"""Formula Studio controls for named Excel lookup and tabular references."""

from dataclasses import asdict
import json
import sqlite3

import streamlit as st

from metricverity.formula_studio_ui import formula_action_slots

from metricverity.formulas import numeric_input
from metricverity.disk_relationship_ui import ColumnSource
from metricverity.excel_reference import LOOKUPS, ReferencePlan, evaluate_reference
from metricverity.model_receipts_ui import collect_model_result
from metricverity.result_columns_ui import aligned_column, column_target_is_current, broadcast_scalar, updated_frame_preview


MODES = {
    "VLOOKUP": ("Exact", "Ascending floor", "Wildcard"),
    "HLOOKUP": ("Exact", "Ascending floor", "Wildcard"),
    "LOOKUP": ("Ascending floor",),
    "MATCH": ("Exact", "Ascending floor", "Descending ceiling", "Wildcard"),
    "XMATCH": ("Exact", "Exact or next smaller", "Exact or next larger", "Wildcard"),
}


def plan_control(operation, active_fields, reference_fields, scope):
    def integer(label, key, *, minimum=1, default=1):
        return st.number_input(label, min_value=minimum, max_value=1_000_000_000, value=default, step=1,
                               key=f"{scope}:{key}")

    def field(label, key):
        return st.selectbox(label, reference_fields, index=None, key=f"{scope}:{key}")

    settings = {}
    if operation in LOOKUPS:
        match = st.selectbox("Match mode", MODES[operation], key=f"{scope}:match")
        if operation == "XMATCH":
            search = st.selectbox("Search order", ("First", "Last"), key=f"{scope}:search")
        else:
            search = "Last" if match in ("Ascending floor", "Descending ceiling") else "First"
        key_type = ("Text" if match == "Wildcard" else st.selectbox(
            "Lookup key type", ("Text", "Number"), key=f"{scope}:key-type"))
        settings.update(match=match, search=search, key_type=key_type)
    if operation in ("HLOOKUP", "INDEX", "OFFSET", "INDIRECT"):
        st.caption("Fields define columns A, B, C and onward in selection order. Row 1 is the first retained record.")
        selected = tuple(st.multiselect("Ordered range fields", reference_fields, max_selections=32, key=f"{scope}:range"))
    elif operation in ("VLOOKUP", "LOOKUP"):
        selected = field("Reference lookup field", "lookup"), field("Reference return field", "return")
    else:
        selected = (field("Reference lookup field", "lookup"),)
    if operation == "HLOOKUP":
        settings.update(row=integer("Header row position", "row"), height=integer("Return row within range", "return-row"))
    elif operation in ("INDEX", "OFFSET"):
        settings.update(row=integer("Row position" if operation == "INDEX" else "Anchor row", "row"),
                        column=integer("Column position" if operation == "INDEX" else "Anchor column", "column"))
        if operation == "OFFSET":
            settings.update(row_offset=integer("Row offset", "row-offset", minimum=-1_000_000_000, default=0),
                            column_offset=integer("Column offset", "column-offset", minimum=-1_000_000_000, default=0),
                            height=integer("Range height", "height"), width=integer("Range width", "width"))

    if operation in (*LOOKUPS, "INDIRECT"):
        label = "A1 reference" if operation == "INDIRECT" else "Lookup value"
        mode = ("Constant" if settings.get("match") == "Wildcard" else
                st.selectbox(f"{label} source", ("Column", "Constant"), key=f"{scope}:source-mode"))
        if mode == "Column":
            source_field = st.selectbox(f"{label} field", active_fields, index=None, key=f"{scope}:source-field")
            if source_field is None:
                return None
            settings["source_field"] = source_field
        else:
            settings["literal"] = st.text_input(f"{label} constant", max_chars=250, key=f"{scope}:constant")
            if not settings["literal"].strip():
                return None
    if not selected or None in selected:
        return None
    return ReferencePlan(operation, selected, **settings)


def excel_reference_control(operation, tables, *, pin, role, revision, scope, connect_reference, read_records):
    active_label = next(iter(tables))
    active = tables[active_label]
    fields = tuple(active.columns)
    target = st.selectbox("Lookup reference table", tuple(tables), key=f"{scope}:target")
    connect_reference()
    reference = tables[target]
    reference_fields = tuple(reference.columns)
    target_pin = ((reference.source.identity, reference.role, reference.revision) if isinstance(reference, ColumnSource)
                  else pin[:3] if target == active_label else (pin[-1][tuple(tables).index(target) - 1], "Original"))
    updated_frame_preview(scope)
    plan = plan_control(operation, fields, reference_fields, f"{scope}:plan:{target}")
    settings = asdict(plan) if plan else {}
    settings.pop("operation", None)
    formula = f"={operation}({json.dumps({'table': target, **settings}, ensure_ascii=False)})" if plan else ""
    if formula:
        st.code(formula, language=None)
    state = st.session_state
    result_key, analysis_key = f"{scope}:result", f"{scope}:analysis"
    context = pin, target_pin, plan
    saved = state.get(result_key)
    available = bool(plan and saved and saved[0] == context)

    def calculate(sink=None):
        return evaluate_reference(plan, fields, read_records(active), reference_fields, read_records(reference),
                                  evidence=sink)

    validate, analyse, apply, report = formula_action_slots()
    if validate.button("Validate & Preview", key=f"{scope}:run", disabled=plan is None, width="stretch"):
        state.pop(result_key, None)
        state.pop(analysis_key, None)
        try:
            with st.spinner("Scanning the selected revisions…"):
                saved = context, calculate()
        except (ValueError, OSError, sqlite3.Error) as error:
            st.error(str(error) if isinstance(error, ValueError) else "The selected revisions could not be read.")
            available = False
        else:
            state[result_key] = saved
            available = True
    if analyse.button("View Analysis", key=f"{scope}:view-analysis", disabled=not available, width="stretch"):
        state[analysis_key] = context
    aligned = available and plan.source_field is not None and saved[1].included > 0
    scalar = None
    if available and plan.source_field is None and saved[1].result_records == 1 and saved[1].included:
        raw_value = saved[1].rows[0][-2]
        scalar, _ = numeric_input(raw_value)
        if scalar is not None and format(scalar, "f") != raw_value:
            scalar = None
    can_apply = bool(fields and len(formula) <= 4000 and (aligned or (
        scalar is not None and (not scalar or abs(scalar.adjusted()) <= 300))))
    can_apply = can_apply and column_target_is_current(role, revision)
    if not can_apply:
        scalar, aligned = None, False
    requested = apply.button("Add to Column", key=f"{scope}:add-column", disabled=not can_apply, width="stretch")
    reporting = report.button("Add to Report", key=f"{scope}:collect", disabled=not available, width="stretch")
    if not available:
        return
    result = saved[1]
    if state.get(analysis_key) == context:
        st.caption(f"{result.included:,} values · {result.result_records:,} results · "
                   f"{result.reference_records:,} reference rows in the selected revision.")
    st.dataframe([dict(zip(result.columns, row, strict=True)) for row in result.rows], hide_index=True)
    if aligned:
        def stream_pairs(sink):
            calculate(lambda row: sink(row["Source Row ID"], row["Result"]) if row["Status"] == "Included" else None)

        aligned_column(formula, stream_pairs=stream_pairs, config_field=plan.source_field, fields=fields,
                       role=role, revision=revision, scope=scope, signature=context, requested=requested)
    elif scalar is not None:
        broadcast_scalar(formula, technology="Excel", config_field=fields[0], value=scalar, fields=fields,
                         role=role, revision=revision, scope=scope, requested=requested)
    can_apply = can_apply and column_target_is_current(role, revision)
    if not can_apply:
        st.caption("Add to Column requires a numeric scalar or usable results aligned to active source rows.")
    collect_model_result(f"Excel · {operation}", role, revision, formula, plan.fields, result,
                         {"operation": operation, "source_table": active_label, "source_pin": pin,
                          "reference_table": target, "reference_pin": target_pin, "arguments": settings},
                         key=scope, stream_rows=calculate, requested=reporting)
