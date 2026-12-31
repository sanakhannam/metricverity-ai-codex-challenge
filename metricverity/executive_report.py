"""Translate captured report files into an executive brief without recalculating results."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO
from itertools import islice
import json

import pandas as pd

from metricverity.formatting import money, number, percentage
from metricverity.performance import PERFORMANCE
from metricverity.reports import INSIGHTS_ORIGIN

TABLE_LIMIT = 80
EVIDENCE_LIMIT = 20
STATUS_FIELDS = ("Status", "Input status", "Original status", "Cleaned status", "Analysis status")
RESULT_KEYS = {"result.json", "dataset-profile-and-quality.json", "cleaning-audit.json",
               "original.csv", "cleaned.csv", "source-rows.json", "relationship-model.json", "objectives.json"}
DETAIL_LABELS = {
    "included_rows": "Included rows", "unusable_rows": "Rows with unusable inputs",
    "unknown_dates": "Missing or invalid dates", "contributing_rows": "Contributing rows",
    "excluded_in_version": "Excluded within selected version", "removed_by_review": "Removed by review",
    "eligible_revenue": "Eligible revenue", "eligible_profit": "Eligible profit",
}
NAMES = {
    "grain": "Calendar grain", "start": "Start date (inclusive)", "end": "End date (inclusive)",
    "periods": "Requested periods", "direction": "Ranking direction", "limit": "Requested rank limit",
    "duplicate_match_columns": "Exact-match fields", "records": "Rank individual source records",
    "comparison": "Comparison", "category": "Requested category", "date_column": "Requested date field",
    "measure": "Requested measure",
}
DISPLAY_VALUES = {"mom": "Month over month", "yoy": "Year over year", "pair": "Compare requested periods"}


def display(value):
    if value is None:
        return "N/A"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, tuple)):
        return ", ".join(display(item) for item in value) or "None"
    if isinstance(value, dict):
        return ", ".join(f"{display(key)} = {display(item)}" for key, item in value.items()) or "None"
    text = str(value)
    if isinstance(value, str) and value != value.strip():
        text = repr(value)  # Preserve meaningful distinctions such as a trailing space in a category.
    return text if len(text) <= 750 else text[:720] + " [see full export]"


@dataclass(frozen=True)
class Table:
    title: str
    headers: tuple
    rows: tuple
    note: str = ""


@dataclass(frozen=True)
class Section:
    title: str
    context: tuple
    notes: tuple
    tables: tuple[Table, ...]
    chart_values: tuple[str, str] | None = None
    charts: tuple = ()
    subsection: bool = False
    interactive: tuple = ()
    dashboard_layout: str = ""
    metrics: tuple = ()


@dataclass(frozen=True)
class ExecutiveReport:
    title: str
    metadata: tuple
    summary: Table
    sections: tuple[Section, ...]


def table(title, headers, rows, *, limit=TABLE_LIMIT):
    shown = tuple(tuple(display(value) for value in row) for row in islice(iter(rows), limit + 1))
    note = f"First {limit} entries shown. See the original report exports for the complete table." if len(shown) > limit else ""
    return Table(title, tuple(headers), shown[:limit], note)


def executive_supported(report):
    return any(file.name in RESULT_KEYS for file in report.files)


def check_revisions(reports, active):
    # An Original snapshot has no reviewed revision. Mapping-free snapshots make no mapping claim.
    first = reports[0].dataset
    for report in reports:
        if report.dataset != first or (
            report.dataset["sha256"], report.dataset["worksheet"], report.dataset["name"],
            report.dataset["source"], report.dataset.get("source_locator_sha256")
        ) != (active.digest, active.worksheet, active.filename, active.source, active.source_locator_sha256):
            raise ValueError("Select reports for a single source file and worksheet.")
    reviewed = {
        (r.revision["review_number"], r.revision["latest_review_event_utc"], tuple(r.revision["active_review_batches"]))
        for r in reports if r.version != "Original"
    }
    mappings = {tuple(sorted(r.revision["confirmed_mappings"].items())) for r in reports if r.uses_mapping}
    if len(reviewed) > 1 or len(mappings) > 1:
        raise ValueError("The selection contains incompatible review revisions or confirmed mappings. "
                         "Choose compatible snapshots or preview the historical report on its own.")


def coverage(rows, evidence):
    tables = []
    for field in STATUS_FIELDS:
        values = Counter(row["fields"][field] for row in rows if field in row["fields"])
        if values:
            tables.append(table(f"Row coverage | {field}", ("Input or selection status", "Rows"), values.most_common()))
    if evidence and rows:
        fields = set(rows[0]["fields"])
        columns = [name for name in (*STATUS_FIELDS, "Matches source row", "Review decision", "Review decisions")
                   if name in fields]
        # Place exclusions first so the executive reader can find the affected records.
        ordered = sorted(rows, key=lambda row: all(row["fields"].get(field) in (None, "Included")
                                                   for field in STATUS_FIELDS))
        tables.append(table("Source-row evidence references", ("Source row", *columns),
                            ((row["source_row"], *(row["fields"].get(key) or "—" for key in columns))
                             for row in ordered), limit=EVIDENCE_LIMIT))
    return tables


def profile(data, evidence):
    findings = Counter(item["kind"] for item in data["findings"])
    tables = [
        table("Trust dimensions", ("Dimension", "Passing checks", "Applicable checks"),
              ((name, counts["passing"], counts["applicable"]) for name, counts in data["trust_dimensions"].items())),
        table("Column profile", ("Column", "Observed format", "Missing cells", "Distinct nonblank values"),
              ((col["Column"], col["Observed format"], col["Missing cells"], col["Distinct nonblank values"])
               for col in data["column_profile"])),
    ]
    if findings:
        tables.insert(0, table("Data quality findings", ("Finding", "Count"), findings.most_common()))
        if evidence:
            tables.append(table("Finding references", ("Source row", "Column", "Finding", "Matching row"),
                                ((item["source_row"], item["column"] or "All fields", item["kind"], item["peer"])
                                 for item in data["findings"]), limit=EVIDENCE_LIMIT))
    headline = (f"{data['record_count']:,} records, {data['column_count']:,} columns, "
                f"{data['duplicate_records']:,} exact repeat records. Trust score {percentage(data['trust_score_percent'])}.")
    notes = [headline, "The trust score averages the applicable completeness, uniqueness, validity and consistency percentages."]
    notes.append("Duplicate records are exact repeats after the first occurrence. "
                 "Blank or whitespace-only values count as missing.")
    if not findings:
        notes.append("No findings under the captured validation rules.")
    return headline, notes, tables


def audit(data, evidence):
    events = data["events"]
    batches = len({event["event"] for event in events})
    headline = f"{batches:,} review events containing {len(events):,} logged actions, including any reversals."
    tables = [table("Review actions", ("Action", "Entries"), Counter(item["action"] for item in events).most_common())]
    headers = ("Event", "Timestamp (UTC)", "Action", "Column", "Reverses event")
    if evidence:
        headers += ("Source row", "Original value", "Reviewed value")
    tables.append(table("Audit trail", headers,
                        ((item["event"], item["timestamp_utc"], item["action"], item["column"] or "All fields",
                          item["undo_of"], *((item.get("source_row"), item.get("before"), item.get("after"))
                          if evidence else ())) for item in events)))
    return headline, [headline], tables


def impact(data):
    values = [("Original revenue subtotal", data["original"]), ("Cleaned revenue subtotal", data["cleaned"]),
              ("Net change", data["difference"]),
              ("Percentage change", percentage(data["percent_change"]))]
    original = display(data["original"])
    cleaned = display(data["cleaned"])
    headline = f"Revenue in source units: {original} Original, {cleaned} Cleaned."
    statuses = Counter(row["fields"].get(key) for row in data["rows"] for key in ("Original status", "Cleaned status"))
    partial = any(status not in ("Included", "Removed by review") for status in statuses)
    notes = ["Partial coverage. See the input status counts for each version."] if partial else []
    notes.append("Amounts use the dataset's source units. Percentage change is displayed to two decimal places.")
    return headline, notes, [table("Revenue reconciliation", ("Metric", "Value"), values)]


def grouped(data):
    results = data["results"]
    request = data["scope"]
    label = data.get("category_column") or ("Period" if request["grain"] else
                                           "Source row" if request["records"] else "Scope")
    unit = "%" if data["aggregation"] == "margin" else ""
    columns = [(label, "label"), ("Result" + (" (%)" if unit else ""), "value")]
    if any(row["rank"] is not None for row in results):
        columns.insert(0, ("Rank", "rank"))
    if data["aggregation"] == "profit and loss":
        columns.append(("Loss", "loss"))
    columns.extend([("Included rows", "rows"), ("Unusable rows", "rejected")])
    if request["comparison"]:
        columns.append(("Baseline", "baseline"))
    comparison = request["comparison"]
    metric = "change" if comparison else "value"
    output_kind = "comparisons" if comparison else "results"
    output_unit = (" pp" if unit else "") if comparison == "pair" else "%" if comparison else unit
    defined = [row for row in results if row[metric] is not None]
    headline = f"{len(defined):,} defined {output_kind} across {len(results):,} scopes."
    if 0 < len(results) <= 3:
        headline += " " + " | ".join(f"{display(row['label'])}: {display(row[metric])}{output_unit}" for row in defined)
    elif defined and defined[0]["rank"] == 1:
        first = defined[0]
        headline += f" Rank 1 includes {display(first['label'])}: {display(first['value'])}{unit}."
    tables = [table("Verified results", [header for header, _ in columns],
                    ((row[key] or "—" if key == "baseline" else row[key] for _, key in columns) for row in results))]
    if request["comparison"]:
        suffix = " (percentage points)" if unit else " (source units)"
        if request["comparison"] != "pair":
            suffix = " (%)"
        tables.append(table("Period comparisons", (label, "Baseline value", "Change" + suffix, "Coverage note"),
                            ((row["label"], row["prior"], row["change"], row["note"] or "—") for row in results)))
    elif any(row["note"] for row in results):
        tables.append(table("Result limitations", (label, "Coverage note"),
                            ((row["label"], row["note"]) for row in results if row["note"])))
    return headline, tables


def shown_result(value):
    text = str(value)
    if "e" in text.lower():
        return text
    return money(value) if "." in text else number(value)


def analysis(report, data):
    if report.origin == "Benchmark Lab" and data.get("benchmark_type") == PERFORMANCE:
        duration = money(Decimal(data["elapsed_ns"]).scaleb(-6))
        metrics = [
            ("Profile duration", f"{duration} ms"),
            ("Peak memory", "Not Measured"),
            *((label, data[key]) for label, key in (
                ("Source records", "source_records"), ("Records processed", "records"),
                ("Explicitly excluded records", "excluded"), ("Columns", "columns"),
                ("Missing cells", "missing"), ("Duplicate records", "duplicates"),
                ("Invalid values", "invalid"), ("Cells checked for validity", "validated_cells"),
            )),
        ]
        return data["status"], [], [table("Processing performance", ("Measure", "Value"), metrics)]
    value = data.get("exact_result")
    unit = data.get("result_unit", "%" if data.get("operation") == "Margin" else "")
    tables = []
    headline = "See verified results and coverage below."
    if value is not None:
        headline = f"Result: {shown_result(value)}{unit}."
        tables.append(table("Verified result", ("Measure", "Value"), [(report.name, f"{shown_result(value)}{unit}")]))
    if "results" in data:
        headline, tables = grouped(data)
    if data.get("groups"):
        tables.append(table("Verified category results", ("Category", "Result" + (" (%)" if unit else "")), data["groups"]))
    if data.get("modes"):
        tables.append(table("Verified modes", ("Mode", "Frequency"), data["modes"]))
    if periods := data.get("periods"):
        if data.get("period_totals_only"):
            tables.append(table("Verified period totals", ("Period", "Total"),
                                ((p["period"], p["total"]) for p in periods)))
        else:
            headers = ("Period", "Total", "Baseline", "Baseline total", "Change" + (" (%)" if unit else ""))
            tables.append(table("Verified period results", headers,
                                ((p["period"], p["total"], p["baseline_period"] or "—", p["baseline_total"], p["result"])
                                 for p in periods)))
    if report.origin == "Benchmark Lab":
        headline = f"Reference agreement: {data.get('status', 'Unavailable')}."
        tables.append(table("Benchmark verification", ("Measure", "Value"), [
            (label, money(data.get(key)) if key in {"expected", "actual"} else data.get(key)) for label, key in (
                ("Reference method", "method"), ("Reference result", "expected"), ("Actual result", "actual"),
                ("Absolute tolerance", "tolerance"), ("Records examined", "records"),
                ("Engine duration (ns)", "elapsed_ns"), ("Executed at (UTC)", "timestamp"),
            )
        ]))
    if data["rows"] and "Calculated value" in data["rows"][0]["fields"]:
        values = ((row["source_row"], row["fields"]["Calculated value"]) for row in data["rows"]
                  if row["fields"]["Calculated value"] != "")
        tables.append(table("Verified row results", ("Source row", "Calculated value" + (" (%)" if unit else "")), values))

    notes = [data["result_status"] + "."] if data.get("result_status") else []
    if (data.get("unusable_rows") or data.get("excluded_in_version") or data.get("missing_mappings")
            or any(row["value"] is None or row["note"] for row in data.get("results", []))
            or any(p["result"] is None for p in data.get("periods", []) if p["baseline_period"])):
        notes.append("Partial coverage or unavailable comparisons. See the result and coverage tables.")
    if data.get("missing_mappings"):
        notes.append(f"Missing required mappings: {display(data['missing_mappings'])}.")
    details = [(label, data[key]) for key, label in DETAIL_LABELS.items() if data.get(key) is not None]
    if details:
        tables.append(table("Calculation coverage", ("Measure", "Value"), details))
    if not unit and data.get("operation") != "Rows":
        notes.append("Values retain their source units or the units defined by the calculation.")
    return headline, notes, tables


def workspace_analytics(data):
    """Summarize Workspace 6 snapshots from their captured results and ledgers."""
    dashboard = data.get("dashboard")
    components = dashboard["components"] if dashboard else [data]
    headline = (f"{len(components):,} dashboard components." if dashboard else
                f"{data['contributors']:,} included source records.")
    tables = [table(
        "Verified analytics", ("Component", "Chart type", "Result", "Included records", "Method"),
        ((item["name"], item["chart_type"],
          f"{shown_result(item['exact_result'])}{item['result_unit']}" if item["exact_result"] is not None else
          f"{len(item['observations']):,} plotted values", item["contributors"], item["method"])
         for item in components),
    )]
    for item in components:
        if item["observations"]:
            title = item["name"] if dashboard else "Exact visualization data"
            tables.append(table(title, ("X or source row", "Y", "Group", "Size"), item["observations"]))
    return headline, [], tables


def business_insights(data):
    headline = data.get("answer") or data.get("finding") or data.get("explanation") or data.get("root_cause_status") or data["section"]
    notes = [item for item in (data.get("answer") or data.get("finding") or data.get("explanation")
                               or data.get("root_cause_status"), *data.get("verified", ()),
                               *data.get("diagnostic_notes", ())) if item]
    tables = []
    if metrics := data.get("metrics") or data.get("exact_metrics"):
        tables.append(table("Metrics", ("Measure", "Value"), metrics))
    if diagnostic := data.get("diagnostic"):
        shares = dict(diagnostic.get("shares_percent", ()))
        tables.append(table(diagnostic["metric"], ("Group or period", "Result", "Share (%)"),
                            ((label, value, shares.get(label)) for label, value, _, _ in diagnostic["observations"])))
    if factors := data.get("factors"):
        tables.append(table("Verified contributing factors", ("Factor", *data["comparison_groups"]), factors))
    if impact := data.get("measured_impact"):
        tables.append(table("Measured impact", ("Measure", "Result", "Unit"), impact))
    if recommendations := data.get("recommendations"):
        tables.append(table("Recommendations", ("Recommendation", "Action"), recommendations))
    return headline, notes, tables


def methodology(scope):
    rows = [("Calculation", scope.calculation)]
    if scope.formula:
        rows.append(("Formula", scope.formula))
    if scope.columns:
        rows.append(("Input columns", scope.columns))
    rows.extend((f"Binding | {role}", column) for role, column in scope.bindings)
    if scope.duplicate_policy:
        rows.append(("Duplicate handling", scope.duplicate_policy))
    for key, value in (scope.filters or {}).items():
        if value is not None and value != "" and value != [] and value != ():
            rows.append((NAMES.get(key, key.replace("_", " ").capitalize()),
                         DISPLAY_VALUES.get(value, value) if isinstance(value, str) else value))
    return table("Calculation methodology and scope", ("Item", "Captured method"), rows)


def section_from(report, active, evidence, visualizations, *, include_shared_context=True):
    files = {file.name: file.content for file in report.files if file.name in RESULT_KEYS}
    context = [f"{report.origin} | {report.version} | {'Current' if report.is_current(active) else 'Historical snapshot'}",
               f"Captured {report.created_at[:19].replace('T', ' ')} UTC"]
    if report.version != "Original":
        revision = report.revision
        context.append(f"Review revision {revision['review_number']} | Active batches: {display(revision['active_review_batches'])}")
        if revision["latest_review_event_utc"]:
            context.append(f"Latest review event {revision['latest_review_event_utc']}")
    if report.uses_mapping:
        mappings = display(report.revision["confirmed_mappings"])
        context.append(f"Confirmed mappings at capture: {mappings}")
    if include_shared_context and report.scope.question:
        context.append(f"Question: {display(report.scope.question)}")
    title = report.name
    if report.origin in ("Ask AI Analyst", "Formula Studio", "Data Integration & Modelling") and "result.json" in files:
        title = f"{report.origin} | {title}"
    chart = None
    if profile_file := files.get("dataset-profile-and-quality.json"):
        headline, notes, tables = profile(json.loads(profile_file), evidence)
    elif audit_file := files.get("cleaning-audit.json"):
        headline, notes, tables = audit(json.loads(audit_file), evidence)
    elif model := files.get("relationship-model.json"):
        data = json.loads(model)
        headline = "Captured relationship rules and verification."
        notes = [headline]
        if data.get("key"):
            notes.append("Declared key fields: " + display(data["key"]))
        if data.get("columns"):
            notes.append("Working Copy fields: " + display(data["columns"]))
        tables = [table("Relationship rules", ("Source field", "Target field", "Matched", "Eligible", "Cardinality"),
                        ((rule["column"], rule["references"], rule["matched"], rule["eligible"], rule["cardinality"])
                         for rule in data["relationships"]))]
    elif "objectives.json" in files:
        headline = report.scope.question
        notes, tables = [headline], []
    elif result := files.get("result.json"):
        data = json.loads(result)
        if data.get("kind") == "captured-evidence" or data.get("section_key"):
            headline = "Captured analytical evidence."
            notes = []
            details = data.get("captured_details", {})
            if data.get("exact_result") is not None:
                details = {"Exact result": data["exact_result"], **details}
            tables = [table("Captured results and coverage", ("Measure", "Value"),
                            ((key, display(value)) for key, value in details.items()))]
            preview = data.get("preview_records", ())
            if preview:
                fields = tuple(dict.fromkeys(key for row in preview for key in row))
                tables.append(table("Captured record excerpt", fields,
                                    (tuple(display(row.get(key)) for key in fields) for row in preview)))
                total = data.get("evidence_records", len(preview))
                notes.append(f"Showing records 1–{len(preview)} of {total:,}. Download evidence for the complete capture.")
        elif (model := data.get("context", {})).get("connected_tables") is not None:
            headline = "Captured relationship model."
            notes = [f"Source table: {model['dataset']}", *data.get("limitations", ())]
            if model.get("source_records") is not None:
                notes.append(f"Source records: {model['source_records']:,}.")
            if any(len(reference["relationships"]) > 2 for reference in model["connected_tables"]):
                notes.append("The diagram shows up to two links per reference. The table and evidence retain additional links.")
            tables = [table("Connected tables and model validation",
                            ("Reference", "Reference records", "Source field", "Reference field", "Cardinality", "Status", "Validation"),
                            ((reference["name"], reference.get("records"), link["source_column"], link["reference_column"], link["cardinality"],
                              link["status"], display(link["validation"]) if link["current_revision"] else "Earlier revision")
                             for reference in model["connected_tables"] for link in reference["relationships"]))]
        elif report.origin == "Analytics, KPIs & Dashboards":
            headline, notes, tables = workspace_analytics(data)
            if visualizations and (data.get("has_visualization") or data.get("dashboard")):
                notes.append("Chart configurations and exact analytical results are included in result.json.")
        elif report.origin == INSIGHTS_ORIGIN:
            headline, notes, tables = business_insights(data)
            if visualizations and data.get("diagnostic"):
                notes.append("The selected chart configuration and exact values are included in result.json.")
        elif report.origin == "Data Integration & Modelling" and data.get("kind") == "workspace-4-result":
            result = data["result"]
            headline = f"{result['result_rows'] if 'result_rows' in result else result['result_records']:,} result records."
            notes = list(data.get("limitations", ()))
            counts = ((name.replace("_", " ").capitalize(), count) for name, count in result.items()
                      if name not in {"rows", "columns"} and type(count) is int)
            tables = [table("Result counts", ("Measure", "Value"), counts)]
            if result["rows"]:
                tables.append(table("Result preview", result["columns"], result["rows"]))
        elif "original" in data:
            headline, notes, tables = impact(data)
            if visualizations and data["original"] is not None and data["cleaned"] is not None:
                chart = (data["original"], data["cleaned"])
            elif visualizations:
                notes.append("The comparison chart requires both subtotals. Available values are in the verified table.")
        else:
            headline, notes, tables = analysis(report, data)
            if visualizations and (data.get("groups") or data.get("periods") or data.get("has_visualization") or
                                   (data.get("results") and any(data.get("scope", {}).get(k)
                                                                for k in ("grain", "category", "records"))) or
                                   data.get("operation") in {"Profit", "Loss", "Margin", "Profitable records", "Loss-making records"}
                                   or (data["rows"] and "Calculated value" in data["rows"][0]["fields"])):
                notes.append("The source visualization is not embedded in this report. "
                             "See the verified results and coverage tables below.")
        tables.extend(coverage(data.get("rows", ()), evidence))
    elif rows_file := files.get("source-rows.json"):
        rows = json.loads(rows_file)["rows"]
        headline = f"Evidence ledger for {len(rows):,} source records."
        notes, tables = [headline], coverage(rows, evidence)
    else:
        content = files.get("original.csv", files.get("cleaned.csv"))
        source_ids = pd.read_csv(BytesIO(content), usecols=[0], dtype=str, keep_default_na=False)
        headline = f"{len(source_ids):,} records across {len(report.scope.columns):,} data columns."
        notes, tables = [headline, "Full records and stable source IDs are available in the dataset export."], []
    tables.append(methodology(report.scope))
    if include_shared_context:
        notes.extend(display(note) for note in report.scope.limitations)
    return headline, Section(title, tuple(context), tuple(notes), tuple(tables), chart)


def build_executive_report(title, reports, active, *, evidence=True, visualizations=True):
    if not reports:
        raise ValueError("Select at least one report section.")
    if not title.strip():
        raise ValueError("Enter a report title.")
    check_revisions(reports, active)
    summaries = []
    sections = []
    source = reports[0].dataset
    metadata = [
        ("Dataset", source["name"]),
        ("Source", "Sample datasets (synthetic)" if source["source"] == "Sample datasets" else source["source"]),
        ("Report generated", datetime.now(timezone.utc).strftime("%d %B %Y, %H:%M UTC")),
        ("Versions in report", ", ".join(dict.fromkeys(report.version for report in reports))),
        ("Source SHA-256", source["sha256"]),
    ]
    if source["worksheet"] is not None:
        metadata.append(("Worksheet", source["worksheet"]))
    if source.get("source_locator_sha256"):
        metadata.append(("Source URL fingerprint", source["source_locator_sha256"]))
    if evidence:
        metadata.append(("Source-row numbering", source["source_row_definition"]))
    for report in reports:
        if not executive_supported(report):
            raise ValueError("A selected snapshot has no supported executive report content.")
        headline, section = section_from(report, active, evidence, visualizations)
        summaries.append((section.title, f"{report.version} | {'Current' if report.is_current(active) else 'Historical'}", headline))
        sections.append(section)
    return ExecutiveReport(title.strip(), tuple(metadata),
                           table("Executive summary", ("Selected report", "Version and status", "Key result or coverage"),
                                 summaries),
                           tuple(sections))
