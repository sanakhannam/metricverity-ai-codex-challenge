"""Incremental UTF-8 JSON collections and bounded record normalization."""

import json
import os
import re

from metricverity.ingestion import FileInputError, _JsonDecimal, _JsonInteger, _invalid_json_number, _unique_object

JSON_EXTENSIONS = ("json", "jsonl", "ndjson")
ROOT = "$"
BLOCK = 64 * 1024
MAX_DEPTH = 64
MAX_COLUMNS = 1000
MAX_COLLECTIONS = 512
TOKEN = re.compile(r'[ \t\r\n]+|[\[\]{},:]|"(?:[^"\\]|\\.)*"|[^ \t\r\n\[\]{},:"]+', re.ASCII)
NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z")


def record_budget():
    value = os.environ.get("METRICVERITY_JSON_MAX_RECORD_CHARS", str(8 * 1024**2))
    if not value.isascii() or not value.isdecimal() or len(value) > 9 or int(value) < 1:
        raise FileInputError("METRICVERITY_JSON_MAX_RECORD_CHARS must be a positive character count.")
    return int(value)


def tokens(stream, budget):
    buffer, pos = "", 0
    def read():
        try:
            return stream.read(BLOCK)
        except UnicodeDecodeError as error:
            raise FileInputError("Save the JSON as valid UTF-8 and try again.") from error

    eof = False
    while not eof or pos < len(buffer):
        if pos == len(buffer):
            buffer, pos = read(), 0
            eof = not buffer
            continue
        match = TOKEN.match(buffer, pos)
        if match is not None:
            token = match[0]
            # A number or keyword may continue in the next block.
            if match.end() < len(buffer) or token[0] in '[]{}:,"' or eof:
                pos = match.end()
                if token[0] not in " \t\r\n":
                    if len(token) > budget:
                        raise FileInputError("A JSON token exceeds the per-record character budget.")
                    yield token
                continue
            if token[0] in " \t\r\n":
                pos = match.end()
                continue
        if eof:
            raise FileInputError("Malformed JSON token or unterminated string.")
        remainder = buffer[pos:]
        if len(remainder) > budget:
            raise FileInputError("A JSON token exceeds the per-record character budget.")
        block = read()
        eof = not block
        buffer, pos = remainder + block, 0


class Parser:
    def __init__(self, stream, budget):
        self.tokens = iter(tokens(stream, budget))
        self.budget = budget
        self.remaining = None
        self.current = next(self.tokens, None)

    def take(self, expected=None):
        token = self.current
        if token is None or expected is not None and token != expected:
            raise FileInputError("Malformed JSON. Check commas, colons and closing brackets.")
        if self.remaining is not None:
            self.remaining -= len(token)
            if self.remaining < 0:
                raise FileInputError("A JSON record exceeds METRICVERITY_JSON_MAX_RECORD_CHARS. Split oversized records or raise the budget.")
        self.current = next(self.tokens, None)
        return token

    def key(self):
        token = self.take()
        if not token.startswith('"'):
            raise FileInputError("JSON object fields must have quoted names.")
        return decode(token)

    def values(self, opening, closing):
        self.take(opening)
        if self.current != closing:
            while True:
                yield
                if self.current == closing:
                    break
                self.take(",")
        self.take(closing)

    def value(self, depth):
        if depth > MAX_DEPTH:
            raise FileInputError("JSON nesting exceeds 64 levels. Simplify the selected structure.")
        token = self.current
        if token == "{":
            result = {}
            for _ in self.values("{", "}"):
                key = self.key()
                if key in result:
                    raise FileInputError("JSON objects must use each field name only once.")
                self.take(":")
                result[key] = self.value(depth + 1)
            return result
        if token == "[":
            return [self.value(depth + 1) for _ in self.values("[", "]")]
        token = self.take()
        if token.startswith('"'):
            return decode(token)
        if token == "true":
            return True
        if token == "false":
            return False
        if token == "null":
            return None
        if NUMBER.fullmatch(token):
            return _JsonDecimal(token) if re.search(r"[.eE]", token) else _JsonInteger(token)
        raise FileInputError("Malformed JSON scalar. Use finite JSON numbers, strings, booleans or null.")

    def limited_value(self, depth):
        self.remaining = self.budget
        try:
            return self.value(depth)
        finally:
            self.remaining = None


def decode(text):
    try:
        return json.loads(text, parse_int=_JsonInteger, parse_float=_JsonDecimal,
                          parse_constant=_invalid_json_number, object_pairs_hook=_unique_object)
    except (json.JSONDecodeError, RecursionError) as error:
        raise FileInputError("Malformed or overly nested JSON. Check the document or JSON Lines record.") from error


def escape(field):
    return field.replace("~", "~0").replace("/", "~1") or "~2"


def collections(parser, path=ROOT, depth=0, *, on_array=None, on_scalar=None):
    """Walk object envelopes, yielding each array element without building a collection."""
    if depth > MAX_DEPTH:
        raise FileInputError("JSON envelope nesting exceeds 64 levels.")
    if parser.current == "{":
        keys = set()
        for _ in parser.values("{", "}"):
            field = parser.key()
            if field in keys:
                raise FileInputError("JSON objects must use each field name only once.")
            keys.add(field)
            if len(keys) > MAX_COLUMNS:
                raise FileInputError("A JSON envelope object exceeds the 1,000-field schema limit.")
            parser.take(":")
            child = "/" + escape(field) if path == ROOT else path + "/" + escape(field)
            yield from collections(parser, child, depth + 1, on_array=on_array, on_scalar=on_scalar)
    elif parser.current == "[":
        if on_array:
            on_array(path)
        for _ in parser.values("[", "]"):
            yield path, parser.limited_value(depth + 1)
    else:
        value = parser.limited_value(depth)
        if on_scalar:
            on_scalar(path, value)


def scan(source, extension, *, on_array=None, on_scalar=None):
    source.seek(0)
    budget = record_budget()
    # Detach the wrapper so repeated passes leave the caller-owned file open.
    from io import TextIOWrapper

    text = TextIOWrapper(source, encoding="utf-8-sig", newline="")
    try:
        if extension in {"jsonl", "ndjson"}:
            while line := text.readline(budget + 2):
                if len(line.rstrip("\r\n")) > budget:
                    raise FileInputError("A JSON Lines record exceeds METRICVERITY_JSON_MAX_RECORD_CHARS.")
                if line.strip():
                    value = decode(line)
                    validate_depth(value)
                    yield ROOT, value
        else:
            parser = Parser(text, budget)
            if parser.current not in ("{", "["):
                raise FileInputError("Choose a JSON array of objects, an object containing record arrays, or a .jsonl/.ndjson file.")
            yield from collections(parser, on_array=on_array, on_scalar=on_scalar)
            if parser.current is not None:
                raise FileInputError("Unexpected content after the JSON document. Use .jsonl or .ndjson for one record per line.")
    except UnicodeError as error:
        raise FileInputError("The JSON contains invalid UTF-8 or an unsupported Unicode surrogate.") from error
    finally:
        text.detach()


def validate_depth(value, depth=0):
    if depth > MAX_DEPTH:
        raise FileInputError("JSON nesting exceeds 64 levels.")
    if isinstance(value, (list, dict)):
        for item in value.values() if isinstance(value, dict) else value:
            validate_depth(item, depth + 1)


def record_paths(source, extension):
    paths = {}
    for path, row in scan(source, extension):
        if len(path) > 4096 or "\x00" in path:
            raise FileInputError("A JSON record path exceeds the supported path length or contains a null character.")
        try:
            path.encode("utf-8")
        except UnicodeError as error:
            raise FileInputError("JSON contains an invalid Unicode field name.") from error
        paths[path] = paths.get(path, True) and isinstance(row, dict) and bool(row)
        if len(paths) > MAX_COLLECTIONS:
            raise FileInputError("The JSON has more than 512 collection paths. Split the document into related collections.")
    choices = tuple(path for path, valid in paths.items() if valid)
    if not choices:
        raise FileInputError("No nonempty collection of record objects was found.")
    return choices


def compact(value):
    """Serialize container cells while keeping numeric tokens and primitive types."""
    if isinstance(value, (_JsonInteger, _JsonDecimal)):
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(map(compact, value)) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(key, ensure_ascii=False) + ":" + compact(item)
                              for key, item in value.items()) + "}"
    return json.dumps(value, ensure_ascii=False)


def flatten(record, prefix=""):
    for key, value in record.items():
        column = prefix + escape(key)
        if isinstance(value, dict) and value:
            yield from flatten(value, column + "/")
            continue
        text = (compact(value) if isinstance(value, (dict, list, bool)) else
                "" if value is None else str(value))
        column.encode("utf-8")
        text.encode("utf-8")
        if "\x00" in column or len(column) > 4096:
            raise FileInputError("JSON field paths must fit within 4,096 characters and contain no null character.")
        # SQLite literal search and control validation require literal values without NUL.
        if "\x00" in text:
            raise FileInputError("A JSON text cell contains a null character. Remove it and retry.")
        yield column, text


def json_batches(source, extension, selected, batch_rows, progress):
    headers = {}
    row_count = 0
    try:
        for path, row in scan(source, extension):
            if path != selected:
                continue
            if not isinstance(row, dict) or not row:
                raise FileInputError("Every record in the selected collection must be a nonempty object.")
            headers.update(dict.fromkeys(column for column, _ in flatten(row)))
            row_count += 1
            if len(headers) > MAX_COLUMNS:
                raise FileInputError("The flattened JSON exceeds the 1,000-column schema limit.")
    except UnicodeError as error:
        raise FileInputError("JSON includes an invalid Unicode surrogate.") from error
    if not row_count:
        raise FileInputError("Choose a nonempty record collection from the document.")
    fields = tuple(headers)
    batch = []
    length = 0
    records = 0
    for path, row in scan(source, extension):
        if path != selected:
            continue
        source_row = dict(flatten(row))
        batch.append(tuple(source_row.get(column, "") for column in fields))
        length += sum(map(len, source_row.values()))
        records += 1
        if len(batch) >= min(batch_rows, max(1, 1000 // len(fields))) or length >= BLOCK:
            if progress:
                progress(records)
            yield fields, batch
            batch, length = [], 0
    if batch:
        yield fields, batch
