"""Explicit creation of the active source's editable Working Copy."""

import sqlite3
from copy import deepcopy

import streamlit as st

from metricverity.dataset_state import DiskSource, create_working_copy, set_active_version


def make_working_copy(*, select=False):
    state = st.session_state
    try:
        if not create_working_copy(state):
            return
    except (OSError, sqlite3.Error, ValueError):
        state["working-copy-error"] = "Working Copy could not be created. The Original is still available."
        return
    source = state["loaded-dataset"][0]
    if isinstance(source, DiskSource):
        prefix = f"disk-policy:{source.identity[0]}"
        state[f"{prefix}:Cleaned"] = deepcopy(state.get(f"{prefix}:Original", {}))
    if select:
        state.pop("profile-version", None)
        state.pop("disk-cleaning-version", None)
        set_active_version(state, "Cleaned")
    state["working-copy-created"] = True


def offer_working_copy(key, *, select=False, guidance="Make a Working Copy to edit this dataset."):
    st.info(guidance)
    st.button("Make Working Copy", key=key, on_click=make_working_copy, kwargs={"select": select})
