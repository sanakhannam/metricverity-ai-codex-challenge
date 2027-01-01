"""Shared SQL Formula Studio editor, query presets and captured result evidence."""

from concurrent.futures import Future
import csv
import json
from math import isfinite
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
from uuid import uuid4

import streamlit as st

from metricverity.formula_studio_ui import formula_action_slots

from metricverity.column_compatibility import compatibility, compatibility_message
from metricverity.custom_analytics import examples, execute_sql
from metricverity.exports import spreadsheet_text
from metricverity.integration_result import save_connected_result
from metricverity.result_columns_ui import aligned_column, column_target_is_current, broadcast_scalar, updated_frame_preview
from metricverity.model_receipts_ui import collect_model_result
from metricverity.sql_capture import SQLCapture
from metricverity.sql_presets import COMPARISONS, DISPLAY_FIELDS, TYPES, WINDOWS, build_query
from metricverity.table_integration_ui import _records
from metricverity.workspace_download import issue


def query_configuration(preset, columns, scope):
    if preset == "Standard and recursive CTEs":
        mode = st.radio("CTE mode", ("Standard", "Bounded recursive sequence"), horizontal=True, key=f"{scope}:cte")
        if mode == "Bounded recursive sequence":
            count = st.number_input("Sequence rows", min_value=1, max_value=10_000, value=10, key=f"{scope}:sequence")
            return build_query(preset, columns, {"recursive": True, "number": count})
    if preset in DISPLAY_FIELDS:
        fields = st.multiselect("Output fields", columns, default=columns[:1], key=f"{scope}:fields")
        return build_query(preset, columns, {"fields": fields}) if fields else None
    primary = "Order field" if preset in WINDOWS else "Input field"
    selected = st.selectbox(primary, columns, index=None, key=f"{scope}:field")
    config = {"field": selected}
    second_field = preset in {"AND", "OR", "CONCAT", "PIVOT", "date difference", "Cohort analysis", "retention"}
    if second_field or preset in WINDOWS:
        config["second"] = st.selectbox("Partition field (optional)" if preset in WINDOWS else "Second input field",
                                        columns, index=None, key=f"{scope}:second")
    needs_measure = preset in {"LAG", "LEAD", "FIRST_VALUE", "LAST_VALUE", "running totals and moving averages", "period growth"}
    if needs_measure:
        config["measure"] = st.selectbox("Measure field", columns, index=None, key=f"{scope}:measure")
    if selected is None or (second_field and config["second"] is None) or (needs_measure and config["measure"] is None):
        return None
    if preset in {"ORDER BY", "LIMIT", "TOP", "OFFSET"} | WINDOWS:
        config["direction"] = st.selectbox("Sort direction", ("ASC", "DESC"), key=f"{scope}:direction")
    if preset in {"LIMIT", "TOP", "OFFSET", "HAVING", "NTILE", "ROUND", "MOD", "POWER", "SUBSTRING",
                  "date addition", "running totals and moving averages"}:
        label = {
            "HAVING": "Minimum group size", "NTILE": "Buckets", "OFFSET": "Rows to skip", "ROUND": "Decimal places",
            "MOD": "Divisor", "POWER": "Exponent", "SUBSTRING": "Start position", "date addition": "Days to add",
            "running totals and moving averages": "Trailing rows",
        }.get(preset, "Row limit")
        config["number"] = st.number_input(label, min_value=0 if preset in {"ROUND", "OFFSET"} else 1, max_value=1_000_000, value=10,
                                           step=1, key=f"{scope}:number")
    if preset == "SUBSTRING":
        config["length"] = st.number_input("Length", min_value=0, max_value=32767, value=1, key=f"{scope}:length")
    if preset in {"WHERE", "AND", "OR", "NOT", "CASE WHEN"}:
        config["comparison"] = st.selectbox("Comparison", COMPARISONS, key=f"{scope}:comparison")
    if preset in {"WHERE", "AND", "OR", "NOT", "CASE WHEN", "IN", "NOT IN", "BETWEEN", "LIKE", "EXISTS",
                  "nested and EXISTS subqueries", "COALESCE", "NULLIF", "PIVOT", "REPLACE"}:
        config["value"] = st.text_input("Literal value", max_chars=250, key=f"{scope}:value")
    if preset in {"AND", "OR", "CASE WHEN", "IN", "NOT IN", "BETWEEN", "PIVOT", "REPLACE"}:
        config["other"] = st.text_input("Second literal value", max_chars=250, key=f"{scope}:other")
    if preset == "CASE WHEN":
        config["otherwise"] = st.text_input("Else result", max_chars=250, key=f"{scope}:else")
    if preset in {"CAST", "CONVERT"}:
        config["type"] = st.selectbox("Target SQLite type", TYPES, key=f"{scope}:type")
    if preset == "Date extraction":
        config["date_part"] = st.selectbox("Date part", ("%Y", "%m", "%d"), key=f"{scope}:date-part")
    return build_query(preset, columns, config)


def sql_control(table, *, pin, role, revision, scope, references=None, connect_reference=None, preset=None):
    columns = tuple(table.columns)
    if notice := st.session_state.pop("sql-connected-notice", None):
        st.success(notice)
    primary = None
    extra = ()
    if preset is None and st.checkbox("Use a reference table", key=f"{scope}:enable-reference"):
        with st.container(border=True, key=f"{scope}:reference-box"):
            st.markdown("#### Reference Table")
            references = references or {}
            primary = st.selectbox("SQL reference table", tuple(references), index=None,
                                   key=f"{scope}:reference", disabled=not references)
            if connect_reference is not None:
                connect_reference()
            if primary is not None:
                eligible = tuple(name for name in references if name != primary)
                extra = tuple(st.multiselect("Additional SQL tables", eligible, key=f"{scope}:additional"))
                st.caption(" · ".join(f"{alias}: {name}" for alias, name in zip(
                    ("reference", *(f"reference_{index}" for index in range(2, len(extra) + 2))),
                    (primary, *extra), strict=True,
                )))
    st.caption("Read-only SQLite. Input fields are text and empty cells become NULL. "
               "Window ordering uses imported text unless the query casts it. Add a tie-breaker in custom SQL when order matters.")
    parameters = ()
    query = ""
    numeric_fields = ()
    st.markdown("#### Generated Formula / Code")
    if preset is None:
        field = st.selectbox("Field for syntax examples", columns, key=f"{scope}:example")
        st.code("\n".join(examples("SQL", field)), language="sql")
        query = st.text_area("Custom expression or query", max_chars=4000, key=f"{scope}:expression")
    else:
        try:
            configured = query_configuration(preset, columns, scope)
        except ValueError as error:
            st.warning(str(error))
            configured = None
        if configured is not None:
            query, parameters = configured
            st.code(query, language="sql")
            if parameters:
                st.caption("Bound values · " + json.dumps(parameters, ensure_ascii=False))
            if note := {
                "TOP": "Uses ordered SQLite LIMIT without WITH TIES or PERCENT.",
                "CONVERT": "Uses SQLite CAST without SQL Server formatting or conversion styles.",
                "PIVOT": "Counts rows for two explicit category values in each group.",
                "UNPIVOT": "Emits field/value pairs and retains NULL values.",
                "Standard and recursive CTEs": "The recursive preset generates a sequence capped at 10,000 rows. Arbitrary recursive queries remain disabled.",
            }.get(preset):
                st.caption(note)
            query, numeric_fields = _validate_named_inputs(preset, table, pin, scope, query)
        else:
            st.caption("Configure the inputs to generate SQL.")
    bindings = tuple((name, references[name][0]) for name in (primary, *extra) if name is not None)
    context = scope, pin, query, parameters, bindings
    state = st.session_state
    cache_key = "workspace4-sql-capture"
    job_key = "workspace4-sql-job"
    job = state.get(job_key)
    if job and job[0] != context:
        job[2].set()
        state.pop(job_key)
        job = None
    if job is not None:
        submitted, future, cancel = job
        if future.done():
            job = None
            state.pop(job_key)
            try:
                result, capture, path, capture_id = future.result()
                if cancel.is_set():
                    capture.cleanup()
                    raise ValueError("The SQL query was cancelled.")
            except (ValueError, OSError, sqlite3.Error) as error:
                st.error(str(error) if isinstance(error, ValueError) else "The selected revision could not be read.")
            else:
                state[cache_key] = submitted, result, capture, path, capture_id
    saved = state.get(cache_key)
    available_result = bool(saved and saved[0][:2] == context[:2])
    current = available_result and saved[0] == context
    scalar = aligned = False
    if current:
        result, path = saved[1], saved[3]
        scalar = (
            (preset is None or preset in {"SUM", "AVG", "MIN", "MAX", "COUNT", "COUNT DISTINCT"})
            and not result.lineage_tables and result.source_records and result.result_records == 1
            and len(result.columns) == 1 and type(result.rows[0][0]) in {int, float} and isfinite(result.rows[0][0])
        )
        aligned = bool(path is not None and result.lineage_tables == ("dataset",)
                       and len(result.columns) == 1 and result.result_records)
    if (scalar or aligned) and not column_target_is_current(role, revision):
        scalar = aligned = False
    validate, analyse, add, report = formula_action_slots()
    if validate.button("Validate & Preview", key=f"{scope}:run", disabled=not query.strip() or job is not None, width="stretch"):
        inputs = tuple(references[name][1] for name in (primary, *extra) if name is not None)
        cancel = Event()
        future = Future()
        Thread(target=_capture_query, args=(future, cancel, query, parameters, table, inputs, numeric_fields),
               daemon=True, name="metricverity-sql").start()
        job = state[job_key] = (context, future, cancel)
    analysis_key = f"{scope}:analysis"
    if analyse.button("View Analysis", key=analysis_key, disabled=not current, width="stretch"):
        state[f"{analysis_key}:capture"] = saved[-1]
    add_requested = add.button("Add to Column", key=f"{scope}:column", disabled=not (scalar or aligned), width="stretch")
    report_requested = report.button("Add to Report", key=f"{scope}:report", disabled=not current, width="stretch")
    updated_frame_preview(scope)
    if job is not None:
        _sql_job_status(job[1], job[2], scope)
    if not available_result:
        return
    saved_context, result, capture, path, capture_id = saved
    if not current:
        st.info("Showing the previous successful result for this selected revision.")
    _, _, query, parameters, bindings = saved_context
    if current and state.get(f"{analysis_key}:capture") == capture_id:
        st.markdown("#### SQL Result Analysis")
        st.caption("This table shows the result captured by the validated query over the selected revisions.")
        st.code(query, language="sql")
    st.caption(f"{result.source_records:,} source records · {result.result_records:,} result records.")
    if result.reference_records is not None:
        names = bindings[0][0] if len(bindings) == 1 else "the selected references"
        st.caption(f"{result.reference_records:,} reference records in {names}.")
    labels = result.columns if len(set(result.columns)) == len(result.columns) else tuple(
        f"{index + 1} · {name}" for index, name in enumerate(result.columns))
    st.dataframe([dict(zip(labels, row, strict=True)) for row in result.rows], hide_index=True)
    if scalar:
        broadcast_scalar(query, technology="SQL", config_field=st.session_state.get(f"{scope}:field", columns[0]),
                              value=result.rows[0][0], fields=columns, role=role, revision=revision, scope=scope, requested=add_requested)
    if aligned:
        def stream_pairs(sink):
            with path.open(encoding="utf-8") as source:
                for line in source:
                    item = json.loads(line)
                    value = item["values"][0]
                    sink(item["parent_rows"]["dataset"], None if value is None else str(value))

        aligned_column(query, stream_pairs=stream_pairs, config_field=columns[0], fields=columns,
                       role=role, revision=revision, scope=scope, signature=saved_context, requested=add_requested)
    if current and not (scalar or aligned):
        st.caption("Add to Column requires a supported scalar or one value per identified source row.")
    lineage = ("Stable parent row IDs for " + ", ".join(result.lineage_tables) + "."
               if result.lineage_tables and path is not None else "Exact parent row IDs are unavailable for this capture.")
    st.caption(lineage)
    if path is None:
        st.warning("Exact output exceeded the 32 MiB capture limit. CSV and connected-table creation are unavailable. "
                   "Add to Report saves the bounded preview and complete result count.")
    else:
        _csv_download(path, result.columns, (saved_context, capture_id), scope)
        if result.result_records > 1 or len(result.columns) > 1:
            _save_result_table(path, labels, scope, pin, query, parameters, bindings, capture_id)

    def stream_rows(sink):
        with path.open(encoding="utf-8") as source:
            for line in source:
                sink(json.loads(line))

    collect_model_result(f"SQL · {preset}" if preset else "SQL custom analysis", role, revision, query, columns, result,
                         {"technology": "SQL", "selected_revision": str(revision), "parameters": parameters,
                          "reference_bindings": bindings, "capture_id": capture_id, "complete_result_capture": path is not None, "result_lineage": lineage},
                         key=scope, stream_rows=stream_rows if path is not None and result.result_records else None,
                         requested=report_requested)




def _validate_named_inputs(preset, table, pin, scope, query):
    main_numeric = {"SUM", "AVG", "MIN", "MAX", "ROUND", "ABS", "POWER", "MOD", "FLOOR", "CEILING",
                    "SQRT", "contribution analysis and cumulative distributions"}
    requirements = []
    if preset in main_numeric:
        requirements.append(("field", "input", "numeric"))
    if preset in {"running totals and moving averages", "period growth"}:
        requirements.append(("measure", "measure", "numeric"))
    if preset in {"Date extraction", "date addition", "date difference", "date truncation and current date/time",
                  "period growth", "Cohort analysis", "retention"}:
        key = "second" if preset in {"Cohort analysis", "retention"} else "field"
        requirements.append((key, "date input", "date"))
    if preset == "date difference":
        requirements.append(("second", "second input", "date"))
    numeric_fields = []
    state = st.session_state
    cache = state.get("sql-compatible-fields")
    if not cache or cache[0] != pin:
        cache = state["sql-compatible-fields"] = (pin, {})
    compatible = cache[1]
    for widget, role, kind in requirements:
        field = state[f"{scope}:{widget}"]
        if kind not in compatible:
            compatible[kind] = compatibility(tuple(table.columns), _records(table), kind,
                                             require_clean=kind == "numeric", sqlite_numeric=kind == "numeric")
        if field not in compatible[kind]:
            st.warning(compatibility_message(preset, field, role, kind, compatible[kind]))
            query = ""
        elif kind == "numeric":
            numeric_fields.append(field)
    return query, tuple(numeric_fields)

@st.fragment(run_every=0.4)
def _sql_job_status(future, cancel, scope):
    if future.done():
        st.rerun(scope="app")
    st.caption("Evaluating the complete selected revisions…")
    if st.button("Cancel SQL query", key=f"{scope}:cancel", disabled=cancel.is_set()):
        cancel.set()


def _capture_query(future, cancel, query, parameters, table, inputs, numeric_fields=()):
    capture = TemporaryDirectory(prefix="metricverity-sql-result-")
    path = Path(capture.name) / "rows.jsonl"
    try:
        references = tuple((tuple(item.columns), _records(item)) for item in inputs)
        with path.open("wb") as output:
            writer = SQLCapture(output)
            records = _records(table)
            if numeric_fields:
                positions = {tuple(table.columns).index(name) for name in numeric_fields}
                records = ((row_id, tuple("" if index in positions and not str(value or "").strip() else value
                                          for index, value in enumerate(row))) for row_id, row in records)
            result = execute_sql(query, tuple(table.columns), records,
                                 reference=references[0] if references else None, extra_references=references[1:],
                                 parameters=parameters, on_row=writer.record, cancelled=cancel.is_set,
                                 on_lineage=writer.record)
        if not writer.complete:
            path.unlink()
        future.set_result((result, capture, path if writer.complete else None, uuid4().hex))
    except Exception as error:
        capture.cleanup()
        future.set_exception(error)

def _csv_download(path, columns, context, scope):
    key = "workspace4-sql-download"
    if st.button("Prepare SQL result CSV", key=f"{scope}:csv"):
        from metricverity.disk_workspace_ui import download_lease

        st.session_state.pop(key, None)
        try:
            with TemporaryDirectory(prefix="metricverity-sql-csv-") as directory:
                csv_path = Path(directory) / "result.csv"
                with csv_path.open("w", newline="", encoding="utf-8-sig") as output, path.open(encoding="utf-8") as rows:
                    writer = csv.writer(output)
                    writer.writerow(spreadsheet_text(column) for column in columns)
                    for row in rows:
                        writer.writerow(spreadsheet_text(str(value)) if value is not None else ""
                                        for value in json.loads(row)["values"])
                lease = download_lease("sql")
                lease.close()
                link, revoke = issue(csv_path, "metricverity-sql-result.csv")
                if link:
                    lease.callback(revoke)
                st.session_state[key] = context, link
        except (OSError, ValueError):
            st.error("The SQL result CSV could not be prepared.")
    prepared = st.session_state.get(key)
    if prepared and prepared[0] == context:
        if prepared[1]:
            st.markdown(f"[Download SQL result CSV]({prepared[1]})")


def _save_result_table(path, labels, scope, pin, query, parameters, bindings, capture_id):
    name = st.text_input("Connected result name", max_chars=100, key=f"{scope}:table-name")
    if not st.button("Save as Connected Table", key=f"{scope}:save-table", disabled=not name.strip()):
        return
    columns = tuple(labels)
    if len(query) > 2000:
        st.error("Use at most 2,000 query characters to save row-level lineage in a connected table.")
        return
    normalized = {column.strip().casefold() for column in columns}
    if len(normalized) != len(columns) or "" in normalized:
        st.error("Use unique, nonblank SQL output aliases to save this result as a connected table.")
        return

    def generate(destination, lineage):
        with path.open(encoding="utf-8") as source, destination.open("w", newline="", encoding="utf-8") as output:
            writer = csv.writer(output)
            writer.writerow((*columns, "Integration lineage"))
            for line in source:
                item = json.loads(line)
                metadata = json.loads(lineage)
                if "parent_rows" in item:
                    metadata["parent_rows"] = item["parent_rows"]
                writer.writerow((*("" if value is None else value for value in item["values"]),
                                 json.dumps(metadata, ensure_ascii=False)))

    try:
        save_connected_result(name, generate, {"source_pin": pin, "query": query, "parameters": parameters,
                                               "reference_bindings": bindings, "capture_id": capture_id,
                                               "lineage": "Captured SQL result rows. Parent rows are recorded where proven."}, columns)
    except (ValueError, OSError, sqlite3.Error) as error:
        st.error(str(error) if isinstance(error, ValueError) else "The SQL result table could not be saved.")
    else:
        st.session_state["sql-connected-notice"] = f"Connected {name.strip()}.csv."
        st.rerun()
