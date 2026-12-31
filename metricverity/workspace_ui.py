"""Explicit, validated transfers of the active workspace."""

from datetime import datetime, timezone

import streamlit as st

from metricverity.relationship_layout import RELATIONSHIP_LAYOUT, capture_layout
from metricverity.derived_tables import DERIVED_TABLES
from metricverity.relationship_analysis import relationship_links
from metricverity.dataset_state import DiskSource, resolve_dataset
from metricverity.preference_state import active_preferences, save_preferences
from metricverity.automation import effective_mapping
from metricverity.automation_config import dataset_key, label
from metricverity.automation_recipes import analytics_spec
from metricverity.report_exports import safe_filename

from metricverity.review import Review
from metricverity.reports import DatasetRevision
from metricverity.staged_workspace import sync_stage
from metricverity.workspace import (
    EXTENSION, FIXED_PREFERENCES, MAX_FILE_MIB, Workspace, WorkspaceError, restore_workspace, save_workspace,
)
from metricverity.workspace_changes import has_unsaved_changes, mark_saved
from metricverity.workspace_store import WorkspaceStorageError
from metricverity.workspace_library import DISABLED, library_available, library_operation
from metricverity.workspace_library_ui import LINK, PENDING_LINK, SAVE_NAME, save_active, save_workspace_action, saved_workspaces, workspace_action_slots


def workspace_choice(widget, label, options, preference, *, key, index=0, **kwargs):
    """Remember supported selections even when Streamlit removes a hidden widget."""
    state = st.session_state
    settings = state.setdefault("workspace_preferences", {})
    if key not in state and preference in settings:
        saved = settings[preference]
        if saved in options or (saved is None and index is None):
            state[key] = saved
    selected = widget(label, options, key=key, index=index, **kwargs)
    if preference not in settings:
        state.setdefault("workspace-choice-defaults", {})[preference] = selected
    settings[preference] = selected
    return selected


def data_version(preference, key):
    versions = FIXED_PREFERENCES[preference] if "cleaning_review" in st.session_state else ("Original",)
    active = st.session_state.get("active-version")
    default = active if active in versions else versions[0]
    return workspace_choice(st.radio, "Data version", versions, preference, horizontal=True, key=key,
                            index=versions.index(default))


def apply_pending_workspace():
    state = st.session_state
    if "pending_workspace" not in state:
        return
    workspace = state.pending_workspace
    saved_link = state.get(PENDING_LINK)
    if saved_link is not None and not library_available():
        state.pop("pending_workspace", None)
        state.pop(PENDING_LINK, None)
        st.warning(DISABLED)
        return
    sync_stage()
    previous_preferences = active_preferences()
    state.clear()
    if workspace is None or workspace.display_preferences is None:
        save_preferences(previous_preferences)
    if workspace is None:
        state["import-mode"] = "Upload File"
        state["loaded-dataset"] = None
        state["workspace-page"] = "upload"
        state["workspace_notice"] = "Started a new workspace. Choose a data source to begin."
        return
    identity = workspace.source.identity
    raw = workspace.versions.raw.frame() if workspace.versions is not None else workspace.raw
    state.update({
        "restored_workspace": (workspace.source, raw),
        "loaded-dataset": (workspace.source, raw),
        "import-mode": "Restore Workspace",
        "active_dataset": identity,
        "report_collections": {identity: workspace.reports},
        "saved-report-configurations": {identity: workspace.saved_reports} if workspace.saved_reports else {},
        "submitted_analyst_question": workspace.question,
        "workspace_preferences": workspace.preferences,
        "workspace-page": workspace.page,
        "active-version": workspace.active_version,
        "workspace_notice": "Workspace restored.",
    })
    if workspace.version_mappings:
        state["version-mappings"] = dict(workspace.version_mappings)
    if workspace.versions is not None:
        state["dataset_versions"] = workspace.versions
    if saved_link is not None:
        state[LINK] = saved_link
    if workspace.display_preferences is not None:
        save_preferences(workspace.display_preferences)
    if workspace.benchmarks is not None:
        state["benchmark-history"] = {identity: workspace.benchmarks}
    if workspace.working_copy:
        state["cleaning_review"] = workspace.review
    if workspace.name:
        state["portable-workspace-name"] = workspace.name
    if workspace.automation is not None:
        state["automation-workspaces"] = {identity: workspace.automation}
    if workspace.calculations:
        state["saved-calculation-recipes"] = workspace.calculations
    if workspace.references:
        state["integration-references"] = {source.identity[1:]: (source, raw) for source, raw in workspace.references}
    state[DERIVED_TABLES] = workspace.derived_tables or {}
    state[RELATIONSHIP_LAYOUT] = workspace.relationship_layout or {}
    if workspace.relationships:
        bindings = state["integration-relationships"] = {}
        for link in workspace.relationships:
            key = workspace.references[link["reference"]][0].identity[1:]
            bindings.setdefault(key, []).append(
                (link["left"], link["right"], link["cardinality"], (link["version"], link["revision"]))
            )
    if workspace.dismissed_relationships:
        dismissed = state["integration-dismissed-suggestions"] = {}
        for index, left, right in workspace.dismissed_relationships:
            key = workspace.references[index][0].identity[1:]
            dismissed.setdefault(key, set()).add((left, right))
    if workspace.report_draft is not None:
        state["report-drafts"] = {identity: workspace.report_draft}
    if workspace.live_analytics:
        slots, dashboard = workspace.live_analytics
        state["analytics-results"] = slots
        if dashboard is not None:
            state["analytics-dashboard"] = dashboard
    if workspace.objective is not None:
        state["business-question"] = workspace.objective
    if workspace.mapping is not None:
        state.confirmed_mapping = workspace.mapping
        version = workspace.preferences.get("mapping-version")
        if version is not None:
            state["mapping_version"] = version
    if workspace.objective_generated:
        version = state["active-version"]
        revision = DatasetRevision.from_state(state, workspace.review, workspace.mapping or {})
        state["insights-replay"] = ((identity, version, revision.token(version, True)), workspace.objective)

    name = workspace.name or "Restored workspace"
    mark_saved(state, capture_workspace(state, workspace.source, raw, workspace.page, name, CONTENTS))


DATA, AUDIT, MODEL, ANALYTICS, INSIGHTS, REPORTS, AUTOMATION = CONTENTS = (
    "Dataset & Versions", "Cleaning Decisions & Audit", "Calculations & Relationships",
    "KPIs, Visualizations & Dashboards", "Business Insights", "Saved Reports & Evidence",
    "Automation Configuration",
)
REQUIRES = {
    AUDIT: (DATA,), MODEL: (DATA, AUDIT), ANALYTICS: (DATA, AUDIT, MODEL),
    INSIGHTS: (DATA, AUDIT, MODEL), REPORTS: (DATA, AUDIT, MODEL, ANALYTICS, INSIGHTS),
    AUTOMATION: (DATA, AUDIT, MODEL, ANALYTICS, INSIGHTS, REPORTS),
}


def included_contents(selected, review=None):
    """Include the review ledger whenever the requested data depends on it."""
    contents = set(selected).union(*(REQUIRES.get(item, ()) for item in selected))
    if DATA in contents and review and (review.history or review.policy):
        contents.add(AUDIT)
        if review.policy or any(batch.calculated for batch in review.history):
            contents.add(MODEL)
    return contents


def capture_workspace(state, source, raw, page, name, selected):
    versions = state.get("dataset_versions")
    contents = included_contents(selected, state.get("cleaning_review"))
    if versions:
        contents = included_contents(contents, versions.original_review)
    if DATA not in contents:
        raise WorkspaceError("Include Dataset & Versions to create a restorable workspace.")
    if not label(name, 120):
        raise WorkspaceError("Enter a workspace name of up to 120 characters.")
    identity = source.identity
    preferences = dict(state.get("workspace_preferences", {}))
    version = state.get("active-version", "Original")
    preferences["active-version"] = version
    preferences.pop("mapping-version", None)
    if AUDIT not in contents:
        preferences = {"active-version": version}
    if state.get("mapping_version") is not None:
        preferences["mapping-version"] = state["mapping_version"]
    review = state.get("cleaning_review") if AUDIT in contents else None
    working_copy = "cleaning_review" in state
    if review is None:
        review = Review(dataset=repr(identity))
    mapping = state.get("confirmed_mapping")
    objective = state.get("business-question") if INSIGHTS in contents else None
    revision = DatasetRevision.from_state(state, review, mapping or {})
    context = (identity, version, revision.token(version, True))
    cached = state.get("insights-result")
    generated = bool(cached and cached[:2] == (context, objective))
    generated |= bool(objective and state.get("insights-replay") == (context, objective))
    analytics = None
    if ANALYTICS in contents:
        columns = [*raw.columns, *review.calculated_columns()] if version == "Cleaned" else raw.columns
        if versions and state.get("loaded-dataset"):
            columns = resolve_dataset(state, version).frame.columns
        analytical = DatasetRevision.from_state(state, review, effective_mapping(columns, mapping or {}))
        analytics = analytics_spec(state, version, current=(identity, version, analytical.token(version, True)))
        if not analytics["slots"] and analytics["dashboard"] is None:
            analytics = None
    inactive_mappings = {}
    for role, bindings in state.get("version-mappings", {}).items():
        if role != version:
            headers = resolve_dataset(state, role).frame.columns
            if all(column in headers for column in bindings.values()):
                inactive_mappings[role] = dict(bindings)
    references = state.get("integration-references", {}) if MODEL in contents else {}
    bindings = state.get("integration-relationships", {})
    relationships = []
    for index, reference in enumerate(references):
        for left, right, cardinality, (version_id, revision) in relationship_links(bindings.get(reference)):
            relationships.append({"reference": index, "left": left, "right": right,
                                  "cardinality": getattr(cardinality, "cardinality", cardinality),
                                  "version": version_id, "revision": revision})
    return Workspace(
        source, state["dataset_versions"].raw.frame() if state.get("dataset_versions") else raw, review, mapping,
        state.get("report_collections", {}).get(identity, {}) if REPORTS in contents else {},
        page, preferences, state.get("submitted_analyst_question") if INSIGHTS in contents else None,
        objective, bool(objective and generated),
        state.get("saved-report-configurations", {}).get(identity, ()) if REPORTS in contents else (),
        name=name, working_copy=working_copy,
        automation=state.get("automation-workspaces", {}).get(identity) if AUTOMATION in contents else None,
        calculations=state.get("saved-calculation-recipes") if MODEL in contents else None,
        analytics=analytics, references=tuple(references.values()),
        relationships=tuple(relationships),
        derived_tables=dict(state.get(DERIVED_TABLES, {})) if MODEL in contents else None,
        relationship_layout=capture_layout(state, (ref.identity[2] for ref, _ in references.values()))
        if MODEL in contents else None,
        dismissed_relationships=tuple(
            (index, left, right) for index, reference in enumerate(references)
            for left, right in sorted(state.get("integration-dismissed-suggestions", {}).get(reference, ()))
        ),
        report_draft=state.get("report-drafts", {}).get(identity) if REPORTS in contents else None,
        display_preferences=state.get("display-preferences"),
        benchmarks=state.get("benchmark-history", {}).get(identity) if REPORTS in contents else None,
        versions=state.get("dataset_versions"),
        version_mappings=inactive_mappings or None,
    )


def active_work_is_dirty(state):
    loaded = state.get("loaded-dataset")
    if not loaded:
        return False
    if isinstance(loaded[0], DiskSource):
        from metricverity.disk_workspace_ui import disk_workspace_is_dirty

        return disk_workspace_is_dirty(loaded[0])
    current = capture_workspace(state, *loaded, "upload", "Active workspace", CONTENTS)
    return has_unsaved_changes(state, current)


def restore_controls(key):
    state = st.session_state
    upload = st.file_uploader("Choose a workspace file", type=[EXTENSION], max_upload_size=MAX_FILE_MIB,
                              key=f"{key}:workspace-file")
    st.caption(f".{EXTENSION} · up to {MAX_FILE_MIB} MiB")
    active = state.get("loaded-dataset") is not None or any(state.get("report_collections", {}).values())
    replace = upload is not None and active
    if replace and active_work_is_dirty(state):
        st.warning("Restoring this file replaces your unsaved changes.")
    confirmed = not replace or st.checkbox("Replace my active workspace with this file",
                                           key=f"{key}:replace:{upload.file_id}")
    if st.button("Restore Workspace", disabled=upload is None or not confirmed, width="stretch",
                 key=f"{key}:restore"):
        try:
            workspace = restore_workspace(upload.getvalue())
        except WorkspaceError as error:
            st.error(str(error))
        else:
            state.pending_workspace = workspace
            st.rerun()


def workspace_management(source, raw, page):
    state = st.session_state
    capture = (lambda name: capture_workspace(state, source, raw, page, name, CONTENTS)) if source else None
    current = capture("Active workspace") if capture else None
    entries = saved_workspaces(source, current)
    st.divider()
    persistent = entries is not None
    if persistent:
        st.caption("Portable workspace files may contain confidential source records and analytical evidence. "
                   "The file uses an integrity checksum and is unencrypted. Store and share it carefully.")
    identity = source.identity if source else None
    default = state.get("portable-workspace-name") or (identity[1].rsplit(".", 1)[0] if identity else "")
    selective = persistent and st.checkbox("Export selected workspace contents", key="portable:selective")
    portable = not persistent or selective
    name = state.get(SAVE_NAME, "").strip() or default
    selected = set(CONTENTS)
    if portable:
        if not persistent:
            name = st.text_input("Workspace Name", value=default[:120], max_chars=120, disabled=source is None,
                                 key=f"portable:name:{dataset_key(identity)}").strip()
        st.markdown("**Workspace Contents**")
        selected = set()
        for index in range(0, len(CONTENTS), 2):
            for column, option in zip(st.columns(2), CONTENTS[index:index + 2]):
                if column.checkbox(option, value=True, disabled=source is None, key=f"portable:content:{option}"):
                    selected.add(option)
        versions = state.get("dataset_versions")
        contents = included_contents(selected, state.get("cleaning_review"))
        if versions:
            contents = included_contents(contents, versions.original_review)
        additional = contents - selected
        if additional:
            st.info("Required dependencies included automatically. " +
                    ", ".join(item for item in CONTENTS if item in additional) + ".")
        if source and DATA not in contents:
            st.warning("Include Dataset & Versions to create a restorable workspace.")
        if source and state.get("analytics-dashboard") and any(
                component.context[1] != state.get("active-version", "Original")
                for component in state["analytics-dashboard"].components):
            st.info("Save dashboard snapshots in Analytics to retain previously captured versions.")
        st.caption("Generated automation download files are available in the running session. "
                   "Portable files retain run details and artifact references.")
    valid_selection = source is not None and DATA in included_contents(selected)
    signature = identity, name, frozenset(selected)
    st.caption("DataFrame archive format: .mvworkspace")
    save_slot, download_slot, new_slot = workspace_action_slots(persistent)
    if save_slot is not None:
        save_workspace_action(save_slot, capture, entries)
    requested = download_slot.button("Download Workspace", disabled=not valid_selection, width="stretch")
    dirty = has_unsaved_changes(state, current, catalog=entries)
    if new_slot.button("New Workspace", width="stretch", disabled=source is None):
        if dirty:
            state["confirm_workspace_reset"] = True
        else:
            state.pending_workspace = None
            st.rerun()

    if state.get("confirm_workspace_reset"):
        st.warning("Starting a new workspace replaces your active work.")
        clicked = state.pop("reset-download-clicked", None)
        if persistent:
            save = st.button("Save Workspace & Continue")
            backup = st.button("Save, Download & Continue")
            if save or backup:
                try:
                    saved = save_active(state.get(SAVE_NAME, "").strip(), capture, entries)
                    if backup:
                        state["reset-download-entry"] = saved
                    else:
                        state.pending_workspace = None
                    st.rerun()
                except (WorkspaceStorageError, WorkspaceError, ValueError) as error:
                    st.error(str(error))
            handoff = state.get("reset-download-entry")
            if handoff and handoff == state.get(LINK) and not dirty:
                try:
                    payload = library_operation("download", handoff.workspace_id, expected_revision=handoff.revision)
                    st.download_button("Download & Continue", payload, safe_filename(handoff.name.lower(), EXTENSION),
                                       on_click=state.__setitem__, args=("reset-download-clicked", handoff))
                    if clicked == handoff:
                        state.pending_workspace = None
                        st.rerun()
                except WorkspaceStorageError as error:
                    st.error(str(error))
        else:
            requested |= st.button("Download Workspace First", disabled=not valid_selection)
        if st.button("Continue Without Saving"):
            state.pending_workspace = None
            st.rerun()
        if st.button("Cancel", key="portable:cancel-reset"):
            for key in ("confirm_workspace_reset", "portable-download", "reset-download-entry", "reset-download-clicked"):
                state.pop(key, None)
            st.rerun()

    if requested and source is not None:
        state.pop("portable-download", None)
        state.pop("portable-handoff", None)
        try:
            workspace = capture_workspace(state, source, raw, page, name, selected)
            encoded = save_workspace(workspace)
            restore_workspace(encoded)
        except (WorkspaceError, ValueError, TypeError, ArithmeticError) as error:
            st.error(str(error))
        else:
            state["portable-workspace-name"] = name
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            filename = safe_filename(f"{name[:70]}_{stamp}", EXTENSION)
            from metricverity.workspace_download import local_streaming
            if local_streaming():
                state["portable-download"] = (signature, encoded, filename)
            else:
                from metricverity.hosted_download import prepare_bytes
                try:
                    prepare_bytes(encoded, filename)
                except OSError:
                    st.error("The workspace download could not be prepared.")
                else:
                    state["portable-download"] = (signature, None, filename)
    prepared = state.get("portable-download")
    if prepared and prepared[0] == signature:
        _, encoded, filename = prepared
        resetting = state.get("confirm_workspace_reset", False)
        if encoded is not None:
            st.download_button("Download .mvworkspace file", encoded, filename, "application/octet-stream",
                               on_click=state.__setitem__ if resetting else "ignore",
                               args=("portable-handoff", filename) if resetting else (),
                               type="primary", width="stretch")
        if resetting and (encoded is None or state.get("portable-handoff") == filename) and st.button(
                "Start New Workspace After Download", help="Confirm after checking your browser download."):
            state.pending_workspace = None
            st.rerun()
