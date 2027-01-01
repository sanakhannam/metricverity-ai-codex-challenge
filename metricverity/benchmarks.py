"""Run bounded calculation benchmarks against independently computed or supplied references."""

from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
import sqlite3
from statistics import median
from tempfile import TemporaryDirectory
from pathlib import Path
from time import perf_counter_ns
from uuid import uuid4

from metricverity.formulas import FormulaInputs, calculate, numeric_input
from metricverity.performance import PERFORMANCE, profile_workload, reconcile

OPERATIONS = {"SUM": "sum", "AVERAGE": "mean", "MEDIAN": "median", "COUNT": "count"}
METHODS = ("Independent reference calculation", "Excel reference result", "SQL reference result",
           "Python reference result")
LIMIT = 100
TOLERANCE = Decimal("0.000000000001")


def _median_order(value):
    """An exact lexical order independent of the Decimal collation."""
    if not value:
        return "1"
    _, digits, _ = value.as_tuple()
    magnitude = f"{value.adjusted() + 100:03d}" + "".join(map(str, digits)).ljust(100, "0")
    return ("0" + magnitude.translate(str.maketrans("0123456789", "9876543210"))
            if value < 0 else "2" + magnitude)


def _sqlite_median(reader, column, independent):
    with TemporaryDirectory(prefix="metricverity-benchmark-") as folder:
        with closing(sqlite3.connect(Path(folder) / "median.sqlite")) as db:
            db.execute("PRAGMA temp_store=FILE")
            db.execute("PRAGMA cache_size=-1024")
            db.create_collation("decimal_value", lambda a, b: (Decimal(a) > Decimal(b)) - (Decimal(a) < Decimal(b)))
            db.execute("CREATE TABLE inputs (value TEXT NOT NULL)")
            started = perf_counter_ns()
            db.executemany("INSERT INTO inputs VALUES (?)", (
                (str(value),) for record in reader.iter_records(columns=(column,))
                if (value := numeric_input(record.values[0])[0]) is not None
            ))
            included, = db.execute("SELECT count(*) FROM inputs").fetchone()
            if not included:
                raise ValueError("The selected field has no usable result.")
            offset, size = (included - 1) // 2, 2 - included % 2
            center = [Decimal(value) for (value,) in db.execute(
                "SELECT value FROM inputs ORDER BY value COLLATE decimal_value LIMIT ? OFFSET ?", (size, offset))]
            with localcontext() as context:
                context.prec = 200
                actual = median(center)
            elapsed = perf_counter_ns() - started
            expected = None
            if independent:
                db.create_function("magnitude", 1, lambda value: _median_order(Decimal(value)), deterministic=True)
                rows = db.execute("SELECT value FROM inputs ORDER BY magnitude(value) LIMIT ? OFFSET ?", (size, offset))
                exact = sum((Fraction(value) for (value,) in rows), Fraction(0)) / size
                with localcontext() as context:
                    context.prec = 200
                    expected = Decimal(exact.numerator) / Decimal(exact.denominator)
    return actual, expected, included, elapsed


def run_sqlite(source, version, revision, column, operation, method, supplied):
    from metricverity.analytics import Recipe, revision_scan

    if operation not in OPERATIONS:
        raise ValueError("This operation is unavailable for SQLite benchmarks.")
    key = OPERATIONS[operation]
    with source.owner.reader(version, revision=revision, include_profile=False) as reader:
        independent = method == METHODS[0]
        if key == "median":
            actual, expected, included, elapsed = _sqlite_median(reader, column, independent)
        else:
            started = perf_counter_ns()
            result = revision_scan(reader, Recipe(operation, key, column)).page()
            elapsed = perf_counter_ns() - started
            actual, included = result.value, result.included
        if actual is None:
            raise ValueError("The selected field has no usable result.")
        if independent and key != "median":
            exact, eligible = Fraction(0), 0
            for record in reader.iter_records(columns=(column,)):
                value = record.values[0]
                number = int(bool(value.strip())) if key == "count" else numeric_input(value)[0]
                if number is not None:
                    exact += Fraction(number)
                    eligible += 1
            if key == "mean":
                exact /= eligible
            with localcontext() as context:
                context.prec = 110
                expected = Decimal(exact.numerator) / Decimal(exact.denominator)
        elif not independent:
            expected = external_value(supplied)
    return {"run_id": uuid4().hex, "version": version, "revision": revision, "operation": operation,
            "column": column, "method": method, "expected": str(expected), "actual": str(actual),
            "agreed": abs(Fraction(actual) - Fraction(expected)) <= Fraction(TOLERANCE),
            "records": reader.info.records, "included": included, "elapsed_ns": elapsed,
            "timestamp": datetime.now(timezone.utc).isoformat(), "source": source.identity[2]}


def run_sqlite_performance(source, version, revision, mapping):
    started = perf_counter_ns()
    with source.owner.reader(version, revision=revision, benchmark_mapping=mapping) as reader:
        quality = reader.profile()["quality"]
        elapsed = perf_counter_ns() - started
        records, columns = reader.info.records, len(reader.info.columns)
        with source.owner.reader("Original", revision=0, include_profile=False) as baseline:
            retained = (row.source_id for row in reader.iter_records(columns=reader.info.columns[:1]))
            target = next(retained, None)
            original_count = matched = 0
            for row in baseline.iter_records(columns=baseline.info.columns[:1]):
                original_count += 1
                if target == row.source_id:
                    matched += 1
                    target = next(retained, None)
            reconciled = target is None and matched == records and original_count == reader.info.source_records
    return {"run_id": uuid4().hex, "benchmark_type": PERFORMANCE, "source": source.identity[2],
            "version": version, "revision": revision, "timestamp": datetime.now(timezone.utc).isoformat(),
            "columns": columns, "mapping": mapping, "peak_rss_bytes": None, **quality,
            "elapsed_ns": elapsed, "source_records": original_count, "records": records,
            "excluded": original_count - records, "reconciled": reconciled}


def external_value(value):
    if not isinstance(value, str) or len(value) > 120:
        raise ValueError("Enter a finite decimal reference value.")
    parsed, _ = numeric_input(value)
    if parsed is None:
        raise ValueError("Enter a finite decimal reference value.")
    return parsed


def run(frame, column, operation, method, supplied, identity, version, revision):
    key = OPERATIONS[operation]
    started = perf_counter_ns()
    actual = calculate(key, FormulaInputs(frame, {}), (column,))
    elapsed = perf_counter_ns() - started
    if actual.summary is None:
        raise ValueError(actual.issue or "The selected field has no usable result.")
    if method == METHODS[0]:
        values = frame[column]
        if key == "count":
            expected = Decimal(sum(bool(value.strip()) for value in values))
        else:
            eligible = [Fraction(number) for value in values if (number := numeric_input(value)[0]) is not None]
            exact = {"sum": sum, "mean": lambda rows: sum(rows) / len(rows), "median": median}[key](eligible)
            with localcontext() as context:
                context.prec = 110
                expected = Decimal(exact.numerator) / Decimal(exact.denominator)
    else:
        expected = external_value(supplied)
    agreed = abs(Fraction(actual.summary) - Fraction(expected)) <= Fraction(TOLERANCE)
    return {"run_id": uuid4().hex, "version": version, "revision": revision, "operation": operation, "column": column, "method": method,
            "expected": str(expected), "actual": str(actual.summary), "agreed": agreed, "records": len(frame),
            "included": actual.contributors, "elapsed_ns": elapsed,
            "timestamp": datetime.now(timezone.utc).isoformat(), "source": identity[2]}


def run_performance(raw, frame, mapping, identity, version, review, *, inherited=()):
    excluded = {change.finding.row for _, change in review.decision_entries()
                if change.column is None and change.action != "Reject"} if review else set()
    excluded.update(inherited)
    _, metrics = profile_workload(raw, frame, mapping)
    return {
        "run_id": uuid4().hex, "benchmark_type": PERFORMANCE, "source": identity[2], "version": version,
        "revision": len(review.history) if version == "Cleaned" or review.history else None,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "columns": len(frame.columns), "mapping": mapping, "peak_rss_bytes": None, **metrics, **reconcile(raw, frame, excluded),
    }


def valid_performance(row, source_records):
    counts = {"columns", "elapsed_ns", "source_records", "records", "excluded", "missing", "duplicates",
              "invalid", "validated_cells"}
    return (row.keys() == counts | {"benchmark_type", "source", "version", "revision", "timestamp",
                                    "reconciled", "mapping", "peak_rss_bytes"}
            and all(type(row[key]) is int and row[key] >= 0 for key in counts)
            and row["source_records"] == source_records
            and row["records"] <= source_records and row["excluded"] <= source_records
            and row["columns"] > 0
            and row["missing"] + row["validated_cells"] <= row["records"] * row["columns"]
            and row["invalid"] <= row["validated_cells"] and row["duplicates"] <= row["records"]
            and type(row["reconciled"]) is bool
            and (not row["reconciled"] or row["records"] + row["excluded"] == source_records)
            and (row["version"] != "Original" or row["revision"] is not None or row["excluded"] == 0 and row["records"] == source_records)
            and isinstance(row["mapping"], dict)
            and all(isinstance(value, str) and 0 < len(value) <= 32767 for value in row["mapping"].values())
            and row["peak_rss_bytes"] is None)


def valid_context(row, identity, versions, max_revision, original_events, *, disk=False):
    return (isinstance(row, dict) and row.get("source") == identity[2] and isinstance(row.get("version"), str)
            and row["version"] in versions and "revision" in row
            and ((type(row["revision"]) is int and row["revision"] >= 0) if disk else
                 (row["revision"] is None or type(row["revision"]) is int and 0 < row["revision"] <= original_events) if row["version"] == "Original"
                 else type(row["revision"]) is int and 0 <= row["revision"] <= max_revision)
            and isinstance(row.get("timestamp"), str)
            and datetime.fromisoformat(row["timestamp"]).utcoffset() == timezone.utc.utcoffset(None))


def validate_history(records, identity, versions, max_revision, source_records, *, original_events=0, disk=False):
    keys = {"version", "revision", "operation", "column", "method", "expected", "actual", "agreed",
            "records", "included", "elapsed_ns", "timestamp", "source"}
    if not isinstance(records, list) or len(records) > LIMIT:
        raise ValueError("Invalid benchmark history.")
    validated = []
    ids = set()
    for stored in records:
        if not valid_context(stored, identity, versions, max_revision, original_events, disk=disk):
            raise ValueError("Invalid benchmark record.")
        run_id = stored["run_id"] if "run_id" in stored else uuid4().hex
        if (not isinstance(run_id, str) or len(run_id) != 32
                or any(character not in "0123456789abcdef" for character in run_id) or run_id in ids):
            raise ValueError("Invalid benchmark run identifier.")
        ids.add(run_id)
        row = {key: value for key, value in stored.items() if key != "run_id"}
        validated.append({**row, "run_id": run_id})
        if row.get("benchmark_type") == PERFORMANCE:
            if not valid_performance(row, source_records):
                raise ValueError("Invalid performance benchmark record.")
            continue
        if (row.keys() != keys or row["operation"] not in OPERATIONS or row["method"] not in METHODS
                or not isinstance(row["column"], str) or not 0 < len(row["column"]) <= 32767
                or type(row["agreed"]) is not bool
                or any(type(row[k]) is not int or row[k] < 0 for k in ("records", "included", "elapsed_ns"))
                or row["included"] > row["records"]):
            raise ValueError("Invalid benchmark record.")
        expected, actual = (Decimal(row[key]) for key in ("expected", "actual"))
        if any(not value.is_finite() or abs(value.adjusted()) > 200 or len(value.as_tuple().digits) > 200
               or abs(value.as_tuple().exponent) > 400 for value in (expected, actual)):
            raise ValueError("Invalid benchmark values.")
        if row["agreed"] != (abs(Fraction(actual) - Fraction(expected)) <= Fraction(TOLERANCE)):
            raise ValueError("Invalid benchmark agreement.")
    return validated
