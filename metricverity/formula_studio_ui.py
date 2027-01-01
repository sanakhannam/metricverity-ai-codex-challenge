"""Shared Formula Studio draft controls and calculated-column history actions."""

import sqlite3

import streamlit as st

from metricverity.dataset_state import DiskSource, resolve_dataset
from metricverity.dataset_viewer import value_dropdown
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


def retained_row_id(value):
    if isinstance(value, str) and 1 <= len(value) <= 19 and value.isascii() and value.isdecimal():
        number = int(value)
        if 1 <= number <= 2**63 - 1:
            return number
    return None


def retained_row_dropdown(key, lookup):
    placeholder = "Choose a retained source row"
    choices = lookup(limit=26)
    if len(choices) < 26:
        return st.selectbox("Source Row ID", choices, index=None, key=key, placeholder=placeholder)

    state = st.session_state.get(key, {})
    current = retained_row_id(state.get("value"))
    if current is not None and not lookup(exact=current):
        current = None
    request = state.get("request")
    response = None
    if isinstance(request, dict) and isinstance(request.get("id"), str):
        query = retained_row_id(request.get("search"))
        matches = lookup(exact=query) if query is not None else ()
        response = {"id": request["id"], "values": list(map(str, matches)), "more": False}
    value_dropdown(key=key, data={
        "label": "Source Row ID", "placeholder": placeholder, "maxLength": 19,
        "initial": list(map(str, choices[:25])), "initialMore": False,
        "value": str(current) if current is not None else None, "response": response,
        "emptyMessage": "No retained row matches this Source Row ID.",
    }, on_request_change=lambda: None, on_value_change=lambda: None)
    return current


def scalar_scope(source, role, revision, key):
    """Select one scalar application scope and, when needed, a retained source row."""
    state = st.session_state
    single_key, all_key = f"{key}:scalar-single", f"{key}:scalar-all"

    def choose(selected, other):
        if state[selected]:
            state[other] = False

    first, second = st.columns(2)
    single = first.checkbox("Only a single row", key=single_key, on_change=choose, args=(single_key, all_key))
    every = second.checkbox("Every retained row", key=all_key, on_change=choose, args=(all_key, single_key))
    if not single:
        return every, None
    row_key = f"{key}:scalar-row:{role}:{revision}"
    if isinstance(source, DiskSource):
        with source.owner.reader(role, revision=int(revision), include_profile=False) as reader:
            row = retained_row_dropdown(row_key, reader.source_row_ids)
    else:
        index = resolve_dataset(state, role).frame.index

        def lookup(*, limit=25, exact=None):
            return tuple(map(int, index[:limit])) if exact is None else ((exact,) if exact in index else ())

        row = retained_row_dropdown(row_key, lookup)
    return row is not None, row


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
        ) or any(marker in key for marker in (":scalar-single", ":scalar-all", ":scalar-search", ":scalar-row:")):
            state.pop(key, None)


def formula_heading():
    with st.container(horizontal=True, wrap=False, horizontal_alignment="distribute",
                      vertical_alignment="center"):
        st.subheader("Formula Studio", width="content")
        return st.empty()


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
    st.html("""<style>
      .st-key-formula-heading-actions button { width: 4.5rem; min-height: 2rem; justify-content: center; }
    </style>""")
    with heading.container():
        with st.container(key="formula-heading-actions", horizontal=True, wrap=False, gap="xsmall",
                          horizontal_alignment="right"):
            back = st.button("Undo", key="formula-heading-undo",
                             disabled=not undo, help="Undo calculated column", width="content")
            forward = st.button("Redo", key="formula-heading-redo",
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


def disk_column_history(store, role, revision, heading):
    def is_column(target):
        definition = store.transformation(target) if target else None
        return definition is not None

    redo = store.redo_revision(role, revision)
    undo_column, redo_column = is_column(revision), is_column(redo)
    if action := _history_buttons(heading, undo_column, redo_column):
        try:
            store.move(role, revision, action)
        except (ValueError, OSError, sqlite3.Error):
            st.warning("The revision history changed. Review the current revision and try again.")
        else:
            clear_formula_results(st.session_state)
            st.rerun()
