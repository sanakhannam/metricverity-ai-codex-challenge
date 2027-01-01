"""General Visualization and report evidence for disk-backed revisions."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import streamlit as st

from metricverity.analytics_builder_ui import builder_actions_row, builder_heading, clear_draft
from metricverity.analytics_ui import asset_downloads, chart_controls
from metricverity.automation_recipes import Component, MAX_COMPONENTS
from metricverity.disk_evidence_ui import add_report
from metricverity.analytics import AGGREGATIONS, CATALOGUE, Recipe, revision_scan
from metricverity.analytics_charts import Style, build_chart
from metricverity.dataset_viewer import page_controls
from metricverity.disk_visualization import CHARTS, SERIES_CHARTS, SHARE_CHARTS, TREND_CHARTS, GroupIndex, Visualization, guidance
from metricverity.disk_workspace_ui import download_lease
from metricverity.formula_library import TEMPLATES
from metricverity.formulas import STREAMING_SCALARS
from metricverity.preferences import COLOURS, DISPLAY
from metricverity.profile_ui import VERSIONS
from metricverity.report_exports import safe_filename
from metricverity.workspace_download import issue


class VisualizationLease:
    def __init__(self):
        self.index = self.spec = None

    def close(self):
        if self.index:
            self.index.close()
        self.index = self.spec = None

    def publish(self, spec, index):
        self.close()
        self.spec, self.index = spec, index


@st.cache_resource(scope="session", max_entries=1, on_release=VisualizationLease.close, show_spinner=False)
def visualization_lease(identity):
    return VisualizationLease()


@dataclass(frozen=True)
class ChartPage:
    recipe: Recipe
    points: tuple


def general_visualization(source, role, revision, columns, *, formats, primary=None, anchor=None):
    with st.container(border=True, key="workspace-card-visualization-builder"):
        lease = visualization_lease(source.identity)
        state = st.session_state

        def clear_visualization():
            lease.close()
            clear_draft(state, ("disk-chart-", "disk-group-sort:", "disk-chart:"),
                        ("disk-visualization-download",))
            state["disk-chart-cleared"] = True
            state["disk-visualization-generation"] = state.get("disk-visualization-generation", 0) + 1

        builder_heading("Visualization Builder", "disk-visualization", clear_visualization)
        draft = f"disk-chart-draft:{state.get('disk-visualization-generation', 0)}"
        category_slot, kind_slot = st.columns(2)
        chart_categories = {label: tuple(kind for kind in kinds if kind in CHARTS)
                            for label, kinds in CATALOGUE.items() if any(kind in CHARTS for kind in kinds)}
        family = category_slot.selectbox("Visualization Category", tuple(chart_categories), key=f"{draft}:category-group")
        kind = kind_slot.selectbox("Chart Type", chart_categories[family], key=f"{draft}:kind:{family}")
        operations = ("sum", "count") if kind.startswith("Stacked") or kind in SHARE_CHARTS else tuple(
            item for item in AGGREGATIONS if item in STREAMING_SCALARS
        )
        horizontal = kind.endswith("Bar")
        axis_labels = kind not in (*SHARE_CHARTS, "Data Table")
        category_label = f"Category dimension / {'Y' if horizontal else 'X'}-axis" if axis_labels else "Category dimension"
        measure_label = f"Chart measure / {'X' if horizontal else 'Y'}-axis" if axis_labels else "Chart measure"
        temporal = kind in TREND_CHARTS
        dimensions = tuple(name for name in columns if "Date" in formats[name]) if temporal else columns
        dimension_slot, measure_slot = st.columns(2)
        operation_slot, title_slot = st.columns(2)
        operation = operation_slot.selectbox("Chart Aggregation", operations, format_func=AGGREGATIONS.get,
                                             key=f"{draft}:aggregation:{kind}")
        measures = columns if operation in {"count", "distinct"} else tuple(
            name for name in columns if set(formats[name]) & {"Integer", "Decimal", "Zero-padded digits"}
        )
        category = dimension_slot.selectbox("Date / X-axis" if temporal else category_label, ("", *dimensions),
                                format_func=lambda item: item or "Choose a column",
                                key=f"{draft}:dimension")
        supports_series = kind in SERIES_CHARTS or kind == "Data Table"
        series = st.selectbox("Series", ("", *(name for name in columns if name != category)),
                              format_func=lambda item: item or "Choose a column", key=f"{draft}:series:{kind}") if supports_series else ""
        measure = measure_slot.selectbox(measure_label, measures, index=None, placeholder="Choose a measure",
                                         key=f"{draft}:measure:{operation}")
        name = title_slot.text_input("Visualization Title", max_chars=120, key=f"{draft}:title")
        suggestion = guidance(kind, category, series, operation)
        if suggestion:
            st.caption(suggestion)
        elif not measures:
            st.info("Choose COUNT or DISTINCT COUNT for text, or select a revision with a usable plain-decimal measure.")
        elif not measure:
            st.caption("Choose the measure to aggregate for each category or series.")
        generate, add, report = builder_actions_row("visualization")
        if generate.button("Generate Visualization", type="primary", disabled=bool(suggestion) or not measure,
                           width="stretch"):
            recipe = Recipe(name.strip() or f"{AGGREGATIONS[operation]} · {measure}", operation, measure, category,
                            series, temporal=temporal)
            candidate = GroupIndex()
            try:
                with st.spinner("Aggregating the complete selected revision…"):
                    with source.owner.reader(role, revision=revision, include_profile=False) as reader:
                        spec = Visualization(source.identity, role, int(reader.info.revision), kind, recipe,
                                             (), reader.info.source_records)
                        candidate.build(revision_scan(reader, recipe))
                lease.publish(spec, candidate)
                state.pop("disk-standalone-chart:page", None)
                st.session_state.pop("disk-visualization-download", None)
            except (ValueError, OSError, sqlite3.Error) as error:
                candidate.close()
                st.error(str(error) if isinstance(error, ValueError) else "The complete result could not be prepared.")
        if lease.spec is not None and (lease.spec.role, lease.spec.revision) == (role, int(revision)):
            _display(source, lease.spec, lease.index, primary=primary, anchor=anchor, actions=(add, report))
        else:
            add.button("Add to Dashboard", key="disk-chart:dashboard", disabled=True, width="stretch")
            report.button("Add Visualization to Report", disabled=True, width="stretch")


def _display(source, spec, index, *, primary, anchor, actions):
    recipe, summary = spec.recipe, index.summary
    key = "disk-standalone-chart"
    page = index.page(position=st.session_state.get(f"{key}:page", 1))
    colour_key = "disk-chart-appearance:" + sha256(repr((source.identity, spec.key)).encode()).hexdigest()
    style = st.session_state.get(colour_key)
    if style is None:
        style = Style(colour=COLOURS[DISPLAY.get()["colour"]],
                      label_position="Best Fit" if spec.kind in SHARE_CHARTS else "None")
        conditions = [asdict(item) for item in spec.conditions]
        for receipt in (() if st.session_state.get("disk-chart-cleared") else
                        reversed(tuple(source.owner.evidence.receipts.values()))):
            if (receipt.role, receipt.revision, receipt.scope.get("visualization")) != (spec.role, spec.revision, spec.kind):
                continue
            if (json.dumps(receipt.calculation, sort_keys=True) != json.dumps(asdict(recipe), sort_keys=True)
                    or receipt.scope.get("conditions") != conditions):
                continue
            presentation = receipt.scope.get("presentation")
            if isinstance(presentation, dict):
                try:
                    style = Style.from_saved(spec.kind, presentation)
                except (ValueError, TypeError):
                    pass
            break
    share_available = True
    if spec.kind in SHARE_CHARTS:
        try:
            _ = index.share_total
        except ValueError as error:
            st.warning(str(error))
            share_available = False
    points = ()
    if page.points:
        chart_area = st.container()
        if page.pages > 1:
            page_controls(key, page.page, page.pages, compact=True)
        if spec.kind == "Data Table":
            with chart_area:
                st.dataframe([
                    {recipe.dimension: category, **({recipe.group: series} if recipe.group else {}),
                     "Exact result": format(value, "f")}
                    for category, value, series, _ in page.points
                ], hide_index=True)
        elif share_available:
            try:
                if spec.kind in SHARE_CHARTS:
                    points, _ = index.share_points(page)
                else:
                    displayed = sorted(page.points) if recipe.temporal else page.points
                    points = tuple((x, value, series, None) for x, value, series, _ in displayed)
                projection = ChartPage(recipe, points)
                component = Component(colour_key, projection, (), spec.kind, style)
                style = chart_controls(component, display_scoped=True).style
                st.session_state[colour_key] = style
                with chart_area:
                    st.plotly_chart(build_chart(spec.kind, projection, style), key=colour_key, width="stretch")
            except ValueError as error:
                st.warning(str(error))
        with st.expander("View Analysis"):
            st.text(TEMPLATES[recipe.operation].expression)
            st.caption(TEMPLATES[recipe.operation].explanation)
            if spec.conditions:
                st.caption("Captured filters · " + " · ".join(
                    f"{item.column} {item.operator} {item.value}".rstrip() for item in spec.conditions))
            if spec.kind in SHARE_CHARTS:
                st.caption("Shares use all eligible analytical groups.")
    else:
        st.info("No usable inputs for this visualization.")
    add, report = actions
    from metricverity.disk_dashboard_ui import add_dashboard_component

    dashboard = st.session_state["analytics-dashboard"]
    if add.button("Add to Dashboard", key="disk-chart:dashboard",
                  disabled=not share_available or not summary.included or len(dashboard.components) >= MAX_COMPONENTS,
                  width="stretch"):
        add_dashboard_component(source, spec.role, spec.revision, recipe, spec.conditions, spec.kind, style)
    if page.points and share_available:
        from metricverity.report_document import visualization_files

        downloads = st.popover("Download", key="disk-visualization-images", on_change="rerun")
        if downloads.open:
            with downloads:
                if points:
                    payload = {"chart_type": spec.kind, "name": style.title or recipe.name,
                               "recipe": asdict(recipe), "observations": points, "style": asdict(style)}
                    asset_downloads(visualization_files(payload), "disk-visualization-assets")
                _evidence(source, spec, "visualization")
    if report.button("Add Visualization to Report", disabled=not share_available or not summary.included, width="stretch"):
        add_report(source, title=_report_label(spec.key), section="General Visualization", role=spec.role,
                   revision=spec.revision, recipe=spec.recipe, conditions=spec.conditions, kind=spec.kind,
                   presentation=asdict(style), primary=primary, anchor=anchor)


def _evidence(source, spec, scope):
    link_key = f"disk-{scope}-download"
    if st.button("Prepare complete visualization evidence", key=f"{scope}:prepare"):
        st.session_state.pop(link_key, None)
        try:
            lease = download_lease("visualization")
            lease.close()
            with TemporaryDirectory(prefix="metricverity-visualization-evidence-") as temp:
                path = Path(temp) / "evidence"
                with source.owner.reader(spec.role, revision=spec.revision, include_profile=False) as reader:
                    with path.open("x", encoding="utf-8") as output:
                        revision_scan(reader, spec.recipe, spec.conditions).write_evidence(output, spec.recipe, visualization=spec.kind)
                link, revoke = issue(path, safe_filename(f"{spec.recipe.name}-revision-{spec.revision}", "jsonl"))
                if link:
                    lease.callback(revoke)
                st.session_state[link_key] = (spec, link)
        except (OSError, ValueError, sqlite3.Error):
            st.error("The complete visualization evidence could not be prepared.")
    if (prepared := st.session_state.get(link_key)) and prepared[0] == spec:
        if prepared[1]:
            st.markdown(f"[Download complete visualization evidence]({prepared[1]})")


def _report_label(item):
    role, revision, recipe, kind, conditions = item
    dimensions = " / ".join(field for field in (recipe.dimension, recipe.group) if field)
    filters = ", ".join(f"{term.column} {term.operator} {term.value}".rstrip() for term in conditions)
    return f"{recipe.name} · {VERSIONS[role]} revision {revision} · {kind} · {dimensions}" + (f" · {filters}" if filters else "")


def saved_visualizations(source):
    reports = st.session_state.get("disk-visualization-reports", {}).get(source.identity, {})
    if not reports:
        return
    with st.container(border=True):
        st.subheader("Saved Visualizations")
        key = st.selectbox("Visualization report", tuple(reports),
                           format_func=_report_label)
        spec = reports[key]
        st.caption("Evidence includes every analytical group and source row in the saved revision.")
        _evidence(source, spec, "report-visualization")
