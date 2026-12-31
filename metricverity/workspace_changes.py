"""Compare supported workspace content without serializing dataset rows."""

from copy import deepcopy
from dataclasses import replace

from metricverity.automation_config import blank_state
from metricverity.preferences import DEFAULTS
from metricverity.reports import StoredReportFile
from metricverity.workspace_library import library_operation
from metricverity.workspace_store import WorkspaceStorageError

BASELINE = "workspace-saved-content"


def report_content(reports):
    """Compare immutable evidence descriptions without copying their resource owners."""
    return {
        key: (
            replace(report, files=()),
            tuple((file.name, file.mime, file.size,
                   file.path if isinstance(file, StoredReportFile) else file.content)
                  for file in report.files),
        )
        for key, report in reports.items()
    }



def report_draft_content(draft, filename, library):
    saved = library[-1] if library else None
    draft = draft or {}
    default_title = saved.title if saved else f"{filename} report"
    title = draft.get("title") or default_title
    author = draft.get("author", saved.author if saved else "")
    # Compare effective receipt membership, excluding legacy section order and
    # fields inserted on first render without an edit.
    removed = set(draft.get("removed_components", ()))
    unchecked = set(draft.get("unchecked_components", ())) - removed
    legacy_selection = tuple(draft.get("selection", ())) if "unchecked_components" not in draft else ()
    return title, author, tuple(sorted(removed)), tuple(sorted(unchecked)), legacy_selection

def supported_content(state, workspace):
    defaults = state.get("workspace-choice-defaults", {})
    choices = {key: value for key, value in workspace.preferences.items()
               if key not in defaults or value != defaults[key]}
    draft = report_draft_content(workspace.report_draft, workspace.source.identity[1],
                                 workspace.saved_reports)
    versions = workspace.versions
    return (
        workspace.source.identity,
        (versions.original, versions.working, versions.migrated_from_v1) if versions else None,
        workspace.version_mappings or {},
        (versions.original_review.history, versions.original_review.policy, versions.fork_sequence) if versions else None,
        workspace.working_copy, workspace.review.history, workspace.review.policy,
        workspace.active_version, workspace.mapping or {}, choices,
        workspace.question, workspace.objective, workspace.objective_generated,
        workspace.calculations or {}, workspace.analytics, report_content(workspace.reports), workspace.saved_reports,
        draft, workspace.automation or blank_state(),
        tuple(source.identity for source, _ in workspace.references), workspace.relationships, workspace.dismissed_relationships,
        workspace.derived_tables or {}, workspace.relationship_layout or {},
        workspace.display_preferences or DEFAULTS, workspace.benchmarks or [],
    )


def mark_saved(state, workspace):
    state[BASELINE] = deepcopy(supported_content(state, workspace))


def has_unsaved_changes(state, workspace, *, catalog=None):
    if workspace is None:
        return False
    if state.get(BASELINE) != supported_content(state, workspace):
        return True
    linked = state.get("saved-workspace-link")
    if linked is None:
        return False
    if catalog is None:
        try:
            catalog, _ = library_operation("list")
        except WorkspaceStorageError:
            return True
    return not any(entry.workspace_id == linked.workspace_id and
                   entry.revision == linked.revision for entry in catalog)
