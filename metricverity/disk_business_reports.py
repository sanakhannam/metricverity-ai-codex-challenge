"""Render disk-backed Business Insights receipts in the existing Report Builder."""

from dataclasses import replace
from functools import lru_cache
import json

from metricverity.business_diagnostics import describe
from metricverity.report_configuration import SECTIONS
from metricverity.reports import INSIGHTS_ORIGIN, DatasetRevision, ReportFile, StoredReportFile, ReportScope, json_bytes, snapshot


def business_sections(plan, answer, coverage, points, records, *, count=None):
    findings, root, impact, actions = describe(plan, points, coverage, count)
    included = coverage["Included"]
    first = answer.splitlines()[0]
    return {
        SECTIONS[0]: [f"{first} The calculation used {included:,} of {records:,} selected records."],
        SECTIONS[1]: ["Evaluate the submitted business question against the captured dataset revision.",
                      "Fields: " + ", ".join(plan.columns)],
        SECTIONS[6]: [f"Verified results\n{answer}", f"Calculation: {plan.formula}"],
        SECTIONS[8]: [*findings,
                      f"{included:,} records contributed inputs; {records - included:,} contributed none.",
                      root],
        SECTIONS[9]: [impact or "No separate business impact was measured for this question."],
        SECTIONS[10]: actions,
        SECTIONS[11]: [*([plan.note] if plan.note else []),
                       "Each aggregate uses its own eligible values. Non-distinct aggregates retain repeated records."],
        SECTIONS[12]: [f"For the captured question and revision, {first[:1].lower()}{first[1:]}"],
    }


@lru_cache(maxsize=128)
def read_summary(path, digest):
    """Read captured summaries and a bounded group preview from a receipt."""
    summary, points, records, preview = {}, [], 0, []
    with path.open(encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            if row.get("format") == "report-dashboard":
                return row, [], 0, []
            kind = row.get("type")
            if summary.get("format") in {"report-profile", "report-cleaning", "report-artifact"}:
                if summary["format"] != "report-artifact":
                    if len(preview) < 25:
                        preview.append(row)
                    records += 1
            elif kind in {"metadata", "result", "coverage"} or "result" in row:
                summary.update(row)
            elif kind == "group" and len(points) < 25:
                label = row["group"]
                category, series = label if isinstance(label, (list, tuple)) and len(label) == 2 else (label, "")
                points.append([category, row["value"], series, None])
            else:
                if len(preview) < 25:
                    preview.append(row)
                records += 1
    return summary, points, records, preview


def disk_payload(receipt, path):
    summary, points, records, preview = read_summary(path, receipt.sha256)
    scope = receipt.scope
    if summary.get("format") == "report-dashboard":
        return summary["payload"]
    if "business_sections" in scope:
        answer = scope.get("answer", "")
        if not scope.get("section_key") and not any(name in scope["business_sections"] for name in
                                                   (SECTIONS[0], SECTIONS[1], SECTIONS[6])):
            # Older individual findings receipts carried the overall answer in their scope.
            answer = ""
        return {"section": receipt.title, "answer": answer,
                "business_sections": scope["business_sections"],
                **{key: scope[key] for key in ("section_key", "diagnostic") if key in scope}}
    if summary.get("kind") == "workspace-4-result":
        return summary
    if summary.get("format") in {"report-profile", "report-cleaning", "report-artifact"}:
        payload = summary["payload"]
        if preview:
            payload = {**payload, "preview_records": preview, "evidence_records": records}
        return payload
    result = {
        "kind": "captured-evidence", "exact_result": summary.get("value"),
        "captured_details": {key: summary[key] for key in
                             ("calculation", "recipe", "conditions", "statuses", "analyzed",
                              "total_groups", "version_records", "source_records") if key in summary},
        "preview_records": preview, "evidence_records": records,
    }
    if "source_table" in scope:
        result["captured_details"].update({key: scope[key] for key in
                                          ("source_table", "source_sha256", "source_role", "source_revision")})
    if points:
        result.update(name=receipt.title, observations=points, chart_type=scope.get("visualization"),
                      style=scope.get("presentation", {}), recipe=summary.get("recipe", {}))
    return result


def project_receipts(source, versions, mappings):
    identity = source.identity
    locator, name, digest, worksheet = identity
    role_versions = {"Original": versions.original}
    if versions.working:
        role_versions["Cleaned"] = versions.working
    current = {}
    for role in role_versions:
        with source.owner.reader(role, include_profile=False) as reader:
            current[role] = reader.info.revision

    def pins(role, revision, bindings):
        original = revision if role == "Original" else current["Original"]
        working = revision if role == "Cleaned" else current.get("Cleaned", 0)
        original_pin = f"{versions.original.version_id}@{original}"
        working_pin = versions.working.version_id if versions.working else None
        return DatasetRevision(
            locator[0] if isinstance(locator, tuple) else locator, name, digest, worksheet,
            None, working, tuple(sorted(bindings.items())), (),
            original_revision=original_pin, fork_revision=working_pin,
            inactive_role="Cleaned" if role == "Original" else "Original",
            inactive_mapping=tuple(sorted(mappings.get("Cleaned" if role == "Original" else "Original", {}).items())),
        )

    active = pins("Original", current["Original"], mappings.get("Original", {}))
    reports = {}
    for key, receipt in source.owner.evidence.receipts.items():
        if receipt.role not in role_versions:
            continue
        scope = receipt.scope
        bindings = scope.get("mappings", {}) or {}
        if not isinstance(bindings, dict):
            bindings = {}
        captured = pins(receipt.role, receipt.revision, bindings)
        payload = disk_payload(receipt, source.owner.evidence.path(key))
        origin = INSIGHTS_ORIGIN if receipt.section == "Business Insights" else receipt.section
        formula = receipt.calculation.get("formula", "") or receipt.calculation.get("expression", "")
        report_scope = ReportScope(
            receipt.title, tuple(receipt.calculation.get("columns", ())), captured.mappings,
            str(formula), scope.get("question", ""), filters={"conditions": receipt.calculation.get("conditions", ())},
            limitations=tuple(payload.get("business_sections", {}).get(SECTIONS[11], ())) +
                        (tuple(scope.get("limits", ())) if "dashboard_config" in scope else ()),
        )
        files = (ReportFile("result.json", "application/json", json_bytes(payload)),
                 StoredReportFile("captured-evidence.jsonl", "application/x-ndjson",
                                  source.owner.evidence.path(key), receipt.size, None))
        report = snapshot(receipt.title, origin, receipt.role, captured, report_scope, files,
                          uses_mapping="mappings" in scope)
        reports[key] = replace(report, key=key)
    return active, reports


def render_business_reports(source, versions):
    import streamlit as st

    from metricverity.report_workspace_ui import report_collection

    state = st.session_state
    mappings = dict(state.get("version-mappings", {}))
    mappings[state.get("active-version", "Original")] = state.get("confirmed_mapping", {})
    dataset, reports = project_receipts(source, versions, mappings)
    report_collection(source, dataset, reports)
