"""Portable report selections that reference immutable collected snapshots."""

from dataclasses import dataclass

SECTIONS = (
    "Executive Summary", "Business Questions & Objectives", "Dataset Profile & Data Quality",
    "Data Cleaning & Transformation", "Data Integration & Relationship Model", "Calculations & Methodology",
    "KPIs & Visualizations", "Dashboard", "Business Findings & Root Cause", "Business Impact",
    "Recommendations & Action Plan", "Analysis Limitations", "Conclusion",
)
BUSINESS_SECTIONS = tuple(SECTIONS[index] for index in (0, 1, 6, 7, 8, 9, 10, 11, 12))
SELECTED_CONTENT = "Selected Content Report"
REPORT_TYPES = ("Complete Business Report", "Executive Summary", "Technical Analysis Report", "Custom Report", SELECTED_CONTENT)
PRESETS = {
    REPORT_TYPES[0]: SECTIONS,
    REPORT_TYPES[1]: tuple(SECTIONS[i] for i in (0, 1, 6, 8, 9, 10, 11, 12)),
    REPORT_TYPES[2]: tuple(SECTIONS[i] for i in (1, 2, 3, 4, 5, 6, 7, 11)),
}


@dataclass(frozen=True)
class ReportConfiguration:
    title: str
    author: str
    report_type: str
    sections: tuple
    entries: tuple


def configuration_from(data, reports):
    if not isinstance(data, dict) or set(data) != set(ReportConfiguration.__dataclass_fields__):
        raise ValueError("Saved report configuration is malformed.")
    title, author, kind, sections, entries = (data[key] for key in ReportConfiguration.__dataclass_fields__)
    if (not isinstance(title, str) or not title.strip() or len(title) > 160
            or not isinstance(author, str) or len(author) > 120 or kind not in REPORT_TYPES
            or not isinstance(sections, (list, tuple)) or not sections
            or any(section not in SECTIONS for section in sections) or len(set(sections)) != len(sections)
            or not isinstance(entries, (list, tuple))
            or any(not isinstance(key, str) or key not in reports for key in entries)
            or len(set(entries)) != len(entries)):
        raise ValueError("Saved report configuration is malformed or has missing evidence.")
    return ReportConfiguration(title, author, kind, tuple(sections), tuple(entries))


def configurations_from(data, reports):
    if not isinstance(data, (list, tuple)):
        raise ValueError("Saved report configurations are malformed.")
    configurations = tuple(configuration_from(item, reports) for item in data)
    if len(set(configurations)) != len(configurations):
        raise ValueError("Saved report configurations contain duplicates.")
    return configurations


def validate_selection_draft(draft, reports):
    if not isinstance(draft, dict):
        raise ValueError("Invalid report collection preferences.")
    for key, limit in (("title", 160), ("author", 120)):
        if not isinstance(draft.get(key), str) or len(draft[key]) > limit:
            raise ValueError("Invalid report collection text.")
    for key in ("removed_components", "unchecked_components"):
        entries = draft.get(key, [])
        if (not isinstance(entries, list) or any(not isinstance(item, str) or item not in reports for item in entries)
                or len(set(entries)) != len(entries)):
            raise ValueError("Invalid report collection membership.")
