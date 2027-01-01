"""Formula Studio input controls and result actions for Excel text operations."""

from datetime import UTC, datetime
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

import streamlit as st

from metricverity.formula_studio_ui import formula_action_slots

from metricverity.excel_text import (
    DEFAULTS, INTEGER_ARGS, PARAMETERS, SPLIT_COLUMNS, VARIABLE, TextOperand, TextPlan,
    column_value, evaluate_text, write_split_csv,
)
from metricverity.ingestion import FileInputError
from metricverity.integration_result import save_connected_result
from metricverity.model_receipts_ui import collect_model_result
from metricverity.result_columns_ui import aligned_column, column_target_is_current, updated_frame_preview
from metricverity.table_integration import CSV_ROW_LIMIT
from metricverity.table_integration_ui import _records
from metricverity.workspace_download import issue


def operand_control(label, fields, scope, *, default="", from_column=False, delimiter=False):
    mode = st.selectbox(f"{label} source", ("Column", "Constant"), index=0 if from_column else 1,
                        key=f"{scope}:source")
    if mode == "Column":
        name = st.selectbox(f"{label} field", fields, index=None, key=f"{scope}:field")
        if name is None:
            return None
        raw = None
    else:
        name = None
        raw = st.text_input(f"{label} constant", value=default, max_chars=1000, key=f"{scope}:constant",
                            help="Enter an Excel-style numeric argument." if label in INTEGER_ARGS else None)
    as_list = delimiter and st.checkbox(f"{label} is a JSON list", key=f"{scope}:list",
                                       help='Use a JSON array such as [",",";"] or ["\\n"].')
    return TextOperand(name, raw, as_list)


def configure(operation, fields, scope):
    labels = PARAMETERS[operation]
    ignore_empty = ignore_case = False
    error_padding = True
    if operation in VARIABLE:
        count = st.number_input("Text arguments", min_value=1, max_value=16, value=2, key=f"{scope}:count")
        labels = tuple(f"Text {index + 1}" for index in range(count))
        if operation == "TEXTJOIN":
            labels = ("Delimiter", *labels)
            ignore_empty = st.checkbox("Ignore empty values", value=True, key=f"{scope}:empty")
    elif operation == "TEXTSPLIT":
        ignore_empty = st.checkbox("Ignore empty values", key=f"{scope}:empty")
        ignore_case = st.checkbox("Match delimiters without case", key=f"{scope}:match-case")
        error_padding = st.checkbox("Use #N/A padding", value=True, key=f"{scope}:error-pad")
    all_occurrences = operation == "SUBSTITUTE" and st.checkbox("Replace all occurrences", value=True,
                                                               key=f"{scope}:all")
    args = []
    for label in labels:
        if label == "Occurrence" and all_occurrences:
            args.append(TextOperand(literal=None))
        elif label == "Padding" and error_padding:
            args.append(TextOperand(literal="#N/A"))
        else:
            default = DEFAULTS.get((operation, label), "1" if label in INTEGER_ARGS else "")
            args.append(operand_control(label, fields, f"{scope}:{label}", default=default,
                                        from_column=label in {"Text", "Text 1", "First text", "Within text"},
                                        delimiter=label in {"Column delimiter", "Row delimiter"}))
    if None in args:
        return None
    plan = TextPlan(operation, tuple(args), ignore_empty, ignore_case, error_padding)
    if not plan.fields:
        st.info("Select at least one field for a revision-based calculation.")
        return None
    return plan


def split_actions(scope, context, result, calculate, provenance):
    state = st.session_state
    if notice := state.pop(f"{scope}:notice", None):
        st.success(notice)
    within_limit = 0 < result.result_records <= CSV_ROW_LIMIT and result.included > 0
    if not within_limit:
        st.caption(f"CSV and connected results require split cells and at most {CSV_ROW_LIMIT:,} result rows.")
    name = st.text_input("Connected result name", max_chars=96, key=f"{scope}:connected-name")
    if st.button("Save as Connected Table", key=f"{scope}:save", disabled=not within_limit or not name.strip()):
        try:
            with st.spinner("Saving the split result and source lineage…"):
                save_connected_result(name, lambda path, lineage: write_split_csv(path, calculate, lineage=lineage),
                                      provenance, SPLIT_COLUMNS)
        except (ValueError, OSError, sqlite3.Error, FileInputError) as error:
            st.error(str(error) if isinstance(error, (FileInputError, ValueError)) else "The split result could not be saved.")
        else:
            state[f"{scope}:notice"] = f"Connected {name.strip()}.csv with {result.result_records:,} result records."
            st.rerun()
    download_key = f"{scope}:download"
    if st.button("Prepare result CSV", key=f"{scope}:csv", disabled=not within_limit):
        from metricverity.disk_workspace_ui import download_lease

        state.pop(download_key, None)
        try:
            with TemporaryDirectory(prefix="metricverity-excel-text-") as directory:
                path = Path(directory) / "split.csv"
                write_split_csv(path, calculate)
                lease = download_lease("excel-text")
                lease.close()
                link, revoke = issue(path, "metricverity-textsplit.csv")
                if link:
                    lease.callback(revoke)
                state[download_key] = context, link
        except (ValueError, OSError, sqlite3.Error) as error:
            st.error(str(error) if isinstance(error, ValueError) else "The split CSV could not be prepared.")
    prepared = state.get(download_key)
    if prepared and prepared[0] == context:
        if prepared[1]:
            st.markdown(f"[Download result CSV]({prepared[1]})")


def excel_text_control(operation, table, *, pin, role, revision, scope):
    row_output_control(operation, table, pin=pin, role=role, revision=revision, scope=scope,
                       configure_plan=configure, evaluate=evaluate_text)


def row_output_control(operation, table, *, pin, role, revision, scope, configure_plan, evaluate, pin_clock=False):
    fields = tuple(table.columns)
    updated_frame_preview(scope)
    plan = configure_plan(operation, fields, scope)
    formula = plan.formula if plan else ""
    if plan:
        st.code(formula, language=None)
    state = st.session_state
    result_key, analysis_key = f"{scope}:result", f"{scope}:analysis"
    context = pin, plan
    saved = state.get(result_key)
    ready = bool(plan and saved and saved[0] == context)

    stamp = saved[2] if ready and pin_clock else None

    def calculate(sink=None):
        options = {"stamp": stamp} if pin_clock else {}
        return evaluate(plan, fields, _records(table), evidence=sink, **options)

    validate, analyse, apply, report = formula_action_slots()
    if validate.button("Validate & Preview", key=f"{scope}:run", disabled=plan is None, width="stretch"):
        state.pop(result_key, None)
        state.pop(analysis_key, None)
        state.pop(f"{scope}:download", None)
        try:
            with st.spinner("Evaluating the full revision…"):
                if pin_clock:
                    stamp = datetime.now(UTC).replace(microsecond=0)
                saved = context, calculate(), stamp
        except (ValueError, OSError, sqlite3.Error) as error:
            st.error(str(error) if isinstance(error, ValueError) else "The selected revision could not be evaluated.")
            ready = False
        else:
            state[result_key] = saved
            ready = True
    if analyse.button("View Analysis", key=f"{scope}:view-analysis", disabled=not ready, width="stretch"):
        state[analysis_key] = context
    can_apply = ready and saved[1].writable > 0 and bool(fields) and len(formula) <= 4000 and column_target_is_current(role, revision)
    requested = apply.button("Add to Column", key=f"{scope}:add-column", disabled=not can_apply, width="stretch",
                             help="Expanded split cells can be saved as a connected table." if operation == "TEXTSPLIT"
                             else "Requires a usable result aligned to the current revision.")
    reporting = report.button("Add to Report", key=f"{scope}:collect", disabled=not ready, width="stretch")
    if not ready:
        return
    result = saved[1]
    if state.get(analysis_key) == context:
        st.caption(f"{result.included:,} values · {result.result_records:,} results · "
                   f"{result.source_records:,} source rows in revision {revision}.")
        if stamp is not None:
            st.caption(f"Evaluation timestamp: {stamp.isoformat()} (UTC).")
    st.dataframe([dict(zip(result.columns, row, strict=True)) for row in result.rows], hide_index=True)
    if can_apply:
        def stream_pairs(sink):
            calculate(lambda row: sink(row["Source Row ID"], column_value(row["Result"])) if row["Status"] == "Included" else None)

        aligned_column(formula, stream_pairs=stream_pairs, config_field=plan.fields[0] if plan.fields else fields[0], fields=fields,
                       role=role, revision=revision, scope=scope, signature=context, requested=requested)
    provenance = {"operation": operation, "formula": formula, "source_pin": pin, "fields": plan.fields}
    if stamp is not None:
        provenance["evaluation_timestamp_utc"] = stamp.isoformat()
    collect_model_result(f"Excel · {operation}", role, revision, formula, plan.fields, result, provenance,
                         key=scope, stream_rows=calculate, requested=reporting)
    if operation == "TEXTSPLIT":
        st.caption("Each output cell keeps its source row ID and one-based split coordinates.")
        split_actions(scope, context, result, calculate, provenance)
