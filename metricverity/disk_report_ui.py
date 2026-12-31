"""Version-aware dataset and evidence downloads in Reports & Export."""

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import streamlit as st

from metricverity.disk_business_reports import render_business_reports
from metricverity.disk_workspace_ui import download_lease
from metricverity.profile_ui import VERSIONS
from metricverity.report_exports import safe_filename
from metricverity.workspace_download import issue


def disk_report_workspace(source, versions):
    render_business_reports(source, versions)
    with st.expander("Dataset revision downloads"):
        _revision_downloads(source, versions)


def _revision_downloads(source, versions):
    state = st.session_state
    roles = tuple(VERSIONS) if versions.working else ("Original",)
    active_role = state.get("active-version", "Original")
    role = st.selectbox("Export dataset version", roles, format_func=VERSIONS.get,
                        index=roles.index(active_role), key=f"disk-export-role:{versions.original.version_id}")
    version = versions.original if role == "Original" else versions.working
    scope = st.radio("Export revision", ("Current revision", "Specific revision"), horizontal=True)
    revision = (st.number_input("Revision number", min_value=0, max_value=9_007_199_254_740_991, step=1,
                                key=f"disk-export-revision:{version.version_id}")
                if scope == "Specific revision" else None)
    st.caption("Downloads include the complete selected revision. Revision 0 is the imported Original or the Working Copy fork.")
    if version.parent_revision is not None:
        st.caption(f"Working Copy forked from Original revision {version.parent_revision}.")
    st.caption("CSV and audit JSON Lines are available for disk-backed datasets. Other formats and Evidence Pack integration remain available in existing DataFrame-backed workspaces.")
    csv = st.button("Prepare complete CSV")
    audit = st.button("Prepare revision audit")
    json_source = source.identity[1].lower().endswith((".json", ".jsonl", ".ndjson"))
    json_export = json_source and st.button("Prepare complete JSON",
                                          help="Export normalized text cells and stable source row IDs.")

    selection = (version.version_id, role, revision)
    if csv or audit or json_export:
        state.pop("disk-export-prepared", None)
        lease = download_lease()
        lease.close()
        try:
            with st.spinner("Preparing the selected revision on disk…"), TemporaryDirectory(prefix="metricverity-export-") as temp:
                path = Path(temp) / "export"
                with source.owner.reader(role, revision=revision, include_profile=False) as reader:
                    actual = reader.info.revision
                    count = reader.info.records
                    with path.open("x", encoding="utf-8-sig" if csv else "utf-8", newline="") as output:
                        if csv:
                            reader.write_csv(output)
                        elif json_export:
                            reader.write_json(output)
                        else:
                            reader.write_audit(output, {
                                "dataset_version_id": version.version_id,
                                "parent_version_id": version.parent_version_id,
                                "parent_revision": version.parent_revision,
                            })
                extension = "csv" if csv else "json" if json_export else "jsonl"
                title = f"{Path(source.identity[1]).stem}-{role.lower()}-revision-{actual}"
                if audit:
                    title += "-audit"
                link, revoke = issue(path, safe_filename(title, extension))
                lease.callback(revoke)
                state["disk-export-prepared"] = (selection, actual, count, extension, link)
        except (ValueError, OSError, sqlite3.Error, MemoryError) as error:
            st.error(str(error) if isinstance(error, ValueError) else
                     "The download could not be prepared with the available resources.")
    prepared = state.get("disk-export-prepared")
    if prepared and prepared[0] == selection:
        _, actual, count, extension, link = prepared
        st.success(f"Revision {actual} · {count:,} records")
        label = {"csv": "Download complete CSV", "json": "Download complete JSON", "jsonl": "Download revision audit"}[extension]
        if link:
            st.markdown(f"[{label}]({link})")
