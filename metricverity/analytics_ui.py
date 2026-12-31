"""KPI, visualization and dashboard controls for the active dataset revision."""

from dataclasses import asdict, replace
from decimal import Decimal
from hashlib import sha256
import json
from uuid import uuid4

import streamlit as st

from metricverity.workspace_download import download_button
from metricverity.analytics_builder_ui import builder_heading, clear_draft
from metricverity.reports_ui import collect_report
from metricverity.chart_appearance_ui import colour_overrides
from metricverity.disk_visualization import share_denominator, share_projection
from metricverity.dataset_state import resolve_dataset
from metricverity.analytics import (
    AGGREGATIONS, CATALOGUE, DISTRIBUTION, GROUPED, KPI_OPERATIONS, SHARE, SUPPORTED, TEMPORAL,
    Recipe, compatible, coordinates, evaluate,
)
from metricverity.automation_recipes import Component, Dashboard, MAX_COMPONENTS, replay_dashboard, result_payload
from metricverity.analytics_charts import Style, build_chart, data_table, label_position, label_positions
from metricverity.chart_appearance_ui import colour_overrides
from metricverity.disk_visualization import guidance
from metricverity.preferences import COLOURS, DISPLAY
from metricverity.formatting import number
from metricverity.formula_library import TEMPLATES
from metricverity.formulas import FormulaInputs
from metricverity.objectives import analyse_question, schema_for
from metricverity.report_document import visualization_files
from metricverity.reports import (
    DatasetRevision, ReportFile, ReportScope, JSON, evidence_files, json_bytes, snapshot,
)

ORIGIN = "Analytics, KPIs & Dashboards"


def edit_dashboard(**changes):
    state = st.session_state
    current = state["analytics-dashboard"]
    updated = replace(current, **changes)
    if updated != current:
        undo = state.setdefault("analytics-undo", [])
        undo.append(current)
        del undo[:-30]
        state["analytics-redo"] = []
        state["analytics-dashboard"] = updated


def navigate_history(source, destination):
    state = st.session_state
    state.setdefault(destination, []).append(state["analytics-dashboard"])
    state["analytics-dashboard"] = state[source].pop()
    reset_dashboard_fields()


def reset_dashboard_fields():
    state = st.session_state
    generation = state.get("dashboard:fields-generation", 0)
    clear_draft(state, (f"dashboard:{generation}:",))
    state["dashboard:fields-generation"] = generation + 1


def clear_dashboard():
    defaults = Dashboard()
    edit_dashboard(name=defaults.name, filters=defaults.filters, layout=defaults.layout,
                   components=defaults.components)
    reset_dashboard_fields()


def report_collection():
    state = st.session_state
    return state.setdefault("report_collections", {}).setdefault(state.active_dataset, {})


def collect(name, scope, files, revision, version, success="Added to Reports & Export.", *, target=st):
    try:
        report = snapshot(name, ORIGIN, version, revision, scope, files)
    except (ValueError, OSError) as error:
        target.error(f"Could not save the report. {error}")
    else:
        collect_report(report, target=target, success=success)


def record_counts(result):
    st.text(f"{result.contributors:,} source records included · {len(result.evidence) - result.contributors:,} excluded")


def component_files(component, version, revision):
    result = component.result
    payload = {**result_payload(component, result), "dataset_version": version,
               "dataset_revision": revision.token(version, True), "dataset": revision.filename}
    scope = ReportScope(payload["operation"], result.recipe.columns, formula=result.method,
                        filters={"recipe": asdict(result.recipe), "chart_type": component.kind,
                                 "presentation": asdict(component.style)})
    return scope, evidence_files(payload, result.evidence.rename_axis("Source row"), scope)


def filter_fields(inputs, title, key, previous=(), *, value_label="Filter Value"):
    columns = list(inputs.frame)
    start_column, start_value = previous[0] if previous else (None, None)
    if start_column is not None and start_column not in columns:
        st.warning("The previous filter field is unavailable in this revision.")
    column = st.selectbox(title, [None, *columns], format_func=lambda value: value or "All records",
                          index=columns.index(start_column) + 1 if start_column in columns else 0,
                          key=f"{key}:filter-column")
    if column is None:
        return ()
    values = sorted(inputs.frame[column].unique())
    value = st.selectbox(value_label, values, format_func=lambda label: repr(label) if label != label.strip() or not label else label,
                         index=values.index(start_value) if start_value in values else 0,
                         key=f"{key}:filter-value")
    return ((column, value),) if value is not None else ()


def save_result(slot, kind, recipe, context, inputs, style=Style()):
    results = st.session_state["analytics-results"]
    results.pop(slot, None)
    try:
        result = evaluate(inputs, recipe)
        if kind != "KPI":
            if not compatible(kind, result, inputs):
                raise ValueError("These inputs do not support this chart type. Review the fields or choose Data Table.")
            if len(result.points) <= 200 or result.recipe.operation not in AGGREGATIONS:
                build_chart(kind, result, style)
    except ValueError as error:
        st.error(str(error))
    else:
        results[slot] = Component(uuid4().hex, result, context, kind, style)


def kpi_form(inputs, context):
    options = {key: allowed for key in KPI_OPERATIONS if (allowed := inputs.selection_options(key))}
    question = st.session_state.get("business-question", "")
    operation = column = None
    if question:
        roadmap = analyse_question(question, *schema_for(inputs.frame, inputs.mapping))
        operation = {"Sum numeric values": "sum", "Calculate the arithmetic mean": "mean",
                     "Count distinct nonblank values": "distinct"}.get(roadmap.operation)
        if roadmap.columns:
            column = roadmap.columns[0]
    candidates = [(key, name) for key in options for name in options[key]]
    preferred = [value for value in inputs.mapping.values() if value in inputs.frame]
    candidates.sort(key=lambda pair: (pair != (operation, column), pair[1] not in preferred,
                                      pair[0] not in AGGREGATIONS))
    labels = {pair: f"{TEMPLATES[pair[0]].name} · {pair[1]}" for pair in candidates[:8]}
    selection, naming = st.columns(2)
    mode = DISPLAY.get()["mode"]
    if mode == "Auto":
        selection.caption("Recommended input. Review the selection before generating.")
    elif mode == "Expert":
        selection.caption("Configure the calculation and input fields manually.")
    generation = st.session_state.get("analytics:kpi-generation", 0)
    cleared = generation > 0
    suggestion = selection.selectbox(
        "KPI Selection", (list(labels) + [None]) if mode != "Auto" or not labels else tuple(labels),
        index=None if cleared else len(labels) if mode == "Expert" else 0,
        format_func=lambda pair: labels.get(pair, "Custom KPI"),
        key=f"analytics:kpi:{generation}:selection:{mode}")
    key, suggested_column = suggestion or (next(iter(options), None), None)
    order = [*AGGREGATIONS, *(name for name in options if name not in AGGREGATIONS)]
    available = [name for name in order if name in options]
    default_name = labels.get(suggestion, "")
    selection_key = f"analytics:kpi:{generation}:{suggestion}"
    name = naming.text_input("KPI Name", value=default_name, max_chars=120, key=f"{selection_key}:name")
    measure_column, aggregation_column = st.columns(2)
    aggregation = aggregation_column.selectbox("Aggregation", available,
                               index=available.index(key) if key in available else 0,
                               format_func=lambda value: AGGREGATIONS.get(value, TEMPLATES[value].name),
                               key=f"{selection_key}:aggregation")
    columns = list(options.get(aggregation, ()))
    measure = measure_column.selectbox("Measure Column", columns, index=columns.index(suggested_column)
                           if suggested_column in columns else None if cleared else 0, key=f"{selection_key}:{aggregation}:measure")
    other = ""
    if measure and len(TEMPLATES[aggregation].roles) > 1:
        other = st.selectbox(TEMPLATES[aggregation].roles[1], options[aggregation][measure],
                             key=f"{selection_key}:{aggregation}:{measure}:other")
    percentile = st.slider("Percentile", 0, 100, 50, key=f"{selection_key}:percentile") if aggregation == "percentile" else 50
    recipe = Recipe(name.strip() or (f"{TEMPLATES[aggregation].name} · {measure}" if measure else ""),
                    aggregation, measure, other, percentile=percentile)
    if not available:
        st.info("Load records with usable values to generate a KPI.")
    with st.expander("KPI filters"):
        filters = filter_fields(inputs, "KPI Filter", f"analytics:kpi:{generation}:filter", value_label="KPI Filter Value")
    return replace(recipe, filters=filters), measure is not None



def clear_builder(slot):
    state = st.session_state
    component = state.get("analytics-results", {}).pop(slot, None)
    appearance = (f"{component.uid}:",) if component else ()
    if slot == "kpi":
        clear_draft(state, ("analytics:kpi:", *appearance))
        state["analytics:kpi-generation"] = state.get("analytics:kpi-generation", 0) + 1
    else:
        generation = state.get("analytics:chart-reset-generation", 0)
        clear_draft(state, ("analytics:chart:", *appearance),
                    (f"analytics:category:{generation}",
                     *(f"analytics:{category}:kind:{generation}" for category in CATALOGUE)))
        state["analytics:chart-reset-generation"] = generation + 1
        reset_chart_fields()

def reset_chart_fields():
    state = st.session_state
    state["analytics:chart-fields"] = state.get("analytics:chart-fields", 0) + 1


def visualization_form(inputs, component):
    category, kind_column = st.columns(2)
    prior = component.result.recipe if component else None
    active_kind = component.kind if component else None
    generation = st.session_state.get("analytics:chart-reset-generation", 0)
    categories = list(CATALOGUE)
    selected_category = next((index for index, kinds in enumerate(CATALOGUE.values()) if active_kind in kinds), 0)
    label = category.selectbox("Visualization Category", categories, index=selected_category,
                               key=f"analytics:category:{generation}", on_change=reset_chart_fields)
    kind = kind_column.selectbox("Chart Type", CATALOGUE[label], key=f"analytics:{label}:kind:{generation}",
                                 index=CATALOGUE[label].index(active_kind) if active_kind in CATALOGUE[label] else 0,
                                 format_func=lambda value: value if value in SUPPORTED else f"{value} (planned)",
                                 on_change=reset_chart_fields)
    if kind not in SUPPORTED:
        st.info(f"{kind} is planned. Choose a supported chart type to generate a result.")
        return kind, None, Style()
    x = grouping = size = ""
    bins = 10
    numeric = inputs.numeric_columns()
    key = f"analytics:chart:{kind}:{st.session_state.get('analytics:chart-fields', 0)}"
    table = kind == "Data Table" and prior is not None
    observations = kind in DISTRIBUTION or (table and prior.operation == "observations")
    paired = kind in {"Scatter Plot", "Bubble Chart", "Point Map"} or (table and prior.operation == "paired")
    geographical = kind == "Point Map" or (table and prior.geographical)
    temporal = kind in TEMPORAL or (table and prior.temporal)
    grouped = kind in GROUPED or (table and bool(prior.group))
    x_axis, y_axis = st.columns(2)
    aggregation, filter_column = st.columns(2)

    def field(container, label, options, suffix, preferred=None, **kwargs):
        index = options.index(preferred) if preferred in options else (None if generation and suffix != "agg" else 0)
        return container.selectbox(label, options, index=index,
                                   key=f"{key}:{suffix}", **kwargs)

    if observations:
        operation = "observations"
        y = field(y_axis, "Measure / Y-axis", numeric, "y", prior.measure if prior else None)
        if kind == "Histogram":
            bins = aggregation.slider("Bins", 2, 50, component.style.bins if component else 10, key=f"{key}:bins")
    elif paired:
        operation = "paired"
        xs = coordinates(inputs, "longitude") if geographical else numeric
        ys = coordinates(inputs, "latitude") if geographical else numeric
        xs = [column for column in xs if any(column != other and inputs.usable(column) & inputs.usable(other)
                                             for other in ys)]
        x = field(x_axis, "Dimension / X-axis", xs, "x", prior.dimension if prior else None,
                  help="Longitude" if geographical else "Numeric X")
        partners = [column for column in ys if x and column != x and inputs.usable(column) & inputs.usable(x)]
        y = field(y_axis, "Measure / Y-axis", partners, "y", prior.measure if prior else None,
                  help="Latitude" if geographical else "Numeric Y")
        if kind == "Bubble Chart" or (table and prior.size):
            sizes = [column for column in numeric if x and y and column not in (x, y)
                     and any(amount is not None and amount > 0 for row in inputs.usable(x) & inputs.usable(y)
                             for amount, _ in (inputs.parsed(column, "Numeric value")[row],))]
            if prior and prior.operation == "paired" and not prior.size and (x, y) == (prior.dimension, prior.measure):
                sizes = [None, *bubble_sizes(component.result, inputs)]
            size = field(aggregation, "Size Measure", sizes, "size", prior.size if prior else None)
    else:
        operations = [op for op in AGGREGATIONS if
                      (op in {"sum", "count"} or (kind not in SHARE and not kind.startswith("Stacked")))]
        operation = field(aggregation, "Aggregation", operations, "agg",
                          prior.operation if prior else None, format_func=AGGREGATIONS.get)
        dimensions = inputs.date_columns() if temporal else inputs.text_columns()
        horizontal = kind.endswith("Bar")
        dimension_axis, measure_axis = (y_axis, x_axis) if horizontal else (x_axis, y_axis)
        dimension_label = "Category" if kind in SHARE else f"Dimension / {'Y' if horizontal else 'X'}-axis"
        measure_label = "Measure" if kind in SHARE else f"Measure / {'X' if horizontal else 'Y'}-axis"
        x = field(dimension_axis, dimension_label, dimensions, "x", prior.dimension if prior else None)
        measures = inputs.text_columns() if operation in {"count", "distinct"} else numeric
        y = field(measure_axis, measure_label, [col for col in measures if col != x], "y",
                  prior.measure if prior else None)
        if grouped:
            groups = [col for col in inputs.category_columns() if col not in (x, y)]
            grouping = field(st, "Grouping Field", groups, "group", prior.group if prior else None)
    with filter_column:
        filters = filter_fields(inputs, "Filter", key, prior.filters if prior else (),
                                value_label="Analysis Filter Value")
    if not y or (not observations and not x) or (grouped and not grouping) or (kind == "Bubble Chart" and not size):
        st.info("Select compatible fields to generate this visualization.")
        return kind, None, Style(bins=bins)
    title = (f"{y} by {x}" if x else y) if operation in {"observations", "paired"} else (
        f"{AGGREGATIONS[operation]} {y} by {x}" + (f" and {grouping}" if grouping else ""))
    return kind, Recipe(title, operation, y, x, grouping, size, filters,
                        temporal=temporal, geographical=geographical), Style(bins=bins)


def bubble_sizes(result, inputs):
    rows = result.evidence.index[result.evidence["Analysis status"].eq("Included")]
    available = []
    for column in inputs.numeric_columns():
        if column not in result.recipe.columns:
            parsed = inputs.parsed(column, "Numeric value")
            values = [parsed[row][0] for row in rows]
            if all(value is not None and value >= 0 for value in values) and any(values):
                available.append(column)
    return available


def switch_chart(component, kind, inputs, size=None):
    result = component.result
    if kind == "Bubble Chart" and result.recipe.operation == "paired" and not result.recipe.size:
        if size not in bubble_sizes(result, inputs):
            raise ValueError("Choose a bubble size that is usable for every included row.")
        row_ids = result.evidence.index[result.evidence["Analysis status"].eq("Included")]
        parsed = inputs.parsed(size, "Numeric value")
        points = tuple((x, y, group, parsed[row][0])
                       for (x, y, group, _), row in zip(result.points, row_ids, strict=True))
        evidence = result.evidence.assign(**{f"Input · {size}": inputs.frame[size]})
        result = replace(result, recipe=replace(result.recipe, size=size), evidence=evidence, points=points)
    if not compatible(kind, result, inputs):
        if kind.startswith(("Grouped", "Stacked")) and (message := guidance(kind, result.recipe.dimension,
                                                                            result.recipe.group, result.recipe.operation)):
            raise ValueError(message)
        raise ValueError(f"{kind} needs different fields or aggregation. Adjust the inputs and generate a new visualization, "
                         "or choose a compatible chart type.")
    style = replace(component.style, label_position=label_position(kind, component.style.label_position))
    return replace(component, result=result, kind=kind, style=style)


def chart_controls(component, *, display_scoped=False):
    prefix = component.uid
    result, style, kind = component.result, component.style, component.kind
    with st.container(key=f"analytics-appearance-{prefix}"):
        colour_column, labels_column = st.columns(2, vertical_alignment="bottom")
    colour = colour_column.color_picker("Chart Colour", style.colour, key=f"{prefix}:colour")
    options = label_positions(kind)
    selected_position = label_position(kind, style.label_position)
    position = labels_column.selectbox("Data Label Position", options, index=options.index(selected_position),
                                       disabled=len(options) == 1, key=f"{prefix}:{kind}:label-position")
    style = replace(style, colour=colour, label_position=position)
    with st.expander("Chart Customization"):
        title = st.text_input("Chart Title", style.title or result.recipe.name, max_chars=120, key=f"{prefix}:title")
        legend = st.checkbox("Show Legend", style.legend, key=f"{prefix}:legend")
        grid = st.checkbox("Show Gridlines", style.grid, key=f"{prefix}:grid")
        x_title = st.text_input("X-axis Title", style.x_title, max_chars=120, key=f"{prefix}:x-title")
        y_title = st.text_input("Y-axis Title", style.y_title, max_chars=120, key=f"{prefix}:y-title")
        sort = st.checkbox("Sort by Value", style.sort, key=f"{prefix}:sort")
        precision = st.slider("Display Precision", 0, 2, style.precision, key=f"{prefix}:precision")
        height = st.slider("Chart Height", 240, 600, style.height, key=f"{prefix}:height")
        reference = st.number_input("Reference Line", value=style.reference, key=f"{prefix}:reference")
        bins = (st.slider("Histogram Bins", 2, 50, style.bins, key=f"{prefix}:bins")
                if kind == "Histogram" else style.bins)
        style = replace(style, title=title.strip(), legend=legend, grid=grid, x_title=x_title, y_title=y_title,
                        sort=sort, precision=precision, height=height, reference=reference, bins=bins)
    style = colour_overrides(style, kind, result.recipe, result.points, f"{prefix}:individual-colours", display_scoped=display_scoped)
    return replace(component, result=result, kind=kind, style=style)


def plot_result(component, *, key):
    result = component.result
    kind = component.kind
    if result.recipe.operation in AGGREGATIONS and len(result.points) > 200:
        total = len(result.points)
        page = st.number_input("Chart page", 1, (total + 199) // 200, key=f"{key}:page")
        start = (page - 1) * 200
        st.caption(f"Displaying groups {start + 1:,}–{min(start + 200, total):,} of {total:,}.")
        visible = result.points[start:start + 200]
        if kind in SHARE:
            denominator = share_denominator(amount for _, amount, _, _ in result.points)
            visible, hidden = share_projection(visible, denominator, total)
            st.caption(f"Shares use all {total:,} analytical groups. Outside this page: {hidden:,} groups.")
        result = replace(result, points=visible)
    if kind == "Data Table":
        st.text(component.style.title or result.recipe.name)
        st.dataframe(data_table(result), hide_index=True, width="stretch")
    else:
        chart = build_chart(kind, result, component.style)
        st.plotly_chart(chart, key=key, width="stretch",
                        config={"toImageButtonOptions": {"format": "png", "filename": "visualization"}})


def insight(result):
    if result.recipe.operation in AGGREGATIONS:
        largest = max(point[1] for point in result.points)
        tied = [f"{x} · {group}" if group else x for x, value, group, _ in result.points if value == largest]
        label = ", ".join(tied[:3])
        if len(tied) > 3:
            label += f" and {len(tied) - 3} more"
        st.text(f"Highest analytical value: {number(largest)} at {label}.")
    else:
        st.text(f"{result.recipe.measure} ranges from {number(min(point[1] for point in result.points))} "
                f"to {number(max(point[1] for point in result.points))}.")


def present_kpi(component):
    result = component.result
    st.metric(component.style.title or result.recipe.name, number(result.value))
    record_counts(result)


def present_dashboard(component):
    if component.kind == "KPI":
        present_kpi(component)
    else:
        plot_result(component, key=f"{component.uid}:dashboard-plot")
        insight(component.result)


def builder_chart(component, kind, recipe, inputs):
    if kind not in SUPPORTED:
        return None
    try:
        component = switch_chart(component, kind, inputs, recipe.size if recipe else None)
        result_area = st.container()
        component = chart_controls(component)
        with result_area:
            plot_result(component, key=f"{component.uid}:plot")
    except ValueError as error:
        st.warning(str(error))
        return None
    insight(component.result)
    return component


def builder_actions(slot, generated, enabled, inputs, context, version, revision):
    with st.container(key=f"analytics-{slot}-actions"):
        columns = st.columns(3, gap="small")
    is_kpi = slot == "kpi"
    action = "Generate KPI" if is_kpi else "Generate Visualization"
    kind, recipe, style = generated
    if columns[0].button(action, type="primary", disabled=not enabled, key=f"{slot}:generate", width="stretch"):
        if not is_kpi:
            prior = st.session_state["analytics-results"].get(slot)
            palette = prior.style.colour if prior and prior.context == context and prior.result.recipe == recipe else (
                COLOURS[DISPLAY.get()["colour"]])
            style = replace(style, colour=palette)
        save_result(slot, kind, recipe, context, inputs, style)
    component = st.session_state["analytics-results"].get(slot)
    valid = component is not None and component.context == context
    complete = False
    if valid:
        if is_kpi:
            with st.container(border=True):
                present_kpi(component)
                with st.expander("View Analysis"):
                    result = component.result
                    st.text(result.method)
                    st.caption(TEMPLATES[result.recipe.operation].explanation)
                    st.text(f"{result.recipe.name}: {number(result.value)} · {result.unit}")
                    if not result.exclusions.empty:
                        st.caption("Exclusions · " + " · ".join(f"{reason}: {count:,}" for reason, count in result.exclusions.items()))
                    st.caption("Uses all records in the selected revision. Only eligible records contribute.")
        else:
            component = builder_chart(component, kind, recipe, inputs)
        if component is not None:
            st.session_state["analytics-results"][slot] = component
            complete = True
            scope, files = component_files(component, version, revision)
            if not is_kpi:
                with st.popover("Download"):
                    if component.kind != "Data Table":
                        st.caption("Use the chart toolbar to download the plot as PNG.")
                    asset_downloads(visualization_files(result_payload(component, component.result)), component.uid)
                    for file in files:
                        download_button(file.name, lambda: file.content, file.name, file.mime,
                                           key=f"{component.uid}:{file.name}", on_click="ignore")
    elif component is not None:
        st.warning("This result is stale for the active dataset revision. Generate it again to use or export it.")
    dashboard = st.session_state["analytics-dashboard"]
    if columns[1].button("Add to Dashboard", disabled=not complete or len(dashboard.components) >= MAX_COMPONENTS,
                         key=f"{slot}:dashboard", width="stretch"):
        item = replace(component, uid=uuid4().hex)
        edit_dashboard(components=(*dashboard.components, item))
    if columns[2].button("Add to Report", disabled=not complete, key=f"{slot}:report", width="stretch"):
        collect(component.style.title or component.result.recipe.name, scope, files, revision, version,
                target=columns[2])


def asset_downloads(assets, key):
    for filename, content in assets:
        suffix = filename.rsplit(".", 1)[-1]
        mime = "image/png" if suffix == "png" else "image/svg+xml"
        download_button(f"Download {filename}", content, filename, mime, key=f"{key}:{filename}", on_click="ignore")


def dashboard_files(dashboard, rendered, revision, version):
    components = []
    for component, result in rendered:
        ledger = result.evidence.to_dict("index")
        components.append({**result_payload(component, result),
                           "rows": [{"source_row": row, "fields": fields} for row, fields in ledger.items()]})
    configuration = {"name": dashboard.name, "layout": dashboard.layout, "filters": dashboard.filters,
                     "components": components}
    data = {"dashboard": configuration, "dataset_version": version,
            "dataset_revision": revision.token(version, True), "dataset": revision.filename, "rows": []}
    scope = ReportScope("Dashboard", tuple(dict.fromkeys(
        column for component, _ in rendered for column in component.result.recipe.columns)),
        filters={"dashboard_filter": dashboard.filters, "layout": dashboard.layout,
                 "configuration_sha256": sha256(json_bytes(configuration)).hexdigest()},
        limitations=("Complete component results and source ledgers are in result.json.",))
    return scope, (ReportFile("result.json", JSON, json_bytes(data)),)


def restored_dashboard(report, inputs, context):
    """Validate and replay saved recipes against the bound, current data."""
    file = next(item for item in report.files if item.name == "result.json")
    data = json.loads(file.content)["dashboard"]
    return replay_dashboard({
        "name": data["name"], "layout": data["layout"], "filters": data["filters"],
        "components": [{"recipe": item["recipe"], "kind": item["chart_type"], "style": item["style"]}
                       for item in data["components"]],
    }, inputs, context, empty=False)

def load_dashboard(inputs, context, revision, version):
    saved = [item for item in report_collection().values() if item.origin == ORIGIN
             and item.scope.calculation == "Dashboard" and item.version == version and item.is_current(revision)]
    if not saved:
        return
    with st.popover("Saved Dashboards"):
        chosen = st.selectbox("Saved Dashboard", saved, format_func=lambda item: f"{item.name} · {item.created_at[:19]} UTC")
        if st.button("Load Saved Dashboard"):
            try:
                restored = restored_dashboard(chosen, inputs, context)
            except (KeyError, TypeError, ValueError, IndexError, AttributeError, ArithmeticError, StopIteration):
                st.error("The saved dashboard configuration is invalid or incompatible with this revision.")
                return
            edit_dashboard(**{field: getattr(restored, field) for field in Dashboard.__dataclass_fields__})
            reset_dashboard_fields()
            st.rerun()


def dashboard_designer(inputs, context, revision, version):
    state = st.session_state
    load_dashboard(inputs, context, revision, version)
    dashboard = state["analytics-dashboard"]
    count = len(dashboard.components)
    st.caption(f"{count} {'component' if count == 1 else 'components'} · up to {MAX_COMPONENTS}")
    header = st.columns(2)
    fields = f"dashboard:{state.get('dashboard:fields-generation', 0)}"
    name = header[0].text_input("Dashboard Name", dashboard.name, max_chars=120, key=f"{fields}:name")
    with header[1]:
        filters = filter_fields(inputs, "Dashboard Filter", fields, dashboard.filters)
    edit_dashboard(name=name.strip() or "Dashboard", filters=filters)
    dashboard = state["analytics-dashboard"]
    layout = dashboard.layout
    with st.container(key="analytics-dashboard-toolbar"):
        two, single, undo, redo = st.columns(4, gap="small")
        two.button("Two Columns", type="primary" if layout == "Two Columns" else "secondary",
                   on_click=edit_dashboard, kwargs={"layout": "Two Columns"}, width="stretch")
        single.button("Single Column", type="primary" if layout == "Single Column" else "secondary",
                      on_click=edit_dashboard, kwargs={"layout": "Single Column"}, width="stretch")
        undo.button("Undo", disabled=not state.get("analytics-undo"), on_click=navigate_history,
                    args=("analytics-undo", "analytics-redo"), width="stretch")
        redo.button("Redo", disabled=not state.get("analytics-redo"), on_click=navigate_history,
                    args=("analytics-redo", "analytics-undo"), width="stretch")
    rendered = []
    for index, component in enumerate(dashboard.components):
        if layout == "Two Columns" and index % 2 == 0:
            row = st.columns(2)
        with (row[index % 2].container(border=True) if layout == "Two Columns" else st.container(border=True)):
            controls = st.columns(3)
            move_up = controls[0].button("Move Up", disabled=index == 0, key=f"{component.uid}:up")
            move_down = controls[1].button("Move Down", disabled=index + 1 == len(dashboard.components),
                                           key=f"{component.uid}:down")
            remove = controls[2].button("Remove", key=f"{component.uid}:remove")
            if move_up or move_down or remove:
                updated = list(dashboard.components)
                item = updated.pop(index)
                if not remove:
                    updated.insert(index - 1 if move_up else index + 1, item)
                edit_dashboard(components=tuple(updated))
                st.rerun()
            if component.context != context:
                st.text(component.style.title or component.result.recipe.name)
                st.warning("Stale component. Regenerate it on the active version and replace it.")
                continue
            try:
                result = evaluate(inputs, component.result.recipe, dashboard.filters) if dashboard.filters else component.result
                if component.kind != "KPI" and not compatible(component.kind, result, inputs):
                    raise ValueError("This chart is unavailable for the selected dashboard filter.")
                present_dashboard(replace(component, result=result))
            except ValueError as error:
                st.text(component.style.title or component.result.recipe.name)
                st.warning(str(error))
                continue
            rendered.append((component, result))
    ready = bool(rendered) and len(rendered) == len(dashboard.components)
    if dashboard.components and not ready:
        st.info("Resolve unavailable components to save, report or download this dashboard.")
    scope, files = dashboard_files(dashboard, rendered, revision, version) if ready else (None, ())
    report, save, download = st.columns(3)
    report_clicked = report.button("Add to Report", disabled=not ready, key="dashboard:report", width="stretch")
    save_clicked = save.button("Save Dashboard", disabled=not ready, key="dashboard:save", width="stretch")
    if report_clicked or save_clicked:
        collect(dashboard.name, scope, files, revision, version,
                "Saved in this workspace. Download the workspace file to keep it across sessions."
                if save_clicked else "Added to Reports & Export.", target=save if save_clicked else report)
    download_button("Download Dashboard", lambda: files[0].content,
                    "dashboard.json", JSON, disabled=not ready, width="stretch", container=download)
    if ready:
        with download.popover("Dashboard Images", width="stretch"):
            data = json.loads(files[0].content)
            assets = tuple(visualization_files(data))
            asset_downloads(assets, "dashboard-assets")
            if not any(name == "dashboard.png" for name, _ in assets):
                st.caption("A complete dashboard image requires supported chart components.")


def analytics_workspace(name, mapping, review):
    state = st.session_state
    report_collection()
    state.setdefault("analytics-results", {})
    state.setdefault("analytics-dashboard", Dashboard())
    version = state.get("active-version", "Original")
    frame = resolve_dataset(state, version).frame
    revision = DatasetRevision.from_state(state, review, mapping)
    context = (state.active_dataset, version, revision.token(version, True))
    inputs = FormulaInputs(frame, mapping)
    label = "Original Dataset" if version == "Original" else f"Working Copy · Revision {revision.review_number}"
    st.text(f"{name} · {label}")
    with st.container(border=True, key="workspace-card-kpi-builder"):
        builder_heading("KPI Builder", "frame-kpi", lambda: clear_builder("kpi"))
        with st.container(key="analytics-kpi-fields"):
            recipe, ready = kpi_form(inputs, context)
        builder_actions("kpi", ("KPI", recipe, Style()), ready, inputs, context, version, revision)
    with st.container(border=True, key="workspace-card-visualization-builder"):
        builder_heading("Visualization Builder", "frame-chart", lambda: clear_builder("visualization"))
        component = state["analytics-results"].get("visualization")
        current = component if component and component.context == context else None
        with st.container(key="analytics-visualization-fields"):
            kind, recipe, style = visualization_form(inputs, current)
        builder_actions("visualization", (kind, recipe, style), recipe is not None, inputs, context, version, revision)
    with st.container(border=True, key="workspace-card-dashboard-designer"):
        builder_heading("Dashboard Designer", "frame-dashboard", clear_dashboard)
        dashboard_designer(inputs, context, revision, version)
