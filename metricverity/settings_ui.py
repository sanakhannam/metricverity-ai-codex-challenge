"""Dedicated settings and benchmark workspace."""

from decimal import Decimal
import sqlite3
from uuid import uuid4

import streamlit as st

from metricverity.analytics_builder_ui import builder_heading, clear_draft, compact_action_row
from metricverity.dataset_state import confirmed_business_roles, resolve_dataset
from metricverity.automation import available_versions, effective_mapping
from metricverity.automation_config import VERSIONS
from metricverity.benchmarks import LIMIT, METHODS, OPERATIONS, TOLERANCE, external_value, run, run_performance, run_sqlite, run_sqlite_performance
from metricverity.formula_library import TEMPLATES
from metricverity.formulas import FormulaInputs
from metricverity.formatting import count, illustrative_number, money
from metricverity.performance import LIMITATIONS as PERFORMANCE_LIMITS, METHOD, PERFORMANCE, SQLITE_LIMITATIONS
from metricverity.preference_state import save_preferences
from metricverity.preferences import (
    COLOURS, CURRENCIES, DATES, DEFAULTS, EXPORTS, GROUPINGS, MISSING, MODES, PRECISIONS, ROWS,
    THEMES, TIMES, ZONES, timestamp_label,
)
from metricverity.reports import JSON, DatasetRevision, ReportFile, ReportScope, json_bytes, snapshot, store_report

TYPES = ("Calculation Accuracy", "Data Cleaning Accuracy", PERFORMANCE, "End-to-End Workflow",
         "Time Savings")
ORIGIN = "Benchmark Lab"
LIMITATIONS = ("Timing covers the analytical engine call. Peak memory is not measured.",
               "External references are user-supplied. This application does not execute Excel, SQL or Python externally.")


def preferences():
    state = st.session_state
    current = state.get("display-preferences", DEFAULTS)
    prefix = f"settings:{state.get('settings-generation', 0)}"
    if state.pop("settings-saved", False):
        st.success("Settings saved in this workspace.")

    def choice(target, label, key, options, **kwargs):
        options = tuple(options)
        return target.selectbox(label, options, index=options.index(current[key]), key=f"{prefix}:{key}", **kwargs)

    with st.container(border=True):
        st.subheader("General Preferences", anchor=False)
        st.markdown("**Number & Regional Formatting**")
        a, b = st.columns(2)
        precision = choice(a, "Decimal Precision", "precision", PRECISIONS,
                           format_func=lambda value: f"{value} decimal place{'s' if value != 1 else ''}")
        grouping = choice(b, "Number Format", "grouping", GROUPINGS)
        date = choice(a, "Date Format", "date", DATES)
        time = choice(b, "Time Format", "time", TIMES)
        zone = choice(a, "Time Zone", "zone", ZONES)
        currency = choice(b, "Default Currency", "currency", CURRENCIES)
        example = illustrative_number("1234567.636363636363", {**current, "precision": precision, "grouping": grouping})
        st.caption(f"Illustrative number · {example}")
        if currency != CURRENCIES[0]:
            st.caption(f"Illustrative currency · {currency} {example}. Source currency is never inferred or converted.")

        st.markdown("**Analysis & Data Preferences**")
        a, b = st.columns(2)
        mode = choice(a, "Default Analysis Mode", "mode", MODES)
        rows = choice(b, "Default Rows per Page", "rows", ROWS)
        missing = choice(a, "Missing Value Display", "missing", MISSING)
        st.caption("Analysis mode controls KPI setup defaults. Every mode keeps the existing review and confirmation steps.")

        st.markdown("**Appearance & Visualization**")
        a, b = st.columns(2)
        theme = choice(a, "Application Theme", "theme", THEMES)
        colour = choice(b, "Default Chart Colour", "colour", COLOURS)
        b.html(f'<div aria-label="{colour} chart colour preview" style="width:4rem;height:.7rem;'
               f'border-radius:.2rem;background:{COLOURS[colour]}"></div>')

        st.markdown("**Export Preferences**")
        export = choice(st, "Default Export Format", "export", EXPORTS, format_func=EXPORTS.__getitem__)
        reset, save = st.columns(2)
        if reset.button("Reset Defaults", width="stretch"):
            save_preferences(DEFAULTS)
            state["settings-generation"] = state.get("settings-generation", 0) + 1
            st.rerun()
        if save.button("Save Settings", type="primary", width="stretch"):
            save_preferences({
                "precision": precision, "date": date, "rows": rows, "zone": zone, "grouping": grouping,
                "time": time, "currency": currency, "mode": mode, "missing": missing, "theme": theme,
                "colour": colour, "export": export,
            })
            state["settings-saved"] = True
            st.rerun()


def duration_label(row):
    return f"{money(Decimal(row['elapsed_ns']).scaleb(-6))} ms"


def benchmark_status(row):
    if row.get("benchmark_type") == PERFORMANCE:
        return "Records Reconciled" if row["reconciled"] else "Records Do Not Reconcile"
    return "Agrees" if row["agreed"] else "Differs"


def benchmark_result(row, performance_limits):
    if row.get("benchmark_type") == PERFORMANCE:
        st.text(f"{VERSIONS[row['version']]} · {timestamp_label(row['timestamp'])}")
        st.caption(f"Record reconciliation · {count(row['source_records'])} source records · "
                   f"{count(row['records'])} processed · {count(row['excluded'])} explicitly excluded")
        st.caption(f"{count(row['columns'])} columns · {count(row['missing'])} missing cells · "
                   f"{count(row['duplicates'])} duplicate records · {count(row['invalid'])} invalid values "
                   f"in {count(row['validated_cells'])} evaluated cells")
        st.caption(METHOD + ". " + " ".join(performance_limits))
        return
    st.text(f"{row['operation']} · {row['column']} · {VERSIONS[row['version']]}" +
            (f" · Revision {row['revision']}" if row["revision"] is not None else ""))
    st.text(f"{timestamp_label(row['timestamp'])} · {row['method']}")
    st.text(f"Actual Result · {money(row['actual'])} · Reference Result · {money(row['expected'])} · Absolute tolerance {TOLERANCE}")
    st.caption(f"{row['included']} contributing records · {row['records'] - row['included']} excluded · {row['records']} records examined")
    if row["method"] != METHODS[0]:
        st.caption("Reference value supplied by the user.")


def clear_benchmark_configuration():
    state = st.session_state
    clear_draft(state, ("benchmark-config:",))
    state["benchmark-config-generation"] = state.get("benchmark-config-generation", 0) + 1
    state["benchmark-preview"] = None
    state["benchmark-preview-required"] = True


def remove_benchmark(identity, run_id):
    state = st.session_state
    records = state["benchmark-history"][identity]
    records[:] = [row for row in records if row["run_id"] != run_id]
    if state["benchmark-current"].get(identity) == run_id:
        state["benchmark-current"][identity] = None
    state.pop("portable-download", None)


def benchmark(source, review, *, disk=False):
    performance_limits = SQLITE_LIMITATIONS if disk else PERFORMANCE_LIMITS
    state = st.session_state
    identity = source.identity if source else None
    records = state.setdefault("benchmark-history", {}).setdefault(identity, []) if identity else []
    for row in records:
        if "run_id" not in row:
            row["run_id"] = uuid4().hex
    displayed = state.setdefault("benchmark-current", {})
    if identity and identity not in displayed:
        displayed[identity] = records[-1]["run_id"] if records else None
    last = next((row for row in records if row["run_id"] == displayed.get(identity)), None)
    st.html("""
        <style>
        @media (max-width: 480px) {
            :is(.st-key-analytics-heading-benchmark-configuration,
                .st-key-analytics-heading-benchmark-results) h3 {
                font-size: clamp(1rem, 4.5vw, 1.3rem);
            }
        }
        </style>
    """)
    with st.container(border=True):
        builder_heading("Benchmark Configuration", "benchmark-configuration", clear_benchmark_configuration)
        a, b = st.columns(2)
        prefix = f"benchmark-config:{state.get('benchmark-config-generation', 0)}"
        kind = a.selectbox("Benchmark Type", TYPES, key=f"{prefix}:type")
        dataset_versions = state.get("dataset_versions")
        if disk:
            versions = ("Original", "Cleaned") if dataset_versions.working else ("Original",)
        else:
            versions = available_versions(state) if source else ()
        version = b.selectbox("Dataset", versions, disabled=not versions,
                              format_func=lambda key: f"{identity[1]} · {VERSIONS[key]}", key="benchmark-dataset")
        if not source:
            st.info("Load a dataset or a synthetic sample in Upload & Connect Data.")
        selected = resolve_dataset(state, version) if source and version is not None else None
        frame = selected.frame if selected and not disk else None
        disk_info = schema = None
        if disk and selected:
            with source.owner.reader(version, revision=int(selected.data_revision)) as reader:
                disk_info, schema = reader.info, reader.profile()["schema"]
        rows = disk_info.records if disk_info else len(frame) if frame is not None else 0
        fields = disk_info.columns if disk_info else tuple(frame.columns) if frame is not None else ()
        column = supplied = None
        operation, method = "SUM", METHODS[0]
        if kind == TYPES[0] and selected is not None:
            left, right = st.columns(2)
            operation = left.selectbox("Analytical Operation", tuple(OPERATIONS), key=f"{prefix}:operation")
            if disk:
                choices = tuple(name for name in fields if schema[name].formats and
                                (operation == "COUNT" or schema[name].formats.keys() &
                                 {"Integer", "Decimal", "Zero-padded digits"}))
            else:
                choices = FormulaInputs(frame, {}).selection_options(OPERATIONS[operation])
            column = right.selectbox("Input Column", tuple(choices), disabled=not choices, key=f"{prefix}:column")
            method = left.selectbox("Reference Method", METHODS, key=f"{prefix}:method")
            if method != METHODS[0]:
                supplied = right.text_input("Verified Reference Value", max_chars=120, key=f"{prefix}:reference",
                                            help="Enter a result obtained independently for these same inputs.")
            if not choices:
                st.warning("This operation needs a compatible field with usable values.")
        elif kind != TYPES[0] and kind != PERFORMANCE:
            st.info({
                TYPES[1]: "Requires reviewed ground-truth cleaning outcomes.",
                TYPES[3]: "Requires an instrumented end-to-end workflow and verification criteria.",
                TYPES[4]: "Requires measured equivalent baseline and comparison workflows.",
            }[kind] + " This benchmark type is pending.")
        performance = kind == PERFORMANCE and selected is not None
        mapping = effective_mapping(fields, confirmed_business_roles(state, version) if disk
                                    else dict(selected.mapping)) if performance else {}
        if performance:
            st.caption(METHOD + ". " + " ".join(performance_limits))
        enabled = column is not None or performance
        preview, execute = st.columns(2)
        revision = (selected.data_revision, selected.audit_sequence) if selected else None
        configuration = (identity, revision, version, kind, operation,
                         column, method, supplied, tuple(sorted(mapping.items())))
        if preview.button("Preview Benchmark", disabled=not enabled, width="stretch"):
            try:
                if not performance and method != METHODS[0]:
                    external_value(supplied)
            except ValueError as error:
                st.error(str(error))
            else:
                state["benchmark-preview"] = configuration
        preview_required = state.get("benchmark-preview-required", False)
        preview_current = state.get("benchmark-preview") == configuration
        if preview_current and enabled:
            if performance:
                st.info(f"{identity[1]} · {VERSIONS[version]} · {METHOD}")
                st.caption(f"{count(rows)} records · {count(len(fields))} columns")
            else:
                st.info(f"{identity[1]} · {VERSIONS[version]} · {operation} · {column} · {method}")
                st.caption(f"{rows} input records · Absolute tolerance {TOLERANCE}"
                           + (f" · Supplied reference {supplied}" if supplied else ""))
        if enabled and preview_required and not preview_current:
            st.caption("Preview the current configuration to run the benchmark.")
        if execute.button("Run Benchmark", type="primary", width="stretch",
                          disabled=not enabled or len(records) >= LIMIT or preview_required and not preview_current):
            try:
                if disk:
                    pinned = int(selected.data_revision)
                    last = (run_sqlite_performance(source, version, pinned, mapping) if performance else
                            run_sqlite(source, version, pinned, column, operation, method, supplied))
                elif performance:
                    baseline = dataset_versions.raw.frame()
                    inherited = baseline.index.difference(dataset_versions.fork_frame().index) if version == "Cleaned" else ()
                    ledger = review if version == "Cleaned" else dataset_versions.original_review
                    last = run_performance(baseline, frame, mapping, identity, version, ledger, inherited=inherited)
                else:
                    last = run(frame, column, operation, method, supplied, identity, version,
                               selected.audit_sequence if version == "Cleaned" else selected.audit_sequence or None)
            except (ValueError, ArithmeticError, OSError, sqlite3.Error) as error:
                st.error(str(error))
            else:
                records.append(last)
                displayed[identity] = last["run_id"]
                state.pop("benchmark-preview", None)
                state.pop("benchmark-preview-required", None)
                state.pop("portable-download", None)
        if len(records) >= LIMIT:
            st.warning("Benchmark history has reached 100 records for this dataset.")
    with st.container(border=True):
        builder_heading("Benchmark Results", "benchmark-results", lambda: displayed.update({identity: None}),
                        disabled=last is None)
        performance = last is not None and last.get("benchmark_type") == PERFORMANCE
        status = benchmark_status(last) if last else "Not Applicable"
        for card, (label, value) in zip(st.columns(4), (
                ("Verification Status" if performance else "Accuracy", status),
                ("Processing Time", duration_label(last) if last else "Not Measured"),
                ("Records Processed", last["records"] if last else "Not Measured"), ("Peak Memory", "Not Measured"))):
            card.metric(label, value)
        if last:
            benchmark_result(last, performance_limits)
            if not performance:
                st.caption(" ".join(LIMITATIONS))
        add, download = st.columns(2)
        last_version = resolve_dataset(state, last["version"]) if last and last["version"] in versions else None
        current = last_version is not None and (last["revision"] or 0) == (
            int(last_version.data_revision) if disk else last_version.audit_sequence)
        payload = {}
        receipt = {key: value for key, value in last.items() if key != "run_id"} if last else {}
        if performance:
            if disk and current:
                with source.owner.reader(last["version"], revision=last["revision"], include_profile=False) as reader:
                    mapping = effective_mapping(reader.info.columns, confirmed_business_roles(state, last["version"]))
            elif last_version and not disk:
                mapping = effective_mapping(last_version.frame.columns, dict(last_version.mapping))
            else:
                mapping = {}
            current = current and last["mapping"] == mapping
            payload = {**receipt, "dataset": identity[1], "method": METHOD,
                       "status": status, "limitations": performance_limits}
        elif last:
            payload = {**receipt, "benchmark_type": TYPES[0], "dataset": identity[1], "tolerance": str(TOLERANCE),
                       "status": status, "limitations": LIMITATIONS, "excluded": last["records"] - last["included"]}
        report_requested = add.button("Add to Report", disabled=not current, width="stretch")
        if report_requested and disk:
            from metricverity.reports_ui import save_with_feedback

            def capture():
                store = source.owner.evidence
                before = len(store.receipts)
                title = PERFORMANCE if performance else f"{last['operation']} benchmark"
                data = {**payload, "section_key": "Calculations & Methodology", "captured_details": payload}
                if not performance:
                    data["exact_result"] = last["actual"]
                line = json_bytes({"type": "metadata", "format": "report-artifact", "payload": data})
                store.save_stream(lambda output: output.write(line.decode().replace("\n", "") + "\n"),
                                  title=title, section=ORIGIN, role=last["version"], revision=last["revision"],
                                  version_id=last_version.version.version_id,
                                  calculation={"columns": [] if performance else [last["column"]],
                                               "formula": METHOD if performance else TEMPLATES[OPERATIONS[last["operation"]]].expression},
                                  scope={"benchmark_run_id": last["run_id"], **({"mappings": mapping} if performance else {})})
                return len(store.receipts) > before

            save_with_feedback(capture, target=add)
        elif report_requested:
            if performance:
                name = PERFORMANCE
                scope = ReportScope(METHOD, bindings=tuple(sorted(mapping.items())),
                                    filters={"benchmark_at": last["timestamp"]}, limitations=performance_limits)
                evidence = {**payload, "rows": [], "section_key": "Calculations & Methodology",
                            "captured_details": payload}
            else:
                name = f"{last['operation']} benchmark"
                scope = ReportScope(f"Benchmark {last['operation']}", (last["column"],),
                                    formula=TEMPLATES[OPERATIONS[last["operation"]]].expression,
                                    filters={"benchmark_at": last["timestamp"]}, limitations=LIMITATIONS)
                evidence = {**payload, "exact_result": last["actual"], "rows": [],
                            "section_key": "Calculations & Methodology", "captured_details": payload}
            document = snapshot(name, ORIGIN, last["version"],
                                DatasetRevision.from_state(state, review, mapping if performance else {}), scope,
                                (ReportFile("result.json", JSON, json_bytes(evidence)),), uses_mapping=performance)
            try:
                added = store_report(state.setdefault("report_collections", {}), identity, document)
                from metricverity.report_collection import reinclude
                restored = reinclude(state, identity, (document.key,))
                added = added or restored
            except ValueError as error:
                st.error(str(error))
            else:
                st.success("Added to Reports & Export." if added else "This benchmark is already saved.")
        if last and not current:
            st.caption("Run the benchmark with the current data revision and mappings to add it to a report.")
        download.download_button("Download Results", json_bytes(payload), "benchmark-results.json", JSON,
                                 disabled=not last, on_click="ignore", width="stretch")
    with st.container(border=True):
        st.subheader("Benchmark History", anchor=False)
        if not records:
            st.caption("No benchmark runs for this dataset.")
        else:
            st.caption(f"{count(len(records))} benchmark {'run' if len(records) == 1 else 'runs'}")
        for row in reversed(records):
            kind = row.get("benchmark_type", TYPES[0])
            run_id = row["run_id"]
            label = f"{row.get('operation', kind)} · {benchmark_status(row)} · {timestamp_label(row['timestamp'])}"
            with compact_action_row(f"benchmark-history-{run_id}"):
                with st.expander(label, key=f"benchmark-run-{run_id}"):
                    st.caption(f"{kind} · {identity[1]}")
                    benchmark_result(row, performance_limits)
                    st.caption(duration_label(row))
                    if kind != PERFORMANCE:
                        st.caption(" ".join(LIMITATIONS))
                st.button("Remove", key=f"remove-benchmark-{run_id}", width="content",
                          help=f"Remove benchmark run {label}", on_click=remove_benchmark,
                          args=(identity, run_id))


def settings_workspace(source, review, *, disk=False):
    settings, lab = st.tabs(("Settings", "Benchmark Lab"))
    with settings:
        preferences()
    with lab:
        benchmark(source, review, disk=disk)
