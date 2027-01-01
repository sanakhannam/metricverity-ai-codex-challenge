"""Collect, inspect and export dataset-scoped report snapshots."""

from dataclasses import replace
from hashlib import sha256
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

import streamlit as st

from metricverity.exports import audit_json, cleaned_csv, cleaned_excel, excel_compatible
from metricverity.impact import revenue_impact
from metricverity.reports import (
    CSV, JSON, XLSX, DatasetRevision, ReportFile, ReportScope, StoredReportFile, evidence_files, impact_payload, impact_scope,
    json_bytes, profile_files, report_zip, snapshot, store_report,
)


def report_feedback(added, *, target=st, success="Added to Reports & Export."):
    if added:
        target.success(success)
        st.toast("Report snapshot saved.")
    else:
        target.info("This unchanged snapshot is already added.")
        st.toast("Already added to Reports & Export.")


def save_with_feedback(save, *, target=st, success="Added to Reports & Export."):
    state = st.session_state
    key = "report-submission-in-progress"
    if state.get(key):
        target.info("Report evidence is already being saved.")
        return False
    from metricverity.dataset_state import DiskSource
    from metricverity.report_collection import reinclude

    loaded = state.get("loaded-dataset")
    disk = loaded[0] if loaded and isinstance(loaded[0], DiskSource) else None
    if disk is not None:
        disk.owner.evidence.last_saved_key = None
    state[key] = True
    try:
        with st.spinner("Saving report evidence…"):
            added = save()
    except (ValueError, OSError, sqlite3.Error) as error:
        message = str(error) if isinstance(error, ValueError) else "Check available storage and try again."
        target.error(f"Could not save the report. {message}")
        return False
    finally:
        state.pop(key, None)
    if disk is not None and (receipt_key := disk.owner.evidence.last_saved_key):
        restored = reinclude(state, disk.identity, (receipt_key,))
        added = added or restored
    report_feedback(added, target=target, success=success)
    return added


def collect_report(report, *, target=st, success="Added to Reports & Export."):
    state = st.session_state
    from metricverity.report_collection import reinclude

    def save():
        added = store_report(state.setdefault("report_collections", {}), state.active_dataset, report)
        restored = reinclude(state, state.active_dataset, (report.key,))
        return added or restored

    return save_with_feedback(save, target=target, success=success)


def add_analysis_report(name, origin, version, review, mapping, scope, payload, evidence, *, key, action="Add to Report", stretch=False):
    if st.button(action, key=f"collect:{key}", width="stretch" if stretch else "content"):
        dataset = DatasetRevision.from_state(st.session_state, review, mapping)
        return collect_report(snapshot(name, origin, version, dataset, scope, evidence_files(payload, evidence, scope)))
    return None


def dataset_files(frame, version):
    stem = version.lower()
    yield ReportFile(f"{stem}.csv", CSV, cleaned_csv(frame))
    if excel_compatible(frame):
        yield ReportFile(f"{stem}.xlsx", XLSX, cleaned_excel(frame, sheet_name=f"{version} data"))
    else:
        yield ReportFile(f"{stem}.json", JSON, json_bytes({
            "columns": list(frame),
            "rows": [{"source_row": row, "fields": fields} for row, fields in frame.to_dict("index").items()],
        }))


def dataset_reports(raw, mapping, review, dataset, *, clean=None):
    if clean is None:
        clean, _ = review.materialize(raw)
    column = mapping.get("Revenue")
    impact = revenue_impact(raw, mapping, review, cleaned=clean) if column in clean else None
    for version, frame in (("Original", raw), ("Cleaned", clean)):
        yield (
            f"{version} Dataset", version, ReportScope(
                "All records in the selected version", tuple(frame), duplicate_policy=(
                    "All source records are retained." if version == "Original" else
                    "Approved review exclusions affect Cleaned. Remaining repeats are retained."
                ),
                limitations=("Excel is included when its field limits permit. JSON preserves raw text when Excel is unavailable.",),
            ),
            lambda frame=frame, version=version: dataset_files(frame, version), False,
            "This version has no records." if frame.empty else "",
        )
    yield (
        "Dataset Profile and Data Quality Report", "Original",
        ReportScope("Original column profile and findings under the current validation rules", tuple(raw)),
        lambda: profile_files(raw, mapping), True, "",
    )
    yield (
        "Cleaning and Audit History", "Original and Cleaned",
        ReportScope("Chronological review events including reversals", tuple(clean)),
        lambda: (ReportFile("cleaning-audit.json", JSON,
                            audit_json(review, raw, dataset.filename, dataset.digest, dataset.worksheet)),),
        False, "" if review.history else "Review a cleaning finding or approve a calculated column to start the audit.",
    )
    yield (
        "Business Impact Report", "Original and Cleaned", impact_scope(column),
        lambda: evidence_files(impact_payload(impact), impact.evidence, impact_scope(column)), True,
        "" if impact is not None and (impact.original is not None or impact.cleaned is not None) else
        "Confirm a Revenue mapping with usable amounts in Profile & Validate Data.",
    )


def browse_available(available_reports, dataset, reports):
    saved = {item.name for item in reports.values() if item.origin == "Dataset exports" and item.is_current(dataset)}
    for name, version, scope, files, uses_mapping, reason in available_reports:
        with st.container(border=True):
            left, right = st.columns([3, 1], vertical_alignment="center")
            left.markdown(f":material/description: **{name}**")
            if reason:
                left.caption(f"Unavailable · {reason}")
            else:
                collected = name in saved
                left.caption(f"{'Collected' if collected else 'Available'} · {version}")
                if right.button("Add to Report", key=f"collect-source:{name}", width="stretch", disabled=collected):
                    report = snapshot(name, "Dataset exports", version, dataset, scope, files(),
                                      uses_mapping=uses_mapping)
                    if collect_report(report):
                        st.rerun()
    st.caption("Collect Data Integration & Modelling and AI Analyst results with Add to Report on a defined result. "
               "Their calculation evidence is included and can also be collected separately from the report preview.")


def file_preview(file):
    with file.open() as stream:
        excerpt = b"".join(stream.read(6500).splitlines(keepends=True)[:30])
    sample = excerpt.decode("utf-8-sig", errors="ignore")
    st.code(sample, language="json" if file.mime == JSON else None, height=320)
    if file.size > len(excerpt):
        st.caption("Preview is truncated. The downloaded file contains the full contents.")


def _stream_collected(scope, filename, create, *, column=st):
    from metricverity.disk_workspace_ui import download_lease
    from metricverity.workspace_download import issue

    key = f"collected-download:{scope}"
    if column.button(f"Prepare {filename}", key=f"{key}:prepare"):
        lease = download_lease(key)
        lease.close()
        st.session_state.pop(key, None)
        try:
            link, revoke = create(issue)
            if link:
                lease.callback(revoke)
            st.session_state[key] = link
        except (ValueError, OSError):
            st.error("The report download could not be prepared.")
    if link := st.session_state.get(key):
        column.markdown(f"[Download {filename}]({link})")


def _zip_link(issue, selected, dataset):
    with TemporaryDirectory(prefix="metricverity-collected-download-") as folder:
        path = Path(folder) / "reports.zip"
        report_zip(selected, dataset, destination=path)
        return issue(path, "metricverity-reports.zip")


def browse_collected(reports, dataset, protected=()):
    from metricverity.workspace_download import download_button, local_streaming

    if not reports:
        st.info("No reports collected for this dataset. Collect an available report or add a verified calculation.")
        return

    def label(key):
        report = reports[key]
        state = "Current" if report.is_current(dataset) else "Historical"
        created = report.created_at[:19].replace("T", " ")
        return f"{report.name} · {report.version} · {state} · {created} UTC"

    current = [key for key, report in reports.items() if report.is_current(dataset)]
    selection_key = "report-selection"
    widget_key = "report-selection-widget"
    eligible = [key for key in st.session_state.get(selection_key, []) if key in reports]
    if widget_key not in st.session_state or st.session_state[widget_key] != eligible:
        st.session_state[widget_key] = eligible

    def remember_selection():
        st.session_state[selection_key] = st.session_state[widget_key]

    actions = st.columns(2)
    actions[0].button("Select all current reports", disabled=not current, on_click=st.session_state.update,
                      args=({selection_key: current},))
    actions[1].button("Clear selection", disabled=not eligible, on_click=st.session_state.update,
                      args=({selection_key: []},))
    keys = st.multiselect("Select reports", list(reports), format_func=label, key=widget_key,
                          on_change=remember_selection)
    if len(current) != len(reports):
        st.warning("Historical reports were captured before a dataset review, mapping change, or reload. "
                   "Select them individually to export the captured results.")
    download, remove = st.columns(2)
    if keys:
        selected = tuple(reports[key] for key in keys)
        if not local_streaming() or any(isinstance(file, StoredReportFile) for report in selected for file in report.files):
            scope = sha256(repr((dataset.digest, tuple(keys))).encode()).hexdigest()
            _stream_collected(scope, "selected ZIP", lambda issue: _zip_link(issue, selected, dataset), column=download)
        else:
            download.download_button("Download selected ZIP", lambda: report_zip(selected, dataset),
                                     "metricverity-reports.zip", "application/zip", on_click="ignore")
        if remove.button("Remove selected reports", disabled=any(key in protected for key in keys)):
            for key in keys:
                del reports[key]
            st.session_state.pop(selection_key, None)
            st.rerun()
    else:
        download.button("Download selected ZIP", disabled=True)
        remove.button("Remove selected reports", disabled=True)

    key = st.selectbox("Preview collected report", list(reports), index=None, format_func=label)
    if key is None:
        return
    report = reports[key]
    metadata = json_bytes(report.metadata(dataset))
    metadata_file = ReportFile("report-metadata.json", JSON, metadata)
    files = {file.name: file for file in (*report.files, metadata_file)}
    file = files[st.selectbox("Report file", list(files))]
    if file.mime == XLSX:
        file_preview(next(item for item in report.files if item.mime == CSV))
        st.caption("The worksheet and CSV share the same source rows. Excel stores source fields as text.")
    else:
        file_preview(file)
    if isinstance(file, StoredReportFile):
        scope = sha256(repr((dataset.digest, key, file.name)).encode()).hexdigest()
        _stream_collected(scope, "report file", lambda issue: issue(file.path, file.name))
    else:
        download_button("Download report file", lambda: file.content, file.name, file.mime, on_click="ignore")
    evidence = files.get("source-rows.csv")
    result = files.get("result.json")
    if evidence and result and st.button("Add to Report", key="collect-calculation-evidence", help="Add the source-row evidence as a separate report."):
        rows = json.loads(result.content)["rows"]
        collect_report(replace(
            report, key=sha256(f"evidence:{report.key}".encode()).hexdigest(),
            name=f"Calculation Evidence · {report.name}",
            files=(evidence, ReportFile("source-rows.json", JSON, json_bytes({"rows": rows}))),
        ))
