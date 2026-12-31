"""Ordered lookup and bounded tabular references for both Formula Studio engines."""

from contextlib import closing
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from metricverity.custom_analytics import CustomResult
from metricverity.excel_analytics import decimal_order
from metricverity.formulas import numeric_input


LOOKUPS = ("VLOOKUP", "HLOOKUP", "LOOKUP", "MATCH", "XMATCH")
OPERATIONS = (*LOOKUPS, "INDEX", "OFFSET", "INDIRECT")
RESULT_COLUMNS = ("Source Row ID", "Reference Row ID", "Reference Position", "Reference Field", "Result", "Status")
PREVIEW_LIMIT = 25
A1 = re.compile(r"\$?([A-Za-z]{1,5})\$?([1-9][0-9]{0,8})", re.ASCII)


@dataclass(frozen=True)
class ReferencePlan:
    operation: str
    fields: tuple[str, ...]
    source_field: str | None = None
    literal: str = ""
    key_type: str = "Text"
    match: str = "Exact"
    search: str = "First"
    row: int = 1
    column: int = 1
    row_offset: int = 0
    column_offset: int = 0
    height: int = 1
    width: int = 1


def reference_address(text):
    """Parse one A1 cell or rectangle without resolving table names or expressions."""
    if not isinstance(text, str):
        return None
    tokens = text.strip().split(":")
    if len(tokens) not in (1, 2):
        return None
    cells = []
    for token in tokens:
        match = A1.fullmatch(token)
        if not match:
            return None
        letters, row = match.groups()
        column = 0
        for letter in letters.upper():
            column = column * 26 + ord(letter) - ord("A") + 1
        cells.append((int(row), column))
    first_row, first_column = cells[0]
    last_row, last_column = cells[-1]
    if first_row > last_row or first_column > last_column:
        return None
    return first_row, first_column, last_row - first_row + 1, last_column - first_column + 1


def _key(raw, key_type):
    if raw is None or not raw.strip():
        return None
    if key_type == "Text":
        return raw.casefold()
    value, _ = numeric_input(raw)
    return str(value) if value is not None else None


def _wildcard(text):
    parts = []
    index = 0
    while index < len(text):
        character = text[index]
        index += 1
        if character == "~" and index < len(text) and text[index] in "*?~":
            parts.append(re.escape(text[index]))
            index += 1
        else:
            parts.append({"*": ".*", "?": "."}.get(character, re.escape(character)))
    return re.compile("".join(parts), re.DOTALL)


def _entry(db, position):
    row = db.execute("SELECT source_id, payload FROM revision_rows WHERE position = ?", (position,)).fetchone()
    return (row[0], json.loads(row[1])) if row else None


def _write_rows(db, fields, schema, records):
    indexes = tuple(schema.index(field) for field in fields)
    db.execute("CREATE TABLE revision_rows (position INTEGER PRIMARY KEY, source_id INTEGER, payload TEXT NOT NULL)")
    db.executemany("INSERT INTO revision_rows VALUES (?, ?, ?)", (
        (position, int(row_id), json.dumps([values[index] for index in indexes], ensure_ascii=False))
        for position, (row_id, values) in enumerate(records, 1)
    ))
    return db.execute("SELECT COUNT(*) FROM revision_rows").fetchone()[0]


def _index_keys(db, plan, keys):
    collation = "decimal_key" if plan.key_type == "Number" else "BINARY"
    db.create_collation("decimal_key", decimal_order)
    db.execute(f"CREATE TABLE lookup_keys (position INTEGER PRIMARY KEY, key TEXT COLLATE {collation})")
    ordered = plan.match in {"Ascending floor", "Descending ceiling"}
    previous = None

    def valid_keys():
        nonlocal previous
        for position, raw in keys:
            key = _key(raw, plan.key_type)
            if key is None:
                if ordered:
                    raise ValueError("#N/A — Sorted matching requires every key to be nonblank and of the selected type.")
                continue
            if ordered and previous is not None:
                comparison = decimal_order(previous, key) if plan.key_type == "Number" else (previous > key) - (previous < key)
                if (plan.match == "Ascending floor" and comparison > 0
                        or plan.match == "Descending ceiling" and comparison < 0):
                    raise ValueError("#N/A — The selected lookup range is out of order for this match mode.")
            previous = key
            yield position, key

    db.executemany("INSERT INTO lookup_keys VALUES (?, ?)", valid_keys())
    db.execute("CREATE INDEX lookup_key_order ON lookup_keys(key)")


def _find(db, plan, raw):
    key = _key(raw, plan.key_type)
    if key is None:
        return None
    position_order = "DESC" if plan.search == "Last" else "ASC"
    if plan.match == "Wildcard":
        pattern = _wildcard(key)
        return next((position for position, candidate in db.execute(
            f"SELECT position,key FROM lookup_keys ORDER BY position {position_order}"
        ) if pattern.fullmatch(candidate)), None)
    operator, key_order = {
        "Exact": ("=", "ASC"), "Ascending floor": ("<=", "DESC"), "Descending ceiling": (">=", "ASC"),
        "Exact or next smaller": ("<=", "DESC"), "Exact or next larger": (">=", "ASC"),
    }[plan.match]
    result = db.execute(f"SELECT position FROM lookup_keys WHERE key {operator} ? "
                        f"ORDER BY key {key_order}, position {position_order} LIMIT 1", (key,)).fetchone()
    return result[0] if result else None


def _lookup_row(db, plan, source_id, raw, horizontal_entry):
    if raw is None or not raw.strip():
        return source_id, None, None, None, None, "Missing lookup input"
    if _key(raw, plan.key_type) is None:
        return source_id, None, None, None, None, "#VALUE!"
    position = _find(db, plan, raw)
    if position is None:
        return source_id, None, None, None, None, "#N/A"
    if plan.operation == "HLOOKUP":
        reference_id, values = horizontal_entry
        return _result(source_id, reference_id, plan.row + plan.height - 1, plan.fields[position - 1], values[position - 1])
    reference_id, values = _entry(db, position)
    if plan.operation in {"MATCH", "XMATCH"}:
        return _result(source_id, reference_id, position, plan.fields[0], str(position))
    return _result(source_id, reference_id, position, plan.fields[1], values[1])


def _result(source_id, reference_id, position, field, value):
    return source_id, reference_id, position, field, value, "Included" if value not in (None, "") else "Blank return"


def _rectangle(db, plan, count, source_id, rectangle):
    if rectangle is not None:
        row, column, height, width = rectangle
        if (row >= 1 and column >= 1 and height >= 1 and width >= 1
                and row + height - 1 <= count and column + width - 1 <= len(plan.fields)):
            entries = db.execute("SELECT position,source_id,payload FROM revision_rows "
                                 "WHERE position BETWEEN ? AND ? ORDER BY position", (row, row + height - 1))
            for position, reference_id, payload in entries:
                values = json.loads(payload)
                for index in range(column - 1, column + width - 1):
                    yield _result(source_id, reference_id, position, plan.fields[index], values[index])
            return
    yield source_id, None, None, None, None, "#REF!"


def evaluate_reference(plan, source_schema, source_records, reference_schema, reference_records, *, evidence=None):
    """Stage only configured reference fields; keep preview and each source lookup bounded."""
    if plan.operation not in OPERATIONS or not plan.fields or not set(plan.fields).issubset(reference_schema):
        raise ValueError("Choose a supported operation and reference fields from the selected table.")
    if plan.source_field is not None and plan.source_field not in source_schema:
        raise ValueError("Choose a lookup input field from the active table.")
    with TemporaryDirectory(prefix="metricverity-excel-reference-") as directory, closing(
        sqlite3.connect(Path(directory) / "lookup.sqlite3")
    ) as db:
        db.execute("PRAGMA temp_store=FILE")
        db.execute("PRAGMA cache_size=-4096")
        reference_count = _write_rows(db, plan.fields, reference_schema, reference_records)
        horizontal_entry = None
        if plan.operation == "HLOOKUP":
            header = _entry(db, plan.row)
            horizontal_entry = _entry(db, plan.row + plan.height - 1) if plan.height >= 1 else None
            if header and horizontal_entry:
                _index_keys(db, plan, enumerate(header[1], 1))
        elif plan.operation in LOOKUPS:
            _index_keys(db, plan, ((position, json.loads(payload)[0]) for position, payload in db.execute(
                "SELECT position,payload FROM revision_rows ORDER BY position")))

        if plan.source_field is None:
            inputs = ((None, plan.literal),)
        else:
            index = source_schema.index(plan.source_field)
            inputs = ((int(row_id), cells[index]) for row_id, cells in source_records)

        preview = []
        source_count = total = included = 0
        for source_id, raw in inputs:
            source_count += 1
            if plan.operation == "HLOOKUP" and not horizontal_entry:
                rows = ((source_id, None, None, None, None, "#REF!" if plan.height >= 1 else "#VALUE!"),)
            elif plan.operation in LOOKUPS:
                rows = (_lookup_row(db, plan, source_id, raw, horizontal_entry),)
            else:
                if plan.operation == "INDEX":
                    rectangle = (plan.row, plan.column, 1, 1)
                elif plan.operation == "OFFSET":
                    rectangle = None
                    if 1 <= plan.row <= reference_count and 1 <= plan.column <= len(plan.fields):
                        rectangle = (plan.row + plan.row_offset, plan.column + plan.column_offset, plan.height, plan.width)
                else:
                    rectangle = reference_address(raw)
                    if source_id is not None and rectangle is not None and rectangle[2:] != (1, 1):
                        rectangle = None
                rows = _rectangle(db, plan, reference_count, source_id, rectangle)
            for row in rows:
                total += 1
                included += row[-1] == "Included"
                if total <= PREVIEW_LIMIT:
                    preview.append(row)
                if evidence is not None:
                    evidence(dict(zip(RESULT_COLUMNS, row, strict=True)) | {"kind": "reference_result", "input": raw})
    return CustomResult(RESULT_COLUMNS, tuple(preview), source_count, total, included, reference_count)
