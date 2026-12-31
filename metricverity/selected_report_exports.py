"""Write only selected receipt artifacts, with bounded reads for disk evidence."""

import csv
from io import TextIOWrapper
import json
from zipfile import ZIP_DEFLATED, ZipFile

from metricverity.executive_pdf import executive_pdf
from metricverity.report_document import build_document, result_data, visualization_files
from metricverity.report_exports import Sheet, numerical, safe_filename, workbook_bytes
from metricverity.reports import json_bytes
from metricverity.exports import spreadsheet_text
from metricverity.word_report import word_report

FORMATS = {
    "PDF": ("pdf", "application/pdf"), "Word": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "Excel": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "CSV tables (ZIP)": ("zip", "application/zip"), "JSON": ("json", "application/json"),
    "Evidence Pack": ("zip", "application/zip"),
}


def value_rows(value, path=""):
    if isinstance(value, dict):
        for name, child in value.items():
            yield from value_rows(child, f"{path}/{name.replace('~', '~0').replace('/', '~1')}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from value_rows(child, f"{path}/{index}")
    else:
        # Chunk unusually long fields before passing them to Excel.
        if isinstance(value, str) and len(value) > 16000:
            for start in range(0, len(value), 16000):
                yield path, start, value[start:start + 16000]
        else:
            yield path, 0, numerical(value)


def receipt_sheet(file):
    def rows():
        with file.open() as source:
            if file.name.endswith(".jsonl"):
                for index, line in enumerate(source, 1):
                    yield from value_rows(json.loads(line), f"/{index}")
            else:
                yield from value_rows(json.load(source))
    return Sheet(("Field path", "Character offset", "Value"), rows)


def export_tables(reports, dataset):
    yield "Captured revisions", Sheet(("Item", "Source", "Dataset version", "Revision and mapping"),
        lambda: ((report.name, report.dataset["name"], report.version, json.dumps(report.revision)) for report in reports))
    for index, report in enumerate(reports, 1):
        from metricverity.report_document import report_sections
        from metricverity.report_document import project_selected_receipt
        data = result_data(report)
        if report_sections(report, data):
            _, section = project_selected_receipt(report, data, dataset)
            for number, item in enumerate(section.tables, 1):
                if item.rows:
                    yield f"Item {index} summary {number}", Sheet(item.headers, lambda item=item: iter(item.rows))
        for number, file in enumerate(report.files, 1):
            name = f"Item {index} table {number}"
            if file.name.endswith(".csv"):
                def rows(file=file):
                    with file.open() as stream:
                        yield from csv.reader(TextIOWrapper(stream, encoding="utf-8-sig"))
                header = next(rows(), ())
                if header:
                    def body(read=rows):
                        iterator = read()
                        next(iterator, None)
                        yield from iterator
                    yield name, Sheet(tuple(header), body)
            elif file.name.endswith((".json", ".jsonl")):
                yield name, receipt_sheet(file)


def write_selected(path, format_name, config, reports, dataset, historical):
    selected = tuple(reports[key] for key in config.entries)
    if format_name in ("PDF", "Word"):
        document = build_document(config, reports, dataset, historical=historical)
        path.write_bytes((executive_pdf if format_name == "PDF" else word_report)(document))
    elif format_name == "Excel":
        workbook_bytes(dict(export_tables(selected, dataset)), destination=path, split_rows=True)
    elif format_name == "CSV tables (ZIP)":
        with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
            for name, sheet in export_tables(selected, dataset):
                with archive.open(safe_filename(name, "csv"), "w", force_zip64=True) as stream:
                    with TextIOWrapper(stream, encoding="utf-8-sig", newline="") as text:
                        writer = csv.writer(text)
                        writer.writerow(sheet.headers)
                        writer.writerows(tuple(spreadsheet_text(value) if isinstance(value, str) else value
                                               for value in row) for row in sheet.rows())
    elif format_name == "JSON":
        write_json(path, selected, dataset)
    else:
        write_pack(path, selected, dataset)


def write_json(path, reports, dataset):
    with path.open("wb") as output:
        output.write(b'{"selected_receipts":[')
        for index, report in enumerate(reports):
            if index:
                output.write(b",")
            output.write(b'{"receipt":')
            output.write(json_bytes({"key": report.key, **report.metadata(dataset)}))
            output.write(b',"evidence":{')
            files = (file for file in report.files if file.name.endswith((".json", ".jsonl", ".csv")))
            for number, file in enumerate(files):
                if number:
                    output.write(b",")
                output.write(json_bytes(file.name) + b":")
                with file.open() as source:
                    if file.name.endswith(".jsonl"):
                        output.write(b"[")
                        for line_number, line in enumerate(source):
                            if line_number:
                                output.write(b",")
                            output.write(line.strip())
                        output.write(b"]")
                    elif file.name.endswith(".csv"):
                        output.write(b"[")
                        for row_index, row in enumerate(csv.DictReader(TextIOWrapper(source, encoding="utf-8-sig"))):
                            if row_index:
                                output.write(b",")
                            output.write(json_bytes(row))
                        output.write(b"]")
                    else:
                        for block in iter(lambda: source.read(1024**2), b""):
                            output.write(block)
            output.write(b"}}")
        output.write(b"]}")


def write_pack(path, reports, dataset):
    from hashlib import sha256

    manifest = {"receipts": {}, "files": {}}
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for index, report in enumerate(reports, 1):
            manifest["receipts"][report.key] = report.metadata(dataset)
            for file in report.files:
                name = f"item-{index:03}/{file.name}"
                digest = sha256()
                with file.open() as source, archive.open(name, "w", force_zip64=True) as target:
                    for block in iter(lambda: source.read(1024**2), b""):
                        target.write(block)
                        digest.update(block)
                manifest["files"][name] = {"sha256": digest.hexdigest(), "receipt": report.key}
            for asset, content in visualization_files(result_data(report)):
                name = f"item-{index:03}/assets/{asset}"
                archive.writestr(name, content)
                manifest["files"][name] = {"sha256": sha256(content).hexdigest(), "receipt": report.key}
        archive.writestr("manifest.json", json_bytes(manifest))
