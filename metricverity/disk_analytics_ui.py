"""Disk-backed KPI and grouped aggregation controls in the analytics workspace."""

from decimal import localcontext
from math import ceil
import sqlite3

import streamlit as st

from metricverity.disk_visualization_ui import general_visualization
from metricverity.disk_dashboard_ui import add_dashboard_component, disk_dashboard
from metricverity.automation_recipes import Dashboard, MAX_COMPONENTS
from metricverity.derived_tables import DERIVED_TABLES, active_references
from metricverity.derived_tables_ui import reference_name

from metricverity.analytics_builder_ui import analysis_table, builder_actions_row, builder_heading, clear_draft
from metricverity.column_compatibility import compatibility, compatibility_message
from metricverity.analytics import AGGREGATIONS, Recipe, revision_scan
from metricverity.disk_evidence_ui import add_report
from metricverity.formula_library import TEMPLATES
from metricverity.formulas import STREAMING_SCALARS
from metricverity.impact import sum_precision
from metricverity.profile_ui import VERSIONS


def _value(value):
    return format(value, "f") if value is not None else "No usable inputs"


@st.cache_data(scope="session", max_entries=24, show_spinner=False)
def analysis_formats(_source, identity, role, revision):
    with _source.owner.reader(role, revision=revision) as reader:
        return {name: tuple(field.formats) for name, field in reader.profile()["schema"].items()}


def disk_analytics_workspace(source, versions):
    state = st.session_state
    state.setdefault("analytics-dashboard", Dashboard())
    references = active_references(source.owner.references, state.get(DERIVED_TABLES, {}), lambda ref: ref)
    active_role = state.get("active-version", "Original")
    chosen = analysis_table(source.identity[1], active_role, {
        key: reference_name(ref, ref.identity[1]) for key, ref in references.items()
    })
    primary, source = source, references[chosen] if chosen is not None else source
    role = active_role if chosen is None else "Original"
    try:
        with source.owner.reader(role, include_profile=False) as reader:
            columns = reader.info.columns
            pinned = int(reader.info.revision)
        formats = analysis_formats(source, source.identity, role, pinned)
    except (ValueError, sqlite3.Error) as error:
        st.warning(str(error) if isinstance(error, ValueError) else "The selected revision could not be opened.")
        return
    anchor_role = active_role
    anchor_version = versions.original if anchor_role == "Original" else versions.working
    if chosen is None:
        anchor_revision = pinned
    else:
        with primary.owner.reader(anchor_role, include_profile=False) as reader:
            anchor_revision = int(reader.info.revision)
    anchor = (anchor_role, anchor_revision, anchor_version.version_id)
    with st.container(border=True, key="workspace-card-kpi-builder"):
        def clear_kpi():
            clear_draft(state, ("disk-kpi:",), ("disk-aggregation-result", "disk-aggregation-link"))
            state["disk-kpi-generation"] = state.get("disk-kpi-generation", 0) + 1

        builder_heading("KPI Builder", "disk-kpi", clear_kpi)
        key = f"disk-kpi:{state.get('disk-kpi-generation', 0)}"
        selection_slot, name_slot = st.columns(2)
        numeric = tuple(name for name in columns if set(formats[name]) & {"Integer", "Decimal", "Zero-padded digits"})
        presets = tuple(("sum", name) for name in numeric[:4]) + tuple(("count", name) for name in columns[:4])
        selection = selection_slot.selectbox("KPI Selection", (None, *presets),
                                             format_func=lambda item: f"{AGGREGATIONS[item[0]]} · {item[1]}"
                                             if item else "Custom KPI", key=f"{key}:selection")
        operation_default, measure_default = selection or ("sum", None)
        form_key = f"{key}:{selection}"
        name = name_slot.text_input("KPI Name", value=f"{AGGREGATIONS[operation_default]} · {measure_default}"
                                    if selection else "", max_chars=120, key=f"{form_key}:name")
        measure_slot, aggregation_slot = st.columns(2)
        operations = tuple(name for name in AGGREGATIONS if name in STREAMING_SCALARS)
        operation = aggregation_slot.selectbox("Aggregation", operations, index=operations.index(operation_default),
                                               format_func=AGGREGATIONS.get, key=f"{form_key}:operation")
        measure = measure_slot.selectbox("Measure Column", columns,
                                         index=columns.index(measure_default) if selection else None,
                                         key=f"{form_key}:measure")
        generate, add, report = builder_actions_row("kpi")
        apply = generate.button("Generate KPI", type="primary", disabled=not measure, width="stretch")
        if apply:
            state.pop("disk-aggregation-result", None)
            state.pop("disk-aggregation-link", None)
            recipe = Recipe(name.strip() or AGGREGATIONS[operation], operation, measure)
            try:
                with source.owner.reader(role, revision=pinned, include_profile=False) as reader:
                    if operation not in {"count", "distinct"}:
                        compatible = compatibility(columns, ((item.source_id, item.values)
                                                   for item in reader.iter_records()), "numeric")
                        if measure not in compatible:
                            raise ValueError(compatibility_message(operation.upper(), measure, "measure", "numeric", compatible))
                    result = revision_scan(reader, recipe).page()
                    pinned = int(reader.info.revision)
                state["disk-aggregation-result"] = (source.identity, role, pinned, recipe, (), 1, result, None)
            except (ValueError, OSError, sqlite3.Error) as error:
                st.error(str(error) if isinstance(error, ValueError) else "The complete calculation could not be prepared.")
        saved = state.get("disk-aggregation-result")
        if saved and saved[:3] == (source.identity, role, pinned):
            _render(source, *saved[1:], primary=primary, anchor=anchor, actions=(add, report))
        else:
            add.button("Add to Dashboard", key="disk-kpi:dashboard", disabled=True, width="stretch")
            report.button("Add KPI to Report", disabled=True, width="stretch")
    general_visualization(source, role, pinned, columns, formats=formats, primary=primary, anchor=anchor)
    disk_dashboard(primary, source, (source.identity, role, pinned), columns, anchor)


def _render(source, role, revision, recipe, conditions, page, result, counterpart, *, primary, anchor, actions):
    with st.container(border=True):
        st.metric(recipe.name, _value(result.value) if not recipe.dimension else f"{result.groups:,} groups")
        with st.expander("View Analysis"):
            st.text(TEMPLATES[recipe.operation].expression)
            st.caption(TEMPLATES[recipe.operation].explanation)
            st.caption(f"{result.included:,} source records included · {result.records - result.included:,} excluded")
            st.caption("Uses eligible inputs from the selected revision.")
            if conditions:
                st.text("Captured filters · " + " · ".join(
                    f"{item.column} {item.operator} {item.value}".rstrip() for item in conditions))
            if result.exclusions:
                st.caption("Exclusions · " + " · ".join(
                    f"{status}: {count:,}" for status, count in sorted(result.exclusions.items())))
            if recipe.dimension:
                st.caption(f"{result.groups:,} total groups · Page {page:,} of {max(1, ceil(result.groups / 25)):,} · "
                           f"{len(result.points):,} displayed groups")
                st.dataframe([
                    {**dict(zip(filter(None, (recipe.dimension, recipe.group)), group, strict=True)),
                     recipe.name: _value(value), "Analyzed records": count}
                    for group, value, count in result.points
                ], hide_index=True)
            if counterpart:
                other, other_revision, other_result = counterpart
                entries = {role: (revision, result), other: (other_revision, other_result)}
                original, working = entries["Original"][1], entries["Cleaned"][1]
                st.dataframe([{"Version": VERSIONS[key], "Revision": rev, "Version records": item.records,
                               "Matched records": item.matched, "Analyzed records": item.included, "Result": _value(item.value)}
                              for key, (rev, item) in sorted(entries.items(), reverse=True)], hide_index=True)
                if original.value is not None and working.value is not None:
                    with localcontext() as context:
                        context.prec = sum_precision(100, max(original.records, working.records))
                        st.metric("Working Copy − Original", _value(working.value - original.value))
    add, report = actions
    full = len(st.session_state["analytics-dashboard"].components) >= MAX_COMPONENTS
    if add.button("Add to Dashboard", key="disk-kpi:dashboard", disabled=full or not result.included, width="stretch"):
        add_dashboard_component(source, role, revision, recipe, conditions, "Data Table" if recipe.dimension else "KPI")
    if report.button("Add KPI to Report", width="stretch"):
        add_report(source, title=f"{recipe.name} · {recipe.measure}", section="KPI Builder",
                   role=role, revision=revision, recipe=recipe, conditions=conditions,
                   primary=primary, anchor=anchor)
