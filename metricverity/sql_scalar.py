"""Portable metadata for explicitly approved numeric scalar captures."""

from decimal import Decimal, InvalidOperation
import json


def captured_scalar(payload):
    try:
        metadata = json.loads(payload)
        if (not isinstance(metadata, dict) or set(metadata) not in ({"query", "value", "revision"}, {"query", "value", "revision", "technology"})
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
        return metadata["query"], value
    except (ValueError, TypeError, InvalidOperation):
        raise ValueError("Invalid captured scalar definition.") from None
