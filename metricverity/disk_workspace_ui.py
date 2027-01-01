"""Save, download, resume and restore disk-backed workspace snapshots."""

from contextlib import ExitStack, closing
from copy import deepcopy
from dataclasses import asdict
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

import streamlit as st

from metricverity.relationship_layout import RELATIONSHIP_LAYOUT, capture_layout
from metricverity.derived_tables import DERIVED_TABLES
from metricverity.browser_upload import BrowserUpload
from metricverity.browser_upload_ui import JS, UPLOAD_CSS, browser_upload, upload_markup
from metricverity.dataset_state import activate_disk_source
from metricverity.disk_visualization import restored_visualizations
from metricverity.disk_workspace import EXTENSION, manifest_from, open_archive, read_archive, write_archive
from metricverity.preference_state import active_preferences, save_preferences
from metricverity.workspace import MAGIC, MAX_FILE_BYTES, WorkspaceError, restore_workspace
from metricverity.workspace_download import issue
from metricverity.workspace_library import DISABLED, library_available
from metricverity.workspace_store import WorkspaceStore, _display_name
from metricverity.workspace_library_ui import workspace_action_slots

component = st.components.v2.component(
    "metricverity.portable_restore", js=JS,
    html=upload_markup("Choose a workspace file", ".mvworkspace,.mvdisk", ".mvworkspace, .mvdisk"),
    css=UPLOAD_CSS,
)
RESTORE_KEY = "chunked-workspace-restore"
ERRORS = (WorkspaceError, ValueError, TypeError, KeyError, OSError, sqlite3.Error, BadZipFile, OverflowError, RecursionError)


@st.cache_resource(scope="session", show_spinner=False, on_release=BrowserUpload.close)
def restore_upload():
    return BrowserUpload(archive=True)


@st.cache_resource(scope="session", show_spinner=False, on_release=ExitStack.close)
def download_lease(scope):
    return ExitStack()


def _restore(path, *, library_link=None):
    state = st.session_state
    with ExitStack() as stack:
        with st.spinner("Validating the archive and rebuilding the SQLite workspace…"):
            source, versions, settings = read_archive(path, stack)
            roles = ("Original", "Cleaned") if versions.working else ("Original",)
            reports = restored_visualizations(source, roles, settings.get("visualizations", []))

        def activate():
            activate_disk_source(state, source)
            state["dataset_versions"] = versions
            state[DERIVED_TABLES] = settings.get("derived_tables", {})
            state[RELATIONSHIP_LAYOUT] = settings.get("relationship_layout", {})
            state["integration-relationships"] = settings.get("relationships", {})
            state["integration-dismissed-suggestions"] = {
                identity: set(map(tuple, pairs)) for identity, pairs in settings.get("dismissed_relationships", {}).items()
            }
            state["disk-visualization-reports"] = {source.identity: reports}
            state.setdefault("saved-report-configurations", {})[source.identity] = settings.get("business_report_configurations", ())
            drafts = state.setdefault("report-drafts", {})
            drafts.pop(source.identity, None)
            if "report_draft" in settings:
                drafts[source.identity] = settings["report_draft"]
            if "automation" in settings:
                state.setdefault("automation-workspaces", {})[source.identity] = settings["automation"]
            else:
                state.get("automation-workspaces", {}).pop(source.identity, None)
            state.setdefault("benchmark-history", {})[source.identity] = settings.get("benchmarks", [])
            state.setdefault("benchmark-current", {}).pop(source.identity, None)
            role = settings["role"]
            state["active-version"] = role
            state["version-mappings"] = settings["mappings"]
            if role in settings["mappings"]:
                state["confirmed_mapping"] = settings["mappings"][role]
                state["mapping_version"] = role
            for version, policy in settings["policies"].items():
                state[f"disk-policy:{source.identity[0]}:{version}"] = policy
            save_preferences(settings["display"])
            state["workspace-page"] = "Dataset profile"
            state["workspace_notice"] = "Disk-backed workspace restored."
            for key in ("source-dialog", "disk-restore-open", "disk-download-link"):
                state.pop(key, None)

        browser_upload().adopt(source, stack, activate)
        state[DISK_BASELINE] = deepcopy(_disk_workspace_content(source))
        state[DISK_LINK] = (source.owner, *library_link) if library_link else None
        state.pop("disk-workspace:name", None)
    restore_upload().reset()
    st.rerun()


def _confirm_replace(key):
    return not st.session_state.get("loaded-dataset") or st.checkbox(
        "Replace my active workspace with this file", key=key
    )


def disk_restore_controls():
    upload = restore_upload()
    packet = st.session_state.get(RESTORE_KEY, {}).get("packet")
    if isinstance(packet, dict) and packet:
        upload.accept(packet)
    if upload.source_path is None:
        component(key=RESTORE_KEY, data=upload.snapshot(), on_packet_change=lambda: None)
        return
    from metricverity.workspace_ui import active_work_is_dirty

    if st.session_state.get("loaded-dataset") and active_work_is_dirty(st.session_state):
        st.warning("Restoring this file replaces your unsaved changes.")
    st.success(f"Received {upload.size:,} bytes")
    confirmed = _confirm_replace(f"disk-restore-confirm:{upload.token}")
    if st.button("Restore Workspace", disabled=not confirmed, width="stretch"):
        try:
            with upload.source_path.open("rb") as archive:
                legacy = archive.read(len(MAGIC) + 1) == MAGIC + b"\n"
                if legacy:
                    archive.seek(0)
                    st.session_state.pending_workspace = restore_workspace(archive.read(MAX_FILE_BYTES + 1))
            if legacy:
                upload.reset()
                st.session_state.pop("source-dialog", None)
                st.rerun()
            _restore(upload.source_path)
        except ERRORS:
            upload.reset()
            st.error("The workspace file could not be restored. Your active workspace is unchanged.")
            component(key=RESTORE_KEY, data=upload.snapshot(), on_packet_change=lambda: None)


def _root():
    return WorkspaceStore.from_environment(local_single_user=True).root


def _settings(source):
    state = st.session_state
    role = state.get("active-version", "Original")
    mappings = dict(state.get("version-mappings", {}))
    if "confirmed_mapping" in state:
        mappings[role] = dict(state["confirmed_mapping"])
    reports = state.get("disk-visualization-reports", {}).get(source.identity, {})
    configs = state.get("saved-report-configurations", {}).get(source.identity, ())
    draft = state.get("report-drafts", {}).get(source.identity)
    automation = state.get("automation-workspaces", {}).get(source.identity)
    benchmarks = state.get("benchmark-history", {}).get(source.identity, [])
    history = state.get(DERIVED_TABLES, {})
    layout = capture_layout(state, source.owner.references)
    return {
        **({"derived_tables": dict(history)} if history else {}),
        **({"relationship_layout": layout} if layout else {}),
        **({"benchmarks": benchmarks} if benchmarks else {}),
        **({"report_draft": draft} if draft else {}),
        **({"automation": automation} if automation else {}),
        **({"business_report_configurations": [asdict(config) for config in configs]} if configs else {}),
        **({"visualizations": [spec.portable() for spec in reports.values()]} if reports else {}),
        **({"relationships": {key: link for key, link in state.get("integration-relationships", {}).items()
                                if key in source.owner.references}} if source.owner.references else {}),
        "dismissed_relationships": {
            key: sorted(pairs) for key, pairs in state.get("integration-dismissed-suggestions", {}).items()
            if key in source.owner.references and pairs
        },
        "role": role, "display": active_preferences(), "mappings": mappings,
        "policies": {version: state[key] for version in ("Original", "Cleaned")
                     if (key := f"disk-policy:{source.identity[0]}:{version}") in state},
    }


DISK_BASELINE = "disk-workspace-saved-content"
DISK_LINK = "disk-workspace-linked-entry"


def _disk_workspace_content(source, settings=None):
    versions = st.session_state["dataset_versions"]
    with closing(sqlite3.connect(source.owner.versions.path)) as db:
        db.execute("BEGIN")
        heads = tuple(db.execute("SELECT role,head FROM version_heads ORDER BY role"))
        revision, = db.execute("SELECT coalesce(max(id),0) FROM version_revisions").fetchone()
        navigation, = db.execute("SELECT coalesce(max(id),0) FROM version_navigation").fetchone()
    from metricverity.workspace_changes import report_draft_content
    from metricverity.automation_config import blank_state

    comparison = dict(_settings(source) if settings is None else settings)
    draft = comparison.pop("report_draft", None)
    configs = st.session_state.get("saved-report-configurations", {}).get(source.identity, ())
    comparison["report_selection"] = report_draft_content(draft, source.identity[1], configs)
    comparison.setdefault("automation", blank_state())
    return (
        source.identity, versions.original, versions.working, heads, revision, navigation,
        comparison,
        tuple(ref.identity for ref in source.owner.references.values()),
        tuple(sorted((key, receipt.sha256) for key, receipt in source.owner.evidence.receipts.items())),
    )


def disk_workspace_is_dirty(source):
    saved = st.session_state.get(DISK_BASELINE)
    return saved is None or saved != _disk_workspace_content(source)


def _prepare_download(path, name):
    lease = download_lease("workspace-archive")
    lease.close()
    link, revoke = issue(path, name)
    if link:
        lease.callback(revoke)
    st.session_state["disk-download-link"] = link


def _archive_workspace(source, name, *, save=False, include_reports=True, include_automation=True):
    state = st.session_state
    name = _display_name(name)
    store = WorkspaceStore.from_environment(local_single_user=True) if save and library_available() else None
    if save and store is None:
        raise WorkspaceError(DISABLED)
    with TemporaryDirectory(prefix=".disk-workspace-", dir=store.root if store else None) as local_dir:
        path = Path(local_dir) / "snapshot"
        path.touch(mode=0o600)
        with st.spinner("Streaming source and revision history to the archive…"):
            settings = _settings(source)
            snapshot = deepcopy(_disk_workspace_content(source, settings)) if save else None
            if not include_reports:
                for key in ("business_report_configurations", "report_draft", "visualizations", "benchmarks"):
                    settings.pop(key, None)
            if not include_automation:
                settings.pop("automation", None)
            write_archive(path, source, state["dataset_versions"], settings, name,
                          include_reports=include_reports)
        if not save:
            _prepare_download(path, f"{name}.{EXTENSION}")
            return
        linked = state.get(DISK_LINK)
        expected = (linked[1], linked[3]) if linked and linked[0] is source.owner and linked[2] == name else None
        with path.open("rb") as saved:
            os.fsync(saved.fileno())
        target, modified = store.publish_disk_snapshot(path, linked=expected)
        state[DISK_LINK] = source.owner, target, name, modified
        state[DISK_BASELINE] = snapshot


def disk_workspace_management(source=None, *, show_library=True):
    state = st.session_state
    local = library_available()
    if show_library and local:
        _library()
    if source is None:
        if link := state.get("disk-download-link"):
            st.markdown(f"[Download .mvdisk file]({link})")
        return
    linked = state.get(DISK_LINK)
    default = linked[2] if linked and linked[0] is source.owner else Path(source.identity[1]).stem
    name = st.text_input("Workspace Name", value=default[:120], max_chars=120, key="disk-workspace:name")
    st.caption("Dataset, revision history, mappings and connected-table provenance are required in disk archives.")
    include_reports = st.checkbox("Saved Reports & Evidence", value=True, key="disk-workspace:include-reports")
    include_automation = st.checkbox("Workflows & Run History", value=True, key="disk-workspace:include-automation")
    if include_automation and not include_reports:
        automation = state.get("automation-workspaces", {}).get(source.identity, {})
        if any(config["report"] for config in automation.get("configs", ())):
            include_reports = True
            st.caption("Saved Reports & Evidence is included because a saved workflow needs it.")
    dirty = disk_workspace_is_dirty(source)
    if local:
        st.caption("SQLite archive format: .mvdisk. Archives are unencrypted and may contain confidential data.")
        st.caption("Unsaved changes" if dirty else "All changes saved")
    else:
        st.caption("SQLite archive format: .mvdisk")
    save_slot, download_slot, new_slot = workspace_action_slots(local)
    save = save_slot is not None and save_slot.button("Save Workspace", type="primary", width="stretch")
    download = download_slot.button("Download Workspace", width="stretch")
    if new_slot.button("New Workspace", key="disk-workspace:new", width="stretch"):
        if dirty:
            state["disk-workspace:confirm-new"] = True
            state.pop("disk-download-link", None)
        else:
            state.pending_workspace = None
            st.rerun()
    resetting = state.get("disk-workspace:confirm-new", False)
    save_and_continue = False
    if resetting:
        st.warning("Starting a new workspace replaces your active work.")
        save_and_continue = local and st.button("Save Workspace & Continue")
        download |= st.button("Download Workspace First")
        if st.button("Continue Without Saving", key="disk-workspace:discard"):
            state.pending_workspace = None
            st.rerun()
        if st.button("Cancel", key="disk-workspace:cancel"):
            state.pop("disk-workspace:confirm-new", None)
            state.pop("disk-download-link", None)
            st.rerun()
    if save or save_and_continue or download:
        try:
            if save or save_and_continue:
                _archive_workspace(source, name, save=True)
                if save_and_continue:
                    state.pending_workspace = None
                else:
                    state["disk-workspace:notice"] = "Disk workspace saved."
                st.rerun()
            state.pop("disk-download-link", None)
            _archive_workspace(source, name, include_reports=include_reports, include_automation=include_automation)
        except ERRORS as error:
            st.error(str(error) if isinstance(error, (ValueError, WorkspaceError)) else "The disk workspace could not be saved.")
    if notice := state.pop("disk-workspace:notice", None):
        st.success(notice)
    if (link := state.get("disk-download-link")) is not None:
        if link:
            st.markdown(f"[Download .mvdisk file]({link})")
        if resetting and st.button("Start New Workspace After Download", help="Confirm after checking your browser download."):
            state.pending_workspace = None
            st.rerun()


def _library():
    st.subheader("Saved disk workspaces")
    try:
        entries = {}
        for path in _root().glob(f"*.{EXTENSION}"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                with open_archive(path) as archive:
                    entries[path] = _display_name(manifest_from(archive)["name"])
            except ERRORS:
                continue
        if not entries:
            st.caption("No disk workspaces have been saved.")
            return
        path = st.selectbox("Saved disk workspace", sorted(entries), format_func=lambda key: entries[key])
        confirmed = _confirm_replace(f"disk-resume-confirm:{path.stem}")
        if st.button("Resume disk workspace", disabled=not confirmed):
            _restore(path, library_link=(path, entries[path], path.stat().st_mtime_ns))
        if st.button("Prepare saved disk workspace download"):
            _prepare_download(path, f"{entries[path]}.{EXTENSION}")
    except ERRORS:
        st.error("The saved disk workspace could not be opened. Your active workspace is unchanged.")
