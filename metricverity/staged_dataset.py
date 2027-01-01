"""Read-only dataset access over a verified, privately owned SQLite stage."""

from contextlib import closing, contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass, replace
from hashlib import file_digest, sha256
import io
import json
from itertools import zip_longest
from math import ceil
from pathlib import Path
import re
from shutil import disk_usage
import sqlite3
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4

from metricverity.exports import write_records_csv
from metricverity.disk_versions import DiskVersions
from metricverity.ingestion import MAX_RECORDS, source_row_label
from metricverity.disk_transform import bound_transforms, project_revision
from metricverity.preferences import ROWS as PAGE_SIZES
from metricverity.staged_csv import JOURNAL_RESERVE, PAGE_BYTES, StagingError, _stage_in, summarize_cents

MAX_READERS = 8
MAX_QUERY_TEXT = 32767
VERSIONS = ("Original", "Cleaned")


class DatasetQueryError(ValueError):
    """An unsupported query, identity, or reader lifecycle operation."""


@dataclass(frozen=True)
class DatasetInfo:
    identity: tuple
    stage_id: str
    version: str
    revision: str
    columns: tuple[str, ...]
    source_records: int
    records: int
    primary_key: tuple[str, ...] = ()

    @property
    def version_identity(self):
        return self.identity, self.version, self.revision

    @property
    def column_count(self):
        return len(self.columns)

    @property
    def excluded(self):
        return self.source_records - self.records


@dataclass(frozen=True)
class TextFilter:
    column: str
    value: str
    mode: str = "contains"


@dataclass(frozen=True)
class Record:
    source_id: int
    values: tuple[str, ...]
    source_page: int | None = None


@dataclass(frozen=True)
class Page:
    columns: tuple[str, ...]
    records: tuple[Record, ...]
    page: int
    page_size: int
    last_page: int
    matching_records: int


class _DigestInput(io.RawIOBase):
    def __init__(self, source):
        self.source = source
        self.digest = sha256()

    def readable(self):
        return True

    def readinto(self, buffer):
        data = self.source.read(len(buffer))
        self.digest.update(data)
        buffer[:len(data)] = data
        return len(data)


def _check_identity(identity, scalable):
    extensions = (".csv", ".tsv", ".xlsx", ".json", ".jsonl", ".ndjson", ".pdf", ".mvdb") if scalable else (".csv",)
    if not isinstance(identity, tuple) or len(identity) != 4:
        raise DatasetQueryError("Use a source identity with locator, supported filename, SHA-256 and a worksheet, record path or PDF table when applicable.")
    locator, filename, digest, worksheet = identity
    parts = locator if isinstance(locator, tuple) else (locator,)
    if (not 1 <= len(parts) <= 4 or any(not isinstance(part, str) or not 1 <= len(part) <= 4096 for part in parts)
            or not isinstance(filename, str) or not 1 <= len(filename) <= 255 or not filename.lower().endswith(extensions)
            or filename.lower().endswith(".mvdb") != (parts[0] == "Database Connection")
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or (not isinstance(worksheet, str) or not worksheet or len(worksheet) > 4096
                if filename.lower().endswith((".xlsx", ".json", ".jsonl", ".ndjson", ".pdf")) else worksheet is not None)):
        raise DatasetQueryError("Use a source identity with locator, supported filename, SHA-256 and a worksheet, record path or PDF table when applicable.")


@contextmanager
def open_staged_dataset(source, identity, *, batch_rows=250, mapping=None, approved_duplicates=(),
                        expected_original_rows=None, scalable=False, progress=None):
    """Own a verified stage. Scalable mode retains disk-backed CSV/TSV rows."""
    _check_identity(identity, scalable)
    temporary = TemporaryDirectory(prefix="metricverity-stage-interface-")
    directory = Path(temporary.name)
    stream = _DigestInput(source)
    excel = identity[1].lower().endswith(".xlsx")
    json_source = identity[1].lower().endswith((".json", ".jsonl", ".ndjson"))
    pdf = identity[1].lower().endswith(".pdf")
    database = identity[1].lower().endswith(".mvdb") and identity[0][0] == "Database Connection"
    structured = excel or json_source or pdf or database
    database_columns = []
    database_details = {}
    pdf_notes = {}
    notes = {"cached": 0, "uncached": 0}
    try:
        options = {}
        if scalable:
            budget = disk_usage(directory).free // 2
            if budget < JOURNAL_RESERVE + PAGE_BYTES:
                raise StagingError("There is insufficient temporary storage to stage the dataset.")
            extension = identity[1].rsplit(".", 1)[-1].lower()
            if structured:
                if file_digest(source, "sha256").hexdigest() != identity[2]:
                    raise DatasetQueryError("Staged bytes do not match the source identity.")
                source.seek(0)
                if excel:
                    from metricverity.staged_xlsx import worksheet_batches

                    batches = worksheet_batches(source, identity[3], directory, budget, batch_rows, progress, notes)
                elif pdf:
                    from metricverity.staged_pdf import pdf_batches

                    batches = pdf_batches(source, identity[3], progress, pdf_notes)
                elif database:
                    from metricverity.database_ingestion import snapshot_batches

                    batches = snapshot_batches(source, batch_rows, progress, database_columns, database_details)
                else:
                    from metricverity.staged_json import json_batches

                    batches = json_batches(source, extension, identity[3], batch_rows, progress)
                options = {"max_store_bytes": budget, "batches": batches, "page_refs": pdf}
            else:
                options = {"max_store_bytes": budget, "upload": (extension, None, progress, batch_rows)}
        input_stream = nullcontext(source) if structured else io.BufferedReader(stream) if scalable else nullcontext(stream)
        batch_context = closing(options["batches"]) if structured else nullcontext()
        with input_stream as buffered, batch_context, _stage_in(
            directory, buffered, batch_rows=batch_rows, mapping=mapping,
            approved_duplicates=approved_duplicates, with_working_profile=True, **options,
        ) as stage:
            if not structured and stream.digest.hexdigest() != identity[2]:
                raise DatasetQueryError("Staged bytes do not match the source identity.")
            if expected_original_rows is not None and any(
                staged != expected for staged, expected in zip_longest(stage.rows(), expected_original_rows)
            ):
                raise DatasetQueryError("Staged values or row lineage differ from the protected baseline.")
            owner = _DatasetOwner(temporary, identity, stage, database_columns)
            owner.xlsx_formula_counts = notes if excel else None
            owner.pdf_notes = pdf_notes if pdf else None
            owner.database_provider = database_details.get("provider")
    except BaseException:
        temporary.cleanup()
        raise
    try:
        yield owner
    finally:
        owner._retire()


class _DatasetOwner:
    def __init__(self, temporary, identity, stage, database_columns=()):
        self._temporary = temporary
        self._uri = (Path(temporary.name) / "records.sqlite3").as_uri() + "?mode=ro"
        self._lock = Lock()
        self._readers = 0
        self._retired = False
        self._disk_bytes = stage.disk["published_bytes"]
        self._budget_pages = (stage.disk["budget_bytes"] - JOURNAL_RESERVE) // PAGE_BYTES
        self.versions = None
        self.references = {}
        self._reference_resources = {}
        from metricverity.disk_evidence import EvidenceStore

        self.evidence = EvidenceStore(Path(temporary.name) / "evidence")
        self.database_columns = tuple(database_columns)
        primary_key = tuple(item["name"] for item in self.database_columns if item["primary"])
        stage_id = uuid4().hex
        revision = sha256()
        id_width = max(4, (stage.records.bit_length() + 7) // 8)
        for (source_id,) in stage._db.execute("SELECT source_id FROM records WHERE excluded = 1 ORDER BY source_id"):
            revision.update(source_id.to_bytes(id_width, "big"))
        self._info = {
            "Original": DatasetInfo(identity, stage_id, "Original", identity[2], stage.headers,
                                    stage.records, stage.records, primary_key),
            "Cleaned": DatasetInfo(identity, stage_id, "Cleaned", revision.hexdigest(), stage.headers,
                                   stage.records, stage.records - stage.excluded, primary_key),
        }
        self._profiles = {
            "Original": (stage.profile, stage.schema, stage.rules, stage.quality),
            "Cleaned": stage.working_profile,
        }

    @property
    def disk_bytes(self):
        """Committed main-file bytes, excluding SQLite-managed query scratch."""
        return self._disk_bytes

    def enable_versions(self):
        with self._lock:
            if self._retired:
                raise DatasetQueryError("The staging owner is closed.")
            if self.versions is None:
                self.versions = DiskVersions(Path(self._temporary.name) / "records.sqlite3",
                                             self._info["Original"].columns, self._profiles["Original"],
                                             self._budget_pages)

    def adopt_reference(self, source, resources, activate):
        key = source.identity[2]
        with self._lock:
            if self._retired or key in self.references or len(self.references) >= 8:
                raise DatasetQueryError("Choose a new reference. A stage supports up to eight connected tables.")
            activate(source)
            self.references[key] = source
            self._reference_resources[key] = resources.pop_all()

    def remove_reference(self, key):
        with self._lock:
            self.references.pop(key)
            resources = self._reference_resources.pop(key)
        resources.close()

    def _retire(self):
        with self._lock:
            self._retired = True
            for resources in self._reference_resources.values():
                resources.close()
            self.references.clear()
            self._reference_resources.clear()
            if not self._readers:
                self._temporary.cleanup()

    @contextmanager
    def reader(self, version="Original", *, include_profile=True, revision=None, benchmark_mapping=None):
        """Lease one thread-local read-only connection to one dataset version."""
        if version not in VERSIONS:
            raise DatasetQueryError("Choose Original or Cleaned.")
        with self._lock:
            if self._retired:
                raise DatasetQueryError("The staging owner is closed.")
            if self._readers == MAX_READERS:
                raise DatasetQueryError(f"One stage supports at most {MAX_READERS} readers.")
            self._readers += 1
        db = None
        try:
            db = sqlite3.connect(self._uri, uri=True)
            db.execute("PRAGMA cache_size = -512")
            db.execute("PRAGMA temp_store = FILE")
            db.create_function("fold_text", 1, str.casefold, deterministic=True)
            info, profile = self._info[version], self._profiles[version]
            if self.versions:
                db.execute("BEGIN")
                head, revision = self.versions.select_revision(db, version, revision)
                if revision == head:
                    self.versions.view(db, version, base=True)
                else:
                    self.versions.historical_view(db, version, revision, base=True)
                columns, operations = bound_transforms(db, info.columns, revision, self.versions.fork_revision(db, version))
                project_revision(db, operations)
                if benchmark_mapping is not None:
                    records, profile = self.versions.benchmark_receipt(db, columns, benchmark_mapping)
                elif include_profile:
                    records, profile = self.versions.receipt(db, version, revision, info.source_records, columns)
                else:
                    records, = db.execute("SELECT count(*) FROM records").fetchone()
                    profile = None
                info = replace(info, revision=str(revision), records=records, columns=columns)
            elif revision is not None:
                raise DatasetQueryError("This dataset does not have revision history.")
            db.execute("PRAGMA query_only = ON")
            reader = _DatasetReader(db, info, profile, self._info["Original"].columns,
                                    self._profiles["Original"][2])
            try:
                yield reader
            finally:
                reader._db = None
        finally:
            try:
                if db is not None:
                    db.close()
            finally:
                with self._lock:
                    self._readers -= 1
                    if self._retired and not self._readers:
                        self._temporary.cleanup()


def _query_text(value):
    if not isinstance(value, str) or len(value) > MAX_QUERY_TEXT or "\x00" in value:
        raise DatasetQueryError(f"Use literal text of at most {MAX_QUERY_TEXT} characters.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise DatasetQueryError("Use valid Unicode text.") from error


def _where(conditions):
    return " WHERE " + " AND ".join(conditions) if conditions else ""


class _DatasetReader:
    def __init__(self, db, info, profile, base_columns=None, source_rules=None):
        self._db = db
        self.info = info
        self._profile = profile
        self._source_rules = source_rules or {}
        self._base_columns = base_columns if base_columns is not None else info.columns
        self._column_paths = {name: f"$[{index}]" for index, name in enumerate(info.columns)}
        self._version_condition = ("excluded = 0",) if info.version == "Cleaned" else ()

    @property
    def source_page_column(self):
        if not self.info.identity[1].lower().endswith(".pdf"):
            return None
        label = "PDF source page"
        columns = {name.casefold() for name in self.info.columns}
        while label.casefold() in columns:
            label += " (reference)"
        return label

    def source_page_for(self, source_id):
        if self.source_page_column:
            row = self._connection().execute("SELECT page FROM source_pages WHERE source_id=?", (source_id,)).fetchone()
            return row[0] if row else None
        return None

    def _page_projection(self):
        return ", (SELECT page FROM source_pages WHERE source_pages.source_id=records.source_id)" if self.source_page_column else ""

    def _record_with_page(self, row):
        return Record(row[0], row[1:-1], row[-1]) if self.source_page_column else Record(row[0], row[1:])

    def _connection(self):
        if self._db is None:
            raise DatasetQueryError("The staging reader is closed.")
        return self._db

    def _path(self, column):
        if not isinstance(column, str) or column not in self._column_paths:
            raise DatasetQueryError("Choose an existing source column.")
        return self._column_paths[column]

    def _selection(self, columns):
        if columns is None:
            columns = self.info.columns
        if not isinstance(columns, (tuple, list)) or not 1 <= len(columns) <= self.info.column_count:
            raise DatasetQueryError("Choose one or more source columns.")
        paths = tuple(self._path(column) for column in columns)
        if len(set(paths)) != len(paths):
            raise DatasetQueryError("Choose each selected column only once.")
        return tuple(columns), paths, ", ".join("json_extract(records.payload, ?)" for _ in paths)

    def profile(self):
        """Return copies of the bounded column profile, schema, rules and quality counts."""
        self._connection()
        if self._profile is None:
            raise DatasetQueryError("Open this dataset with profiling enabled.")
        columns, schema, rules, quality = deepcopy(self._profile)
        return {"columns": columns, "schema": schema, "rules": rules, "quality": quality}

    def mapped_profile(self, mapping):
        """Apply confirmed semantic roles to the profile of this pinned revision."""
        from metricverity.cleaning import DATE, NUMBER
        from metricverity.schema import field_from_formats
        from metricverity.staged_csv import ColumnProfile

        profile = self.profile()
        rules = {}
        for column in self.info.columns:
            if column in (mapping.get("Revenue"), mapping.get("Cost")):
                rules[column] = NUMBER
            elif column == mapping.get("Transaction date"):
                rules[column] = DATE
            elif column not in mapping.values() and column in self._source_rules:
                rules[column] = self._source_rules[column]
        if rules == profile["rules"]:
            return profile
        summaries = {column: ColumnProfile() for column in set(rules) | set(profile["rules"])}
        for record in self.iter_records(columns=tuple(summaries)):
            for summary, value in zip(summaries.values(), record.values, strict=True):
                summary.observe(value)
        for column, summary in summaries.items():
            profile["schema"][column] = field_from_formats(
                column, summary.formats, summary.binary_digits, rule=rules.get(column))
        profile["rules"] = rules
        profile["quality"]["validated_cells"] = sum(summaries[column].present for column in rules)
        profile["quality"]["invalid"] = sum(
            summaries[column].decimal_errors if rule == NUMBER
            else summaries[column].present - summaries[column].valid_dates
            for column, rule in rules.items())
        return profile

    def record(self, source_id, *, columns=None):
        """Look up an exact, one-based logical source record in this version."""
        db = self._connection()
        if type(source_id) is not int or not 1 <= source_id <= max(MAX_RECORDS, self.info.source_records):
            raise DatasetQueryError("Use a source row ID within the supported range.")
        _, paths, projection = self._selection(columns)
        where = _where((*self._version_condition, "source_id = ?"))
        found = db.execute(f"SELECT source_id, {projection}{self._page_projection()} FROM records{where}", (*paths, source_id)).fetchone()
        return self._record_with_page(found) if found else None

    def distinct_values(self, column, *, search="", offset=0, limit=100):
        """Return a bounded, ordered value page and whether more choices remain."""
        _query_text(search)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise DatasetQueryError("Choose a valid distinct-value page.")
        db = self._connection()
        scope = _where(self._version_condition)
        params = [self._path(column)]
        match = ""
        if search:
            match = "WHERE instr(fold_text(value), ?) > 0"
            params.append(search.casefold())
        rows = db.execute(f"WITH values_for_column AS (SELECT json_extract(payload, ?) AS value FROM records{scope}) "
                          f"SELECT DISTINCT value FROM values_for_column {match} "
                          "ORDER BY value COLLATE BINARY LIMIT ? OFFSET ?", (*params, limit + 1, offset))
        choices = tuple(value for (value,) in rows)
        return choices[:limit], len(choices) > limit

    def find_identifier(self, column, value, *, page=1, page_size=25, columns=None):
        """Return every exact business-ID match through bounded pages."""
        self._path(column)
        if column not in self.info.primary_key and self._profile[1][column].expected != "Identifier":
            raise DatasetQueryError("Choose a column inferred as an identifier.")
        return self.page(page, page_size, columns=columns, filters=(TextFilter(column, value, "exact"),))

    def page(self, page=1, page_size=25, *, columns=None, search="", filters=(), sort=None, ascending=True):
        """Resolve a bounded page with exact counts and stable source-ID ties."""
        db = self._connection()
        if type(page_size) is not int or page_size not in PAGE_SIZES:
            raise DatasetQueryError("Use a supported page size of 25, 50, 100 or 500.")
        if page != "last" and (type(page) is not int or not 1 <= page <= max(MAX_RECORDS, self.info.source_records)):
            raise DatasetQueryError("Use a positive page number or 'last'.")
        if type(ascending) is not bool or (sort is None and not ascending):
            raise DatasetQueryError("Descending order requires a supported sort column.")
        names, paths, projection = self._selection(columns)
        _query_text(search)
        conditions, parameters = list(self._version_condition), []
        if search:
            conditions.append("EXISTS (SELECT 1 FROM json_each(records.payload) "
                              "WHERE instr(fold_text(json_each.value), ?) > 0)")
            parameters.append(search.casefold())
        if not isinstance(filters, (tuple, list)) or len(filters) > self.info.column_count:
            raise DatasetQueryError("Use at most one supported filter per source column.")
        seen = set()
        for term in filters:
            if not isinstance(term, TextFilter) or term.mode not in ("contains", "exact"):
                raise DatasetQueryError("Choose literal contains or exact text filters.")
            path = self._path(term.column)
            if path in seen:
                raise DatasetQueryError("Use at most one supported filter per source column.")
            seen.add(path)
            _query_text(term.value)
            if term.mode == "exact":
                conditions.append("json_extract(records.payload, ?) COLLATE BINARY = ?")
                parameters.extend((path, term.value))
            elif term.value:
                conditions.append("instr(fold_text(json_extract(records.payload, ?)), ?) > 0")
                parameters.extend((path, term.value.casefold()))

        select_key, order, sort_parameters = "source_id", "source_id", ()
        if sort is not None:
            select_key += ", json_extract(records.payload, ?) AS sort_value"
            order = f"sort_value COLLATE BINARY {'ASC' if ascending else 'DESC'}, source_id"
            sort_parameters = (self._path(sort),)
        where = _where(conditions)
        matching = self.info.records
        if parameters:
            matching, = db.execute(f"SELECT COUNT(*) FROM records{where}", parameters).fetchone()
        last_page = max(1, ceil(matching / page_size))
        page = last_page if page == "last" else page
        if page > last_page:
            raise DatasetQueryError(f"The requested page exceeds the last page ({last_page}).")
        offset = (page - 1) * page_size

        # The first query sorts only keys and IDs. Project source values after the limit.
        outer_order = order.replace("source_id", "chosen.source_id")
        result = db.execute(
            f"WITH chosen AS MATERIALIZED (SELECT {select_key} FROM records{where} ORDER BY {order} LIMIT ? OFFSET ?) "
            f"SELECT chosen.source_id, {projection}{self._page_projection()} FROM chosen JOIN records USING (source_id) ORDER BY {outer_order}",
            (*sort_parameters, *parameters, page_size, offset, *paths),
        )
        return Page(names, tuple(self._record_with_page(row) for row in result), page, page_size, last_page, matching)

    def iter_records(self, *, columns=None):
        """Stream selected values and stable IDs in source order."""
        db = self._connection()
        _, paths, projection = self._selection(columns)
        where = _where(self._version_condition)
        with closing(db.execute(f"SELECT source_id, {projection}{self._page_projection()} FROM records{where} ORDER BY source_id", paths)) as rows:
            for row in rows:
                yield self._record_with_page(row)

    def source_row_ids(self, *, limit=25, exact=None):
        """Return only a bounded list of retained immutable source identifiers."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise DatasetQueryError("Choose a bounded source-row page.")
        conditions = self._version_condition
        parameters = []
        if exact is not None:
            if type(exact) is not int or not 1 <= exact <= 2**63 - 1:
                return ()
            conditions = (*conditions, "source_id=?")
            parameters.append(exact)
        rows = self._connection().execute(
            f"SELECT source_id FROM records{_where(conditions)} ORDER BY source_id LIMIT ?", (*parameters, limit)
        )
        with closing(rows):
            return tuple(row for (row,) in rows)

    def analytical_rows(self, columns, predicates, order, *, evidence=False, date_column=None):
        """Project and order analytical inputs using constrained SQLite expressions."""
        from metricverity.disk_analysis import comparison_predicate

        db = self._connection()
        names, paths, _ = self._selection(columns)
        aliases = tuple(f"value_{index}" for index in range(len(paths)))
        projection = ", ".join(f"json_extract(payload, ?) AS {name}" for name in aliases)
        terms = []
        for index, (column, operator, value) in enumerate(predicates):
            function = f"analytical_filter_{index}"
            db.create_function(function, 1, comparison_predicate(operator, value), deterministic=True)
            terms.append(f"{function}({aliases[names.index(column)]})")
        condition = " AND ".join(terms) or "1"
        selected = f"CASE WHEN {condition} THEN 1 ELSE 0 END" if evidence else "1"
        filtered = "" if evidence else f" WHERE {condition}"
        order_terms = {column: aliases[names.index(column)] for column in order}
        if date_column in order_terms:
            from metricverity.formulas import other_input

            db.create_function("analytical_date", 1, lambda text: other_input(text, "Transaction date")[0],
                               deterministic=True)
            order_terms[date_column] = f"analytical_date({order_terms[date_column]})"
        ordering = ", ".join(order_terms.values())
        if not ordering:
            ordering = "source_id"
        scope = _where(self._version_condition)
        sql = (f"WITH inputs AS (SELECT source_id,{projection} FROM records{scope}) "
               f"SELECT source_id,{selected},{','.join(aliases)} FROM inputs{filtered} ORDER BY {ordering}")
        with closing(db.execute(sql, paths)) as rows:
            for row, matched, *values in rows:
                yield row, bool(matched), tuple(values)

    def write_csv(self, output, *, columns=None):
        """Write the selected version to a text stream without building an export buffer."""
        names, _, _ = self._selection(columns)
        with closing(self.iter_records(columns=names)) as rows:
            page_column = self.source_page_column
            if page_column:
                names = (*names, page_column)
            write_records_csv(output, source_row_label(self.info.columns), names,
                              ((row.source_id, *row.values, str(row.source_page)) if page_column else
                               (row.source_id, *row.values) for row in rows))

    def write_json(self, output):
        """Stream the selected revision's normalized text cells and stable IDs."""
        output.write("[")
        separator = ""
        label = source_row_label(self.info.columns)
        for row in self.iter_records():
            values = {label: row.source_id, **dict(zip(self.info.columns, row.values, strict=True))}
            output.write(separator + json.dumps(values, ensure_ascii=False, separators=(",", ":")))
            separator = ",\n"
        output.write("]\n")

    def reconciliation_history(self, working_revision, measures):
        from metricverity.disk_impact import revision_history

        columns = self._base_columns
        return revision_history(self._connection(), columns, int(self.info.revision), working_revision, measures)

    def write_audit(self, output, provenance):
        from metricverity.disk_report_exports import write_audit

        write_audit(self._connection(), self.info, output, provenance)

    def summarize(self, amount, group=None):
        """Return supported exact aggregates over one version, using a cursor scan."""
        db = self._connection()
        path = self._path(amount)
        where = _where(self._version_condition)
        # A missing group column means scalar-only execution and allocates no category state.
        if group is None:
            rows = db.execute(f"SELECT json_extract(payload, ?), NULL FROM records{where}", (path,))
        else:
            rows = db.execute(f"SELECT json_extract(payload, ?), json_extract(payload, ?) FROM records{where}",
                              (path, self._path(group)))
        return summarize_cents(rows)
