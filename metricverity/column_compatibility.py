"""Discover role-compatible fields from the pinned revision, including numeric text."""

from math import isfinite

from metricverity.formulas import numeric_input
from metricverity.schema import NUMERIC, value_kind


def compatibility(columns, records, kind, *, require_clean=False, sqlite_numeric=False):
    def eligible(value):
        if kind == "date":
            return value_kind(value) in {"Date", "DateTime"}
        if sqlite_numeric:
            return value_kind(value) in NUMERIC | {"Zero-padded digits"} and isfinite(float(value))
        return numeric_input(value)[0] is not None

    valid, invalid = set(), set()
    for _, row in records:
        for column, value in zip(columns, row, strict=True):
            if value is None or not str(value).strip():
                continue
            if column in invalid and (require_clean or column in valid):
                continue
            if not eligible(str(value).strip()):
                invalid.add(column)
            else:
                valid.add(column)
    return tuple(name for name in columns if name in valid and (not require_clean or name not in invalid))


def compatibility_message(operation, field, role, kind, compatible):
    reason = ("is empty or contains text incompatible with decimal arithmetic" if kind == "numeric"
              else "contains no recognizable date or timestamp values")
    suggestions = (f"Suggested {kind} columns: {', '.join(compatible)}."
                   if compatible else f"No compatible {kind} columns were found.")
    return f"{operation} requires a {kind} {role}. The selected column '{field}' {reason}. {suggestions}"
