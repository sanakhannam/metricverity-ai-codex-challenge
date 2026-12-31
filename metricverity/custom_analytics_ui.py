"""Shared Custom Analytics controls for both revision readers."""

import sqlite3
from decimal import DecimalException

import streamlit as st

from metricverity.formula_studio_ui import formula_action_slots, pending_controls

from metricverity.column_compatibility import compatibility, compatibility_message
from metricverity.custom_analytics import compile_aggregate, examples, execute, format_aggregate, quote_identifier
from metricverity.excel_calendar import TEXT_FORMAT
from metricverity.excel_calendar_ui import excel_calendar_control
from metricverity.excel_logic_ui import excel_logic_control
from metricverity.excel_math import ARGUMENTS
from metricverity.excel_math_ui import excel_math_control
from metricverity.excel_text_ui import excel_text_control
from metricverity.formulas import numeric_input
from metricverity.excel_analytics import CRITERIA, CRITERIA_OPERATORS, COUNTING, EXCEL_OPERATIONS, PAIRED, SINGLE_CRITERION, evaluate_criteria, evaluate_excel
from metricverity.result_columns_ui import aligned_column, column_target_is_current, broadcast_scalar, updated_frame_preview
from metricverity.model_receipts_ui import collect_model_result
from metricverity.table_integration_ui import _records
from metricverity.sql_analytics_ui import sql_control
from metricverity.requested_operation_catalogue import REQUESTED_CATALOGUE
from metricverity.operation_catalog import NAMED_OPERATIONS
from metricverity.requested_operation_inventory import INVENTORY, operation_options


def custom_analytics_control(technology, table, *, pin, role, revision, record_count, scope, references=None, connect_reference=None, preset=None):
    columns = tuple(table.columns)
    if not columns:
        st.info("The selected revision has no available fields.")
        pending_controls()
        return
    if technology == "SQL":
        sql_control(table, pin=pin, role=role, revision=revision, scope=scope, references=references,
                    connect_reference=connect_reference, preset=preset)
        return
    updated_frame_preview(scope)
    st.caption("MetricVerity compatible aggregate syntax. Aggregates use "
               "eligible decimal inputs from the full revision. Native vendor execution is unavailable.")
    if preset is None:
        field = st.selectbox("Field for syntax examples", columns, key=f"{scope}:example")
        st.code("\n".join(examples(technology, field)), language="sql" if technology == "SQL" else None)
        expression = st.text_area("Custom expression or query", max_chars=4000, key=f"{scope}:expression")
    else:
        field = st.selectbox("Input field", columns, index=None, key=f"{scope}:field")
        if field is None:
            pending_controls("Select an input field.")
            return
        expression = format_aggregate(technology, preset.removeprefix("List."), field)
        st.code(expression)
    state_key = f"{scope}:result"
    context = pin, technology, expression
    invalid = False
    if expression.strip():
        try:
            key, field = compile_aggregate(technology, expression, columns)
        except ValueError:
            pass
        else:
            if key != "count":
                invalid = not numeric_fields_valid(table, pin, technology if preset is None else preset,
                                                   ((field, "input"),))
    validate, analyse, add, report = formula_action_slots()
    if validate.button("Validate & Preview", key=f"{scope}:run", disabled=not expression.strip() or invalid, width="stretch"):
        st.session_state.pop(f"{scope}:analysis", None)
        st.session_state.pop(state_key, None)
        try:
            with st.spinner("Evaluating the selected revision…"):
                result = execute(technology, expression, columns, _records(table), record_count)
            st.session_state[state_key] = context, result
        except (ValueError, OSError, sqlite3.Error) as error:
            st.error(str(error) if isinstance(error, ValueError) else "The selected revision could not be read.")
    saved = st.session_state.get(state_key)
    ready = bool(saved and saved[0] == context)
    if analyse.button("View Analysis", key=f"{scope}:view-analysis", disabled=not ready, width="stretch"):
        st.session_state[f"{scope}:analysis"] = context
    writable = ready and saved[1].source_records and saved[1].rows[0][0] is not None and column_target_is_current(role, revision)
    requested = add.button("Add to Column", key=f"{scope}:add-column", disabled=not writable, width="stretch",
                           help="Requires a captured scalar and at least one source row.")
    reporting = report.button("Add to Report", key=f"{scope}:collect", disabled=not ready, width="stretch")
    if ready:
        result = saved[1]
        if st.session_state.get(f"{scope}:analysis") == context:
            st.markdown("#### Calculation analysis")
            st.caption(f"Bound to {role} revision {revision}. Eligible decimal inputs cover the full source.")
        st.caption(f"{result.source_records:,} source records · {result.result_records:,} result records.")
        if result.included is not None:
            st.caption(f"{result.included:,} eligible numeric records.")
        # SQL can return duplicate labels. Keep each position available in the preview.
        labels = result.columns if len(set(result.columns)) == len(result.columns) else tuple(
            f"{index + 1} · {name}" for index, name in enumerate(result.columns))
        st.dataframe([dict(zip(labels, row, strict=True)) for row in result.rows], hide_index=True)
        _, bound_field = compile_aggregate(technology, expression, columns)
        if writable:
            broadcast_scalar(expression, technology=technology, config_field=bound_field,
                             value=result.rows[0][0], fields=columns, role=role, revision=revision, scope=scope, requested=requested)

        def source_evidence():
            field = bound_field
            position = columns.index(field)
            for row_id, values in _records(table):
                raw = values[position]
                value, status = numeric_input(raw)
                yield {"kind": "source", "row": int(row_id), "field": field, "value": raw,
                       "status": status, "eligible_value": format(value, "f") if value is not None else None}

        collect_model_result(f"{technology} · {preset}" if preset else f"{technology} custom analysis",
                             role, revision, expression, columns, result,
                             {"technology": technology, "selected_revision": str(revision)}, key=scope, evidence=source_evidence, requested=reporting)



def numeric_fields_valid(table, pin, operation, inputs):
    state = st.session_state
    cached = state.get("compatible-aggregate-fields")
    if not cached or cached[0] != pin:
        cached = state["compatible-aggregate-fields"] = (
            pin, compatibility(tuple(table.columns), _records(table), "numeric"))
    fields = cached[1]
    valid = True
    for field, role in inputs:
        if field not in fields:
            st.warning(compatibility_message(operation, field, role, "numeric", fields))
            valid = False
    return valid

def named_operation_control(technology, category, table, *, pin, role, revision, record_count, scope, operation=None):
    names = NAMED_OPERATIONS.get((technology, category))
    if not names:
        return False
    if operation is None:
        operation = st.selectbox("Select Operation", operation_options(technology, category, names),
                             format_func=lambda label: label if label in names else f"{label} · unavailable",
                             key=f"{scope}:operation")
    if operation not in names:
        st.info("This operation requires an execution adapter for its technology-specific semantics.")
        pending_controls()
        return True
    if technology == "Excel" and (category == "Date and Time" or operation == TEXT_FORMAT):
        excel_calendar_control(operation, table, pin=pin, role=role, revision=revision, scope=f"{scope}:{operation}")
        return True
    if technology == "Excel" and category == "Text Functions":
        excel_text_control(operation, table, pin=pin, role=role, revision=revision, scope=f"{scope}:{operation}")
        return True
    if technology == "Excel" and category == "Logical Functions":
        excel_logic_control(operation, table, pin=pin, role=role, revision=revision, scope=f"{scope}:{operation}")
        return True
    if technology == "Excel" and category == "Mathematical Functions" and operation in ARGUMENTS:
        excel_math_control(operation, table, pin=pin, role=role, revision=revision, scope=f"{scope}:{operation}")
        return True
    if technology == "Excel" and operation in EXCEL_OPERATIONS.get(category, ()):
        excel_operation_control(operation, table, pin=pin, role=role, revision=revision, scope=f"{scope}:{operation}")
        return True
    custom_analytics_control(technology, table, pin=pin, role=role, revision=revision,
                             record_count=record_count, scope=f"{scope}:{operation}", preset=operation)
    return True


def excel_operation_control(operation, table, *, pin, role, revision, scope):
    fields = tuple(table.columns)
    updated_frame_preview(scope)
    count_criteria = operation in CRITERIA and operation.startswith("COUNT")
    first = None if count_criteria else st.selectbox("Input field", fields, index=None, key=f"{scope}:field")
    second = (st.selectbox("Second input field", fields, index=None, key=f"{scope}:second")
              if operation in PAIRED else None)
    columns = (first, second) if operation in PAIRED else () if count_criteria else (first,)
    conditions = ()
    if operation in CRITERIA:
        st.caption("All criteria must match. Equality supports case-insensitive text, * and ? wildcards, and ~ escapes. "
                   "Ordered comparisons require decimals. Numeric text is eligible.")
        size = 1 if operation in SINGLE_CRITERION else st.number_input(
            "Conditions", min_value=1, max_value=8, step=1, key=f"{scope}:criteria-size")
        pairs = []
        for index in range(size):
            field, operator, value = st.columns(3)
            name = field.selectbox(f"Criteria field {index + 1}", fields, index=None, key=f"{scope}:criteria-field:{index}")
            compare = operator.selectbox(f"Operator {index + 1}", CRITERIA_OPERATORS, key=f"{scope}:criteria-op:{index}")
            literal = value.text_input(f"Criteria value {index + 1}", max_chars=250, key=f"{scope}:criteria-value:{index}")
            pairs.append((name, compare, literal))
        if any(name is None for name, _, _ in pairs):
            pending_controls("Select all criteria fields.")
            return
        conditions = tuple(pairs)
        columns = tuple(dict.fromkeys((*columns, *(name for name, _, _ in pairs))))
    parameter = None
    if operation == "PERCENTILE":
        parameter = st.number_input("Percentile fraction", 0.0, 1.0, 0.5, key=f"{scope}:parameter")
    elif operation == "QUARTILE":
        parameter = st.number_input("Quartile", 0, 4, 2, key=f"{scope}:parameter")
    elif operation in {"LARGE", "SMALL"}:
        parameter = st.number_input("Position", min_value=1, step=1, key=f"{scope}:parameter")

    st.caption("Compatible dataset semantics. Numeric operations parse eligible decimal text and omit unusable inputs "
               "or incomplete pairs. Whitespace-only inputs count as blank. MODE returns the smallest tied mode. "
               "RANK uses descending competition rank and returns eligible source rows.")
    if None in columns:
        pending_controls("Select all required input fields.")
        return
    operands = [f"Dataset[{column}]" for column in columns]
    if conditions:
        condition_operands = []
        for name, operator, literal in conditions:
            escaped = (("" if operator == "=" else operator) + literal).replace('"', '""')
            condition_operands.extend((f"Dataset[{name}]", f'"{escaped}"'))
        if operation in {"SUMIF", "AVERAGEIF"}:
            operands = [*condition_operands, f"Dataset[{first}]"]
        else:
            operands = ([] if count_criteria else [f"Dataset[{first}]"]) + condition_operands
    if parameter is not None:
        operands.append(str(parameter))
    formula = f"={operation}({', '.join(operands)})"
    st.code(formula, language=None)
    context = pin, columns, parameter, conditions
    position = tuple(fields.index(column) for column in columns)

    def calculate(evidence=None):
        inputs = ((row_id, tuple(row[index] for index in position)) for row_id, row in _records(table))
        if conditions:
            return evaluate_criteria(operation, columns, inputs, conditions=conditions, evidence=evidence)
        return evaluate_excel(operation, columns, inputs, parameter=parameter, evidence=evidence)

    numeric_inputs = (() if operation in COUNTING or count_criteria else
                      ((first, "input"), (second, "second input")) if second is not None else ((first, "input"),))
    valid = not numeric_inputs or numeric_fields_valid(table, pin, operation, numeric_inputs)
    validate, analyse, add, report = formula_action_slots()
    if validate.button("Validate & Preview", key=f"{scope}:run", disabled=not valid, width="stretch"):
        st.session_state.pop(f"{scope}:analysis", None)
        st.session_state.pop(f"{scope}:result", None)
        try:
            with st.spinner("Evaluating the full revision…"):
                st.session_state[f"{scope}:result"] = context, calculate()
        except (ValueError, OSError, sqlite3.Error, DecimalException) as error:
            st.error(str(error) if isinstance(error, ValueError) else "The calculation exceeded its numeric or storage limits.")
    saved = st.session_state.get(f"{scope}:result")
    ready = bool(saved and saved[0] == context)
    if analyse.button("View Analysis", key=f"{scope}:view-analysis", disabled=not ready, width="stretch"):
        st.session_state[f"{scope}:analysis"] = context
    writable = ready and bool(saved[1].result_records) and (
        operation == "RANK" or (
            saved[1].source_records and saved[1].result_records == 1 and saved[1].rows[0][0] is not None
        )
    )
    writable = writable and column_target_is_current(role, revision)
    requested = add.button("Add to Column", key=f"{scope}:add-column", disabled=not writable, width="stretch",
                           help="Requires a usable scalar or source-aligned ranks on the current revision.")
    reporting = report.button("Add to Report", key=f"{scope}:collect", disabled=not ready, width="stretch")
    if not ready:
        return
    result = saved[1]
    if st.session_state.get(f"{scope}:analysis") == context:
        st.markdown("#### Calculation analysis")
        st.caption(f"{operation} · {role} revision {revision} · {result.source_records - result.included:,} excluded records.")
    st.caption(f"{result.included:,} eligible of {result.source_records:,} source records · "
               f"{result.result_records:,} result records.")
    st.dataframe([dict(zip(result.columns, row, strict=True)) for row in result.rows], hide_index=True)
    if writable and operation == "RANK":
        def stream_pairs(sink):
            calculate(lambda row: sink(row["row"], str(row["rank"])) if row["kind"] == "rank_result" else None)

        aligned_column(formula, stream_pairs=stream_pairs, config_field=columns[0], fields=fields,
                       role=role, revision=revision, scope=scope, signature=context, requested=requested)
    if writable and operation != "RANK":
        broadcast_scalar(formula, technology="Excel", config_field=columns[0], value=result.rows[0][0],
                         fields=fields, role=role, revision=revision, scope=scope, requested=requested)
    collect_model_result(f"Excel · {operation}", role, revision, formula, columns, result,
                         {"technology": "Excel", "parameter": parameter, "conditions": conditions}, key=scope, stream_rows=calculate, requested=reporting)


def unavailable_inventory_control(technology, category, scope):
    operations = INVENTORY[technology].get(category)
    if not operations:
        return False
    st.selectbox("Select Operation", operations, format_func=lambda item: f"{item} · unavailable",
                 key=f"{scope}:unavailable")
    st.info("This category still requires an execution adapter for the requested technology semantics.")
    pending_controls()
    return True


def requested_catalogue(technology, scope):
    panel = st.expander("Complete technology catalogue", on_change="rerun", key=f"{scope}:catalogue")
    if panel.open:
        with panel:
            st.caption("Owner-requested capabilities. Use the operations and Custom Analytics syntax controls to see the executable subset.")
            st.markdown(REQUESTED_CATALOGUE[technology])
