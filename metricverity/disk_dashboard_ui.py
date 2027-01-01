"""Render the shared dashboard editor against pinned SQLite recipes."""

from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

import streamlit as st

from metricverity.analytics import AGGREGATIONS
from metricverity.analytics_builder_ui import builder_heading
from metricverity.analytics_charts import Style, build_chart, data_table
from metricverity.analytics_ui import ORIGIN, asset_downloads, clear_dashboard, dashboard_editor, edit_dashboard, reset_dashboard_fields
from metricverity.automation_recipes import Component, Dashboard, MAX_COMPONENTS, check_component, check_filters
from metricverity.disk_analysis import CONDITIONS, Condition
from metricverity.disk_dashboard import DiskComponent, evaluate_projection, scan_component
from metricverity.disk_visualization import CHARTS, guidance
from metricverity.formula_library import TEMPLATES
from metricverity.formulas import STREAMING_SCALARS
from metricverity.report_document import visualization_files
from metricverity.reports import JSON, json_bytes
from metricverity.reports_ui import save_with_feedback
from metricverity.workspace_download import download_button, issue, prepared_link_available


def add_dashboard_component(source, role, revision, recipe, conditions, kind, style=Style()):
    dashboard = st.session_state["analytics-dashboard"]
    if len(dashboard.components) < MAX_COMPONENTS:
        edit_dashboard(components=(*dashboard.components, Component(
            uuid4().hex, DiskComponent(recipe, tuple(conditions)), (source.identity, role, revision), kind, style,
        )))


@st.cache_data(scope="session", max_entries=36, show_spinner=False)
def dashboard_projection(_source, context, spec, kind, filters):
    _, role, revision = context
    return evaluate_projection(_source, role, revision, spec, kind, filters)


def dashboard_filter(source, context, columns, fields, previous):
    previous_column, previous_value = previous[0] if previous else (None, None)
    options = (None, *columns)
    column = st.selectbox("Dashboard Filter", options, format_func=lambda value: value or "All records",
                          index=options.index(previous_column) if previous_column in options else 0,
                          key=f"{fields}:filter-column")
    if column is None:
        return ()
    search = st.text_input("Find filter values", max_chars=256, key=f"{fields}:search")
    _, role, revision = context
    with source.owner.reader(role, revision=revision, include_profile=False) as reader:
        choices, more = reader.distinct_values(column, search=search, limit=50)
    if more:
        st.caption("Showing up to 50 values. Search to find additional values.")
    values = list(choices)
    if column == previous_column and previous_value not in values:
        values.insert(0, previous_value)
    value = st.selectbox("Filter Value", values, index=values.index(previous_value) if previous_value in values else None,
                         format_func=lambda item: repr(item) if not item or item != item.strip() else item,
                         key=f"{fields}:filter-value:{column}:{search}")
    return ((column, value),) if value is not None else ()


def portable_dashboard(dashboard):
    return {"name": dashboard.name, "layout": dashboard.layout, "filters": dashboard.filters,
            "components": [{"recipe": asdict(item.result.recipe), "kind": item.kind, "style": asdict(item.style),
                            "conditions": [asdict(condition) for condition in item.result.conditions]}
                           for item in dashboard.components]}


def restored_dashboard(config, context, columns):
    if (not isinstance(config["name"], str) or not 1 <= len(config["name"]) <= 120
            or config["layout"] not in ("Two Columns", "Single Column")
            or not 1 <= len(config["components"]) <= MAX_COMPONENTS):
        raise ValueError("Invalid dashboard configuration.")
    components = []
    for item in config["components"]:
        recipe, kind, style = check_component({key: item[key] for key in ("recipe", "kind", "style")}, columns)
        if recipe.operation not in STREAMING_SCALARS or (
            kind != "KPI" and (kind not in CHARTS or guidance(kind, recipe.dimension, recipe.group, recipe.operation))
        ) or (kind == "KPI" and recipe.dimension):
            raise ValueError("This calculation is unavailable for the SQLite revision.")
        conditions = tuple(Condition(**condition) for condition in item["conditions"])
        if len(conditions) > 2 or any(
            condition.column not in columns or condition.operator not in CONDITIONS
            or not isinstance(condition.value, str) or len(condition.value) > 500 for condition in conditions
        ):
            raise ValueError("This dashboard has invalid calculation filters.")
        components.append(Component(uuid4().hex, DiskComponent(recipe, conditions), context, kind, style))
    return Dashboard(config["name"], config["layout"], check_filters(config["filters"], columns), tuple(components))


def dashboard_pin(source, role, revision):
    return {"dataset": source.identity[1], "source_sha256": source.identity[2], "role": role, "revision": revision}


def dashboard_payload(dashboard, rendered, pin):
    components = []
    for component, result in rendered:
        recipe = result.recipe
        components.append({
            "name": component.style.title or recipe.name, "operation": AGGREGATIONS.get(recipe.operation, recipe.operation),
            "exact_result": result.value, "result_unit": " records" if recipe.operation in {"count", "distinct"} else " source units",
            "chart_type": component.kind, "has_visualization": component.kind not in {"KPI", "Data Table"},
            "recipe": asdict(recipe), "style": asdict(component.style), "observations": result.points,
            "contributors": result.included, "exclusions": result.exclusions, "method": TEMPLATES[recipe.operation].expression,
            "total_groups": result.groups, "version_records": result.records,
            **({"display_limit": "First 25 analytical groups. The evidence contains all groups."}
               if result.groups > 25 else {}),
        })
    return {**pin, "dataset_version": pin["role"], "dataset_revision": pin["revision"],
            "dashboard": {"name": dashboard.name, "layout": dashboard.layout,
                          "filters": dashboard.filters, "components": components}}


def stream_dashboard(output, source, context, dashboard, payload):
    metadata = json.loads(json_bytes({"type": "metadata", "format": "report-dashboard", "payload": payload}))
    output.write(json.dumps(metadata, ensure_ascii=False, separators=(",", ":")) + "\n")
    _, role, revision = context
    for index, component in enumerate(dashboard.components, 1):
        def write(line):
            output.write('{"component":' + str(index) + ',"evidence":' + line.rstrip("\n") + "}\n")

        with source.owner.reader(role, revision=revision, include_profile=False) as reader:
            scan_component(reader, component.result, dashboard.filters).write_evidence(
                SimpleNamespace(write=write), component.result.recipe, visualization=component.kind)


def disk_dashboard(primary, source, context, columns, anchor):
    _, role, revision = context
    state = st.session_state
    pin = dashboard_pin(source, role, revision)
    store = primary.owner.evidence
    with st.container(border=True, key="workspace-card-dashboard-designer"):
        builder_heading("Dashboard Designer", "disk-dashboard", clear_dashboard)
        saved = [receipt for receipt in store.receipts.values() if receipt.scope.get("dashboard_pin") == pin]
        if saved:
            with st.popover("Saved Dashboards"):
                entry = st.selectbox("Saved Dashboard", saved, format_func=lambda item: item.title)
                if st.button("Load Saved Dashboard"):
                    try:
                        restored = restored_dashboard(entry.scope["dashboard_config"], context, columns)
                    except (ValueError, TypeError, KeyError) as error:
                        st.error(f"Could not load the saved dashboard. {error}")
                    else:
                        edit_dashboard(name=restored.name, layout=restored.layout,
                                       filters=restored.filters, components=restored.components)
                        reset_dashboard_fields()
                        st.rerun()

        def render(component, filters):
            result = dashboard_projection(source, context, component.result, component.kind, filters)
            if component.kind == "KPI":
                st.metric(component.result.recipe.name, format(result.value, "f"))
                st.text(f"{result.included:,} source records included · {result.records - result.included:,} excluded")
            elif component.kind == "Data Table":
                st.dataframe(data_table(result), hide_index=True)
            else:
                st.plotly_chart(build_chart(component.kind, result, component.style),
                                key=f"{component.uid}:dashboard-plot", width="stretch")
            if result.groups > 25:
                st.caption(f"Showing the first 25 of {result.groups:,} groups. Evidence includes every group.")
            return result

        def actions(dashboard, rendered, ready):
            report, save, download = st.columns(3)
            report_clicked = report.button("Add to Report", disabled=not ready, key="dashboard:report", width="stretch")
            save_clicked = save.button("Save Dashboard", disabled=not ready, key="dashboard:save", width="stretch")
            payload = dashboard_payload(dashboard, rendered, pin) if ready else {}
            if report_clicked or save_clicked:
                anchor_role, anchor_revision, version_id = anchor
                def capture():
                    before = len(store.receipts)
                    store.save_stream(
                        lambda output: stream_dashboard(output, source, context, dashboard, payload),
                        title=dashboard.name, section=ORIGIN, role=anchor_role, revision=anchor_revision,
                        version_id=version_id, scope={"dashboard_pin": pin, "dashboard_config": portable_dashboard(dashboard),
                                                     "limits": ["Chart previews show up to 25 groups. The evidence includes all groups."]
                                                     if any(result.groups > 25 for _, result in rendered) else []},
                        calculation={"columns": tuple(dict.fromkeys(
                            column for item, _ in rendered for column in item.result.recipe.columns)),
                            "formula": "Component recipes with the captured dashboard filter"},
                    )
                    return len(store.receipts) > before

                save_with_feedback(capture, success="Saved in this workspace. Download the workspace file to keep it across sessions."
                                   if save_clicked else "Added to Reports & Export.")
            download_button("Download Dashboard", lambda: json_bytes(payload), "dashboard.json", JSON,
                            disabled=not ready, container=download, width="stretch", key="disk-dashboard-json")
            if ready:
                images = download.popover("Dashboard Images", width="stretch",
                                          key="disk-dashboard-images", on_change="rerun")
                if images.open:
                    with images:
                        assets = tuple(visualization_files(payload))
                        asset_downloads(assets, "disk-dashboard-assets")
                        if not any(name == "dashboard.png" for name, _ in assets):
                            st.caption("A complete dashboard image requires supported chart components.")
                if download.button("Prepare Dashboard Evidence", width="stretch"):
                    try:
                        with TemporaryDirectory(prefix="metricverity-dashboard-") as temp:
                            path = Path(temp) / "dashboard.jsonl"
                            with path.open("x", encoding="utf-8") as stream:
                                stream_dashboard(stream, source, context, dashboard, payload)
                            link, _ = issue(path, "dashboard-evidence.jsonl")
                            state["disk-dashboard-evidence"] = context, link
                    except (OSError, ValueError, sqlite3.Error):
                        st.error("The complete dashboard evidence could not be prepared.")
                evidence = state.get("disk-dashboard-evidence")
                if evidence and evidence[0] == context and evidence[1] and prepared_link_available(evidence[1]):
                    download.markdown(f"[Download dashboard evidence]({evidence[1]})")

        dashboard_editor(context, lambda fields, previous: dashboard_filter(source, context, columns, fields, previous),
                         render, actions)
