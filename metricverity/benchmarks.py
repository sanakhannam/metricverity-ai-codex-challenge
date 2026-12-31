"""Run bounded calculation benchmarks against independently computed or supplied references."""

from datetime import datetime, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
from statistics import median
from time import perf_counter_ns
from uuid import uuid4

from metricverity.formulas import FormulaInputs, calculate, numeric_input
from metricverity.performance import PERFORMANCE, profile_workload, reconcile

OPERATIONS = {"SUM": "sum", "AVERAGE": "mean", "MEDIAN": "median", "COUNT": "count"}
METHODS = ("Independent reference calculation", "Excel reference result", "SQL reference result",
           "Python reference result")
LIMIT = 100
TOLERANCE = Decimal("0.000000000001")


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


def valid_context(row, identity, versions, max_revision, original_events):
    return (isinstance(row, dict) and row.get("source") == identity[2] and isinstance(row.get("version"), str)
            and row["version"] in versions and "revision" in row
            and ((row["revision"] is None or type(row["revision"]) is int and 0 < row["revision"] <= original_events) if row["version"] == "Original"
                 else type(row["revision"]) is int and 0 <= row["revision"] <= max_revision)
            and isinstance(row.get("timestamp"), str)
            and datetime.fromisoformat(row["timestamp"]).utcoffset() == timezone.utc.utcoffset(None))


def validate_history(records, identity, versions, max_revision, source_records, *, original_events=0):
    keys = {"version", "revision", "operation", "column", "method", "expected", "actual", "agreed",
            "records", "included", "elapsed_ns", "timestamp", "source"}
    if not isinstance(records, list) or len(records) > LIMIT:
        raise ValueError("Invalid benchmark history.")
    validated = []
    ids = set()
    for stored in records:
        if not valid_context(stored, identity, versions, max_revision, original_events):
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
