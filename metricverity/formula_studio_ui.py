"""Shared Formula Studio draft controls and calculated-column history actions."""

import sqlite3

import streamlit as st

from metricverity.dataset_state import DiskSource, resolve_dataset, set_active_version
from metricverity.cleaning_ui import confirm_original_edit
from metricverity.operation_catalog import BUSINESS_RECIPES


TRANSIENT_KEYS = frozenset({
    "integration-stage", "integration-result", "integration-drafts", "integration-chart",
    "disk-formula-result", "disk-formula-column", "disk-transform-preview",
    "disk-transform-analysis", "disk-transform-approval", "disk-transform-notice", "disk-transform-saved-table", "formula-studio:evidence",
    "workspace4-captured-updated-frame", "workspace4-sql-capture", "workspace4-sql-download",
    "sql-connected-notice", "disk-scalar-name", "disk-scalar-broadcast",
})
RESULT_SUFFIXES = frozenset({
    ":result", ":analysis", ":analysis-result", ":analysis:capture", ":broadcast-open",
    ":csv-link", ":download", ":updated-table", ":notice", ":approve-broadcast", ":column-name",
})
DRAFT_PREFIXES = ("integration:", "disk-formula:", "disk-custom:")
ACTIONS = ("Validate & Preview", "View Analysis", "Add to Column", "Add to Report")


def formula_action_slots():
    return st.columns(len(ACTIONS))


def pending_controls(reason=None):
    for slot, label in zip(formula_action_slots(), ACTIONS, strict=True):
        slot.button(label, disabled=True, width="stretch", help=reason)


def clear_formula_results(state):
    job = state.pop("workspace4-sql-job", None)
    if job is not None:
        job[2].set()
    for key in tuple(state):
        if key in TRANSIENT_KEYS or key.startswith("disk-transform-updated:") or (
            key.startswith(DRAFT_PREFIXES) and key.endswith(tuple(RESULT_SUFFIXES))
        ):
            state.pop(key, None)


def formula_heading():
    with st.container(horizontal=True, wrap=False, horizontal_alignment="distribute",
                      vertical_alignment="center"):
        st.subheader("Formula Studio", width="content")
        return st.empty()


def formula_source_version(roles, scope):
    state = st.session_state
    current = state.get("active-version", "Original")
    key = f"{scope}:source-role:{current}"
    def select_version():
        if key in state and state.get("active-version", "Original") == current:
            set_active_version(state, state[key])

    return st.selectbox("Data version", roles, index=roles.index(current), key=key,
                        format_func={"Original": "Original Dataset", "Cleaned": "Working Copy"}.get,
                        on_change=select_version)


def apply_formula_mutation(role, revision, apply, *, cancel=None, destination=None):
    state = st.session_state
    captured = resolve_dataset(state, role)
    if captured is None or str(captured.data_revision) != str(revision):
        st.warning("The captured revision changed. Validate and preview again.")
        return

    def execute(target):
        current = resolve_dataset(state, role)
        if (current is None or current.version.version_id != captured.version.version_id
                or str(current.data_revision) != str(revision)):
            raise ValueError("The captured revision changed. Validate and preview again.")
        expected = revision
        if target != role:
            working = resolve_dataset(state, target)
            if (working.version.parent_version_id != captured.version.version_id
                    or str(working.version.parent_revision) != str(revision)
                    or (str(working.data_revision) != "0" if isinstance(working.raw, DiskSource)
                        else working.audit_sequence != 0)):
                raise ValueError("The Working Copy differs from the captured revision. Validate on Working Copy.")
            expected = working.data_revision
        apply(target, expected)

    if role == "Original" and destination != "Cleaned":
        confirm_original_edit(execute, cancel=cancel)
    else:
        try:
            execute(destination or role)
        except (ValueError, OSError, sqlite3.Error) as error:
            st.error(str(error) if isinstance(error, ValueError) else "The calculated change could not be applied.")
        else:
            st.rerun()


def default_category(categories):
    options = iter(categories)
    for label in options:
        if label == "Custom Analytics":
            return next((option for option in options if option != BUSINESS_RECIPES), label)
    return next(iter(categories))


def formula_category(technology, categories, *, scope, remember=None):
    state = st.session_state
    marker = f"{scope}:category-technology"
    key = f"{scope}:category:{technology}"
    first = default_category(categories)
    options = tuple(categories)
    if state.get(marker) != technology:
        state.pop(key, None)
        state[marker] = technology
        if remember is not None:
            state.setdefault("workspace_preferences", {}).pop(f"formula:{technology}:category", None)
    if remember is not None:
        return remember(st.selectbox, "Operation Category", options, f"formula:{technology}:category",
                        key=key, index=options.index(first))
    return st.selectbox("Operation Category", options, key=key, index=options.index(first))


def _history_buttons(heading, undo, redo):
    paths = {
        "undo": "M3 12h13a4 4 0 0 1 0 8h-2M3 12l5 5m-5-5 5-5",
        "redo": "M21 12H8a4 4 0 0 0 0 8h2m11-8-5 5m5-5-5-5",
        "clear": "M18 6 6 18M6 6l12 12",
    }
    styles = ""
    for action, path in paths.items():
        icon = ("%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' "
                f"stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='{path}'/%3E%3C/svg%3E")
        styles += f'.st-key-formula-heading-{action} button::before {{mask:url("data:image/svg+xml,{icon}") center / contain no-repeat;}}'
    st.html("<style>" + styles + """
      .st-key-formula-heading-actions button {
        width: 2rem; min-height: 2rem; padding: 0; position: relative;
        border: 1px solid var(--mv-border,#94a3b8);
      }
      .st-key-formula-heading-actions button p {
        position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%);
      }
      .st-key-formula-heading-actions button::before {
        content: ""; width: 1rem; height: 1rem; background: currentColor;
      }
    </style>""")
    with heading.container():
        with st.container(key="formula-heading-actions", horizontal=True, wrap=False, gap="xsmall",
                          horizontal_alignment="right"):
            back = st.button("Undo calculated column", key="formula-heading-undo",
                             disabled=not undo, help="Undo calculated column", width="content")
            forward = st.button("Redo calculated column", key="formula-heading-redo",
                                disabled=not redo, help="Redo calculated column", width="content")
            st.button("Clear", key="formula-heading-clear", width="content", help="Clear calculation previews",
                      on_click=clear_formula_results, args=(st.session_state,))
    return "Undo" if back else "Redo" if forward else None


def frame_column_history(review, heading):
    active = review.active()
    redo = review.redo_target()
    undo_column = bool(active and active[-1].calculated is not None and active[-1].reversible)
    redo_column = redo is not None and review.history[redo - 1].calculated is not None
    if action := _history_buttons(heading, undo_column, redo_column):
        if action == "Undo":
            review.undo()
        else:
            review.redo()
        clear_formula_results(st.session_state)
        st.rerun()


def disk_column_history(store, role, revision, heading, *, writable=True):
    def is_column(target):
        definition = store.transformation(target) if target else None
        return definition is not None

    redo = store.redo_revision(role, revision)
    undo_column, redo_column = writable and is_column(revision), writable and is_column(redo)
    if action := _history_buttons(heading, undo_column, redo_column):
        try:
            store.move(role, revision, action)
        except (ValueError, OSError, sqlite3.Error):
            st.warning("The revision history changed. Review the current revision and try again.")
        else:
            clear_formula_results(st.session_state)
            st.rerun()
