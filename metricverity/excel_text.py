"""Excel-compatible text operations over the same revision stream on both engines."""

import csv
from dataclasses import dataclass
from functools import lru_cache
from io import StringIO
import json
import re

from metricverity.custom_analytics import CustomResult
from metricverity.exports import spreadsheet_text
from metricverity.formulas import numeric_input
from metricverity.table_integration import CSV_BYTE_LIMIT, CSV_ROW_LIMIT


PARAMETERS = {
    "LEFT": ("Text", "Character count"), "RIGHT": ("Text", "Character count"),
    "MID": ("Text", "Start position", "Character count"),
    "LEN": ("Text",), "TRIM": ("Text",), "CLEAN": ("Text",), "UPPER": ("Text",),
    "LOWER": ("Text",), "PROPER": ("Text",), "CONCAT": (), "CONCATENATE": (),
    "TEXTJOIN": (), "FIND": ("Find text", "Within text", "Start position"),
    "SEARCH": ("Find text", "Within text", "Start position"),
    "SUBSTITUTE": ("Text", "Old text", "New text", "Occurrence"),
    "REPLACE": ("Text", "Start position", "Character count", "New text"),
    "EXACT": ("First text", "Second text"),
    "TEXTSPLIT": ("Text", "Column delimiter", "Row delimiter", "Padding"),
}
INTEGER_ARGS = frozenset(("Start position", "Character count", "Occurrence"))
VARIABLE = frozenset(("CONCAT", "CONCATENATE", "TEXTJOIN"))
DEFAULTS = {("LEFT", "Character count"): "1", ("RIGHT", "Character count"): "1",
            ("FIND", "Start position"): "1", ("SEARCH", "Start position"): "1", ("TEXTSPLIT", "Padding"): "#N/A"}
PREVIEW_LIMIT = 25
TEXT_LIMIT = 32_767
SPLIT_CELL_LIMIT = 10_000
SEARCH_WORK_LIMIT = 5_000_000
SCALAR_COLUMNS = ("Source Row ID", "Result", "Type", "Status")
SPLIT_COLUMNS = ("Source Row ID", "Split Row", "Split Column", "Result", "Type", "Status")
CONTROL_CODES = dict.fromkeys(range(32))


@dataclass(frozen=True)
class TextOperand:
    field: str | None = None
    literal: str | None = ""
    delimiter_list: bool = False

    def label(self):
        if self.field is not None:
            return f"Dataset[{json.dumps(self.field, ensure_ascii=False)}]"
        return json.dumps(self.literal, ensure_ascii=False) if self.literal is not None else "omitted"


@dataclass(frozen=True)
class TextPlan:
    operation: str
    operands: tuple[TextOperand, ...]
    ignore_empty: bool = False
    ignore_case: bool = False
    error_padding: bool = True

    @property
    def fields(self):
        return tuple(dict.fromkeys(arg.field for arg in self.operands if arg.field is not None))

    @property
    def formula(self):
        arguments = [arg.label() for arg in self.operands]
        if self.operation in ("TEXTJOIN", "TEXTSPLIT"):
            arguments.append(f"ignore_empty={str(self.ignore_empty).upper()}")
        if self.operation == "TEXTSPLIT":
            arguments.append(f"match_mode={int(self.ignore_case)}")
            arguments.append(f"default_padding={str(self.error_padding).upper()}")
            arguments.append(f"delimiter_lists={','.join(str(i) for i, arg in enumerate(self.operands, 1) if arg.delimiter_list)}")
        return f"={self.operation}({', '.join(arguments)})"


@dataclass(frozen=True)
class TextResult(CustomResult):
    writable: int = 0


class TextError(ValueError):
    """A formula error associated with one source row."""


def text_value(raw):
    if raw is None:
        return ""
    if isinstance(raw, bool):
        return "TRUE" if raw else "FALSE"
    return str(raw)


def integer(raw, *, minimum):
    number, _ = numeric_input(text_value(raw) or "0")
    if number is None or int(number) < minimum:
        raise TextError("#VALUE!")
    return int(number)


def proper(text):
    chars = []
    previous_letter = False
    for character in text:
        chars.append(character.lower() if previous_letter else character.upper())
        previous_letter = character.isalpha()
    return "".join(chars)


@lru_cache(maxsize=128)
def search_tokens(pattern):
    tokens = []
    index = 0
    while index < len(pattern):
        character = pattern[index]
        index += 1
        if character == "~" and index < len(pattern) and pattern[index] in "*?~":
            tokens.append(("literal", pattern[index].casefold()))
            index += 1
        elif character in "*?":
            if character != "*" or not tokens or tokens[-1][0] != "*":
                tokens.append((character, ""))
        else:
            tokens.append(("literal", character.casefold()))
    return tuple(tokens)


def search_text(pattern, text, offset):
    # Simple substring matching uses regex only for escaped literal text.
    if not any(character in pattern for character in "*?~"):
        found = re.search(re.escape(pattern), text[offset:], flags=re.IGNORECASE)
        return offset + found.start() if found else -1
    tokens = search_tokens(pattern)
    length = len(text) - offset
    if length * len(tokens) > SEARCH_WORK_LIMIT:
        raise TextError("#VALUE! Wildcard search exceeds the operation budget")
    chars = [character.casefold() for character in text[offset:]]
    matches = bytearray(b"\x01") * (length + 1)
    for kind, character in reversed(tokens):
        current = bytearray(length + 1)
        if kind == "*":
            current[length] = matches[length]
            for index in range(length - 1, -1, -1):
                current[index] = matches[index] or current[index + 1]
        else:
            for index in range(length):
                current[index] = matches[index + 1] and (kind == "?" or chars[index] == character)
        matches = current
    position = matches.find(b"\x01")
    return offset + position if position >= 0 else -1


def substitute(text, old, new, occurrence):
    if not old:
        return text
    if occurrence is None:
        return text.replace(old, new)
    offset = 0
    for _ in range(occurrence):
        start = text.find(old, offset)
        if start < 0:
            return text
        offset = start + len(old)
    return text[:start] + new + text[offset:]


def calculate_text(operation, raw, *, ignore_empty=False):
    values = tuple(map(text_value, raw))
    first = values[0]
    if operation in ("LEFT", "RIGHT", "MID"):
        count = integer(raw[-1], minimum=0)
        if operation == "LEFT":
            return first[:count]
        if operation == "RIGHT":
            return first[-count:] if count else ""
        start = integer(raw[1], minimum=1) - 1
        return first[start:start + count]
    if operation == "LEN":
        return len(first)
    if operation == "TRIM":
        return " ".join(part for part in first.split(" ") if part)
    if operation == "CLEAN":
        return first.translate(CONTROL_CODES)
    if operation == "UPPER":
        return first.upper()
    if operation == "LOWER":
        return first.lower()
    if operation == "PROPER":
        return proper(first)
    if operation in ("CONCAT", "CONCATENATE"):
        return "".join(values)
    if operation == "TEXTJOIN":
        return first.join(value for value in values[1:] if value or not ignore_empty)
    if operation in ("FIND", "SEARCH"):
        text = values[1]
        start = integer(raw[2], minimum=1)
        if start > max(1, len(text)):
            raise TextError("#VALUE!")
        position = text.find(first, start - 1) if operation == "FIND" else search_text(first, text, start - 1)
        if position < 0:
            raise TextError("#VALUE!")
        return position + 1
    if operation == "SUBSTITUTE":
        occurrence = None if raw[3] is None else integer(raw[3], minimum=1)
        return substitute(first, values[1], values[2], occurrence)
    if operation == "REPLACE":
        start = integer(raw[1], minimum=1) - 1
        count = integer(raw[2], minimum=0)
        return first[:start] + values[3] + first[start + count:]
    if operation == "EXACT":
        return first == values[1]
    raise ValueError("Choose a supported text function.")


def delimiters(raw, as_list):
    value = text_value(raw)
    if not value:
        return ()
    if not as_list:
        return (value,)
    try:
        items = json.loads(value)
    except ValueError as error:
        raise TextError("#VALUE! Enter a JSON array of nonempty text delimiters") from error
    if not isinstance(items, list) or len(items) > 16 or any(not isinstance(item, str) or not item for item in items):
        raise TextError("#VALUE! Enter up to 16 nonempty text delimiters")
    return tuple(items)


@lru_cache(maxsize=128)
def _split_pattern(columns, rows, ignore_case):
    groups = []
    for name, items in (("row", rows), ("column", columns)):
        if items:
            groups.append(f"(?P<{name}>" + "|".join(map(re.escape, items)) + ")")
    return re.compile("|".join(groups), re.IGNORECASE if ignore_case else 0)


def split_rows(plan, raw):
    text = text_value(raw[0])
    if len(text) > TEXT_LIMIT:
        raise TextError("#VALUE! Input exceeds the text limit")
    columns = delimiters(raw[1], plan.operands[1].delimiter_list)
    rows = delimiters(raw[2], plan.operands[2].delimiter_list)
    if not columns and not rows:
        raise TextError("#VALUE! Select at least one nonempty delimiter")
    if any(len(item) > 250 for item in (*columns, *rows)):
        raise TextError("#VALUE! A delimiter exceeds 250 characters")
    pattern = _split_pattern(columns, rows, plan.ignore_case)
    matrix, parts = [], []
    start = count = width = 0

    def add_piece(piece):
        nonlocal count
        if piece or not plan.ignore_empty:
            count += 1
            if count > SPLIT_CELL_LIMIT:
                raise TextError("#CALC! Split exceeds the per-source cell limit")
            parts.append(piece)

    for match in pattern.finditer(text):
        add_piece(text[start:match.start()])
        start = match.end()
        if match.lastgroup == "row" and parts:
            matrix.append(parts)
            width = max(width, len(parts))
            parts = []
    add_piece(text[start:])
    if parts:
        matrix.append(parts)
        width = max(width, len(parts))
    if not width:
        raise TextError("#CALC! No split cells")
    if len(matrix) * width > SPLIT_CELL_LIMIT:
        raise TextError("#CALC! Padded split exceeds the per-source cell limit")
    pad = text_value(raw[3])
    if len(pad) > TEXT_LIMIT:
        raise TextError("#VALUE! Padding exceeds the text limit")
    for row_index, parts in enumerate(matrix, 1):
        for column_index in range(1, width + 1):
            if column_index <= len(parts):
                yield row_index, column_index, parts[column_index - 1], "Text", "Included"
            else:
                yield row_index, column_index, pad, "Error" if plan.error_padding else "Text", "Padding"


def _result_rows(plan, row_id, raw):
    split = plan.operation == "TEXTSPLIT"
    try:
        if split:
            for row in split_rows(plan, raw):
                yield (row_id, *row)
            return
        value = calculate_text(plan.operation, raw, ignore_empty=plan.ignore_empty)
        if isinstance(value, str) and len(value) > TEXT_LIMIT:
            raise TextError("#VALUE! Output exceeds the text limit")
        kind = "Boolean" if isinstance(value, bool) else "Number" if isinstance(value, int) else "Text"
        yield row_id, value, kind, "Included"
    except TextError as error:
        yield (row_id, None, None, None, "Error", str(error)) if split else (row_id, None, "Error", str(error))


def evaluate_text(plan, fields, records, *, evidence=None):
    if plan.operation not in PARAMETERS or not plan.fields:
        raise ValueError("Select a supported text function and at least one field.")
    columns = SPLIT_COLUMNS if plan.operation == "TEXTSPLIT" else SCALAR_COLUMNS
    positions = tuple(fields.index(arg.field) if arg.field is not None else None for arg in plan.operands)
    preview = []
    source_count = total = included = writable = 0
    for row_id, values in records:
        source_count += 1
        raw = tuple(values[index] if index is not None else arg.literal
                    for index, arg in zip(positions, plan.operands, strict=True))
        for row in _result_rows(plan, int(row_id), raw):
            total += 1
            included += row[-1] == "Included" or (row[-1] == "Padding" and row[-2] == "Text")
            if plan.operation != "TEXTSPLIT" and row[-1] == "Included" and column_value(row[1]) != "":
                writable += 1
            if total <= PREVIEW_LIMIT:
                preview.append(row)
            if evidence is not None:
                evidence(dict(zip(columns, row, strict=True)) | {"kind": "text_result", "inputs": raw})
    return TextResult(columns, tuple(preview), source_count, total, included, writable=writable)


def column_value(value):
    """Serialize a typed scalar for the existing string-valued calculated-column store."""
    return text_value(value)


def write_split_csv(path, stream_rows, *, lineage=None):
    """Stream a long-form split with row and cell coordinates and bounded CSV size."""
    with path.open("wb") as output:
        buffer = StringIO(newline="")
        writer = csv.writer(buffer)
        size = count = 0

        def line(cells):
            nonlocal size
            buffer.seek(0)
            buffer.truncate(0)
            writer.writerow(cells)
            data = buffer.getvalue().encode("utf-8")
            size += len(data)
            if size > CSV_BYTE_LIMIT:
                raise ValueError("The split result exceeds the CSV byte limit.")
            output.write(data)

        line((*SPLIT_COLUMNS, "Integration lineage") if lineage is not None else SPLIT_COLUMNS)

        def append(row):
            nonlocal count
            count += 1
            if count > CSV_ROW_LIMIT:
                raise ValueError("The split result exceeds the CSV row limit.")
            values = tuple(column_value(row[column]) for column in SPLIT_COLUMNS)
            if lineage is not None:
                line((*values, lineage))
            else:
                line(spreadsheet_text(value) for value in values)

        stream_rows(append)
