"""Full-revision join counts and bounded result previews over streamed records."""

from contextlib import closing
import csv
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from metricverity.exports import spreadsheet_text
from metricverity.relationship_analysis import key_family


OPERATIONS = ("Inner join", "Left join", "Right join", "Full outer join",
              "Cross join", "Self join", "Lookup", "Append", "Union", "Intersect", "Except")
KEYLESS = frozenset({"Cross join", "Append", "Union", "Intersect", "Except"})
CSV_ROW_LIMIT = 1_000_000
CSV_BYTE_LIMIT = 128 * 1024**2


@dataclass(frozen=True)
class IntegrationPreview:
    source_rows: int
    reference_rows: int
    result_rows: int
    matched_source: int | None
    matched_reference: int | None
    blank_source: int | None
    blank_reference: int | None
    repeated_source: int | None
    repeated_reference: int | None
    matched_pairs: int | None
    columns: tuple
    rows: tuple


def _write_table(db, table, records, positions):
    families = [set() for _ in positions]
    count = blanks = 0

    def inputs():
        nonlocal count, blanks
        for row_id, values in records:
            count += 1
            key_values = tuple(values[position] for position in positions)
            key = None
            if positions:
                for family, value in zip(families, key_values, strict=True):
                    if value is not None and str(value).strip():
                        family.add(key_family(str(value)))
                if all(value is not None and str(value).strip() for value in key_values):
                    key = json.dumps(key_values, ensure_ascii=False)
                else:
                    blanks += 1
            yield str(row_id), key, json.dumps(values, ensure_ascii=False)

    db.execute(f"CREATE TABLE {table}(source_id TEXT, key TEXT, payload TEXT NOT NULL)")
    db.executemany(f"INSERT INTO {table} VALUES (?, ?, ?)", inputs())
    if positions:
        db.execute(f"CREATE INDEX {table}_key ON {table}(key)")
    for family in families:
        if "Zero-padded digits" in family:
            family.difference_update({"Integer", "Zero-padded digits"})
            family.add("Text")
        elif "Integer" in family:
            family.remove("Integer")
            family.add("Number")
    return count, blanks, families


def preview_integration(operation, source_columns, reference_columns, source_records,
                        reference_records, source_keys=(), reference_keys=(), *, csv_path=None, lineage=None, set_by_position=False, reference_output=None, evidence_sink=None):
    """Return exact counts and up to 25 results. Key comparisons use exact source values."""
    if operation not in OPERATIONS:
        raise ValueError("Select a supported integration operation.")
    append = operation in KEYLESS and operation != "Cross join"
    if operation in {"Intersect", "Except"} and lineage is not None:
        raise ValueError("Connected result materialization is unavailable for INTERSECT and EXCEPT.")
    if append and set_by_position and len(source_columns) != len(reference_columns):
        raise ValueError("SQL set operations require the same number of columns on both sides.")
    if append and not set_by_position and set(source_columns) != set(reference_columns):
        raise ValueError("Set operations require matching column names on both tables.")
    if reference_output is not None and (
        operation != "Lookup" or not reference_output or not set(reference_output).issubset(reference_columns)
    ):
        raise ValueError("Select a result field from the reference table.")
    output_columns = reference_output if reference_output is not None else reference_columns
    output_positions = tuple(reference_columns.index(column) for column in output_columns)
    if operation not in KEYLESS and (
        not source_keys or len(source_keys) != len(reference_keys)
        or len(set(source_keys)) != len(source_keys) or len(set(reference_keys)) != len(reference_keys)
        or not set(source_keys).issubset(source_columns) or not set(reference_keys).issubset(reference_columns)
    ):
        raise ValueError("Select the same number of distinct matching fields from both tables.")
    left_positions = () if operation in KEYLESS else tuple(source_columns.index(key) for key in source_keys)
    right_positions = () if operation in KEYLESS else tuple(reference_columns.index(key) for key in reference_keys)
    if append and not set_by_position:
        order = tuple(reference_columns.index(column) for column in source_columns)
        reference_records = ((row, tuple(values[position] for position in order))
                             for row, values in reference_records)

    with TemporaryDirectory(prefix="metricverity-integration-") as directory:
        with closing(sqlite3.connect(Path(directory) / "preview.sqlite3")) as db:
            left, left_blanks, left_types = _write_table(db, "lhs", source_records, left_positions)
            right, right_blanks, right_types = _write_table(db, "rhs", reference_records, right_positions)
            if append:
                selection = "SELECT payload FROM lhs " + (
                    {"Append": "UNION ALL", "Union": "UNION", "Intersect": "INTERSECT", "Except": "EXCEPT"}[operation]
                ) + " SELECT payload FROM rhs"
                count, = db.execute(f"SELECT count(*) FROM ({selection})").fetchone()
                def output_rows(query):
                    for payload, in db.execute(query):
                        yield tuple(json.loads(payload))

                if lineage is None:
                    rows = _prepare_output(output_rows, selection, count, source_columns, csv_path, evidence_sink=evidence_sink)
                else:
                    _save_set_with_lineage(db, operation, source_columns, count, csv_path, lineage)
                    rows = tuple(output_rows(selection + " LIMIT 25"))
                if evidence_sink is not None and operation in {"Append", "Union"}:
                    for side, table in (("source", "lhs"), ("reference", "rhs")):
                        for row_id, payload in db.execute(f"SELECT source_id, payload FROM {table} ORDER BY rowid"):
                            evidence_sink({"kind": "set_contributor", "side": side,
                                           "parent_row_id": row_id, "values": json.loads(payload)})
                return IntegrationPreview(left, right, count, None, None, None, None, None, None, None,
                                          source_columns, rows)
            columns = ("Source row ID", "Reference row ID", *(f"Source · {item}" for item in source_columns),
                       *(f"Reference · {item}" for item in output_columns))
            if operation == "Cross join":
                selection = "SELECT l.source_id,r.source_id,l.payload,r.payload FROM lhs l CROSS JOIN rhs r"
                count = left * right
                matched = (left if right else 0, right if left else 0, None, None, None, None, count)
            else:
                if any(a and b and a != b for a, b in zip(left_types, right_types, strict=True)):
                    raise ValueError("Matching fields have incompatible observed data types.")
                db.executescript("""
                    CREATE TABLE left_keys AS SELECT key, count(*) AS frequency FROM lhs
                        WHERE key IS NOT NULL GROUP BY key;
                    CREATE TABLE right_keys AS SELECT key, count(*) AS frequency FROM rhs
                        WHERE key IS NOT NULL GROUP BY key;
                    CREATE UNIQUE INDEX left_key_index ON left_keys(key);
                    CREATE UNIQUE INDEX right_key_index ON right_keys(key);
                """)
                # Python integers retain exact result cardinality even for highly repetitive keys.
                left_matched = right_matched = pairs = 0
                for first, second in db.execute("""
                    SELECT l.frequency, r.frequency FROM left_keys l JOIN right_keys r USING(key)
                """):
                    left_matched += first
                    right_matched += second
                    pairs += first * second
                left_distinct, = db.execute("SELECT count(*) FROM left_keys").fetchone()
                right_distinct, = db.execute("SELECT count(*) FROM right_keys").fetchone()
                left_repeats, right_repeats = left - left_blanks - left_distinct, right - right_blanks - right_distinct
                if operation == "Lookup" and right_repeats:
                    raise ValueError("Lookup requires unique nonblank keys in the reference table. Use a join to review row multiplication.")
                include_left = operation in {"Left join", "Full outer join", "Lookup"}
                include_right = operation in {"Right join", "Full outer join"}
                count = pairs + (left - left_matched if include_left else 0) + (right - right_matched if include_right else 0)
                matched = (left_matched, right_matched, left_blanks, right_blanks, left_repeats, right_repeats, pairs)
                selection = ("SELECT l.source_id,r.source_id,l.payload,r.payload FROM lhs l "
                             + ("LEFT JOIN" if include_left else "JOIN") + " rhs r ON l.key=r.key")
                if include_right:
                    selection += (" UNION ALL SELECT NULL,r.source_id,NULL,r.payload FROM rhs r "
                                  "WHERE NOT EXISTS (SELECT 1 FROM lhs l WHERE l.key=r.key)")
            def project_reference(payload):
                if payload is None:
                    return (None,) * len(output_positions)
                values = json.loads(payload)
                return tuple(values[index] for index in output_positions)

            def output_rows(query):
                for left_id, right_id, left_data, right_data in db.execute(query):
                    yield (left_id, right_id, *(json.loads(left_data) if left_data else (None,) * len(source_columns)),
                           *project_reference(right_data))

            rows = _prepare_output(output_rows, selection, count, columns, csv_path, lineage=lineage, evidence_sink=evidence_sink)
            return IntegrationPreview(left, right, count, *matched, columns, rows)


SET_LINEAGE_COLUMNS = ("Source row ID", "Reference row ID", "Source occurrence count", "Reference occurrence count")


def result_table_columns(operation, columns):
    if operation in {"Append", "Union"}:
        names = (*columns, *SET_LINEAGE_COLUMNS)
        if len({name.strip().casefold() for name in names}) != len(names):
            raise ValueError("Rename input columns that use reserved row lineage headers before saving the result.")
        return names
    return columns


def _save_set_with_lineage(db, operation, columns, count, path, lineage):
    if operation == "Append":
        query = ("SELECT payload,source_id,NULL,1,0 FROM lhs "
                 "UNION ALL SELECT payload,NULL,source_id,0,1 FROM rhs")
    else:
        query = """WITH inputs AS (
            SELECT payload,source_id AS lhs_id,NULL AS rhs_id FROM lhs
            UNION ALL SELECT payload,NULL,source_id FROM rhs)
            SELECT payload,min(CAST(lhs_id AS INTEGER)),min(CAST(rhs_id AS INTEGER)),
                   count(lhs_id),count(rhs_id) FROM inputs GROUP BY payload"""

    def output_rows(selection):
        for payload, *parents in db.execute(selection):
            yield (*json.loads(payload), *parents)

    _prepare_output(output_rows, query, count, result_table_columns(operation, columns), path, lineage=lineage)



def _prepare_output(output_rows, selection, count, columns, csv_path, *, lineage=None, evidence_sink=None):
    if evidence_sink is not None:
        if count > CSV_ROW_LIMIT:
            raise ValueError(f"Complete integration evidence supports up to {CSV_ROW_LIMIT:,} result records.")
        for index, values in enumerate(output_rows(selection), 1):
            evidence_sink({"kind": "result_row", "result_row": index, "values": values})
    if csv_path is not None:
        if count > CSV_ROW_LIMIT:
            raise ValueError(f"CSV export supports up to {CSV_ROW_LIMIT:,} result records.")
        with csv_path.open("x", encoding="utf-8-sig", newline="") as output:
            writer = csv.writer(output, quoting=csv.QUOTE_ALL)
            if lineage is None:
                writer.writerow(spreadsheet_text(column) for column in columns)
            else:
                writer.writerow((*columns, "Integration lineage"))
            for index, row in enumerate(output_rows(selection)):
                if lineage is None:
                    writer.writerow(spreadsheet_text(str(value)) if value is not None else "" for value in row)
                else:
                    writer.writerow((*row, lineage))
                if index % 1000 == 0 and output.tell() > CSV_BYTE_LIMIT:
                    raise ValueError("The result exceeds the integration CSV size limit of 128 MiB.")
            if output.tell() > CSV_BYTE_LIMIT:
                raise ValueError("The result exceeds the integration CSV size limit of 128 MiB.")
    return tuple(output_rows(selection + " LIMIT 25"))
