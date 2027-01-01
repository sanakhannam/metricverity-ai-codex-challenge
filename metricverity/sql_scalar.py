"""Portable metadata for explicitly approved numeric scalar captures."""

from decimal import Decimal, InvalidOperation
import json


def captured_scalar(payload):
    query, value, _ = scalar_definition(payload)
    return query, value


def validate_scalar_row(row):
    if row is not None and (type(row) is not int or not 1 <= row <= 2**63 - 1):
        raise ValueError("Choose a valid retained source row.")
    return row


def scalar_definition(payload):
    try:
        metadata = json.loads(payload)
        if (not isinstance(metadata, dict) or not {"query", "value", "revision"} <= metadata.keys()
                or metadata.keys() - {"query", "value", "revision", "technology", "source_row_id"}
                or not isinstance(metadata["query"], str) or not metadata["query"].strip()
                or ("technology" not in metadata and not metadata["query"].startswith("SELECT "))
                or not isinstance(metadata.get("technology", "SQL"), str)
                or not 1 <= len(metadata.get("technology", "SQL")) <= 24
                or len(metadata["query"]) > 4000 or not isinstance(metadata["value"], str)
                or len(metadata["value"]) > 200 or not isinstance(metadata["revision"], str)
                or not 1 <= len(metadata["revision"]) <= 128):
            raise ValueError
        value = Decimal(metadata["value"])
        if not value.is_finite() or (value and abs(value.adjusted()) > 300):
            raise ValueError
        return metadata["query"], value, validate_scalar_row(metadata.get("source_row_id"))
    except (ValueError, TypeError, InvalidOperation):
        raise ValueError("Invalid captured scalar definition.") from None
