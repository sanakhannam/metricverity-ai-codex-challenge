"""Formula Studio controls for named, row-aligned Excel mathematics."""

import sqlite3

import streamlit as st

from metricverity.excel_math import ARGUMENTS, Operand, evaluate_math
from metricverity.formulas import numeric_input
from metricverity.model_receipts_ui import collect_model_result
from metricverity.result_columns_ui import aligned_column, updated_frame_preview
from metricverity.table_integration_ui import _records


def excel_math_control(operation, table, *, pin, role, revision, scope):
    fields = tuple(table.columns)
    updated_frame_preview(scope)
    operands = []
    for index, label in enumerate(ARGUMENTS[operation]):
        key = f"{scope}:operand:{index}"
        mode = st.selectbox(f"{label} source", ("Column", "Constant"), index=int(index > 0), key=f"{key}:mode")
        if mode == "Column":
            field = st.selectbox(f"{label} field", fields, index=None, key=f"{key}:field")
            operands.append(Operand(field) if field is not None else None)
        else:
            raw = st.text_input(f"{label} constant", value="0" if operation in {"ROUND", "ROUNDUP", "ROUNDDOWN", "TRUNC"}
                                and index > 0 else "", max_chars=105, key=f"{key}:literal")
            value, status = numeric_input(raw)
            if raw and value is None:
                st.warning(f"{label} constant: {status}.")
            operands.append(Operand(None, value) if value is not None else None)

    ready = None not in operands and any(arg.field is not None for arg in operands)
    if None not in operands and not ready:
        st.info("Select at least one dataset field for a row-aligned calculation.")
    formula = f"={operation}({', '.join(arg.label for arg in operands)})" if ready else ""
    if formula:
        st.code(formula, language=None)
    context = pin, formula
    state = st.session_state
    result_key = f"{scope}:result"
    analysis_key = f"{scope}:analysis"
    saved = state.get(result_key)
    available = bool(ready and saved and saved[0] == context)
    validate, analyse, apply, report = st.columns(4)
    if validate.button("Validate & Preview", key=f"{scope}:run", disabled=not ready, width="stretch"):
        state.pop(result_key, None)
        state.pop(analysis_key, None)
        try:
            with st.spinner("Evaluating the full revision…"):
                saved = context, evaluate_math(operation, operands, fields, _records(table))
        except (ValueError, OSError, sqlite3.Error):
            st.error("The selected revision could not be evaluated.")
            available = False
        else:
            state[result_key] = saved
            available = True
    if analyse.button("View Analysis", key=f"{scope}:view-analysis", disabled=not available, width="stretch"):
        state[analysis_key] = context
    requested = apply.button("Add to Column", key=f"{scope}:add-column",
                             disabled=not available or not saved[1].included, width="stretch")
    reporting = report.button("Add to Report", key=f"{scope}:collect", disabled=not available, width="stretch")
    if not available:
        return

    result = saved[1]
    if state.get(analysis_key) == context:
        st.caption(f"{result.included:,} calculated · {result.source_records - result.included:,} missing or invalid "
                   f"· {result.source_records:,} source rows in revision {revision}.")
    st.dataframe([dict(zip(result.columns, row, strict=True)) for row in result.rows], hide_index=True)

    def calculate(sink):
        return evaluate_math(operation, operands, fields, _records(table), evidence=sink)

    selected_fields = tuple(dict.fromkeys(arg.field for arg in operands if arg.field is not None))
    if result.included:
        def stream_pairs(sink):
            calculate(lambda row: sink(row["row"], row["value"]) if row["value"] is not None else None)

        aligned_column(formula, stream_pairs=stream_pairs, config_field=selected_fields[0], fields=fields,
                       role=role, revision=revision, scope=scope, signature=context, requested=requested)
    collect_model_result(f"Excel · {operation}", role, revision, formula, selected_fields, result,
                         {"technology": "Excel", "operation": operation, "selected_revision": str(revision)},
                         key=scope, stream_rows=calculate, requested=reporting)
