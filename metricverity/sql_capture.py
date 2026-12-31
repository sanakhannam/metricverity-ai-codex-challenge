"""Disk-backed exact SQL output with an inclusive serialized byte budget."""

import json
from math import isfinite


SQL_CAPTURE_LIMIT = 32 * 1024**2


def _json_value(value):
    if isinstance(value, bytes):
        return {"sqlite_blob_hex": value.hex()}
    if isinstance(value, float) and not isfinite(value):
        return {"sqlite_float": str(value)}
    return value


class SQLCapture:
    """Write whole JSONL rows and mark the capture unusable on overflow."""

    def __init__(self, output, limit=SQL_CAPTURE_LIMIT):
        self.output = output
        self.limit = limit
        self.bytes_written = 0
        self.complete = True

    def record(self, index, row, parents=None):
        if not self.complete:
            return
        item = {"result_row": index, "values": [_json_value(value) for value in row]}
        if parents is not None:
            item["parent_rows"] = parents
        line = (json.dumps(item, ensure_ascii=False) + "\n").encode("utf-8")
        if self.bytes_written + len(line) > self.limit:
            self.complete = False
            return
        self.output.write(line)
        self.bytes_written += len(line)
