"""Preview and approve row-local transformations against a specific revision."""

from contextlib import nullcontext
import sqlite3

import streamlit as st

from metricverity.calculated_columns import column_name_error_for
from metricverity.custom_analytics import CustomResult
from metricverity.formula_studio_ui import apply_formula_mutation, formula_action_slots, pending_controls
from metricverity.model_receipts_ui import collect_model_result
from metricverity.dataset_viewer import disk_dataset_viewer
from metricverity.disk_analysis import CONDITIONS
from metricverity.disk_transform import OPERATIONS, preview_transform
from metricverity.formula_custom import GRAMMAR, parse_expression
from metricverity.profile_ui import VERSIONS


def preview_spec_for(spec, columns):
    if spec["name"]:
        return spec
    existing = {column.strip().casefold() for column in columns}
    fallback = "Preview value"
    suffix = 1
    while fallback.casefold() in existing:
        suffix += 1
        fallback = f"Preview value {suffix}"
    return {**spec, "name": fallback}


def transformation_controls(source, role, revision, columns, *, custom=False):
    panel = nullcontext() if custom else st.expander("Calculated columns and transformations")
    with panel:
        st.caption(f"Apply to {VERSIONS[role]} revision {revision}. The new column is evaluated from each retained row.")
        operation = "Custom arithmetic" if custom else st.selectbox("Transformation operation", OPERATIONS)
        name = st.text_input("New column name", max_chars=100)
        args = {}
        if operation == "Custom arithmetic":
            st.caption("Execution mode · MetricVerity constrained decimal arithmetic.")
            st.caption(GRAMMAR)
            expression = st.text_input("Arithmetic expression", max_chars=160)
            try:
                parsed = parse_expression(expression) if expression else None
            except ValueError as error:
                st.warning(str(error))
                if custom:
                    pending_controls()
                    return
                parsed = None
            if not parsed:
                if custom:
                    pending_controls("Enter a valid mapped arithmetic expression.")
                return
            args = {"expression": expression, "bindings": {
                alias: st.selectbox(f"Input column for {alias}", columns, key=f"disk-transform:{alias}")
                for alias in parsed.aliases
            }}
        else:
            args["column"] = st.selectbox("Transformation input column", columns)
            if operation == "Conditional value":
                args["condition"] = st.selectbox("Transformation condition", CONDITIONS)
                args["value"] = st.text_input("Comparison value", max_chars=500)
                args["yes"] = st.text_input("Result when condition is met", max_chars=500)
                args["no"] = st.text_input("Result otherwise", max_chars=500)
        spec = {"name": name.strip(), "operation": operation, "arguments": args}
        context = (source.identity, role, revision, spec)
        state = st.session_state
        if custom:
            validate, analysis, add, report = formula_action_slots()
            run = validate.button("Validate & Preview", width="stretch")
        else:
            run = st.button("Preview transformation", disabled=not name.strip())
        if run:
            state.pop("disk-transform-analysis", None)
            state.pop("disk-transform-approval", None)
            state.pop("disk-transform-preview", None)
            try:
                with st.spinner("Reviewing every retained row…"):
                    with source.owner.reader(role, revision=revision, include_profile=False) as reader:
                        counts, sample = preview_transform(reader, preview_spec_for(spec, columns) if custom else spec)
                state["disk-transform-preview"] = context, counts, sample
            except (ValueError, OSError, sqlite3.Error) as error:
                st.error(str(error) if isinstance(error, ValueError) else "The transformation could not be previewed.")
        preview = state.get("disk-transform-preview")
        ready = bool(preview and preview[0] == context)
        if custom:
            error = column_name_error_for(name, (*columns, "Source Row ID"))
            if analysis.button("View Analysis", disabled=not ready, width="stretch"):
                state["disk-transform-analysis"] = context
            can_write = ready and not error and bool(preview[1].get("Included"))
            if add.button("Add to Column", disabled=not can_write, width="stretch",
                          help="Requires usable values and an available destination column name."):
                state["disk-transform-approval"] = context
            reporting = report.button("Add to Report", disabled=not ready, width="stretch")
        if not ready:
            return
        _, counts, sample = preview
        if custom and reporting:
            def evidence(sink):
                with source.owner.reader(role, revision=revision, include_profile=False) as reader:
                    preview_transform(reader, preview_spec_for(spec, columns), evidence=sink)

            labels = ("Source Row ID", "Result", "Input status")
            total = sum(counts.values())
            result = CustomResult(labels, tuple(tuple(row[label] for label in labels) for row in sample),
                                  total, total, counts.get("Included", 0))
            collect_model_result("Mapped arithmetic", role, revision, args["expression"],
                                 tuple(args["bindings"].values()), result,
                                 {"bindings": args["bindings"], "status_counts": counts},
                                 key="disk-transform", stream_rows=evidence, requested=True)
        if custom and state.get("disk-transform-analysis") == context:
            st.markdown("#### Calculation analysis")
            st.caption(f"Mapped arithmetic · {VERSIONS[role]} revision {revision}.")
        st.caption(f"Preview evaluated {sum(counts.values()):,} retained rows. Showing {len(sample):,} source rows.")
        if counts:
            st.text(" · ".join(f"{status}: {count:,}" for status, count in sorted(counts.items())))
        st.dataframe(sample, hide_index=True)
        if custom and state.get("disk-transform-approval") != context:
            return
        with st.form("disk-transform-review"):
            note = st.text_input("Transformation verification note", max_chars=2000)
            reviewed = st.checkbox("I reviewed the transformation and its coverage")
            if st.form_submit_button("Add Column to the Table" if custom else "Apply reviewed transformation",
                                     disabled=not name.strip()):
                if not reviewed:
                    st.warning("Confirm your review before applying the transformation.")
                    return
                def apply(destination, expected):
                    store = source.owner.versions
                    applied = store.transform(destination, int(expected), spec, note)
                    state.pop("disk-transform-preview", None)
                    state["disk-transform-notice"] = f"Added {spec['name']} in {VERSIONS[destination]} revision {applied}."
                    state["disk-transform-saved-table"] = source.identity, destination, applied

                apply_formula_mutation(role, revision, apply, cancel=lambda: state.pop(
                    "disk-transform-approval" if custom else "disk-transform-preview", None))


def updated_table(source, role, revision):
    state = st.session_state
    if state.get("disk-transform-saved-table") != (source.identity, role, revision):
        return
    scope = f"disk-transform-updated:{source.identity[2]}:{role}:{revision}"
    open_key = f"{scope}:open"
    opened = state.get(open_key, False)
    if st.button("Hide Updated Table" if opened else "View Updated Table", key=scope):
        state[open_key] = not opened
        st.rerun()
    if opened:
        with source.owner.reader(role, revision=revision, include_profile=False) as reader:
            disk_dataset_viewer(reader, scope=scope, compact=True)
