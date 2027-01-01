"""Transactional sparse revisions over a session-owned SQLite dataset."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import sqlite3

from metricverity.cleaning import valid_value
from metricverity.cleaning import DUPLICATE, MISSING, SPACE, Finding
from metricverity.cleaning_rules import FORMAT, KEY, OUTLIER, POTENTIAL, RuleBook, normal
from metricverity.disk_findings import encoded, evaluate, packed
from metricverity.disk_transform import bound_transforms, compile_transform, scalar_row
from metricverity.staged_csv import _profile


REVISION_LINEAGE = """WITH RECURSIVE lineage(id) AS (
    SELECT ? UNION SELECT ? UNION SELECT r.parent FROM version_revisions r JOIN lineage ON r.id=lineage.id
)"""


_SCHEMA = """
CREATE TABLE version_heads(role TEXT PRIMARY KEY, head INTEGER NOT NULL);
INSERT INTO version_heads VALUES ('Original', 0);
CREATE TABLE version_rows(role TEXT, source_id INTEGER, payload TEXT NOT NULL, excluded INTEGER NOT NULL,
                          PRIMARY KEY(role, source_id)) WITHOUT ROWID;
CREATE TABLE version_revisions(id INTEGER PRIMARY KEY, role TEXT NOT NULL, parent INTEGER NOT NULL,
                               action TEXT NOT NULL, note TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE version_events(revision INTEGER, source_id INTEGER, before TEXT NOT NULL, after TEXT NOT NULL,
                            before_excluded INTEGER NOT NULL, after_excluded INTEGER NOT NULL,
                            PRIMARY KEY(revision, source_id)) WITHOUT ROWID;
CREATE TABLE version_transforms(revision INTEGER PRIMARY KEY, definition TEXT NOT NULL);
CREATE TABLE version_redo(role TEXT, revision INTEGER, PRIMARY KEY(role, revision)) WITHOUT ROWID;
CREATE TABLE version_navigation(id INTEGER PRIMARY KEY, role TEXT NOT NULL, previous INTEGER NOT NULL,
                                current INTEGER NOT NULL, action TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE review_cache(role TEXT PRIMARY KEY, signature TEXT NOT NULL);
CREATE TABLE review_findings(role TEXT NOT NULL,row INTEGER NOT NULL,col TEXT NOT NULL,kind TEXT NOT NULL,
                             issue TEXT NOT NULL, PRIMARY KEY(role,row,col,kind)) WITHOUT ROWID;
CREATE TABLE review_decisions(revision INTEGER NOT NULL,row INTEGER NOT NULL,col TEXT NOT NULL,kind TEXT NOT NULL,
                              issue TEXT NOT NULL,status TEXT NOT NULL,result TEXT,
                              PRIMARY KEY(revision,row,col,kind)) WITHOUT ROWID;
"""


class DiskVersions:
    def __init__(self, path, headers, profile, budget_pages):
        self.path, self.headers, self.baseline = path, headers, profile
        self.budget_pages = budget_pages
        self._profiles = {}
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.create_function("fold_finding", 1, lambda value: value.casefold() if value is not None else "", deterministic=True)
            db.execute("PRAGMA temp_store=FILE")
            db.execute("PRAGMA cache_size=-512")
            db.execute(f"PRAGMA max_page_count={self.budget_pages}")
            db.execute("BEGIN IMMEDIATE")
            with db:
                yield db

    @staticmethod
    def head(db, role):
        row = db.execute("SELECT head FROM version_heads WHERE role=?", (role,)).fetchone()
        if row is None:
            raise ValueError("The requested dataset version does not exist.")
        return row[0]

    def fork(self):
        with self.transaction() as db:
            parent = self.head(db, "Original")
            db.execute("INSERT INTO version_heads VALUES ('Cleaned', 0)")
            db.execute("INSERT INTO version_rows SELECT 'Cleaned', source_id, payload, excluded "
                       "FROM version_rows WHERE role='Original'")
            db.execute("INSERT INTO version_navigation(role,previous,current,action) VALUES ('Cleaned',?,0,'Fork')",
                       (parent,))
        return parent

    @staticmethod
    def view(db, role, *, base=False):
        if role not in {"Original", "Cleaned"}:
            raise ValueError("Choose a valid dataset version.")
        view = "revision_base" if base else "records"
        db.execute(f"""CREATE TEMP VIEW {view} AS
            SELECT b.source_id, coalesce(v.payload,b.payload) AS payload, b.first_id, 0 AS excluded
            FROM main.records b LEFT JOIN main.version_rows v
            ON v.source_id=b.source_id AND v.role='{role}'
            WHERE coalesce(v.excluded,b.excluded)=0""")

    @staticmethod
    def select_revision(db, role, revision=None):
        head = DiskVersions.head(db, role)
        if revision is not None and (type(revision) is not int or not 0 <= revision <= 2**63 - 1 or
                revision and not db.execute("SELECT 1 FROM version_revisions WHERE id=? AND role=?",
                                            (revision, role)).fetchone()):
            raise ValueError("That revision does not belong to the selected dataset version.")
        return head, head if revision is None else revision

    @staticmethod
    def fork_revision(db, role):
        if role != "Cleaned":
            return 0
        fork = db.execute("SELECT previous FROM version_navigation WHERE role=? AND action='Fork'", (role,)).fetchone()
        return fork[0] if fork else 0

    @staticmethod
    def historical_view(db, role, revision, *, base=False):
        """Project the latest event for each touched row in the requested ancestry."""
        db.execute("CREATE TEMP TABLE export_rows(source_id INTEGER PRIMARY KEY,payload TEXT,excluded INTEGER)")
        db.execute("INSERT INTO export_rows " + REVISION_LINEAGE + """,
            ranked AS (
                SELECT source_id,after,after_excluded,
                       row_number() OVER(PARTITION BY source_id ORDER BY revision DESC) AS priority
                FROM version_events JOIN lineage ON revision=lineage.id
            )
            SELECT source_id,after,after_excluded FROM ranked WHERE priority=1""",
                   (revision, DiskVersions.fork_revision(db, role)))
        view = "revision_base" if base else "records"
        db.execute(f"""CREATE TEMP VIEW {view} AS
            SELECT r.source_id, coalesce(e.payload,r.payload) AS payload, r.first_id, 0 AS excluded
            FROM main.records r LEFT JOIN export_rows e USING(source_id)
            WHERE coalesce(e.excluded,r.excluded)=0""")

    def receipt(self, db, role, revision, source_records, columns):
        cache = self._profiles.get(role)
        if cache is not None and cache[0] == revision:
            return cache[1]
        if role == "Original" and revision == 0:
            return source_records, self.baseline
        count, = db.execute("SELECT COUNT(*) FROM records").fetchone()
        duplicates, = db.execute("SELECT coalesce(sum(n-1),0) FROM (SELECT count(*) n FROM revision_base GROUP BY payload)").fetchone()
        db.execute("CREATE TEMP TABLE distinct_cells (column_id INTEGER, value TEXT, "
                   "PRIMARY KEY(column_id,value)) WITHOUT ROWID")
        receipt = count, _profile(db, columns, {}, duplicates)
        self._profiles[role] = (revision, receipt)
        return receipt

    def benchmark_receipt(self, db, columns, mapping):
        """Compute a fresh profile in the pinned reader's file-backed temp store."""
        from metricverity.cleaning import DATE, NUMBER

        rules = {column: rule for column, rule in self.baseline[2].items()
                 if column in columns and column not in mapping.values()}
        for semantic, rule in (("Revenue", NUMBER), ("Cost", NUMBER), ("Transaction date", DATE)):
            if mapping.get(semantic) in columns:
                rules[mapping[semantic]] = rule
        records, = db.execute("SELECT count(*) FROM records").fetchone()
        duplicates, = db.execute("""SELECT coalesce(sum(n-1),0)
            FROM (SELECT count(*) n FROM records GROUP BY payload)""").fetchone()
        db.execute("CREATE TEMP TABLE distinct_cells (column_id INTEGER, value TEXT, "
                   "PRIMARY KEY(column_id,value)) WITHOUT ROWID")
        return records, _profile(db, columns, mapping, duplicates, source_rules=rules)

    def _revision(self, db, role, expected, action, note):
        if self.head(db, role) != expected:
            raise ValueError("The dataset changed. Review the current revision and try again.")
        if not isinstance(note, str) or not note.strip() or len(note) > 2000:
            raise ValueError("Enter a verification note of up to 2,000 characters.")
        revision = db.execute(
            "INSERT INTO version_revisions(role,parent,action,note) VALUES (?,?,?,?)",
            (role, expected, action, note.strip()),
        ).lastrowid
        return revision

    def transform(self, role, expected, spec, note):
        with self.transaction() as db:
            revision = self._revision(db, role, expected, "Apply calculated column", note)
            columns, _ = bound_transforms(db, self.headers, expected, self.fork_revision(db, role))
            compile_transform(columns, spec)
            if (target := scalar_row(spec)) is not None:
                self.view(db, role)
                if db.execute("SELECT 1 FROM records WHERE source_id=?", (target,)).fetchone() is None:
                    raise ValueError("Choose a source row currently retained in this revision.")
            db.execute("INSERT INTO version_transforms VALUES (?,?)",
                       (revision, json.dumps(spec, ensure_ascii=False, separators=(",", ":"))))
            self._publish(db, role, revision)
        return revision

    @staticmethod
    def _publish(db, role, revision):
        db.execute("UPDATE version_heads SET head=? WHERE role=?", (revision, role))
        db.execute("DELETE FROM version_redo WHERE role=?", (role,))

    @staticmethod
    def _write(db, role, revision, source_id, before, after, excluded, before_excluded=0):
        db.execute("INSERT INTO version_events VALUES (?,?,?,?,?,?)",
                   (revision, source_id, before, after, before_excluded, excluded))
        db.execute("INSERT OR REPLACE INTO version_rows VALUES (?,?,?,?)", (role, source_id, after, excluded))

    def _value(self, column, value, *, clear, rule=None):
        if column not in self.headers:
            raise ValueError("Choose an existing column.")
        if not isinstance(value, str) or "\x00" in value or len(value) > 32767:
            raise ValueError("Enter valid text of at most 32,767 characters.")
        validation_rule = self.baseline[2].get(column) if rule is None else rule
        if not clear and (not value.strip() or not valid_value(value.strip(), validation_rule)):
            raise ValueError("Enter a nonblank value that passes the column validation rule.")
        return self.headers.index(column)

    def edit(self, role, expected, row, column, value, note, *, clear=False, rule=None, mapping=None, policy=None,
             expected_value=None):
        book = (RuleBook.from_profile(self.headers, mapping or {}, policy or {}, self.baseline[2], self.baseline[1])
                if mapping is not None or policy is not None else None)
        index = self._value(column, value, clear=clear and value == "",
                            rule=book.legacy.get(column, "") if book else rule)
        with self.transaction() as db:
            revision = self._revision(db, role, expected, "Set missing" if clear else "Manual edit", note)
            self.view(db, role)
            record = db.execute("SELECT payload FROM records WHERE source_id=?", (row,)).fetchone()
            if record is None:
                raise ValueError("Choose a source row currently present in this version.")
            before, = record
            values = json.loads(before)
            if expected_value is not None and values[index] != expected_value:
                raise ValueError("The current value changed in this version. Review the finding again.")
            if values[index] == value:
                raise ValueError("Enter a different value.")
            if book and (finding := next(book.local_checks(column, value), None)):
                raise ValueError(f"Source row {row}, {column}. {finding[1]}")
            values[index] = value
            after = packed(values)
            issue = Finding(row, column, "Manual correction", json.loads(before)[index], detail="Verified manual correction.")
            self._decision(db, revision, issue, "Manually Corrected", value)
            if book:
                db.execute("CREATE TEMP TABLE review_changes(row INTEGER PRIMARY KEY,before TEXT,after TEXT,removed INTEGER,"
                           "before_removed INTEGER DEFAULT 0)")
                db.execute("INSERT INTO review_changes VALUES (?,?,?,0,0)", (row, before, after))
                self._validate_review(db, book, revision)
            self._write(db, role, revision, row, before, after, 0)
            self._publish(db, role, revision)
        return revision

    @staticmethod
    def _decision(db, revision, issue, status, result):
        db.execute("INSERT INTO review_decisions VALUES (?,?,?,?,?,?,?)",
                   (revision, issue.row, issue.column or "", issue.kind, encoded(issue), status, result))

    def _review_context(self, db, role, expected, mapping, policy):
        if self.head(db, role) != expected:
            raise ValueError("The dataset changed. Refresh the findings and review again.")
        self.view(db, role)
        book = RuleBook.from_profile(self.headers, mapping, policy, self.baseline[2], self.baseline[1])
        data_revision, = db.execute("""WITH RECURSIVE lineage(id) AS (
            SELECT ? UNION SELECT r.parent FROM version_revisions r JOIN lineage ON r.id=lineage.id
        ) SELECT coalesce(max(id),0) FROM lineage WHERE EXISTS (
            SELECT 1 FROM version_events WHERE revision=lineage.id
        )""", (expected,)).fetchone()
        signature = packed([data_revision, sorted(mapping.items()), policy])
        cached = db.execute("SELECT signature FROM review_cache WHERE role=?", (role,)).fetchone()
        if cached != (signature,):
            db.execute("DELETE FROM review_findings WHERE role=?", (role,))
            db.executemany("INSERT INTO review_findings VALUES (?,?,?,?,?)", (
                (role, issue.row, issue.column or "", issue.kind, encoded(issue))
                for issue in evaluate(db, book, self.headers)
            ))
            db.execute("INSERT OR REPLACE INTO review_cache VALUES (?,?)", (role, signature))
        fork = db.execute("SELECT previous FROM version_navigation WHERE role='Cleaned' AND action='Fork'").fetchone()
        inherited = fork[0] if role == "Cleaned" and fork else 0
        db.execute("""CREATE TEMP TABLE review_latest AS
            WITH RECURSIVE lineage(id) AS (
                SELECT ? UNION SELECT ? UNION SELECT r.parent FROM version_revisions r JOIN lineage ON r.id=lineage.id
            ), latest AS (
                SELECT d.*, r.note, row_number() OVER(PARTITION BY d.row,d.col,d.kind ORDER BY d.revision DESC) AS priority
                FROM review_decisions d JOIN lineage ON lineage.id=d.revision JOIN version_revisions r ON r.id=d.revision
            ) SELECT * FROM latest WHERE priority=1""", (expected, inherited))
        db.execute("CREATE UNIQUE INDEX temp.review_lookup ON review_latest(row,col,kind)")
        return book

    def _selection(self, role, status, kind, query, search_by=None):
        if status in {"Pending", "Open"}:
            sql = """SELECT f.row,f.col,f.kind,f.issue,'Pending' AS status,NULL AS result,NULL AS note
                     FROM review_findings f LEFT JOIN review_latest d USING(row,col,kind)
                     WHERE f.role=? AND (d.status IS NULL OR d.status<>'Rejected' OR d.issue<>f.issue)"""
            if status == "Open":
                sql = """SELECT f.row,f.col,f.kind,f.issue,
                         CASE WHEN d.status='Rejected' AND d.issue=f.issue THEN 'Rejected' ELSE 'Pending' END,
                         NULL,NULL FROM review_findings f LEFT JOIN review_latest d USING(row,col,kind)
                         WHERE f.role=?"""
            args = [role]
        else:
            sql = "SELECT row,col,kind,issue,status,result,note FROM review_latest WHERE (?='Reviewed' OR status=?)"
            args = [status, status]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        if query and search_by == ("row", None):
            sql = f"SELECT q.* FROM ({sql}) q WHERE CAST(q.row AS TEXT)=?"
            args.append(query.strip())
        elif query and search_by is not None and search_by[0] == "column":
            if search_by[1] not in self.headers:
                raise ValueError("Choose an available search column.")
            path = f"$[{self.headers.index(search_by[1])}]"
            sql = (f"SELECT q.* FROM ({sql}) q JOIN main.records b ON b.source_id=q.row "
                   "LEFT JOIN records r ON r.source_id=q.row "
                   "WHERE instr(fold_finding(json_extract(b.payload,?)),?)>0 "
                   "OR instr(fold_finding(json_extract(r.payload,?)),?)>0")
            args.extend((path, query.casefold(), path, query.casefold()))
        elif query and search_by == ("value", None):
            sql = (f"SELECT q.* FROM ({sql}) q JOIN main.records b ON b.source_id=q.row "
                   "WHERE instr(fold_finding(json_extract(q.issue,'$.value')),?)>0 OR "
                   "instr(fold_finding(CASE WHEN q.col='' THEN b.payload "
                   "ELSE (SELECT j.value FROM json_each(b.payload) j JOIN json_each(?) p ON p.value=j.key WHERE p.key=q.col) END),?)>0")
            args.extend((query.casefold(), packed(dict(zip(self.headers, range(len(self.headers))))), query.casefold()))
        elif query:
            identifiers = [(index, name) for index, name in enumerate(self.headers)
                           if self.baseline[1][name].expected == "Identifier"]
            terms = ["instr(CAST(q.row AS TEXT),?)>0", "instr(lower(q.issue),lower(?))>0"]
            search_args = [query, query]
            for index, _ in identifiers:
                terms.append("instr(lower(json_extract(b.payload,?)),lower(?))>0")
                search_args.extend((f"$[{index}]", query))
            sql = f"SELECT q.* FROM ({sql}) q JOIN main.records b ON b.source_id=q.row WHERE " + " OR ".join(terms)
            args.extend(search_args)
        return sql, args

    def findings(self, role, expected, mapping, policy, *, status="Pending", kind="", query="", search_by=None, offset=0, limit=25):
        with self.transaction() as db:
            self._review_context(db, role, expected, mapping, policy)
            sql, args = self._selection(role, status, kind, query, search_by)
            total, = db.execute(f"SELECT count(*) FROM ({sql})", args).fetchone()
            rows = db.execute(f"SELECT * FROM ({sql}) ORDER BY row,col,kind LIMIT ? OFFSET ?",
                              (*args, limit, offset)).fetchall()
            raw = {row: (json.loads(original), json.loads(current) if current is not None else None)
                   for row, original, current in (
                       db.execute("SELECT b.source_id,b.payload,r.payload FROM main.records b "
                                  "LEFT JOIN records r USING(source_id) WHERE b.source_id=?", (item[0],)).fetchone()
                       for item in rows
                   )}
            counts = {"Pending": db.execute(f"SELECT count(*) FROM ({self._selection(role, 'Pending', '', '')[0]})",
                                           (role,)).fetchone()[0]}
            counts.update(dict(db.execute("SELECT status,count(*) FROM review_latest GROUP BY status")))
            return total, rows, raw, counts

    def finding_summary(self, role, expected, mapping, policy, *, reviewed=False, open_findings=False):
        with self.transaction() as db:
            self._review_context(db, role, expected, mapping, policy)
            sql, args = self._selection(role, "Reviewed" if reviewed else "Open" if open_findings else "Pending", "", "")
            categories = dict(db.execute(f"SELECT kind,count(*) FROM ({sql}) GROUP BY kind", args))
            unique, = db.execute("SELECT count(DISTINCT row) FROM review_latest").fetchone()
            return categories, unique

    def _selected_findings(self, db, role, selection):
        scopes, included, excluded = selection
        db.execute("CREATE TEMP TABLE selected_findings(row INTEGER,col TEXT,kind TEXT,issue TEXT,"
                   "PRIMARY KEY(row,col,kind)) WITHOUT ROWID")
        for kind, query, field in scopes:
            sql, args = self._selection(role, "Open", kind, query, field)
            db.execute(f"INSERT OR IGNORE INTO selected_findings SELECT row,col,kind,issue FROM ({sql})", args)
        db.executemany("INSERT OR IGNORE INTO selected_findings VALUES (?,?,?,?)", included)
        db.executemany("DELETE FROM selected_findings WHERE (row,col,kind,issue)=(?,?,?,?)", excluded)

    def selected_exclusions(self, role, expected, mapping, policy, scope, excluded):
        if not excluded:
            return ()
        with self.transaction() as db:
            self._review_context(db, role, expected, mapping, policy)
            self._selected_findings(db, role, ((), excluded, ()))
            sql, args = self._selection(role, "Open", *scope)
            return db.execute(f"SELECT f.* FROM selected_findings f JOIN ({sql}) USING(row,col,kind,issue)",
                              args).fetchall()

    def category_values(self, role, expected, column, value):
        with self.transaction() as db:
            if self.head(db, role) != expected:
                raise ValueError("The dataset changed. Refresh the findings and review again.")
            self.view(db, role)
            db.create_function("normalize_category", 1, normal, deterministic=True)
            path = f"$[{self.headers.index(column)}]"
            return tuple(label for label, in db.execute("""SELECT DISTINCT json_extract(payload,?) AS label
                FROM records WHERE normalize_category(json_extract(payload,?))=? ORDER BY label LIMIT 100""",
                (path, path, normal(value))))

    def review_selection(self, role, expected, mapping, policy, selection, scope, visible):
        if not selection[0] and not selection[1]:
            return 0, 0, set(), ()
        with self.transaction() as db:
            self._review_context(db, role, expected, mapping, policy)
            self._selected_findings(db, role, selection)
            selected = {item for item in visible if db.execute(
                "SELECT 1 FROM selected_findings WHERE (row,col,kind,issue)=(?,?,?,?)", item).fetchone()}
            match, args = self._selection(role, "Open", *scope)
            total, = db.execute("SELECT count(*) FROM selected_findings").fetchone()
            inside, = db.execute(f"SELECT count(*) FROM selected_findings JOIN ({match}) USING(row,col,kind,issue)",
                                 args).fetchone()
            pending, args = self._selection(role, "Pending", scope[0], "")
            groups = db.execute(f"""SELECT kind,col,count(*),
                sum(json_extract(issue,'$.proposed') IS NOT NULL), sum(json_extract(issue,'$.safe'))
                FROM selected_findings f JOIN ({pending}) USING(row,col,kind,issue)
                WHERE kind<>? OR NOT EXISTS (SELECT 1 FROM review_latest d
                    WHERE (d.row,d.col,d.kind)=(f.row,f.col,f.kind) AND d.status='Rejected')
                GROUP BY kind,col ORDER BY kind,col""", (*args, DUPLICATE)).fetchall()
            return total, inside, selected, groups

    def reviewed_rows(self, role, expected, mapping, policy, status, *, offset=0, limit=100):
        with self.transaction() as db:
            self._review_context(db, role, expected, mapping, policy)
            counts = dict(db.execute("SELECT status,count(*) FROM review_latest GROUP BY status"))
            unique, = db.execute("SELECT count(DISTINCT row) FROM review_latest").fetchone()
            sql, args = self._selection(role, status, "", "")
            total, = db.execute(f"SELECT count(DISTINCT row) FROM ({sql})", args).fetchone()
            rows = db.execute(f"""SELECT q.row,group_concat(DISTINCT status),r.source_id IS NULL
                FROM ({sql}) q LEFT JOIN records r ON r.source_id=q.row
                GROUP BY q.row ORDER BY q.row LIMIT ? OFFSET ?""", (*args, limit, offset)).fetchall()
            return unique, counts, total, rows

    def decide(self, role, expected, mapping, policy, action, note, *, kind="", query="", target=None,
               selected=(), value=None, search_by=None, eligibility=None, preview=False,
               selection=None, bulk_field=None, preview_page=None, clear=False,
               include_targets=False, expected_targets=None):
        if action not in {"Approve", "Reject", "Manually Corrected"}:
            raise ValueError("Choose an available review decision.")
        with self.transaction() as db:
            book = self._review_context(db, role, expected, mapping, policy)
            sql, args = self._selection(role, "Pending", kind, query, search_by)
            prior = None
            if target is not None:
                sql = "SELECT row,col,kind,issue FROM review_findings WHERE role=? AND (row,col,kind,issue)=(?,?,?,?)"
                args = [role, *target]
                if action in {"Reject", "Manually Corrected", "Approve"}:
                    prior = db.execute("SELECT revision,result FROM review_latest WHERE "
                                       "(row,col,kind,issue)=(?,?,?,?) AND status IN ('Approved','Manually Corrected')",
                                       target).fetchone()
                    if prior and (action != "Approve" or target[1]):
                        sql, args = "SELECT ? AS row,? AS col,? AS kind,? AS issue", target
                    elif action == "Approve":
                        prior = None
            else:
                sql = f"SELECT row,col,kind,issue FROM ({sql})"
                if selected:
                    db.execute("CREATE TEMP TABLE review_selected(row INTEGER,col TEXT,kind TEXT,issue TEXT, "
                               "PRIMARY KEY(row,col,kind)) WITHOUT ROWID")
                    db.executemany("INSERT INTO review_selected VALUES (?,?,?,?)", selected)
                    sql = f"SELECT f.* FROM ({sql}) f JOIN review_selected USING(row,col,kind,issue)"
            if selection is not None and target is None:
                self._selected_findings(db, role, selection)
                sql = f"SELECT f.* FROM ({sql}) f JOIN selected_findings USING(row,col,kind,issue)"
            if eligibility == "duplicates" and action == "Approve" and target is None:
                sql = (f"SELECT q.* FROM ({sql}) q WHERE q.kind=? AND NOT EXISTS "
                       "(SELECT 1 FROM review_latest d WHERE (d.row,d.col,d.kind)=(q.row,q.col,q.kind) "
                       "AND d.status='Rejected')")
                args = (*args, DUPLICATE)
            elif eligibility == "replacements" and action == "Manually Corrected" and target is None:
                sql = f"SELECT * FROM ({sql}) WHERE kind IN (?,?) AND col<>''"
                args = (*args, MISSING, OUTLIER)
            elif eligibility == "custom" and action == "Manually Corrected" and bulk_field:
                sql = f"SELECT * FROM ({sql}) WHERE kind=? AND col=? AND col<>''"
                args = (*args, *bulk_field)
            elif eligibility == "suggested" and action == "Approve":
                sql = f"SELECT * FROM ({sql}) WHERE kind NOT IN (?,?,?,?,?) AND json_extract(issue,'$.proposed') IS NOT NULL"
                args = (*args, DUPLICATE, MISSING, OUTLIER, SPACE, FORMAT)
            elif eligibility == "safe" and action == "Approve":
                sql = f"SELECT * FROM ({sql}) WHERE json_extract(issue,'$.safe')=1"
            elif eligibility == "format" and action == "Approve":
                sql = f"SELECT * FROM ({sql}) WHERE kind IN (?,?) AND json_extract(issue,'$.proposed') IS NOT NULL AND json_extract(issue,'$.safe')=0"
                args = (*args, SPACE, FORMAT)
            elif eligibility is not None:
                raise ValueError("Choose a bulk operation available for this version.")
            if preview:
                return db.execute(f"SELECT count(*) FROM ({sql})", args).fetchone()[0]
            db.execute(f"CREATE TEMP TABLE review_targets AS {sql}", args)
            if not (count := db.execute("SELECT count(*) FROM review_targets").fetchone()[0]):
                raise ValueError("No current findings match this review.")
            if selected and eligibility is None and count != len(selected):
                raise ValueError("Some selected findings changed. Review the current results and try again.")
            targets = None
            if include_targets or expected_targets is not None:
                receipt = sha256()
                for row in db.execute("SELECT * FROM review_targets ORDER BY row,col,kind"):
                    receipt.update(packed(row).encode())
                    receipt.update(b"\n")
                targets = receipt.hexdigest()
                if expected_targets is not None and targets != expected_targets:
                    raise ValueError("The selected findings changed in this version. Preview the action again.")
            if preview_page is not None:
                db.execute("SAVEPOINT preview_decision")
            revision = self._revision(db, role, expected, action, note)
            db.execute("CREATE TEMP TABLE review_changes(row INTEGER PRIMARY KEY,before TEXT,after TEXT,removed INTEGER,"
                       "before_removed INTEGER DEFAULT 0)")
            for row, col, kind, payload in db.execute("SELECT * FROM review_targets ORDER BY row,col,kind"):
                issue = Finding(**json.loads(payload))
                status = {"Approve": "Approved", "Reject": "Rejected", "Manually Corrected": action}[action]
                if action == "Reject":
                    if prior:
                        self._reverse_decision(db, role, issue, prior)
                    self._decision(db, revision, issue, status, issue.value)
                    continue
                before, = db.execute("SELECT payload FROM records WHERE source_id=?", (row,)).fetchone()
                existing = db.execute("SELECT after,removed FROM review_changes WHERE row=?", (row,)).fetchone()
                if existing and existing[1]:
                    raise ValueError("The review would both remove and change the same record. Narrow the selection.")
                if not col:
                    if action != "Approve" or existing:
                        raise ValueError("Approve a verified duplicate separately from cell corrections.")
                    if not issue.peer or not db.execute("SELECT 1 FROM records WHERE source_id=?", (issue.peer,)).fetchone():
                        raise ValueError("The matching source record must remain.")
                    db.execute("INSERT INTO review_changes(row,before,after,removed) VALUES (?,?,?,1)", (row, before, before))
                    self._decision(db, revision, issue, status, None)
                    continue
                replacement = value if action == "Manually Corrected" else issue.proposed
                before_value = prior[1] if prior else issue.value
                if replacement is None or (not clear and not replacement.strip()) or replacement == before_value:
                    raise ValueError("One or more findings require a verified custom replacement.")
                index = self._value(col, replacement, clear=clear and replacement == "", rule=book.legacy.get(col, ""))
                if kind == SPACE and replacement != replacement.strip():
                    raise ValueError("Remove surrounding spaces to resolve a whitespace finding.")
                if detail := next(book.local_checks(col, replacement), None):
                    raise ValueError(f"Source row {row}, {col}. {detail[1]}")
                values = json.loads(existing[0] if existing else before)
                if prior:
                    self._check_latest_field(db, issue, prior[0])
                if values[index] != before_value and values[index] != replacement:
                    raise ValueError("The review proposes conflicting changes for one cell.")
                values[index] = replacement
                db.execute("INSERT OR REPLACE INTO review_changes(row,before,after,removed) VALUES (?,?,?,0)",
                           (row, before, packed(values)))
                self._decision(db, revision, issue, status, replacement)
            self._validate_review(db, book, revision)
            if preview_page is not None:
                rows = db.execute("""SELECT d.issue,d.status,d.result FROM review_decisions d
                    WHERE d.revision=? ORDER BY d.row,d.col,d.kind LIMIT 10 OFFSET ?""",
                    (revision, (preview_page - 1) * 10)).fetchall()
                db.execute("ROLLBACK TO preview_decision")
                db.execute("RELEASE preview_decision")
                return (count, rows, targets) if include_targets else (count, rows)
            for row, before, after, removed, was_removed in db.execute("SELECT * FROM review_changes"):
                self._write(db, role, revision, row, before, after, removed, was_removed)
            self._publish(db, role, revision)
            return count

    def _reverse_decision(self, db, role, issue, prior):
        revision, result = prior
        self._check_latest_field(db, issue, revision)
        current = db.execute("SELECT payload,excluded FROM version_rows WHERE role=? AND source_id=?",
                             (role, issue.row)).fetchone()
        if current is None:
            raise ValueError("This decision no longer represents the current record.")
        before, excluded = current
        after = before
        if issue.column is not None:
            index = self.headers.index(issue.column)
            values = json.loads(before)
            if excluded or values[index] != result:
                raise ValueError("The corrected value has changed since this decision.")
            values[index] = issue.value
            after = packed(values)
        elif not excluded:
            raise ValueError("The record has already been restored.")
        db.execute("INSERT INTO review_changes VALUES (?,?,?,0,?)", (issue.row, before, after, excluded))

    @staticmethod
    def _check_latest_field(db, issue, revision):
        if db.execute("SELECT 1 FROM review_latest WHERE row=? AND col=? AND revision>? AND status<>'Rejected'",
                      (issue.row, issue.column or "", revision)).fetchone():
            raise ValueError("A newer correction affects this field. Review that decision first.")

    def _validate_review(self, db, book, revision):
        db.execute("""CREATE TEMP VIEW review_final AS
            SELECT r.source_id,coalesce(c.after,r.payload) AS payload
            FROM records r LEFT JOIN review_changes c ON r.source_id=c.row WHERE coalesce(c.removed,0)=0
            UNION ALL SELECT row,after FROM review_changes WHERE before_removed=1 AND removed=0""")
        for payload in db.execute("SELECT issue FROM review_decisions WHERE revision=? AND col='' AND status='Approved'",
                                  (revision,)):
            issue = Finding(**json.loads(payload[0]))
            peer = db.execute("SELECT payload FROM review_final WHERE source_id=?", (issue.peer,)).fetchone()
            if not peer:
                raise ValueError("The verified matching record would also be removed.")
            before, = db.execute("SELECT before FROM review_changes WHERE row=?", (issue.row,)).fetchone()
            a, b = json.loads(before), json.loads(peer[0])
            matches = (a == b if issue.kind == DUPLICATE else
                       list(map(normal, a)) == list(map(normal, b)) if issue.kind == POTENTIAL else
                       all(a[self.headers.index(key)] == b[self.headers.index(key)] for key in book.key))
            if not matches:
                raise ValueError("The matching record would no longer satisfy the duplicate rule.")
        paths = {name: f"$[{index}]" for index, name in enumerate(self.headers)}
        db.execute("CREATE TEMP TABLE final_reference(field TEXT,value TEXT, PRIMARY KEY(field,value)) WITHOUT ROWID")
        for name in {rule[field] for rule in book.relationships for field in ("column", "references")}:
            db.execute("INSERT INTO final_reference SELECT ?,json_extract(payload,?) FROM review_final GROUP BY 2",
                       (name, paths[name]))

        def contains(name, value):
            return db.execute("SELECT 1 FROM final_reference WHERE field=? AND value=?", (name, value)).fetchone() is not None

        if book.key and db.execute("SELECT 1 FROM review_decisions WHERE revision=? AND status<>'Rejected' AND col IN (" +
                                  ",".join("?" for _ in book.key) + ") LIMIT 1", (revision, *book.key)).fetchone():
            key_args = tuple(paths[name] for name in book.key)
            fields = ",".join("json_extract(payload,?)" for _ in book.key)
            db.execute("CREATE TEMP TABLE final_keys(k TEXT PRIMARY KEY,n INTEGER) WITHOUT ROWID")
            db.execute(f"INSERT INTO final_keys SELECT json_array({fields}),count(*) FROM review_final GROUP BY 1",
                       key_args)
        for row, col in db.execute("SELECT row,col FROM review_decisions WHERE revision=? AND col<>'' AND status<>'Rejected'", (revision,)):
            payload, = db.execute("SELECT after FROM review_changes WHERE row=?", (row,)).fetchone()
            values = json.loads(payload)
            if detail := next(book.context_checks(col, lambda name: values[self.headers.index(name)], contains), None):
                raise ValueError(f"Source row {row}, {col}. {detail[1]}")
            if col in book.key:
                key = [values[self.headers.index(name)] for name in book.key]
                if all(value.strip() for value in key):
                    if db.execute("SELECT 1 FROM final_keys WHERE k=json(?) AND n>1", (packed(key),)).fetchone():
                        raise ValueError("The replacement duplicates the configured unique key.")
        for rule in book.relationships:
            parent = rule["references"]
            for (value,) in db.execute("SELECT DISTINCT json_extract(before,?) FROM review_changes", (paths[parent],)):
                if value.strip() and not contains(parent, value) and contains(rule["column"], value):
                    raise ValueError("The change would remove a referenced value.")

    def _targets(self, operation, column, match):
        if operation == "Remove exact duplicates":
            return ("SELECT source_id,payload FROM (SELECT source_id,payload,"
                    "row_number() OVER (PARTITION BY payload ORDER BY source_id) AS n FROM records) WHERE n>1", ())
        path = f"$[{self.headers.index(column)}]"
        if operation == "Fill missing values":
            return "SELECT source_id,payload FROM records WHERE is_blank(json_extract(payload,?))", (path,)
        if operation == "Replace exact value":
            return "SELECT source_id,payload FROM records WHERE json_extract(payload,?)=?", (path, match)
        raise ValueError("Choose an available bulk operation.")

    def bulk(self, role, expected, operation, column, match, value, note=None, *, rule=None):
        duplicate = operation == "Remove exact duplicates"
        index = None if duplicate else self._value(column, value, clear=False, rule=rule)
        if operation == "Replace exact value" and match == value:
            raise ValueError("Choose a replacement different from the current value.")
        with self.transaction() as db:
            if self.head(db, role) != expected:
                raise ValueError("The dataset changed. Preview this operation again.")
            self.view(db, role)
            db.create_function("is_blank", 1, lambda cell: not cell.strip(), deterministic=True)
            sql, args = self._targets(operation, column, match)
            if note is None:
                return db.execute(f"SELECT count(*) FROM ({sql})", args).fetchone()[0]
            revision = self._revision(db, role, expected, operation, note)
            db.execute(f"CREATE TEMP TABLE targets AS {sql}", args)
            count = 0
            for row, before in db.execute("SELECT source_id,payload FROM targets ORDER BY source_id"):
                after = before
                if not duplicate:
                    values = json.loads(before)
                    values[index] = value
                    after = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
                self._write(db, role, revision, row, before, after, int(duplicate))
                issue = Finding(row, None if duplicate else column, operation,
                                before if duplicate else json.loads(before)[index], detail=operation)
                self._decision(db, revision, issue, "Approved", None if duplicate else value)
                count += 1
            if not count:
                raise ValueError("No records match this operation.")
            self._publish(db, role, revision)
            return count

    @staticmethod
    def _replay(db, role, revision, forward):
        value, flag = ("after", "after_excluded") if forward else ("before", "before_excluded")
        db.execute(f"INSERT OR REPLACE INTO version_rows SELECT ?,source_id,{value},{flag} "
                   "FROM version_events WHERE revision=?", (role, revision))

    def move(self, role, expected, action, target=None):
        with self.transaction() as db:
            head = self.head(db, role)
            if head != expected:
                raise ValueError("The dataset changed. Review the current revision and try again.")
            parents = dict(db.execute("SELECT id,parent FROM version_revisions WHERE role=?", (role,)))
            if action == "Undo" and head:
                target = parents[head]
                db.execute("INSERT INTO version_redo VALUES (?,?)", (role, head))
            elif action == "Redo":
                target = self._redo_revision(db, role, head)
                if target is None:
                    raise ValueError("There is no revision to redo.")
                db.execute("DELETE FROM version_redo WHERE role=? AND revision=?", (role, target))
            elif action == "Restore revision" and (target == 0 or target in parents):
                db.execute("DELETE FROM version_redo WHERE role=?", (role,))
            else:
                raise ValueError("Choose an available history action.")
            ancestors, cursor = {0}, target
            while cursor:
                ancestors.add(cursor)
                cursor = parents[cursor]
            while head not in ancestors:
                self._replay(db, role, head, False)
                head = parents[head]
            forward, cursor = [], target
            while cursor != head:
                forward.append(cursor)
                cursor = parents[cursor]
            for revision in reversed(forward):
                self._replay(db, role, revision, True)
            db.execute("UPDATE version_heads SET head=? WHERE role=?", (target, role))
            db.execute("INSERT INTO version_navigation(role,previous,current,action) VALUES (?,?,?,?)",
                       (role, expected, target, action))
        return target

    @staticmethod
    def _redo_revision(db, role, head):
        row = db.execute("SELECT id FROM version_revisions JOIN version_redo ON id=revision "
                         "WHERE version_redo.role=? AND parent=?", (role, head)).fetchone()
        return row[0] if row else None

    def redo_revision(self, role, head):
        with closing(sqlite3.connect(self.path)) as db:
            return self._redo_revision(db, role, head)

    def history(self, role, *, offset=0, limit=25):
        with closing(sqlite3.connect(self.path)) as db:
            revisions = db.execute("SELECT id,parent,action,note,created FROM version_revisions "
                                   "WHERE role=? ORDER BY id DESC LIMIT ? OFFSET ?", (role, limit, offset)).fetchall()
            count, = db.execute("SELECT count(*) FROM version_revisions WHERE role=?", (role,)).fetchone()
            redo = db.execute("SELECT 1 FROM version_redo WHERE role=? LIMIT 1", (role,)).fetchone() is not None
            return revisions, count, redo

    def transformation(self, revision):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT definition FROM version_transforms WHERE revision=?", (revision,)).fetchone()
            return json.loads(row[0]) if row else None

    def audit(self, role, revision, *, offset=0, limit=25):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT source_id,before,after,after_excluded FROM version_events "
                              "JOIN version_revisions ON id=revision WHERE role=? AND revision=? "
                              "ORDER BY source_id LIMIT ? OFFSET ?", (role, revision, limit, offset)).fetchall()

    def review_audit(self, role, revision, *, offset=0, limit=25):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT row,col,kind,status,issue,result,note FROM review_decisions "
                              "JOIN version_revisions ON id=revision WHERE role=? AND revision=? "
                              "ORDER BY row,col,kind LIMIT ? OFFSET ?", (role, revision, limit, offset)).fetchall()

    def navigation(self, role, *, offset=0, limit=25):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT previous,current,action,created FROM version_navigation WHERE role=? "
                              "ORDER BY id DESC LIMIT ? OFFSET ?", (role, limit, offset)).fetchall()

    def navigation_generation(self, role):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT coalesce(max(id),0) FROM version_navigation WHERE role=?", (role,)).fetchone()[0]
