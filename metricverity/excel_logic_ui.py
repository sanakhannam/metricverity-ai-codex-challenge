"""Formula Studio controls for bounded Excel logical plans."""

import sqlite3

import streamlit as st

from metricverity.excel_logic import (
    COMPARISONS, PAIR_LIMIT, Arithmetic, Condition, LogicPlan, Operand, evaluate_logic, parse_literal,
)
from metricverity.formula_custom import GRAMMAR, parse_expression
from metricverity.model_receipts_ui import collect_model_result
from metricverity.result_columns_ui import aligned_column, updated_frame_preview
from metricverity.table_integration_ui import _records


def operand_control(label, fields, key, *, default="Column"):
    modes = ("Column", "Text column", "Constant")
    mode = st.selectbox(f"{label} source", modes, index=modes.index(default), key=f"{key}:source")
    if mode != "Constant":
        name = st.selectbox(f"{label} field", fields, index=None, key=f"{key}:field")
        return Operand(field=name, text_field=mode == "Text column") if name is not None else None
    raw = st.text_input(f"{label} constant", max_chars=250, key=f"{key}:constant")
    try:
        parse_literal(raw)
    except ValueError as error:
        st.warning(str(error))
        return None
    return Operand(literal=raw.strip())


def condition_control(label, fields, key):
    operator = st.selectbox(f"{label} operator", ("Logical value", *COMPARISONS), key=f"{key}:operator")
    left = operand_control(label, fields, f"{key}:left")
    if operator == "Logical value":
        return Condition(left, operator) if left else None
    right = operand_control(f"{label} right operand", fields, f"{key}:right", default="Constant")
    return Condition(left, operator, right) if left and right else None


def arithmetic_control(fields, key):
    source = st.text_input("Arithmetic expression", max_chars=160, key=f"{key}:expression", help=GRAMMAR)
    if not source.strip():
        return None
    try:
        expression = parse_expression(source)
    except ValueError as error:
        st.warning(str(error))
        return None
    bindings = []
    for alias in expression.aliases:
        field = st.selectbox(f"Field for {alias}", fields, index=None, key=f"{key}:{alias}")
        bindings.append((alias, Operand(field=field)) if field is not None else None)
    return Arithmetic(source.strip(), expression, tuple(bindings)) if None not in bindings else None


def plan_control(operation, fields, scope):
    def value(label, key, default="Constant"):
        return operand_control(label, fields, f"{scope}:{key}", default=default)

    def condition(label, key):
        return condition_control(label, fields, f"{scope}:{key}")

    if operation == "IF":
        arguments = [condition("Condition", "condition"), value("If true", "true"), value("If false", "false")]
    elif operation in ("IFS", "SWITCH"):
        size = st.number_input("Cases", min_value=1, max_value=PAIR_LIMIT, value=2, key=f"{scope}:pairs")
        arguments = [value("Expression", "target", "Column")] if operation == "SWITCH" else []
        for index in range(1, size + 1):
            match = (condition(f"Condition {index}", f"match:{index}") if operation == "IFS"
                     else value(f"Match {index}", f"match:{index}"))
            arguments.extend((match, value(f"Result {index}", f"result:{index}")))
        if operation == "SWITCH" and st.checkbox("Use default result", key=f"{scope}:default-enabled"):
            arguments.append(value("Default result", "default"))
    elif operation in ("IFERROR", "IFNA"):
        mode = st.selectbox("Evaluate", ("Value", "Mapped arithmetic"), key=f"{scope}:evaluate")
        primary = (arithmetic_control(fields, scope) if mode == "Mapped arithmetic"
                   else value("Input", "input", "Column"))
        arguments = [primary, value("Fallback", "fallback")]
    else:
        size = 1 if operation == "NOT" else st.number_input(
            "Conditions", min_value=1, max_value=PAIR_LIMIT, value=2, key=f"{scope}:conditions")
        arguments = [condition(f"Condition {index}", f"condition:{index}") for index in range(1, size + 1)]
    if None in arguments:
        return None
    plan = LogicPlan(operation, tuple(arguments))
    if not plan.fields:
        st.info("Select at least one dataset field for a row-aligned calculation.")
        return None
    return plan


def excel_logic_control(operation, table, *, pin, role, revision, scope):
    fields = tuple(table.columns)
    updated_frame_preview(scope)
    st.caption('Constants accept decimals, TRUE, FALSE, quoted text, Excel error tokens, or blank.')
    plan = plan_control(operation, fields, scope)
    formula = plan.formula if plan else ""
    if formula:
        st.code(formula, language=None)
    state = st.session_state
    result_key, analysis_key = f"{scope}:result", f"{scope}:analysis"
    context = pin, formula
    saved = state.get(result_key)
    available = bool(plan and saved and saved[0] == context)

    def calculate(sink=None):
        return evaluate_logic(plan, fields, _records(table), evidence=sink)

    validate, analyse, apply, report = st.columns(4)
    if validate.button("Validate & Preview", key=f"{scope}:run", disabled=plan is None, width="stretch"):
        state.pop(result_key, None)
        state.pop(analysis_key, None)
        try:
            with st.spinner("Evaluating the full revision…"):
                saved = context, calculate()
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
        st.caption(f"{result.included:,} calculated · {result.source_records - result.included:,} blank, missing or error "
                   f"· {result.source_records:,} source rows in revision {revision}.")
    st.dataframe([dict(zip(result.columns, row, strict=True)) for row in result.rows], hide_index=True)
    if result.included:
        def stream_pairs(sink):
            calculate(lambda row: sink(row["row"], row["value"]) if row["status"] == "Included" else None)

        aligned_column(formula, stream_pairs=stream_pairs, config_field=plan.fields[0], fields=fields,
                       role=role, revision=revision, scope=scope, signature=context, requested=requested)
    collect_model_result(f"Excel · {operation}", role, revision, formula, plan.fields, result,
                         {"technology": "Excel", "operation": operation, "selected_revision": str(revision)},
                         key=scope, stream_rows=calculate, requested=reporting)
