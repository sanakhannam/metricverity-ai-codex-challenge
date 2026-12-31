"""Disk-backed KPI and grouped aggregation controls in the analytics workspace."""

from decimal import localcontext
from math import ceil
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import streamlit as st

from metricverity.disk_visualization_ui import general_visualization

from metricverity.analytics_builder_ui import builder_heading, clear_draft
from metricverity.column_compatibility import compatibility, compatibility_message
from metricverity.analytics import AGGREGATIONS, Recipe, revision_scan
from metricverity.disk_analysis import CONDITIONS, Condition
from metricverity.disk_evidence_ui import add_report
from metricverity.disk_workspace_ui import download_lease
from metricverity.formula_library import TEMPLATES
from metricverity.formulas import STREAMING_SCALARS
from metricverity.impact import sum_precision
from metricverity.profile_ui import VERSIONS
from metricverity.report_exports import safe_filename
from metricverity.workspace_download import issue


def _value(value):
    return format(value, "f") if value is not None else "No usable inputs"


def disk_analytics_workspace(source, versions):
    state = st.session_state
    roles = tuple(VERSIONS) if versions.working else ("Original",)
    role = st.selectbox("Analysis dataset version", roles, format_func=VERSIONS.get,
                        index=roles.index(state.get("active-version", "Original")), key="disk-analysis-role")
    explicit = st.radio("Analysis revision", ("Current revision", "Specific revision"), horizontal=True)
    revision = st.number_input("Analysis revision number", min_value=0, step=1) if explicit == "Specific revision" else None
    try:
        with source.owner.reader(role, revision=revision, include_profile=False) as reader:
            columns = reader.info.columns
            pinned = int(reader.info.revision)
    except (ValueError, sqlite3.Error) as error:
        st.warning(str(error) if isinstance(error, ValueError) else "The selected revision could not be opened.")
        return
    with st.container(border=True, key="workspace-card-kpi-builder"):
        def clear_kpi():
            clear_draft(state, ("disk-kpi:",), ("disk-aggregation-result", "disk-aggregation-link"))
            state["disk-kpi-generation"] = state.get("disk-kpi-generation", 0) + 1

        builder_heading("KPI Builder", "disk-kpi", clear_kpi)
        key = f"disk-kpi:{state.get('disk-kpi-generation', 0)}"
        with st.form(f"{key}:form"):
            operation = st.selectbox("Aggregation", [name for name in AGGREGATIONS if name in STREAMING_SCALARS],
                                     format_func=AGGREGATIONS.get, key=f"{key}:operation")
            name = st.text_input("KPI Name", max_chars=120, key=f"{key}:name")
            measure = st.selectbox("Measure Column", columns, index=None, key=f"{key}:measure")
            dimensions = [st.selectbox(label, ("", *columns), format_func=lambda item: item or "None", key=f"{key}:{label}")
                          for label in ("Group by", "Then group by")]
            conditions = []
            for index in (1, 2):
                field, operator, operand = st.columns(3)
                column = field.selectbox(f"Filter {index} column", ("", *columns),
                                         format_func=lambda name: name or "None", key=f"{key}:filter-field:{index}")
                term = operator.selectbox(f"Filter {index} condition", CONDITIONS, key=f"{key}:filter-op:{index}")
                value = operand.text_input(f"Filter {index} value", key=f"{key}:filter-value:{index}")
                if column:
                    conditions.append(Condition(column, term, value))
            page = st.number_input("Group results page", min_value=1, step=1, key=f"{key}:page")
            compare = st.checkbox("Compare Original and Working Copy", disabled=versions.working is None, key=f"{key}:compare")
            apply = st.form_submit_button("Generate KPI", type="primary")
        if apply:
            state.pop("disk-aggregation-result", None)
            state.pop("disk-aggregation-link", None)
            dimensions = tuple(name for name in dimensions if name)
            recipe = Recipe(name.strip() or AGGREGATIONS[operation], operation, measure, *dimensions)
            if not measure:
                st.warning("Choose a measure column to generate a KPI.")
            elif compare and dimensions:
                st.error("Clear the grouping columns to compare scalar results across versions.")
            else:
                try:
                    with source.owner.reader(role, revision=revision, include_profile=False) as reader:
                        if operation not in {"count", "distinct"}:
                            compatible = compatibility(columns, ((item.source_id, item.values)
                                                   for item in reader.iter_records()), "numeric")
                            if measure not in compatible:
                                raise ValueError(compatibility_message(operation.upper(), measure, "measure", "numeric", compatible))
                        result = revision_scan(reader, recipe, conditions).page(page=page)
                        pinned = int(reader.info.revision)
                    counterpart = None
                    if compare:
                        other = "Cleaned" if role == "Original" else "Original"
                        with source.owner.reader(other, include_profile=False) as reader:
                            counterpart = (other, reader.info.revision, revision_scan(reader, recipe, conditions).page())
                    state["disk-aggregation-result"] = (source.identity, role, pinned, recipe, tuple(conditions),
                                                        page, result, counterpart)
                except (ValueError, OSError, sqlite3.Error) as error:
                    st.error(str(error) if isinstance(error, ValueError) else "The complete calculation could not be prepared.")
        saved = state.get("disk-aggregation-result")
        if saved and saved[:3] == (source.identity, role, pinned):
            _render(source, *saved[1:])
    general_visualization(source, role, pinned, columns)
    with st.container(border=True, key="workspace-card-dashboard-designer"):
        st.subheader("Dashboard Designer")
        st.info("Dashboard Designer is available for DataFrame datasets.")


def _render(source, role, revision, recipe, conditions, page, result, counterpart):
    st.caption(f"{VERSIONS[role]} · Revision {revision} · {TEMPLATES[recipe.operation].expression}")
    if conditions:
        st.text("Filters · " + " · ".join(f"{item.column} {item.operator} {item.value}".rstrip() for item in conditions))
    for column, (name, count) in zip(st.columns(4), (
        ("Version records", result.records), ("Matched records", result.matched),
        ("Analyzed records", result.included), ("Filtered out", result.records - result.matched),
    )):
        column.metric(name, f"{count:,}")
    if result.exclusions:
        st.caption("Excluded after filtering · " + " · ".join(
            f"{status}: {count:,}" for status, count in sorted(result.exclusions.items())))
    if recipe.dimension:
        st.caption(f"{result.groups:,} total groups · Page {page:,} of {max(1, ceil(result.groups / 25)):,} · "
                   f"{len(result.points):,} displayed groups")
        st.dataframe([
            {**dict(zip(filter(None, (recipe.dimension, recipe.group)), group, strict=True)),
             recipe.name: _value(value), "Analyzed records": count}
            for group, value, count in result.points
        ], hide_index=True)
    else:
        st.metric(recipe.name, _value(result.value))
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
    with st.expander("View Analysis"):
        st.text(TEMPLATES[recipe.operation].expression)
        st.caption(TEMPLATES[recipe.operation].explanation)
        st.caption(f"{result.included:,} source records included · {result.records - result.included:,} excluded")
        if not recipe.dimension:
            st.text(f"{recipe.name}: {_value(result.value)}")
        st.caption("Uses all records in the selected revision. Filters and input eligibility determine contributors.")
    if st.button("Add KPI to Report"):
        add_report(source, title=f"{recipe.name} · {recipe.measure}", section="KPI Builder",
                   role=role, revision=revision, recipe=recipe, conditions=conditions)
    if st.button("Prepare calculation evidence"):
        try:
            lease = download_lease()
            lease.close()
            st.session_state.pop("disk-aggregation-link", None)
            with TemporaryDirectory(prefix="metricverity-analysis-") as temp:
                path = Path(temp) / "evidence"
                with source.owner.reader(role, revision=int(revision), include_profile=False) as reader:
                    with path.open("x", encoding="utf-8") as output:
                        revision_scan(reader, recipe, conditions).write_evidence(output, recipe)
                link, revoke = issue(path, safe_filename(f"aggregation-{role}-revision-{revision}", "jsonl"))
                lease.callback(revoke)
                st.session_state["disk-aggregation-link"] = link
        except (ValueError, OSError, sqlite3.Error):
            st.error("The calculation evidence could not be prepared.")
    if link := st.session_state.get("disk-aggregation-link"):
        st.markdown(f"[Download calculation evidence]({link})")
