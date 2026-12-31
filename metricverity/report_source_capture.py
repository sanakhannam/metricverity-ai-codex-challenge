"""Collect profile and cleaning evidence through the existing receipt stores."""

import json

import streamlit as st

from metricverity.dataset_state import DiskSource, confirmed_columns, resolve_dataset
from metricverity.exports import audit_json
from metricverity.navigation import LABELS
from metricverity.reports import DatasetRevision, ReportFile, ReportScope, profile_files, snapshot
from metricverity.reports_ui import collect_report, save_with_feedback


def collect_source_report(source, route):
    profile = route == "Dataset profile"
    title = "Dataset profile and validation" if profile else "Cleaning and reviewed records"
    if not st.button("Add to Report", key=f"source-report:{route}", help=f"Collect {title.lower()}"):
        return
    state = st.session_state
    role = state.get("active-version", "Original")
    if isinstance(source, DiskSource):
        versions = state["dataset_versions"]
        version = versions.original if role == "Original" else versions.working
        with source.owner.reader(role) as reader:
            info = reader.info
            mapping = confirmed_columns(state, info.columns)
            if profile:
                data = reader.mapped_profile(mapping)
                payload = {"section_key": "Dataset Profile & Data Quality",
                           "captured_details": {"Revision records": info.records, **data["quality"]},
                           "preview_records": data["columns"]}
            else:
                payload = {"section_key": "Data Cleaning & Transformation",
                           "captured_details": {"Imported records": info.source_records,
                                                "Retained records": info.records,
                                                "Excluded records": info.source_records - info.records}}

            def generate(output):
                output.write(json.dumps({"type": "metadata", "format": "report-profile" if profile else "report-cleaning",
                                         "payload": payload}, default=str) + "\n")
                if not profile:
                    reader.write_audit(output, {"dataset_version_id": version.version_id})

            store = source.owner.evidence
            def save():
                before = len(store.receipts)
                store.save_stream(generate, title=title, section=LABELS[route], role=role,
                                  revision=info.revision, version_id=version.version_id,
                                  calculation={}, scope={"mappings": mapping})
                return len(store.receipts) > before

            save_with_feedback(save)
        return

    selected = resolve_dataset(state, role)
    review = selected.review or state["dataset_versions"].original_review
    mapping = dict(selected.mapping)
    revision = DatasetRevision.from_state(state, review, mapping)
    files = profile_files(selected.frame, mapping) if profile else (
        ReportFile("cleaning-audit.json", "application/json",
                   audit_json(review, selected.raw.frame(), source.identity[1], source.identity[2], source.identity[3])),
    )
    collect_report(snapshot(title, LABELS[route], role, revision, ReportScope(title), files))
