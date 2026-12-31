"""Assemble document sections from collected evidence and explicitly saved selections."""

from dataclasses import replace
import json

from metricverity.executive_report import ExecutiveReport, Section, check_revisions, executive_supported, section_from, table
from metricverity.report_configuration import REPORT_TYPES, SECTIONS, SELECTED_CONTENT
from metricverity.report_charts import ChartAsset, chart_asset, component_chart, dashboard_image
from metricverity.reports import INSIGHTS_ORIGIN


def result_data(report):
    return next((json.loads(file.content) for file in report.files if file.name == "result.json"), {})


def report_charts(data):
    if (context := data.get("context", {})).get("connected_tables") is not None:
        from metricverity.relationship_report_asset import diagram_asset
        asset = diagram_asset(context)
        return ((asset,) if asset else ()), int(asset is None)
    if dashboard := data.get("dashboard"):
        charts = [component_chart(item) for item in dashboard["components"]]
        missing = sum(item.get("chart_type") not in {"KPI", "Data Table"} and chart is None
                      for item, chart in zip(dashboard["components"], charts, strict=True))
        available = tuple(chart for chart in charts if chart)
        if charts and not missing:
            from io import BytesIO
            from PIL import Image
            png = dashboard_image(dashboard, available)
            with Image.open(BytesIO(png)) as image:
                return (ChartAsset(dashboard["name"], png, b"", image.width, image.height),), 0
        return available, missing
    if "original" in data and data["original"] is not None and data["cleaned"] is not None:
        asset = chart_asset("Revenue comparison · Source units",
                            (("Original", data["original"]), ("Cleaned", data["cleaned"])))
    elif diagnostic := data.get("diagnostic"):
        asset = component_chart(diagram_component(data))
    elif data.get("chart_type"):
        asset = component_chart(data)
    elif data.get("groups"):
        asset = chart_asset("Verified category results", data["groups"])
    elif periods := data.get("periods"):
        asset = chart_asset("Verified period totals", [(row["period"], row["total"]) for row in periods], line=True)
    elif data.get("results") and any(data.get("scope", {}).get(field) for field in ("grain", "category", "records")):
        request = data["scope"]
        field = "change" if request.get("comparison") else "value"
        asset = chart_asset("Verified comparison results",
                            [(row["label"], row[field]) for row in data["results"]], line=bool(request.get("grain")))
    else:
        asset = None
    return ((asset,) if asset else ()), int(not asset and bool(
        data.get("has_visualization") or (data.get("diagnostic") or {}).get("chart_type") not in (None, "Data Table")))


def report_sections(report, data):
    if data.get("section_key") in SECTIONS:
        return (data["section_key"], SECTIONS[11])
    if sections := data.get("business_sections"):
        return tuple(name for name in SECTIONS if name in sections and name != SECTIONS[0])
    names = {file.name for file in report.files}
    indexes = []
    if data.get("context", {}).get("connected_tables") is not None:
        indexes.append(4)
    elif "dataset-profile-and-quality.json" in names:
        indexes.append(2)
    elif "cleaning-audit.json" in names:
        indexes.append(3)
    elif "relationship-model.json" in names:
        indexes.append(4)
    elif report.origin in ("Analytics, KPIs & Dashboards", "KPI Builder", "General Visualization"):
        indexes.append(7 if data.get("dashboard") else 6)
    elif report.origin == INSIGHTS_ORIGIN:
        if "recommendations" in data:
            indexes.append(10)
        elif "measured_impact" in data:
            indexes.append(9)
        elif "answer" in data:
            if data.get("exact_metrics"):
                indexes.append(6)
        else:
            indexes.append(8)
            if data.get("diagnostic"):
                indexes.append(6)
    elif "original" in data:
        indexes.append(9)
    elif executive_supported(report) and names & {"result.json", "source-rows.json"}:
        indexes.append(5)
    if report.scope.question and names & {"result.json", "objectives.json"}:
        indexes.append(1)
    if not indexes and names & {"result.json", "original.csv", "cleaned.csv"}:
        indexes.append(5)
    if report.scope.limitations and indexes:
        indexes.append(11)
    if report.origin == INSIGHTS_ORIGIN and data.get("answer"):
        indexes.append(12)
    return tuple(SECTIONS[index] for index in indexes)


def chosen_reports(configuration, reports, dataset, historical):
    if not configuration.title.strip():
        raise ValueError("Enter a report title.")
    if not configuration.sections and not (configuration.entries and configuration.report_type == SELECTED_CONTENT):
        raise ValueError("Select at least one available report section.")
    if any(key not in reports for key in configuration.entries):
        raise ValueError("A selected result is missing. Collect it again before exporting.")
    chosen = tuple(reports[key] for key in configuration.entries)
    for report in chosen:
        check_revisions((report,), dataset)
    if not historical and any(not report.is_current(dataset) for report in chosen):
        raise ValueError("Selected results are stale. Regenerate and collect current results, or explicitly use the saved historical report.")
    return chosen


def _revision_label(report):
    revision = report.revision
    if report.version == "Original":
        pin = revision.get("original_revision")
        return f"Original · {pin}" if pin else "Original · imported baseline"
    label = f"{report.version} · review {revision['review_number']}"
    if fork := revision.get("fork_revision"):
        label += f" · fork {fork}"
    return label



def project_selected_receipt(report, data, dataset):
    """Project exactly one immutable receipt, regardless of its business section roles."""
    headline, item = section_from(report, dataset, evidence=True, visualizations=False, include_shared_context=False)
    charts, unavailable = report_charts(data)
    narrative = data.get("business_sections", {})
    if narrative:
        notes = tuple(line for lines in narrative.values() for line in lines)
        if data.get("answer") and not any(data["answer"] in line for line in notes):
            notes = (data["answer"], *notes)
    else:
        notes = item.notes
    # A chart explanation can also be the section finding in older captures.
    diagnostic = data.get("diagnostic") or {}
    if diagnostic.get("finding"):
        notes = (*notes, diagnostic["finding"])
    notes = (*notes, *report.scope.limitations)
    notes = tuple(part for note in notes if note for part in note.splitlines())
    if report.scope.question and not any(report.scope.question in line for line in notes):
        notes = (f"Question: {report.scope.question}", *notes)
    if unavailable:
        notes = (*notes, "A captured chart could not be embedded as a static image. Its data and configuration remain in the evidence.")
    if data.get("dashboard"):
        interactive = tuple(data["dashboard"]["components"])
    else:
        component = diagram_component(data)
        interactive = (component,) if component.get("chart_type") and not (diagnostic and component["chart_type"] == "Data Table") else ()
    return headline, replace(
        item, title=report.name, context=(f"{report.origin} | {_revision_label(report)}",),
        notes=tuple(dict.fromkeys(line for line in notes if line)), charts=charts,
        interactive=interactive, dashboard_layout=data.get("dashboard", {}).get("layout", ""),
        metrics=tuple(data.get("metrics") or data.get("exact_metrics") or ()),
    )


def diagram_component(data):
    if diagnostic := data.get("diagnostic"):
        return {**diagnostic, "name": diagnostic["metric"]}
    return data


def build_document(configuration, reports, dataset, *, historical=False):
    chosen = chosen_reports(configuration, reports, dataset, historical)
    source = chosen[0].dataset if chosen else {"name": dataset.filename, "sha256": dataset.digest,
                                               "worksheet": dataset.worksheet, "source": dataset.source}
    packets = tuple((report, result_data(report)) for report in chosen)
    legacy_single = (
        configuration.report_type == REPORT_TYPES[0] and len(packets) == 1
        and set(configuration.sections) == {SECTIONS[0], *report_sections(*packets[0])}
    )
    selected_mode = configuration.report_type == SELECTED_CONTENT or legacy_single
    complete = selected_mode and not legacy_single and SECTIONS[0] in configuration.sections
    kind = REPORT_TYPES[0] if complete and len(chosen) > 1 else SELECTED_CONTENT if selected_mode else configuration.report_type
    metadata = [("Prepared By", configuration.author or "—"), ("Report Type", kind),
                ("Dataset", source["name"]), ("Source", source["source"])]
    if source.get("worksheet") and source["name"].casefold().endswith(".xlsx"):
        metadata.append(("Worksheet", source["worksheet"]))
    metadata.append(("Source SHA-256", source["sha256"]))
    if chosen:
        versions = dict.fromkeys(report.version for report in chosen)
        revisions = dict.fromkeys(_revision_label(report) for report in chosen)
        metadata.extend((("Dataset version", ", ".join(versions)), ("Captured revision", "; ".join(revisions))))
    status = "Saved historical report" if historical else "Current captured results" if chosen else "No captured results included"
    metadata.append(("Status", status))

    if selected_mode:
        items = [project_selected_receipt(report, data, dataset) for report, data in packets]
        sections = [section for _, section in items]
        if complete and items:
            summary = table("Captured findings and coverage", ("Item", "Finding"),
                            ((section.title, headline) for headline, section in items))
            sections.insert(0, Section(SECTIONS[0], (), (), (summary,)))
        return ExecutiveReport(configuration.title.strip(), tuple(metadata),
                               table("Report contents", ("Item",), ((section.title,) for section in sections)),
                               tuple(sections))

    document_sections = []
    for name in configuration.sections:
        if name == SECTIONS[0]:
            summaries = []
            for report, data in packets:
                if data.get("dashboard") and SECTIONS[7] not in configuration.sections:
                    continue
                if report.origin == INSIGHTS_ORIGIN and not data.get("answer"):
                    continue
                if overview := data.get("business_sections", {}).get(SECTIONS[0]):
                    headline = " ".join(overview)
                else:
                    headline, _ = section_from(report, dataset, evidence=False, visualizations=False)
                summaries.append((report.name, report.version, headline))
            if summaries:
                document_sections.append(Section(name, (), (), (table("Captured findings and coverage",
                    ("Result", "Dataset version", "Finding"), summaries),)))
                continue
        items = []
        seen = set()
        for report, data in packets:
            if name not in report_sections(report, data):
                continue
            context = (f"{report.origin} | {report.version} | {_revision_label(report)}",)
            if notes := data.get("business_sections", {}).get(name):
                if name == SECTIONS[1] and report.scope.question:
                    notes = [report.scope.question, *notes]
                items.append(Section(report.name, context, tuple(notes), (), subsection=True))
                continue
            if name in (SECTIONS[1], SECTIONS[11], SECTIONS[12]):
                notes = ((report.scope.question,) if name == SECTIONS[1] else report.scope.limitations
                         if name == SECTIONS[11] else (data["answer"],))
                notes = tuple(note for note in notes if note and note not in seen)
                seen.update(notes)
                if notes:
                    items.append(Section(report.name, context, notes, (), subsection=True))
                continue
            _, item = section_from(report, dataset, evidence=True, visualizations=False, include_shared_context=False)
            charts, unavailable = (report_charts(data) if name in (SECTIONS[6], SECTIONS[7], SECTIONS[9]) or name == SECTIONS[4] or
                                   (name == SECTIONS[8] and report.origin != INSIGHTS_ORIGIN)
                                   else ((), 0))
            notes = item.notes + (("Some captured charts cannot be embedded. Exact results remain available in the evidence.",)
                                  if unavailable else ())
            title = f"{item.title} snapshot" if item.title.strip().casefold() == name.casefold() else item.title
            interactive = ()
            if name in (SECTIONS[6], SECTIONS[7]) and not data.get("business_sections"):
                interactive = tuple(data["dashboard"]["components"]) if data.get("dashboard") else (data,)
            items.append(replace(item, title=title, notes=notes, charts=charts, subsection=True,
                                 interactive=interactive, dashboard_layout=data.get("dashboard", {}).get("layout", "")))
        if items:
            document_sections.append(Section(name, (), (), ()))
            document_sections.extend(items)
        else:
            document_sections.append(Section(name, (), ("No captured evidence is available for this section.",), ()))
    summary = table("Report contents", ("Section",), ((name,) for name in configuration.sections))
    return ExecutiveReport(configuration.title.strip(), tuple(metadata), summary, tuple(document_sections))


def visualization_files(data):
    charts, unavailable = report_charts(data)
    if data.get("dashboard") and len(charts) == 1 and not unavailable:
        yield "dashboard.png", charts[0].png
        return
    for index, chart in enumerate(charts, 1):
        yield f"chart-{index:02}.png", chart.png
        if chart.svg:
            yield f"chart-{index:02}.svg", chart.svg
