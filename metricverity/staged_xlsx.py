"""Read a selected Excel worksheet in bounded batches for the existing SQLite stage."""

from contextlib import closing, contextmanager
from decimal import Decimal, DecimalException
from functools import lru_cache
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from xml.etree.ElementTree import ParseError, iterparse
import zipfile
from zipfile import BadZipFile

from openpyxl.cell.read_only import ReadOnlyCell
from openpyxl.cell.text import Text
from openpyxl.reader.excel import ExcelReader, _find_workbook_part
from openpyxl.styles.stylesheet import apply_stylesheet
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.xml.constants import SHARED_STRINGS, SHEET_MAIN_NS
from openpyxl.worksheet._reader import FORMULA_TAG, VALUE_TAG, WorkSheetParser

from metricverity.ingestion import FileInputError, _excel_text


BLOCK = 1024 * 1024
EXCEL_ROWS, EXCEL_COLUMNS, CELL_CHARS = 1_048_576, 16_384, 32_767
META_BYTES = 16 * BLOCK
SHEET = f"{{{SHEET_MAIN_NS}}}"
ERRORS = (BadZipFile, InvalidFileException, ParseError, KeyError, IndexError, ValueError,
          TypeError, OSError, RuntimeError, OverflowError, DecimalException, sqlite3.Error)


def _expanded_budget(default):
    configured = os.environ.get("METRICVERITY_XLSX_MAX_EXPANDED_BYTES")
    if configured is None:
        return default
    if not configured.isascii() or not configured.isdecimal() or len(configured) > 18 or int(configured) < 1:
        raise FileInputError("METRICVERITY_XLSX_MAX_EXPANDED_BYTES must be a positive byte count.")
    return min(default, int(configured))


def _scan_xml(archive, member, *, limit=None):
    """Reject unsafe XML declarations without loading expanded members into memory."""
    if limit is not None and archive.getinfo(member).file_size > limit:
        raise FileInputError("Workbook metadata exceeds the supported size. Simplify styles or workbook metadata and try again.")
    tail = b""
    with archive.open(member) as source:
        while block := source.read(BLOCK):
            text = tail + block.replace(b"\x00", b"")
            if b"<!DOCTYPE" in text or b"<!ENTITY" in text:
                raise FileInputError("Excel XML document type and entity declarations are unsupported.")
            tail = text[-16:]


@contextmanager
def _workbook(source, budget):
    try:
        end = zipfile._EndRecData(source)
        if (end is None or end[zipfile._ECD_DISK_NUMBER] != 0 or end[zipfile._ECD_DISK_START] != 0
                or end[zipfile._ECD_SIZE] > META_BYTES):
            raise FileInputError("The .xlsx ZIP directory is invalid or exceeds the workbook metadata budget.")
        source.seek(0)
        reader = ExcelReader(source, read_only=True, data_only=True, keep_links=False)
        with reader.archive as archive:
            members = archive.infolist()
            if sum(item.file_size for item in members) > _expanded_budget(budget):
                raise FileInputError("The expanded workbook exceeds the available resource budget. Free temporary disk space or raise the configured XLSX limit.")
            if len({item.filename for item in members}) != len(members):
                raise FileInputError("The workbook contains duplicate ZIP members. Re-save it as .xlsx.")
            # These are the XML parts openpyxl may read entirely while resolving sheet names.
            for name in archive.namelist():
                if name == "[Content_Types].xml" or name.endswith(".rels"):
                    _scan_xml(archive, name, limit=META_BYTES)
            reader.read_manifest()
            _scan_xml(archive, _find_workbook_part(reader.package).PartName[1:], limit=META_BYTES)
            reader.read_workbook()
            sheets = {sheet.name: rel.target for sheet, rel in reader.parser.find_sheets()
                      if rel.Type.endswith("/worksheet")}
            if not sheets or any(name not in archive.namelist() for name in sheets.values()):
                raise FileInputError("The workbook contains no readable worksheets. Re-save it as .xlsx.")
            yield reader, sheets
    except FileInputError:
        raise
    except ERRORS as error:
        raise FileInputError("The workbook could not be read within the available resources. Re-save it as an unprotected .xlsx file and try again.") from error


def worksheet_names(source, budget):
    with _workbook(source, budget) as (_, sheets):
        return tuple(sheets)


class _SharedStrings:
    def __init__(self, db):
        self.lookup = lru_cache(maxsize=128)(lambda index: db.execute(
            "SELECT value FROM strings WHERE id=?", (index,)).fetchone())

    def __getitem__(self, index):
        result = self.lookup(index)
        if result is None:
            raise FileInputError("The workbook references an unavailable shared string.")
        return result[0]


def _shared_strings(reader, db):
    db.execute("PRAGMA cache_size=-512")
    db.execute("CREATE TABLE strings(id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    part = reader.package.find(SHARED_STRINGS)
    if part is None:
        return _SharedStrings(db)
    name = part.PartName[1:]
    _scan_xml(reader.archive, name)
    with reader.archive.open(name) as source:
        events = iterparse(source, events=("start", "end"))
        _, root = next(events)
        index = 0
        for event, node in events:
            if event == "end" and node.tag == SHEET + "si":
                value = Text.from_tree(node).content.replace("x005F_", "")
                _check_value(value)
                db.execute("INSERT INTO strings VALUES (?,?)", (index, value))
                root.remove(node)
                index += 1
    db.commit()
    return _SharedStrings(db)


def _check_value(value):
    if len(value) > CELL_CHARS or "\x00" in value:
        raise FileInputError("A worksheet cell exceeds Excel's 32,767-character limit or contains a null character.")


def _rows(source, reader, strings, notes):
    workbook = reader.wb
    sheet = SimpleNamespace(parent=workbook)
    parser = WorkSheetParser(source, strings, data_only=True, epoch=workbook.epoch,
                             date_formats=workbook._date_formats, timedelta_formats=workbook._timedelta_formats)
    parents, cells, number = [], {}, 0
    for event, node in iterparse(source, events=("start", "end")):
        tag = node.tag
        if event == "start":
            parents.append(node)
            if tag == SHEET + "row":
                row_number = int(node.get("r", number + 1))
                if not number < row_number <= EXCEL_ROWS:
                    raise FileInputError("Worksheet row numbers are out of order or exceed Excel's row limit.")
                number = row_number
                parser.row_counter, parser.col_counter = number, 0
            continue
        parents.pop()
        if tag == SHEET + "c":
            raw = node.findtext(VALUE_TAG)
            formula = node.find(FORMULA_TAG) is not None
            if formula:
                notes["cached" if raw not in (None, "") else "uncached"] += 1
            cell = parser.parse_cell(node)
            column, value = cell["column"], cell["value"]
            if cell["row"] != number or not 1 <= column <= EXCEL_COLUMNS or column in cells:
                raise FileInputError("The selected worksheet contains invalid or duplicate cell coordinates.")
            if value is not None:
                if cell["data_type"] == "n" and raw is not None:
                    amount = Decimal(raw)
                    if not amount.is_finite() or abs(amount.adjusted()) > 308 or not -340 <= amount.as_tuple().exponent <= 308:
                        raise FileInputError("A worksheet number is outside Excel's supported numeric range.")
                    value = format(amount, "f")
                else:
                    value = _excel_text(ReadOnlyCell(sheet, **cell))
                _check_value(value)
            cells[column] = "" if formula and value is None else value
            parents[-1].remove(node)
        elif tag == SHEET + "row":
            yield number, cells
            cells = {}
            parents[-1].remove(node)
        elif parents and not any(parent.tag in {SHEET + "row", SHEET + "c"} for parent in parents):
            parents[-1].remove(node)


def worksheet_batches(source, worksheet, directory, budget, batch_rows, progress, notes):
    with _workbook(source, budget) as (reader, sheets):
        if worksheet not in sheets:
            raise FileInputError("Choose a worksheet from this workbook.")
        if "xl/styles.xml" in reader.archive.namelist():
            _scan_xml(reader.archive, "xl/styles.xml", limit=META_BYTES)
        apply_stylesheet(reader.archive, reader.wb)
        worksheet_path = sheets[worksheet]
        _scan_xml(reader.archive, worksheet_path)
        with closing(sqlite3.connect(Path(directory) / "shared-strings.sqlite3")) as db:
            db.execute(f"PRAGMA max_page_count={max(1, budget // 8192)}")
            strings = _shared_strings(reader, db)
            with reader.archive.open(worksheet_path) as xml:
                rows = _rows(xml, reader, strings, notes)
                row, head = next(rows, (0, {}))
                width = max((column for column, value in head.items() if value not in (None, "")), default=0)
                headers = tuple((head.get(column) or "").strip() for column in range(1, width + 1))
                if row != 1 or not headers or any(not name for name in headers):
                    raise FileInputError("Add nonblank worksheet headers in row 1, without gaps.")
                if len(set(headers)) != len(headers):
                    raise FileInputError("Give each worksheet column a unique header.")
                if width > 1000:
                    raise FileInputError("The worksheet exceeds the current 1,000-column staging limit.")
                batch, count = [], 0
                limit = min(batch_rows, max(1, 1000 // width))
                for number, cells in rows:
                    if not any(value is not None for value in cells.values()):
                        continue
                    if any(column > width and value is not None for column, value in cells.items()):
                        raise FileInputError(f"Worksheet row {number:,} has values outside the header columns.")
                    batch.append(tuple(cells.get(column) or "" for column in range(1, width + 1)))
                    count += 1
                    if len(batch) == limit:
                        if progress:
                            progress(count)
                        yield headers, batch
                        batch = []
                if batch:
                    yield headers, batch
        (Path(directory) / "shared-strings.sqlite3").unlink(missing_ok=True)
