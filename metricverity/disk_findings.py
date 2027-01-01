"""Complete SQLite-backed evaluation with the shared VM-03 rule book."""

from dataclasses import asdict
from decimal import Decimal
from functools import lru_cache
import json

from metricverity.cleaning import CATEGORIES, DUPLICATE, MISSING, SPACE, Finding
from metricverity.cleaning_rules import CATEGORY, FORMAT, KEY, NUMERIC_TYPES, OUTLIER, POTENTIAL, TYPE, normal, numeric
from metricverity.schema import value_kind


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def evaluate(db, book, columns):
    """Yield findings from the complete active records view, with bounded Python state."""
    paths = {name: f"$[{index}]" for index, name in enumerate(columns)}
    def key(payload, mode):
        values = json.loads(payload)
        if mode == "normalize":
            return packed([normal(value) for value in values]) if any(value.strip() for value in values) else None
        values = [values[columns.index(column)] for column in book.key]
        return packed(values) if values and all(value.strip() for value in values) else None

    db.create_function("review_key", 2, key, deterministic=True)
    db.create_function("review_family", 1, family, deterministic=True)
    db.create_function("review_normal", 1, normal, deterministic=True)
    db.create_function("review_trim", 1, str.strip, deterministic=True)
    decimal = lru_cache(maxsize=1024)(Decimal)
    db.create_collation("review_decimal", lambda a, b: (decimal(a) > decimal(b)) - (decimal(a) < decimal(b)))
    db.execute("CREATE TEMP TABLE review_duplicate(source_id INTEGER,kind TEXT,peer INTEGER, PRIMARY KEY(source_id,kind))")
    for kind, expression in ((DUPLICATE, "payload"), (POTENTIAL, "review_key(payload,'normalize')"),
                             (KEY, "review_key(payload,'key')")):
        if kind == KEY and not book.key:
            continue
        db.execute(f"""INSERT INTO review_duplicate
            WITH groups AS MATERIALIZED (SELECT source_id,{expression} AS k FROM records),
            peers AS (SELECT source_id,min(source_id) OVER(PARTITION BY k) AS peer FROM groups WHERE k IS NOT NULL)
            SELECT source_id,?,peer FROM peers WHERE source_id<>peer
            AND (?<>? OR source_id NOT IN (SELECT source_id FROM review_duplicate WHERE kind=?))""",
                   (kind, kind, POTENTIAL, DUPLICATE))
    for row, kind, peer, payload in db.execute("SELECT d.source_id,d.kind,d.peer,r.payload FROM review_duplicate d "
                                               "JOIN records r ON d.source_id=r.source_id"):
        detail = "" if kind == DUPLICATE else (
            f"The configured unique key matches source row {peer}." if kind == KEY else
            f"Normalization matches source row {peer}. Verify whether both rows represent the same record.")
        yield Finding(row, None, kind, packed(dict(zip(columns, json.loads(payload), strict=True))), peer=peer, detail=detail)

    referenced = {rule["references"] for rule in book.relationships}
    db.execute("CREATE TEMP TABLE review_reference(field TEXT,value TEXT,PRIMARY KEY(field,value)) WITHOUT ROWID")
    for column in referenced:
        db.execute("INSERT INTO review_reference SELECT ?,json_extract(payload,?) FROM records GROUP BY 2",
                   (column, paths[column]))
    contexts = {rule["column"] for rule in (*book.relationships, *book.comparisons)}

    def contains(column, value):
        return db.execute("SELECT 1 FROM review_reference WHERE field=? AND value=?", (column, value)).fetchone() is not None

    for column, path in paths.items():
        rule = book.fields.get(column, {})
        category = (book.types[column] == "Category" or rule.get("categories") or
                    column == book.mapping.get("Chart category") or
                    column.strip().casefold() in CATEGORIES and column not in book.mapping.values())
        db.execute("CREATE TEMP TABLE review_labels(value TEXT PRIMARY KEY, n INTEGER, norm TEXT) WITHOUT ROWID")
        if category:
            db.execute("INSERT INTO review_labels SELECT value,count(*),review_normal(value) FROM "
                       "(SELECT json_extract(payload,?) AS value FROM records) GROUP BY value", (path,))
            db.execute("CREATE INDEX temp.review_norm ON review_labels(norm)")
        def labels(value):
            return db.execute("SELECT 1 FROM review_labels WHERE value=?", (value,)).fetchone() is not None
        majority = None
        if column in book.untyped:
            families = db.execute("SELECT review_family(json_extract(payload,?)) f,count(*) n FROM records "
                                  "GROUP BY f HAVING f IS NOT NULL ORDER BY n DESC LIMIT 2", (path,)).fetchall()
            if len(families) == 2:
                present, = db.execute("SELECT count(*) FROM records WHERE review_trim(json_extract(payload,?))<>''", (path,)).fetchone()
                majority = families[0][0] if 2 * families[0][1] > present else ""
        db.execute("CREATE TEMP TABLE review_numbers(value TEXT COLLATE review_decimal,source_id INTEGER,raw TEXT)")
        @lru_cache(maxsize=512)
        def scalar_checks(value):
            trimmed = value.strip()
            if trimmed and book.types[column] in NUMERIC_TYPES:
                grouped = value_kind(trimmed) == "Grouped number" and (
                    book.legacy.get(column) == "Invalid decimal" or book.types[column] == "Integer" and "." not in trimmed
                )
                number = numeric(trimmed) if not book.type_error(column, trimmed) else None
            else:
                grouped, number = False, None
            return grouped, number, tuple(book.local_checks(column, value))

        @lru_cache(maxsize=512)
        def canonical_label(normalized):
            forms = db.execute("SELECT value,n FROM review_labels WHERE norm=? ORDER BY n DESC", (normalized,))
            canonical, tie, top, first, alternate = None, False, None, None, False
            for label, count in forms:
                first = label.strip() if first is None else first
                alternate |= first != label.strip()
                top = count if top is None else top
                if count == top and label == label.strip():
                    tie |= canonical is not None
                    canonical = label
            return canonical, tie, alternate

        needs_context = column in contexts
        projection = "payload" if needs_context else "json_extract(payload,?)"
        for row, projected in db.execute(f"SELECT source_id,{projection} FROM records ORDER BY source_id",
                                         () if needs_context else (path,)):
            values = json.loads(projected) if needs_context else None
            value = values[columns.index(column)] if needs_context else projected
            trimmed = value.strip()
            issues = {}
            if not trimmed and rule.get("required") is not False:
                issues[MISSING] = Finding(row, column, MISSING, value)
            if trimmed and value != trimmed and value not in rule.get("categories", ()):
                issues[SPACE] = Finding(row, column, SPACE, value, trimmed,
                                        safe=bool(category and value.strip(" ") == trimmed and labels(trimmed)))
            if trimmed and majority is not None and family(value) != majority:
                issues[TYPE] = Finding(row, column, TYPE, value, detail="This column mixes incompatible value formats. Confirm its intended type.")
            grouped_number, number, checks = scalar_checks(value)
            if grouped_number:
                issues[FORMAT] = Finding(row, column, FORMAT, value, trimmed.replace(",", ""),
                                          detail="Remove grouping separators for plain numeric input.")
            if number is not None:
                db.execute("INSERT INTO review_numbers VALUES (?,?,?)", (str(number), row, value))
            if trimmed and category and not rule.get("categories"):
                canonical, tie, alternate = canonical_label(normal(value))
                if alternate and (tie or value != canonical):
                    issues[CATEGORY] = Finding(row, column, CATEGORY, value, None if tie else canonical,
                                                detail="Multiple spellings share the same normalized label.")
            for kind, detail, proposed in checks:
                issues[kind] = Finding(row, column, kind, value, proposed, detail=detail)
            if needs_context:
                for kind, detail, proposed in book.context_checks(
                    column, lambda name: values[columns.index(name)], contains, primary_only=True,
                ):
                    issues[kind] = Finding(row, column, kind, value, proposed, detail=detail)
            yield from issues.values()
        count, = db.execute("SELECT count(*) FROM review_numbers").fetchone()
        if count >= 8:
            db.execute("CREATE INDEX temp.review_order ON review_numbers(value,source_id)")
            q1, q3 = [Decimal(db.execute("SELECT value FROM review_numbers ORDER BY value,source_id LIMIT 1 OFFSET ?",
                                         ((count * rank + 3) // 4 - 1,)).fetchone()[0]) for rank in (1, 3)]
            if q3 > q1:
                margin = (q3 - q1) * Decimal("1.5")
                for row, value in db.execute("SELECT source_id,raw FROM review_numbers WHERE value<? OR value>?",
                                             (str(q1 - margin), str(q3 + margin))):
                    yield Finding(row, column, OUTLIER, value, detail="Outside the 1.5 × IQR fences. Review the source and context.")
        db.execute("DROP TABLE review_numbers")
        db.execute("DROP TABLE review_labels")


def family(value):
    if not value.strip():
        return None
    kind = value_kind(value.strip())
    return "Number" if kind in {"Integer", "Decimal", "Grouped number", "Scientific notation"} else kind.removeprefix("Invalid ")


def encoded(issue):
    return packed(asdict(issue))
