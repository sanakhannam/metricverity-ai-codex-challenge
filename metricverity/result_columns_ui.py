"""Shared approval and revision application for captured scalar and source-aligned results."""

import json
import sqlite3
from hashlib import sha256
from tempfile import TemporaryFile

import streamlit as st

from metricverity.aligned_columns import aligned_payload
from metricverity.calculated_columns import Calculation, column_name_error_for
from metricverity.formula_studio_ui import apply_formula_mutation, scalar_scope
from metricverity.dataset_state import DiskSource, resolve_dataset
from metricverity.dataset_viewer import dataset_viewer
from metricverity.sql_scalar import captured_scalar


def updated_frame_preview(scope):
    state = st.session_state
    saved = state.get("workspace4-captured-updated-frame")
    if not saved or saved[0] != scope:
        return
    _, destination, revision = saved
    resolved = resolve_dataset(state, destination)
    if resolved.data_revision != revision:
        return
    st.success("Captured calculated column saved.")
    key = f"{scope}:updated-table"
    opened = state.get(key, False)
    st.button("Hide Updated Table" if opened else "View Updated Table", key=f"{key}:toggle",
              on_click=state.__setitem__, args=(key, not opened))
    if opened:
        dataset_viewer(resolved.frame, key, compact=True)


def column_target_is_current(role, revision):
    active = resolve_dataset(st.session_state, role)
    return active is not None and str(active.data_revision) == str(revision)


def scalar_payload(expression, technology, value, revision, row=None):
    data = {"query": expression, "value": str(value), "revision": str(revision), "technology": technology}
    if row is not None:
        data["source_row_id"] = row
    payload = json.dumps(data, ensure_ascii=False)
    captured_scalar(payload)
    return payload


def broadcast_scalar(expression, *, technology, config_field, value, fields, role, revision, scope, requested=None):
    try:
        payload = scalar_payload(expression, technology, value, revision)
    except ValueError:
        return
    _approve_column(payload, lambda row: scalar_payload(expression, technology, value, revision, row),
                    config_field=config_field, fields=fields, role=role, revision=revision, scope=scope,
                    approval=None,
                    requested=requested)


def aligned_column(expression, *, stream_pairs, config_field, fields, role, revision, scope, signature, requested=None):
    def capture(_row):
        with TemporaryFile(mode="w+t", encoding="utf-8") as spool:
            stream_pairs(lambda source_id, value: spool.write(json.dumps((source_id, value), ensure_ascii=False) + "\n"))
            spool.seek(0)
            return aligned_payload(expression, map(json.loads, spool))

    _approve_column(signature, capture, config_field=config_field, fields=fields, role=role, revision=revision,
                    scope=scope, approval="Apply captured values by source row ID", aligned=True, requested=requested)


def _approve_column(signature, capture, *, config_field, fields, role, revision, scope, approval, aligned=False, requested=None):
    state = st.session_state
    source = state["loaded-dataset"][0]
    if not column_target_is_current(role, revision):
        return
    action = f"{scope}:broadcast-open"
    if requested is None:
        requested = st.button("Add to Column", key=f"{scope}:broadcast")
    if requested:
        state[action] = signature
    if state.get(action) != signature:
        return
    name = st.text_input("New Column Name", max_chars=100, key=f"{scope}:column-name")
    if aligned:
        approved, row = st.checkbox(approval, key=f"{scope}:approve-broadcast"), None
    else:
        pin = sha256(repr((source.identity, role, revision, signature)).encode()).hexdigest()[:24]
        approved, row = scalar_scope(source, role, revision, f"{scope}:{pin}")
    error = column_name_error_for(name, (*fields, "Source Row ID"))
    if name and error:
        st.warning(error)
    if not st.button("Add Column to the Table", key=f"{scope}:broadcast-apply", disabled=not approved or bool(error)):
        return

    try:
        payload = capture(row)
    except (ValueError, OSError, sqlite3.Error) as error:
        st.error(str(error) if isinstance(error, ValueError) else "The calculated result could not be captured.")
        return

    def apply(destination, expected):
        versions = state["dataset_versions"]
        if isinstance(source, DiskSource):
            store = source.owner.versions
            spec = {"name": name.strip(), "operation": "Captured aligned values" if aligned else "Broadcast SQL scalar",
                    "arguments": {"column": config_field, "capture": payload}}
            note = f"Apply captured scalar to source row {row}." if row is not None else (
                "Apply captured source-aligned values." if aligned else "Apply captured scalar to every retained row.")
            applied = store.transform(destination, int(expected), spec, note)
            state["disk-transform-notice"] = f"Added {name.strip()} in revision {applied}."
            state["disk-transform-saved-table"] = source.identity, destination, applied
        else:
            review = versions.original_review if destination == "Original" else state["cleaning_review"]
            calculation = Calculation("captured_aligned" if aligned else "captured_sql_scalar", (config_field,),
                                      payload, mode="row" if aligned else "broadcast")
            raw = versions.raw.frame() if destination == "Original" else versions.fork_frame()
            review.approve_column(raw, calculation, name, dataset=review.dataset,
                                  revision=len(review.history), approved=True)
            state["workspace4-captured-updated-frame"] = scope, destination, resolve_dataset(state, destination).data_revision
        state.pop(action, None)

    apply_formula_mutation(role, revision, apply, cancel=lambda: state.pop(action, None))
