"""Typed tabular downloads and evidence archives from available workspace results."""

import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal
from functools import partial
from hashlib import sha256
from io import BytesIO, StringIO
from itertools import chain
import json
import re
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from metricverity.exports import spreadsheet_text
from metricverity.report_document import report_sections, result_data, visualization_files
from metricverity.reports import CSV, XLSX, json_bytes
from metricverity.schema import NUMERIC, header_type, label_key, value_kind

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ZIP = "application/zip"
PACK_NAME = "MetricVerity_Evidence_Pack.zip"
CATEGORIES = ("Calculation Evidence", "Cleaning Audit", "Dataset Profile", "Business Findings", "Visualizations",
              "Methodology & Limitations", "Original Dataset", "Working Dataset", "Relationship Model",
              "Verification Results")
DATASETS = ("Original Dataset", "Working Dataset", "Cleaned Dataset")
FOLDERS = dict(zip(CATEGORIES, ("05_Calculations", "04_Cleaning_Audit", "03_Data_Quality", "08_Business_Insights",
                               "07_Visualizations", "09_Methodology", "02_Datasets", "02_Datasets",
                               "06_Relationship_Model", "10_Verification"), strict=True))
CSV_CONTENT = (*DATASETS, "Calculated Results", "KPI Summary", "Cleaning Audit")
FORMATS = {
    "PDF": ("pdf", PDF, "picture_as_pdf", "red"),
    "Word": ("docx", DOCX, "description", "blue"),
    "Excel": ("xlsx", XLSX, "table_chart", "green"),
    "CSV": ("csv", CSV, "grid_on", "gray"),
}
CELL_KINDS = NUMERIC | {"Date", "DateTime", "Time", "Boolean"}
EXPECTED_CELL_KINDS = {
    "Integer": NUMERIC, "Decimal": NUMERIC, "Currency / monetary measure": NUMERIC,
    "Date": {"Date"}, "DateTime": {"DateTime"}, "Time": {"Time"}, "Boolean": {"Boolean"},
}
EXCEL_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


@dataclass(frozen=True)
class Sheet:
    headers: tuple
    rows: object


@dataclass(frozen=True)
class EvidenceFile:
    path: str
    content: object
    references: tuple = ()


def safe_filename(title, extension):
    name = re.sub(r"[^\w-]+", "_", title.strip(), flags=re.UNICODE).strip("_-")[:90]
    if re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]", name, re.I):
        name = f"MetricVerity_{name}"
    return f"{name or 'MetricVerity_Export'}.{extension}"


def typed_value(value, kind):
    if kind == "Date":
        return date.fromisoformat(value)
    if kind == "DateTime":
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo is None else value
    if kind == "Time":
        parsed = time.fromisoformat(value)
        return parsed if parsed.tzinfo is None else value
    if kind == "Boolean":
        return value.casefold() in {"yes", "true"}
    if kind in NUMERIC:
        number = Decimal(value)
        if len(number.as_tuple().digits) <= 15 and -307 <= number.adjusted() <= 307:
            return int(number) if kind == "Integer" else number
    return value


def dataset_sheet(frame, *, typed=False, identifiers=()):
    def rows():
        kinds = {}
        if typed:
            declared = frame.attrs.get("source_types", {})
            for name in frame:
                expected = header_type(label_key(name))
                if name in identifiers or expected in {"Identifier", "Category", "Text"}:
                    continue
                if allowed := EXPECTED_CELL_KINDS.get(declared.get(name) or expected):
                    kinds[name] = allowed
                else:
                    observed = {value_kind(value) for value in frame[name].unique() if value}
                    if observed and observed <= CELL_KINDS:
                        kinds[name] = observed
        if not kinds:
            yield from frame.itertuples(index=True, name=None)
            return

        def value_for(name, value):
            kind = value_kind(value) if value and name in kinds else None
            return typed_value(value, kind) if kind in kinds.get(name, ()) else value

        for row in frame.itertuples(index=True, name=None):
            yield (row[0], *(value_for(name, value) for name, value in zip(frame, row[1:], strict=True)))

    return Sheet((frame.index.name, *frame.columns), rows)


def csv_sheet(sheet):
    output = StringIO(newline="")
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    for row in chain((sheet.headers,), sheet.rows()):
        writer.writerow(spreadsheet_text(value) if isinstance(value, str) else value for value in row)
    return output.getvalue().encode("utf-8-sig")


def workbook_bytes(sheets, *, destination=None, split_rows=False):
    if not sheets:
        raise ValueError("Select at least one worksheet.")
    workbook = Workbook(write_only=True)
    workbook.iso_dates = True

    def cell(sheet, value, header=False):
        if isinstance(value, str) and (EXCEL_CONTROL.search(value) or len(value.encode("utf-16-le")) > 65534):
            raise ValueError("A field exceeds Excel's text limits. Use CSV to preserve the original value.")
        result = WriteOnlyCell(sheet, value=value)
        if isinstance(value, str):
            result.data_type = "s"
        if header:
            result.fill = PatternFill("solid", fgColor="286A65")
            result.font = Font(bold=True, color="FFFFFF")
        return result

    def open_sheet(name, headers):
        sheet = workbook.create_sheet(name)
        sheet.freeze_panes = "A2"
        for index, header in enumerate(headers, 1):
            sheet.column_dimensions[get_column_letter(index)].width = max(16, min(45, len(str(header)) + 4))
        sheet.append([cell(sheet, value, True) for value in headers])
        return sheet

    for name, data in sheets.items():
        if len(data.headers) > 16384:
            raise ValueError("This table exceeds Excel's column limit. Use CSV for the complete table.")
        sheet = open_sheet(name, data.headers)
        try:
            for index, row in enumerate(data.rows()):
                if index and index % 1048575 == 0:
                    if not split_rows:
                        raise ValueError("This table exceeds Excel's row limit. Use CSV for the complete table.")
                    sheet.close()
                    part = index // 1048575 + 1
                    sheet = open_sheet(f"{name[:23]} ({part})", data.headers)
                sheet.append([cell(sheet, value) for value in row])
        finally:
            sheet.close()
    if destination is not None:
        workbook.save(destination)
        return None
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def records_sheet(records):
    records = tuple(records)
    headers = tuple(dict.fromkeys(key for row in records for key in row))

    def rows():
        for row in records:
            yield tuple(json.dumps(value, ensure_ascii=False) if isinstance(value := row.get(key), (dict, list, tuple))
                        else value for key in headers)

    return Sheet(headers, rows)


def numerical(value):
    if isinstance(value, str) and (kind := value_kind(value)) in NUMERIC:
        return typed_value(value, kind)
    return value


def analytical_rows(data):
    if data.get("exact_result") is not None:
        yield {"Scope": "Overall", "Result": numerical(data["exact_result"])}
    for label, value in data.get("groups", ()):
        yield {"Scope": label, "Result": numerical(value)}
    for row in data.get("periods", ()):
        yield {"Scope": row["period"], **{key: numerical(value) for key, value in row.items() if key != "period"}}
    for row in data.get("results", ()):
        yield {key: numerical(value) if key in {"value", "change", "prior", "loss"} else value for key, value in row.items()}
    for value, frequency in data.get("modes", ()):
        yield {"Result": numerical(value), "Frequency": frequency}
    for row in data.get("rows", ()):
        value = row["fields"].get("Calculated value")
        if value not in (None, ""):
            yield {"Source Row": row["source_row"], "Result": numerical(value)}
    for x, y, group, size in data.get("observations", ()):
        yield {"Scope": x, "Result": numerical(y), "Group": group, "Size": numerical(size)}
    for key in ("original", "cleaned", "difference", "percent_change"):
        if data.get(key) is not None:
            yield {"Scope": key, "Result": numerical(data[key])}


def sheet_catalog(raw, working, reports, dataset, *, audit, profile, model, calculated, references=(), identifiers=(),
                  calculated_frame=None):
    sheets = {}
    if not raw.empty:
        sheets[DATASETS[0]] = partial(dataset_sheet, raw, identifiers=identifiers)
    if not working.empty:
        for name in DATASETS[1:]:
            sheets[name] = partial(dataset_sheet, working, identifiers=identifiers)
    destination = working if calculated_frame is None else calculated_frame
    if calculated and not destination.empty:
        sheets["Calculated Columns"] = lambda **kw: dataset_sheet(destination.loc[:, list(calculated)], **kw)
    current = [(report, result_data(report)) for report in reports.values() if report.is_current(dataset)]
    results, kpis, findings, recommendations, statistics = [], [], [], [], []
    for report, data in current:
        context = {"Analysis": report.name, "Version": report.version}
        if data.get("chart_type") == "KPI" and data.get("exact_result") is not None:
            kpis.append({**context, "Result": numerical(data["exact_result"]), "Unit": data["result_unit"].strip(),
                         "Records": data["contributors"]})
        for row in analytical_rows(data):
            results.append({**context, **row})
            if data.get("analysis") and data.get("template_key") in {"mean", "median", "std", "variance", "range", "percentile", "mode", "correlation", "slope"}:
                statistics.append({**context, **row})
        if data.get("answer") or data.get("finding") or data.get("root_cause_status") or data.get("explanation"):
            findings.append({**context, "Finding": data.get("answer") or data.get("finding") or
                             data.get("root_cause_status") or data.get("explanation")})
        recommendations.extend({**context, "Recommendation": label, "Action": action}
                               for label, action in data.get("recommendations", ()))
    tables = {"Calculated Results": results, "KPI Summary": kpis, "Statistical Analysis": statistics,
              "Cleaning Audit": audit, "Data Quality Summary": profile, "Business Insights": findings,
              "Recommendations": recommendations, "Relationship Model": model}
    for name, records in tables.items():
        if records:
            sheets[name] = lambda records=records, **_: records_sheet(records() if callable(records) else records)
    for index, frame in enumerate(references, 1):
        if not frame.empty:
            sheets[f"Reference Table {index}"] = partial(dataset_sheet, frame)
    return sheets


def evidence_plan(selected, reports, dataset, direct, final_report=None):
    files = []
    missing = []
    for category in selected:
        folder = FOLDERS[category]
        start = len(files)
        files.extend(EvidenceFile(f"{folder}/{name}", content) for name, content in direct.get(category, ()))
        for number, report in enumerate(reports, 1):
            prefix = f"{folder}/result-{number:02}"
            data = result_data(report)
            sections = report_sections(report, data)
            base = tuple(file.name for file in report.files)
            method = {**report.metadata(dataset), "evidence_files": base}
            content = ()
            if category == "Calculation Evidence" and ("Calculations & Methodology" in sections or "KPIs & Visualizations" in sections):
                content = [(file.name, file.content) for file in report.files]
                references = data.get("analysis", {}).get("prepared_references", {})
                content.extend((name, snippet.encode("utf-8")) for name, technology in (
                    ("calculation.sql", "SQL"), ("calculation.py", "Python"))
                    if isinstance(snippet := references.get(technology), str) and snippet.strip())
            elif category == "Business Findings" and any(section in sections for section in (
                    "Business Findings & Root Cause", "Business Impact", "Recommendations & Action Plan")):
                content = [(file.name, file.content) for file in report.files if file.name in {"result.json", "source-rows.csv"}]
            elif category == "Visualizations" and data:
                content = list(visualization_files(data))
                if data.get("has_visualization") or data.get("dashboard") or data.get("diagnostic"):
                    chart_data = {key: value for key, value in data.items() if key not in {"rows", "dashboard"}}
                    if dashboard := data.get("dashboard"):
                        chart_data["dashboard"] = {**dashboard, "components": [
                            {key: value for key, value in component.items() if key != "rows"}
                            for component in dashboard["components"]
                        ]}
                    content.append(("chart-evidence.json", json_bytes({
                        "report": method, "result": chart_data,
                        "rendered_images": [name for name, _ in content],
                    })))
            elif category == "Methodology & Limitations":
                content = [("methodology.json", json_bytes(method))]
            elif category == "Verification Results" and (verification := data.get("analysis", {}).get("verification")):
                content = [("verification.json", json_bytes({"report": method, "verification": verification}))]
            files.extend(EvidenceFile(f"{prefix}/{name}", value, (report.key,)) for name, value in content)
        if len(files) == start:
            missing.append(category)
    if final_report:
        files.append(EvidenceFile(f"01_Final_Report/{final_report.path}", final_report.content, final_report.references))
    if files:
        files.append(EvidenceFile("README.txt", b"MetricVerity AI Evidence Pack\nSee manifest.json for file hashes, version context and evidence references.\n"))
    return tuple(files), tuple(missing)


def evidence_zip(files, dataset, reports, categories, missing):
    if not files:
        raise ValueError("Select at least one category with available evidence.")
    output = BytesIO()
    manifest_files = []
    references = {key for file in files for key in file.references}
    manifest = {"manifest_version": 2, "generated_at_utc": datetime.now(timezone.utc).isoformat(),
                "dataset": {"name": dataset.filename, "worksheet": dataset.worksheet, "sha256": dataset.digest,
                            "original": dataset.token("Original", False), "working": dataset.token("Cleaned", True)},
                "selected_categories": categories, "unavailable_categories": missing,
                "verification_status": "Contains historical evidence" if any(
                    not report.is_current(dataset) for report in reports if report.key in references
                ) else "Available evidence uses current captured revisions",
                "evidence": {report.key: report.metadata(dataset) for report in reports if report.key in references},
                "files": manifest_files}
    seen = {"manifest.json"}
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for file in files:
            if file.path in seen or not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", file.path) or any(
                    part in {".", ".."} for part in file.path.split("/")):
                raise ValueError("An evidence path is invalid or repeated.")
            seen.add(file.path)
            data = file.content() if callable(file.content) else file.content
            archive.writestr(file.path, data)
            manifest_files.append({"path": file.path, "sha256": sha256(data).hexdigest(),
                                   "bytes": len(data), "evidence_references": file.references})
        manifest_files.append({"path": "manifest.json", "evidence_references": []})
        archive.writestr("manifest.json", json_bytes(manifest))
    return output.getvalue()
