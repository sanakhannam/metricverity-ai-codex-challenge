"""Convert bounded local uploads to the shared source-record representation."""

import csv
import io
import json
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, time
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles.numbers import is_datetime
from openpyxl.utils.exceptions import InvalidFileException


MAX_BYTES = 2 * 1024 * 1024
MAX_COLUMNS = 100
MAX_RECORDS = 20_000
MAX_CELLS = 200_000
MAX_WORKBOOK_BYTES = 16 * 1024 * 1024
FILE_FORMATS = {"csv": "CSV", "xlsx": "Excel (.xlsx)", "json": "JSON", "tsv": "TSV"}
WORKSHEET_ROW_DEFINITION = "Excel worksheet row number, including the header position and any gaps."


class FileInputError(ValueError):
    """An input the analyst can correct and resubmit."""


class CsvInputError(FileInputError):
    """A CSV input the analyst can correct and resubmit."""


def file_extension(filename: str) -> str:
    extension = Path(filename).suffix.lower().lstrip(".")
    if extension not in FILE_FORMATS:
        raise FileInputError("Unsupported file format. Choose a CSV, Excel (.xlsx), JSON or TSV file.")
    return extension


def _check_size(content: bytes) -> None:
    if len(content) > MAX_BYTES:
        raise FileInputError("The file exceeds the 2 MiB limit.")


def _decode(content: bytes, label: str) -> str:
    text = content.decode("utf-8-sig", errors="strict")
    if "\x00" in text:
        raise FileInputError(f"The file contains a null byte. Choose a UTF-8 text {label}.")
    return text


def _check_headers(headers: list[str]) -> None:
    if not headers:
        raise FileInputError("The file needs a header row and at least one data record.")
    if len(headers) > MAX_COLUMNS:
        raise FileInputError(f"The file exceeds the {MAX_COLUMNS}-column limit.")
    normalized = {header.strip().casefold() for header in headers}
    if "" in normalized or len(normalized) != len(headers):
        raise FileInputError("Give every column a nonblank, unique name.")


def _check_dimensions(records: int, columns: int) -> None:
    if records > MAX_RECORDS or records * columns > MAX_CELLS:
        raise FileInputError("The file exceeds 20,000 records or 200,000 data cells.")


def _frame(headers: list[str], records: list, source_rows=None) -> pd.DataFrame:
    if not records:
        raise FileInputError("Add at least one data record below the header.")
    index_name = source_row_label(headers)
    index = (pd.RangeIndex(1, len(records) + 1, name=index_name) if source_rows is None
             else pd.Index(source_rows, name=index_name))
    return pd.DataFrame(records, columns=headers, index=index, dtype="str")


def source_row_label(headers):
    normalized = {header.strip().casefold() for header in headers}
    index_name = "Source row"
    while index_name.casefold() in normalized:
        index_name += " (ID)"
    return index_name


def _delimited_records(text: str | Iterable[str], extension: str, *, check_dimensions=_check_dimensions):
    """Yield the validated header, then complete data records in source order."""
    lines = io.StringIO(text, newline="") if isinstance(text, str) else text
    reader = csv.reader(lines, delimiter="," if extension == "csv" else "\t", strict=True)
    try:
        headers = next(reader, [])
        _check_headers(headers)
        yield headers
        records = 0
        for row in reader:
            if not row:  # A physical blank line, distinct from a quoted empty field.
                continue
            records += 1
            if len(row) != len(headers):
                raise FileInputError(
                    f"Record {records} contains {len(row)} fields. "
                    f"The header defines {len(headers)}."
                )
            check_dimensions(records, len(headers))
            yield row
    except csv.Error as error:
        raise FileInputError(
            f"{extension.upper()} parsing stopped near line {reader.line_num}. "
            "Check field length and the placement of double quotes."
        ) from error


def _read_delimited(text: str, extension: str) -> pd.DataFrame:
    records = _delimited_records(text, extension)
    return _frame(next(records), list(records))


def read_csv(filename: str, content: bytes) -> pd.DataFrame:
    if Path(filename).suffix.lower() != ".csv":
        raise CsvInputError("Choose a file with the .csv extension.")
    try:
        return read_upload(filename, content)
    except FileInputError as error:
        raise CsvInputError(str(error)) from error


def _unique_object(pairs: list[tuple]) -> dict:
    record = dict(pairs)
    if len(record) != len(pairs):
        raise FileInputError("JSON objects must use each field name only once.")
    return record


def _invalid_json_number(value: str) -> None:
    raise FileInputError(f"JSON number {value} is invalid. Use a finite number or null.")


class _JsonInteger(str):
    """Preserve a JSON numeric lexeme while retaining its physical type."""


class _JsonDecimal(str):
    """Preserve decimal and exponent spelling."""


def _declared_type(value):
    if isinstance(value, bool):
        return "Boolean"
    if isinstance(value, (int, _JsonInteger)):
        return "Integer"
    if isinstance(value, (float, _JsonDecimal)):
        return "Decimal"
    if isinstance(value, datetime):
        return "DateTime"
    if isinstance(value, date):
        return "Date"
    if isinstance(value, time):
        return "Time"
    return "Text"


def _record_source_types(frame, types):
    declared = {}
    for name, kinds in zip(frame.columns, types, strict=True):
        if kinds == {"Integer", "Decimal"}:
            declared[name] = "Decimal"
        elif len(kinds) == 1:
            kind = next(iter(kinds))
            if kind != "Text":
                declared[name] = kind
    if declared:
        frame.attrs["source_types"] = declared
    return frame


def _read_json(text: str) -> pd.DataFrame:
    try:
        # Preserve the original decimal representation, including trailing zeros.
        objects = json.loads(text, parse_int=_JsonInteger, parse_float=_JsonDecimal,
                             parse_constant=_invalid_json_number, object_pairs_hook=_unique_object)
    except json.JSONDecodeError as error:
        raise FileInputError(
            f"Invalid JSON at line {error.lineno}, column {error.colno}. "
            "Use a JSON array of record objects."
        ) from error
    except RecursionError as error:
        raise FileInputError("The JSON is too deeply nested. Use flat record objects.") from error
    if not isinstance(objects, list) or not objects:
        raise FileInputError("Use a nonempty JSON array of record objects.")
    headers = {}
    _check_dimensions(len(objects), 0)
    for position, record in enumerate(objects, start=1):
        if not isinstance(record, dict) or not record:
            raise FileInputError(f"JSON record {position} must be a nonempty object.")
        if any(isinstance(value, (dict, list)) for value in record.values()):
            raise FileInputError(f"JSON record {position} contains nested data. Use scalar field values.")
        headers.update(dict.fromkeys(record))
        _check_headers(list(headers))
        _check_dimensions(len(objects), len(headers))
        try:
            for value in (*record, *record.values()):
                if isinstance(value, str):
                    value.encode("utf-8")
        except UnicodeEncodeError as error:
            raise FileInputError("JSON contains an invalid Unicode character.") from error
    records = [
        [str(value).lower() if isinstance(value, bool) else value if value is not None else ""
         for value in (record.get(header) for header in headers)]
        for record in objects
    ]
    types = [{_declared_type(record[header]) for record in objects
              if record.get(header) is not None and record[header] != ""} for header in headers]
    return _record_source_types(_frame(list(headers), records), types)


class ExcelUpload:
    """Read workbook metadata and import a selected worksheet from one open archive."""

    def __init__(self, workbook):
        self._workbook = workbook
        self.worksheets = tuple(sheet.title for sheet in workbook.worksheets)
        if not self.worksheets:
            raise FileInputError("The Excel workbook contains no worksheets.")

    def read(self, worksheet: str) -> pd.DataFrame:
        if worksheet not in self.worksheets:
            raise FileInputError("Choose a worksheet from the uploaded workbook.")
        sheet = self._workbook[worksheet]
        # Read actual XML rows even when an exporting tool supplied stale dimensions.
        sheet.reset_dimensions()
        rows = iter(sheet.rows)
        try:
            headers = [_excel_text(cell) for cell in next(rows, ())]
            while headers and not headers[-1]:
                headers.pop()
            _check_headers(headers)
            records, source_rows = [], []
            types = [set() for _ in headers]
            for number, row in enumerate(rows, start=2):
                if number > 1_048_576:
                    raise FileInputError("A row exceeds Excel's worksheet row limit.")
                if not any(cell.value is not None for cell in row):
                    continue
                if any(cell.value is not None for cell in row[len(headers):]):
                    raise FileInputError(f"Worksheet row {number} has values outside the header columns.")
                _check_dimensions(len(records) + 1, len(headers))
                records.append([_excel_text(cell) for cell in row[:len(headers)]]
                               + [""] * max(0, len(headers) - len(row)))
                for position, cell in enumerate(row[:len(headers)]):
                    if cell.value is None or cell.value == "":
                        continue
                    kind = _declared_type(cell.value)
                    if kind == "DateTime" and len(records[-1][position]) == 10:
                        kind = "Date"
                    if kind in {"Integer", "Decimal"}:
                        if "%" in cell.number_format:
                            kind = "Percentage"
                        elif any(symbol in cell.number_format.replace("[$-", "[") for symbol in ("$", "€", "£", "¥", "₹")):
                            kind = "Currency / monetary measure"
                    types[position].add(kind)
                source_rows.append(number)
            return _record_source_types(_frame(headers, records, source_rows), types)
        finally:
            rows.close()


def _excel_text(cell) -> str:
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, datetime) and value.time() == time() and is_datetime(cell.number_format) == "date":
        return value.date().isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    return str(value)


@contextmanager
def open_excel(content: bytes) -> Iterator[ExcelUpload]:
    _check_size(content)
    try:
        with ZipFile(io.BytesIO(content)) as archive:
            members = archive.infolist()
            if sum(member.file_size for member in members) > MAX_WORKBOOK_BYTES:
                raise FileInputError("The Excel workbook exceeds the 16 MiB expanded size limit.")
            for member in members:
                if member.filename.lower().endswith((".xml", ".rels")):
                    # XML parts can be UTF-16, which interleaves ASCII markup with null bytes.
                    if b"<!DOCTYPE" in archive.read(member).replace(b"\0", b""):
                        raise FileInputError("Excel XML declarations of document types are unsupported.")
        workbook = load_workbook(io.BytesIO(content), read_only=True, keep_links=False)
        try:
            yield ExcelUpload(workbook)
        finally:
            workbook.close()
    except FileInputError:
        raise
    except (BadZipFile, InvalidFileException, ParseError, SyntaxError, ValueError,
            KeyError, IndexError, TypeError, RuntimeError, OSError, OverflowError) as error:
        raise FileInputError(
            "The Excel workbook could not be read. Save a valid, unprotected .xlsx file and try again."
        ) from error


def read_upload(filename: str, content: bytes) -> pd.DataFrame:
    extension = file_extension(filename)
    _check_size(content)
    if extension == "xlsx":
        with open_excel(content) as excel:
            if len(excel.worksheets) > 1:
                raise FileInputError("Choose a worksheet from the uploaded workbook.")
            return excel.read(excel.worksheets[0])
    try:
        text = _decode(content, extension.upper())
    except UnicodeDecodeError as error:
        raise FileInputError(f"Save the {extension.upper()} with UTF-8 encoding and try again.") from error
    if extension == "json":
        return _read_json(text)
    return _read_delimited(text, extension)
