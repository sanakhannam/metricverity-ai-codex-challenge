"""Display read-only profiling and mapping for the active dataset version."""

import sqlite3

import streamlit as st
from metricverity.cleaning import valid_value, validation_rules
from metricverity.dataset_state import confirmed_columns, resolve_dataset, set_active_version
from metricverity.dataset_viewer import active_disk_viewer, dataset_viewer, viewer_open
from metricverity.formatting import count
from metricverity.impact_ui import mapping_panel
from metricverity.profiling import BUSINESS_COLUMNS, profile_columns
from metricverity.schema import infer_schema
from metricverity.staged_dataset import DatasetQueryError
from metricverity.staged_workspace import (
    STAGED_LABEL, STAGE_UNAVAILABLE, STALE_READ, can_publish, experimental_reader, profile_read, sync_stage,
)
from metricverity.working_copy_ui import make_working_copy


VERSIONS = {"Original": "Original Dataset", "Cleaned": "Working Copy"}


def _profile_metrics(records, columns, missing, duplicates):
    metrics = (
        ("Total Records", count(records), "list_alt"),
        ("Total Columns", count(columns), "view_column"),
        ("Missing Cells", count(missing) if missing is not None else "Not evaluated", "grid_off"),
        ("Duplicate Records", count(duplicates) if duplicates is not None else "Not evaluated", "content_copy"),
    )
    for card, (label, value, icon) in zip(st.columns(4), metrics):
        card.metric(label, value, icon=f":material/{icon}:", border=True)


def _select_disk_profile_version(key):
    state = st.session_state
    set_active_version(state, state[key])


def disk_profile_workspace(source, name):
    """Profile the selected disk-backed version with complete revision receipts."""
    versions = st.session_state["dataset_versions"]
    roles = tuple(VERSIONS) if versions.working else ("Original",)
    role = st.session_state.get("active-version", "Original")
    key = f"disk-profile-version:{source.identity[2]}:{role}"
    st.selectbox("Active dataset version", roles, format_func=VERSIONS.get, index=roles.index(role),
                 key=key, on_change=_select_disk_profile_version, args=(key,))
    if not versions.working:
        st.button("Make Working Copy", key="profile-create-copy", on_click=make_working_copy, kwargs={"select": True})
    st.text(f"Active dataset · {name} · {VERSIONS[role]}")
    if source.identity[3] is not None:
        extension = source.identity[1].rsplit(".", 1)[-1].lower()
        location = {"xlsx": "Worksheet", "pdf": "PDF table"}.get(extension, "Record path")
        st.caption(f"{location} · {source.identity[3]}")
    if role == "Cleaned":
        st.caption(f"Working Copy forked from Original revision {versions.working.parent_revision}.")
    viewer_slot = st.empty() if viewer_open("profile") else None
    try:
        with source.owner.reader(role) as reader:
            with st.container(key="profile-metrics"):
                metrics = st.empty()
                validity = st.empty()
            with st.container(border=True, key="workspace-card-profile-schema"):
                st.subheader("Column Profile")
                column_table = st.empty()
            mapping = confirmed_columns(st.session_state, reader.info.columns)
            profile = reader.profile()
            with st.container(border=True, key="workspace-card-profile-mapping"):
                mapping = mapping_panel(list(reader.info.columns), source.identity, mapping,
                                        version=role, fields=profile["schema"])
            profile = reader.mapped_profile({role: column for role, column in mapping.items()
                                             if role in BUSINESS_COLUMNS})
            quality = profile["quality"]
            with metrics.container():
                _profile_metrics(reader.info.records, reader.info.column_count, quality["missing"], quality["duplicates"])
            _validation_caption(validity, quality)
            _column_profile(column_table, profile["schema"], profile["columns"],
                            database_columns=source.owner.database_columns)
        if viewer_slot is not None:
            with viewer_slot.container():
                active_disk_viewer(source, role)
    except (DatasetQueryError, sqlite3.Error, ValueError):
        st.error("The dataset could not be read. Retry Profile & Validate Data.")


def _validation_caption(slot, quality):
    validity = (f"{count(quality['invalid'])} invalid values across {count(quality['validated_cells'])} evaluated cells"
                if quality["validated_cells"] else "Not evaluated. No applicable baseline rules.")
    slot.caption(f"Baseline validity · {validity}")


def _column_profile(slot, fields, summaries=(), *, database_columns=()):
    profiles = {item["Column"]: item for item in summaries}
    database = {item["name"]: item for item in database_columns}
    slot.dataframe([
        {"Column Name": column, "Expected Type": field.expected, "Observed Format": field.observed,
         **({key: profiles[column][key] for key in ("Missing cells", "Distinct nonblank values")}
            if column in profiles else {}),
         **({"Database Type": database[column]["data_type"], "Primary Key": database[column]["primary"]}
            if column in database else {})}
        for column, field in fields.items()
    ], width="stretch", hide_index=True, alt="Column profile and expected types")


def change_profile_version():
    state = st.session_state
    if role := state.get("profile-version"):
        set_active_version(state, role)
        state.pop("disk-cleaning-version", None)


def _read_profile(read):
    with experimental_reader(read) as (reader, notice):
        if reader is None:
            return None, notice, None
        try:
            receipt = reader.profile()
        except (DatasetQueryError, sqlite3.Error):
            return None, STAGE_UNAVAILABLE, None
        return receipt, None, reader.info.stage_id


def profile_workspace(source, name):
    identity = source.identity
    state = st.session_state
    versions = tuple(VERSIONS) if "cleaning_review" in state else ("Original",)
    active = state.get("active-version", "Original")
    version = st.selectbox("Active dataset version", versions, format_func=VERSIONS.get,
                           index=versions.index(active) if active in versions else 0,
                           key="profile-version", on_change=change_profile_version)
    if len(versions) == 1:
        st.button("Make Working Copy", key="profile-create-copy", on_click=make_working_copy, kwargs={"select": True})
    try:
        dataset = resolve_dataset(state, version)
    except ValueError:
        dataset = None
    if dataset is None:
        state.pop("profile-read", None)
        sync_stage()
        st.info(STALE_READ)
        return
    frame = dataset.frame
    frame_key = dataset.raw.snapshot_id, dataset.version.version_id, dataset.data_revision
    mapping = confirmed_columns(state, frame.columns)
    read = profile_read(state, dataset)
    receipt, notice, stage_id = _read_profile(read)
    if not can_publish(read):
        st.info(STALE_READ)
        return
    if not can_publish(read, stage_id):
        receipt, notice = None, STAGE_UNAVAILABLE
    st.text(f"Active dataset · {name} · {VERSIONS[version]}")
    if identity[3] is not None:
        st.caption(f"Worksheet · {identity[3]}")
    provenance_slot = st.empty() if receipt or notice else None

    viewer_slot = st.empty() if viewer_open("profile") else None

    with st.container(key="profile-metrics"):
        if receipt:
            missing, duplicates = (receipt["quality"][key] for key in ("missing", "duplicates"))
        else:
            cached = state.get("frame-profile-data")
            if cached is None or cached[0] != frame_key:
                profile = profile_columns(frame)
                cached = (frame_key, profile["Missing cells"].sum() if frame.size else None,
                          frame.duplicated().sum() if frame.size else None)
                state["frame-profile-data"] = cached
            _, missing, duplicates = cached
        _profile_metrics(len(frame), len(frame.columns), missing, duplicates)
        validity_slot = st.empty()

    raw = dataset.raw.frame()
    analytical = dict(read.mapping)
    def baseline_fields(bindings):
        key = frame_key, tuple(sorted(bindings.items()))
        cached = state.get("frame-profile-schema")
        if cached is None or cached[0] != key:
            cached = key, infer_schema(frame, validation_rules(raw, bindings))
            state["frame-profile-schema"] = cached
        return cached[1]

    fields = receipt["schema"] if receipt else baseline_fields(analytical)
    with st.container(border=True, key="workspace-card-profile-schema"):
        st.subheader("Column Profile")
        column_table = st.empty()

    with st.container(border=True, key="workspace-card-profile-mapping"):
        confirmed = mapping_panel(list(frame.columns), identity, mapping, version=version, fields=fields)
    confirmed_roles = {role: column for role, column in confirmed.items() if role in BUSINESS_COLUMNS}
    if confirmed_roles != analytical:
        read = profile_read(state, dataset)
        receipt, notice, stage_id = _read_profile(read)
        if not can_publish(read, stage_id):
            receipt, notice = None, STAGE_UNAVAILABLE
        fields = receipt["schema"] if receipt else baseline_fields(confirmed_roles)
    if not can_publish(read):
        st.info(STALE_READ)
        return
    if provenance_slot is not None and (receipt or notice):
        provenance_slot.caption(STAGED_LABEL if receipt else notice)
    if receipt:
        _validation_caption(validity_slot, receipt["quality"])
    else:
        rules = validation_rules(raw, confirmed_roles)
        # Count only nonblank cells for each rule, consistent with the staged profile.
        evaluated = invalid = 0
        for column, rule in rules.items():
            for value in frame.get(column, ()):
                if stripped := value.strip():
                    evaluated += 1
                    invalid += not valid_value(stripped, rule)
        _validation_caption(validity_slot, {"invalid": invalid, "validated_cells": evaluated})
    _column_profile(column_table, fields, receipt["columns"] if receipt else ())
    if viewer_slot is not None:
        with viewer_slot.container():
            dataset_viewer(None, f"profile-{version}", read=read)
