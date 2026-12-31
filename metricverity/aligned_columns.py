"""Portable captured cell values indexed by stable source-row identifiers."""

import json


ALIGNED_CAPTURE_LIMIT = 8 * 1024**2


def aligned_payload(expression, rows):
    cells = {}
    size = 0
    for source_id, value in rows:
        key = str(int(source_id))
        if key in cells:
            raise ValueError("The result has multiple values for the same source row.")
        cells[key] = value
        size += len(json.dumps((key, value), ensure_ascii=False).encode("utf-8"))
        if size > ALIGNED_CAPTURE_LIMIT:
            raise ValueError("The aligned values exceed the 8 MiB portable calculated-column limit.")
    payload = json.dumps({"expression": expression, "cells": cells}, ensure_ascii=False, separators=(",", ":"))
    decode_aligned(payload)
    return payload


def decode_aligned(payload):
    if not isinstance(payload, str) or len(payload.encode("utf-8")) > ALIGNED_CAPTURE_LIMIT:
        raise ValueError("The aligned values exceed the 8 MiB portable calculated-column limit.")
    data = json.loads(payload)
    if (not isinstance(data, dict) or set(data) != {"expression", "cells"}
            or not isinstance(data["expression"], str) or not 1 <= len(data["expression"]) <= 4000
            or not isinstance(data["cells"], dict)
            or any(not key.isascii() or not key.isdecimal() or len(key) > 20
                   or (value is not None and not isinstance(value, str))
                   for key, value in data["cells"].items())):
        raise ValueError("Invalid source-aligned calculated-column definition.")
    if not any(value not in (None, "") for value in data["cells"].values()):
        raise ValueError("No source rows have a usable calculated result.")
    return data["expression"], data["cells"]
