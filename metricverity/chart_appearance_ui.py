"""A bounded editor for category, series and measure colour overrides."""

from dataclasses import replace
from hashlib import sha256

import streamlit as st

from metricverity.analytics_charts import appearance_colour


def colour_overrides(style, kind, recipe, points, key, *, display_scoped=False):
    grouped = bool(recipe.group)
    breakdown = "series" if grouped else "category"
    labels = tuple(dict.fromkeys(point[2] if grouped else point[0] for point in points))
    scopes = {"measure": (recipe.measure,)}
    if labels and (kind.endswith(("Bar", "Column")) or kind in {"Pie", "Donut"}):
        scopes[breakdown] = labels
    with st.expander("Individual chart colours"):
        if display_scoped:
            st.caption("Use chart group search or pagination to reach other categories.")
        scope = st.selectbox("Colour by", tuple(scopes), format_func=str.title, key=f"{key}:scope")
        query = st.text_input("Search colours", type="search", key=f"{key}:search").strip().casefold()
        matches = [(index, name) for index, name in enumerate(scopes[scope]) if query in name.casefold()]
        if len(matches) > 100:
            st.caption("Showing the first 100 matches. Refine the search to find another value.")
        lookup = {name: index for index, name in matches[:100]}
        label = st.selectbox("Value to colour", tuple(lookup), index=None, key=f"{key}:{scope}:value")
        colours = {group: dict(entries) for group, entries in style.colours.items()}
        if label is not None:
            old = appearance_colour(replace(style, measure_name=recipe.measure), scope, label, lookup[label])
            field_id = sha256(label.encode()).hexdigest()[:16]
            generation = st.session_state.get(f"{key}:generation", 0)
            token = f"{key}:{scope}:{field_id}:{generation}"
            selected = st.color_picker(f"Colour for {label}", old, key=token)
            if selected != old:
                colours.setdefault(scope, {})[label] = selected
                style = replace(style, colours=colours)
        if st.button("Reset individual colours", key=f"{key}:reset", disabled=not bool(colours)):
            st.session_state[f"{key}:generation"] = st.session_state.get(f"{key}:generation", 0) + 1
            return replace(style, colours={})
    return style
