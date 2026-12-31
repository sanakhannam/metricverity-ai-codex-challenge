"""Session and refresh state for non-sensitive display preferences."""

import json

import streamlit as st

from metricverity.preferences import DEFAULTS, validate_preferences

PARAMETER = "display"


def active_preferences():
    state = st.session_state
    if "display-preferences" not in state:
        encoded = st.query_params.get(PARAMETER, "")
        if encoded and len(encoded) <= 1200:
            try:
                state["display-preferences"] = validate_preferences(json.loads(encoded))
            except (ValueError, TypeError, RecursionError):
                pass
    return state.get("display-preferences", DEFAULTS)


def save_preferences(values):
    values = validate_preferences(values)
    st.session_state["display-preferences"] = values
    st.session_state.pop("portable-download", None)
    if values == DEFAULTS:
        if PARAMETER in st.query_params:
            del st.query_params[PARAMETER]
    else:
        st.query_params[PARAMETER] = json.dumps(values, separators=(",", ":"))
