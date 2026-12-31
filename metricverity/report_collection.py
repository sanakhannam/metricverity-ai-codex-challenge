"""Origin routing and selection for captured report receipts."""

from metricverity.navigation import ALIASES, LABELS, NAVIGATION
from metricverity.report_configuration import SELECTED_CONTENT, SECTIONS, ReportConfiguration
from metricverity.report_document import report_sections, result_data


LEGACY_ORIGINS = {
    "Dataset exports": "upload", "Ask AI Analyst": "Business impact", "Formula Studio": "modelling",
    "Benchmark Lab": "settings", "Business Insights": "Business impact", "KPI Builder": "Overview",
    "General Visualization": "Overview", "Revenue Reconciliation": "Overview",
}


def origin_route(report):
    if report.origin == "Dataset exports":
        names = {file.name for file in report.files}
        if "dataset-profile-and-quality.json" in names:
            return "Dataset profile"
        if names & {"cleaning-audit.json", "cleaned.csv"}:
            return "Cleaning and audit"
        if "relationship-model.json" in names:
            return "modelling"
        if "objectives.json" in names:
            return "Business impact"
    route = ALIASES.get(report.origin, LEGACY_ORIGINS.get(report.origin, report.origin))
    return route if route in LABELS else "modelling"


def grouped_reports(reports):
    groups = {}
    for key, report in reports.items():
        groups.setdefault(origin_route(report), []).append(key)
    return [(title, icon, groups[route]) for route, title, icon in NAVIGATION if route in groups]


def selection_draft(draft, reports, saved=None):
    """Migrate old composition choices and keep new receipts selected by default."""
    if "unchecked_components" not in draft:
        previous = draft.get("component_order", ())
        sections = set(draft["selection"])
        draft["unchecked_components"] = [
            key for key in previous if key in reports and sections and SECTIONS[0] not in sections
            and not sections.intersection(report_sections(reports[key], result_data(reports[key])))
        ]
        if not previous and saved:
            draft["unchecked_components"] = [key for key in reports if key not in saved.entries]
    return draft


def composition(title, author, reports, entries, *, complete=False):
    sections = {SECTIONS[0]} if complete else set()
    for key in entries:
        sections.update(name for name in report_sections(reports[key], result_data(reports[key]))
                        if name != SECTIONS[0])
    return ReportConfiguration(title, author, SELECTED_CONTENT,
                               tuple(section for section in SECTIONS if section in sections), tuple(entries))


def reinclude(state, identity, keys):
    draft = state.get("report-drafts", {}).get(identity)
    if not draft:
        return False
    removed = draft.get("removed_components", [])
    restored = set(keys).intersection(removed)
    if not restored:
        return False
    draft["removed_components"] = [key for key in removed if key not in restored]
    draft["unchecked_components"] = [key for key in draft.get("unchecked_components", ()) if key not in restored]
    return True
