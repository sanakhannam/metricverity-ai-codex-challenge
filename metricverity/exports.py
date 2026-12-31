"""Export cleaned values with stable source IDs and a lossless decision log."""

import csv
from io import BytesIO, StringIO
import json
import re

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from metricverity.cleaning import DECIMAL_PATTERN
from metricverity.ingestion import WORKSHEET_ROW_DEFINITION


def spreadsheet_text(value: str) -> str:
    if value.startswith(("\t", "\n", "\r")) or (
        value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))
        and not DECIMAL_PATTERN.fullmatch(value.strip())
    ):
        return "'" + value
    return value


def cleaned_csv(frame) -> bytes:
    output = StringIO(newline="")
    write_records_csv(output, frame.index.name, frame.columns, frame.itertuples(index=True, name=None))
    return output.getvalue().encode("utf-8-sig")


def write_records_csv(output, source_row_header, columns, rows):
    """Write source IDs and text cells to a caller-owned text stream."""
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(spreadsheet_text(name) for name in [source_row_header, *columns])
    for row in rows:
        writer.writerow([row[0], *(spreadsheet_text(value) for value in row[1:])])


def excel_compatible(frame) -> bool:
    invalid = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
    def fits(value):
        return len(value.encode("utf-16-le")) <= 65_534 and not invalid.search(value)
    return all(fits(name) for name in [frame.index.name, *frame.columns]) and all(
        fits(value) for series in frame.values for value in series
    )


def cleaned_excel(frame, *, sheet_name="Cleaned data") -> bytes:
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(sheet_name)

    def text_cell(value):
        cell = WriteOnlyCell(sheet, value=value)
        cell.data_type = "s"
        return cell

    sheet.append([text_cell(name) for name in [frame.index.name, *frame.columns]])
    for row in frame.itertuples(index=True, name=None):
        sheet.append([row[0], *(text_cell(value) for value in row[1:])])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def audit_json(review, raw, filename, digest, worksheet=None) -> bytes:
    return json.dumps({
        "source_file": filename, "source_sha256": digest,
        **({"source_worksheet": worksheet} if worksheet is not None else {}),
        "source_row_definition": (WORKSHEET_ROW_DEFINITION if worksheet is not None
                                  else "One-based input record number, excluding the header and blank lines."),
        "events": list(review.audit_rows(raw)),
    }, ensure_ascii=False, indent=2).encode("utf-8")
