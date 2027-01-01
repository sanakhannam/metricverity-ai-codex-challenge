"""Shared integration preview for DataFrame and revision-backed table sources."""

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import streamlit as st

from metricverity.formula_studio_ui import formula_action_slots, pending_controls

from metricverity.disk_relationship_ui import ColumnSource
from metricverity.excel_reference import OPERATIONS as EXCEL_REFERENCE_OPERATIONS
from metricverity.excel_reference_ui import excel_reference_control
from metricverity.integration_result import save_connected_result
from metricverity.ingestion import FileInputError
from metricverity.model_receipts_ui import collect_model_result
from metricverity.operation_catalog import CROSS_TABLE
from metricverity.result_columns_ui import aligned_column, column_target_is_current, updated_frame_preview
from metricverity.requested_operation_inventory import operation_options
from metricverity.table_integration import CSV_ROW_LIMIT, KEYLESS, preview_integration, result_table_columns
from metricverity.workspace_download import issue


def _records(table):
    if isinstance(table, ColumnSource):
        with table.source.owner.reader(table.role, revision=table.revision, include_profile=False) as reader:
            for record in reader.iter_records():
                yield record.source_id, record.values
    else:
        yield from zip(table.index, table.itertuples(index=False, name=None), strict=True)


def formula_integration_control(technology, category, tables, *, pin, scope, report_role,
                                report_revision, connect_reference, selected=None):
    operations = CROSS_TABLE.get((technology, category))
    if not operations:
        return False
    excel_reference = technology == "Excel" and category == "Lookup and Reference"
    supported = (*operations, *EXCEL_REFERENCE_OPERATIONS) if excel_reference else tuple(operations)
    if selected is None:
        selected = st.selectbox("Select Operation", operation_options(technology, category, supported),
                            format_func=lambda label: label if label in supported else f"{label} · unavailable",
                            key=f"{scope}:operation")
    if excel_reference and selected in EXCEL_REFERENCE_OPERATIONS:
        excel_reference_control(selected, tables, pin=pin, role=report_role, revision=report_revision,
                                scope=f"{scope}:{selected}", connect_reference=connect_reference, read_records=_records)
        return True
    if selected not in operations:
        st.info("This integration operation requires an adapter for its technology-specific semantics.")
        pending_controls()
        return True
    integration_preview_control(tables, operation=operations[selected], signature=selected, technology=technology,
                                pin=pin, scope=f"{scope}:{selected}", selection_scope=scope, report_role=report_role,
                                report_revision=report_revision, connect_reference=connect_reference)
    return True


def integration_preview_control(tables, *, operation, signature, technology, pin, scope, selection_scope, report_role,
                                report_revision, connect_reference):
    if notice := st.session_state.pop(f"{scope}:notice", None):
        st.success(notice)
    with st.container(border=True, key=f"{selection_scope}:configuration"):
        st.caption("MetricVerity compatibility mode. Field matching uses exact values and the selected revisions.")
        source = st.selectbox("Integration source table", tuple(tables), key=f"{selection_scope}:source")
        if operation == "Self join":
            target = source
        else:
            with st.container(border=True, key=f"{selection_scope}:reference-box"):
                st.markdown("#### Reference Table")
                candidates = tuple(name for name in tables if name != source)
                target = st.selectbox("Integration reference table", candidates,
                                      disabled=not candidates, key=f"{selection_scope}:target:{bool(candidates)}")
                connect_reference()
                if not target:
                    st.caption("Connect another table to configure this operation.")
                    pending_controls("Connect another table.")
                    return
        left, right = tables[source], tables[target]
        left_keys = right_keys = ()
        if operation not in KEYLESS:
            st.caption("Blank keys never match.")
            multiple = st.checkbox("Use multiple matching fields", key=f"{selection_scope}:multiple")
            if multiple:
                st.caption("Select matching fields in the same order.")
                left_keys = tuple(st.multiselect("Source key fields", tuple(left.columns),
                                                 key=f"{selection_scope}:left:{source}"))
                right_keys = tuple(st.multiselect("Reference key fields", tuple(right.columns),
                                                  key=f"{selection_scope}:right:{target}"))
            else:
                left_key = st.selectbox("Source key field", tuple(left.columns), index=None,
                                        key=f"{selection_scope}:single-left:{source}")
                right_key = st.selectbox("Reference key field", tuple(right.columns), index=None,
                                         key=f"{selection_scope}:single-right:{target}")
                left_keys = (left_key,) if left_key is not None else ()
                right_keys = (right_key,) if right_key is not None else ()
        by_position = technology == "SQL"
        reference_output = None
        if operation in {"Append", "Union", "Intersect", "Except"}:
            alignment = "Columns align by position." if by_position else "Columns align by name."
            st.caption(f"{alignment} UNION ALL or append preserves duplicates. Distinct set operations compare complete rows.")
        elif operation == "Lookup":
            st.caption("Exact lookup keeps every source row and requires unique nonblank reference keys.")
            field = st.selectbox("Lookup return field", tuple(right.columns), key=f"{selection_scope}:return:{target}")
            reference_output = (field,)
        elif operation == "Cross join":
            st.caption("Cross join pairs every source record with every reference record.")
        state_key = f"{scope}:result"
        link_key = f"{scope}:download"
        context = (pin, tuple(tables), operation, source, target, left_keys, right_keys, reference_output)

        def execute(**kwargs):
            return preview_integration(operation, tuple(left.columns), tuple(right.columns), _records(left),
                                       _records(right), left_keys, right_keys, set_by_position=by_position,
                                       reference_output=reference_output, **kwargs)
        if operation == "Lookup":
            updated_frame_preview(scope)
        ready = operation in KEYLESS or (bool(left_keys) and len(left_keys) == len(right_keys))
        saved = st.session_state.get(state_key)
        available_result = bool(saved and saved[0] == context)
        can_align = available_result and operation == "Lookup" and source == next(iter(tables)) and saved[1].matched_source
        can_align = can_align and column_target_is_current(report_role, report_revision)
        if technology == "SQL":
            st.markdown("#### Generated Formula / Code")
            st.code(signature, language="sql")
        validate, analysis, add, report = formula_action_slots()
        preview = validate.button("Validate & Preview", key=f"{scope}:preview", width="stretch", disabled=not ready)
        if analysis.button("View Analysis", key=f"{scope}:analysis", width="stretch", disabled=not available_result):
            st.session_state[f"{scope}:analysis-result"] = context
        column_requested = add.button("Add to Column", key=f"{scope}:column", width="stretch", disabled=not can_align,
                                      help="Requires a proven value for each identified source row. Use a connected table for expanded results.")
        report_requested = report.button("Add to Report", key=f"{scope}:report", width="stretch",
                                         disabled=not available_result)
        if preview:
            st.session_state.pop(state_key, None)
            st.session_state.pop(link_key, None)
            try:
                with st.spinner("Scanning the selected table revisions…"):
                    result = execute()
                st.session_state[state_key] = context, result
                st.rerun()
            except (ValueError, OSError, sqlite3.Error) as error:
                st.error(str(error) if isinstance(error, ValueError) else "The selected tables could not be scanned.")
        saved = st.session_state.get(state_key)
        if not saved or saved[0] != context:
            return
        _, result = saved
        if st.session_state.get(f"{scope}:analysis-result") == context:
            st.markdown("#### Integration analysis")
            st.caption(f"{signature} uses the configured table revisions and matching rules.")
        st.metric("Result records", f"{result.result_rows:,}")
        st.caption(f"Source records {result.source_rows:,} · Reference records {result.reference_rows:,}")
        if result.matched_source is not None:
            st.caption(f"Source matched {result.matched_source:,} · Unmatched {result.source_rows - result.matched_source:,} · "
                       f"Reference matched {result.matched_reference:,} · Unmatched {result.reference_rows - result.matched_reference:,}")
            if result.matched_pairs > result.matched_source:
                st.warning("Some source rows match more than one reference row. The join multiplies those source rows.")
        if result.blank_source is not None:
            st.caption(f"Blank keys · Source {result.blank_source:,} · Reference {result.blank_reference:,}. "
                       f"Repeated key rows · Source {result.repeated_source:,} · Reference {result.repeated_reference:,}.")
        st.dataframe([dict(zip(result.columns, row, strict=True)) for row in result.rows], hide_index=True)
        st.caption(f"Showing {len(result.rows):,} preview records. Result counts cover both complete tables.")
        if can_align:
            def stream_pairs(sink):
                def append(row):
                    values = row["values"]
                    sink(values[0], None if values[-1] is None else str(values[-1]))

                execute(evidence_sink=append)

            aligned_column(signature, stream_pairs=stream_pairs, config_field=left_keys[0], fields=tuple(left.columns),
                           role=report_role, revision=report_revision, scope=scope, signature=context, requested=column_requested)
        provenance = {"source_table": source, "reference_table": target, "operation": operation, "signature": signature,
                      "source_keys": left_keys, "reference_keys": right_keys, "reference_output": reference_output,
                      "set_alignment": "position" if by_position else "name", "source_pin": pin,
                      "parents": [
                          {"identity": item.source.identity, "revision": item.revision}
                          if isinstance(item, ColumnSource) else
                          {"identity": pin[0], "revision": report_revision} if label == next(iter(tables)) else
                          {"identity": tuple(pin[-1])[tuple(tables).index(label) - 1], "revision": "Original"}
                          for label, item in ((source, left), (target, right))
                      ]}
        collect_model_result(operation, report_role, report_revision, signature,
                             result.columns, result, provenance, key=scope,
                             stream_rows=lambda sink: execute(evidence_sink=sink), requested=report_requested)
        if operation not in {"Intersect", "Except"} and 0 < result.result_rows <= CSV_ROW_LIMIT:
            name = st.text_input("Connected result name", max_chars=100, key=f"{scope}:name")
            if st.button("Save as Connected Table", key=f"{scope}:save", disabled=not name.strip()):
                def generate(path, lineage):
                    execute(csv_path=path, lineage=lineage)

                try:
                    with st.spinner("Saving the complete result and its lineage…"):
                        columns = result_table_columns(operation, result.columns)
                        lineage = provenance
                        if operation == "Union":
                            lineage = {**provenance, "parent_row_ids": "Earliest matching row per input; counts cover all matching rows."}
                        save_connected_result(name, generate, lineage, columns)
                except (ValueError, OSError, sqlite3.Error, FileInputError) as error:
                    st.error(str(error) if isinstance(error, (ValueError, FileInputError)) else
                             "The result table could not be saved.")
                else:
                    st.session_state[f"{scope}:notice"] = f"Connected {name.strip()}.csv with {result.result_rows:,} result records."
                    st.rerun()
        if st.button("Prepare result CSV", key=f"{scope}:csv",
                     disabled=result.result_rows > CSV_ROW_LIMIT):
            from metricverity.disk_workspace_ui import download_lease

            st.session_state.pop(link_key, None)
            try:
                with TemporaryDirectory(prefix="metricverity-integration-csv-") as directory:
                    path = Path(directory) / "integration.csv"
                    execute(csv_path=path)
                    lease = download_lease("integration")
                    lease.close()
                    link, revoke = issue(path, "metricverity-integration.csv")
                    if link:
                        lease.callback(revoke)
                    st.session_state[link_key] = context, link
            except (ValueError, OSError, sqlite3.Error) as error:
                st.error(str(error) if isinstance(error, ValueError) else "The result CSV could not be prepared.")
        if result.result_rows > CSV_ROW_LIMIT:
            st.caption(f"CSV export supports up to {CSV_ROW_LIMIT:,} result records.")
        prepared = st.session_state.get(link_key)
        if prepared and prepared[0] == context:
            if prepared[1]:
                st.markdown(f"[Download integration CSV]({prepared[1]})")
