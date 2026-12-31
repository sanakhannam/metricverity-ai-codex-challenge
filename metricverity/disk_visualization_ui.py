"""General Visualization and report evidence for disk-backed revisions."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import streamlit as st

from metricverity.analytics_builder_ui import builder_heading, clear_draft
from metricverity.analytics_ui import chart_controls
from metricverity.automation_recipes import Component
from metricverity.chart_appearance_ui import colour_overrides
from metricverity.disk_evidence_ui import add_report
from metricverity.analytics import AGGREGATIONS, CATALOGUE, Recipe, revision_scan
from metricverity.analytics_charts import Style, build_chart
from metricverity.dataset_viewer import page_controls
from metricverity.disk_analysis import CONDITIONS, Condition
from metricverity.disk_visualization import CHARTS, MODES, ORDERS, SHARE_CHARTS, GroupIndex, Visualization, guidance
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


def general_visualization(source, role, revision, columns):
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
        kind = kind_slot.selectbox("Chart type", chart_categories[family], key=f"{draft}:kind:{family}")
        operations = ("sum", "count") if kind.startswith("Stacked") or kind in SHARE_CHARTS else tuple(
            item for item in AGGREGATIONS if item in STREAMING_SCALARS
        )
        operation = st.selectbox("Chart aggregation", operations, format_func=AGGREGATIONS.get,
                                 key=f"{draft}:aggregation:{kind}")
        try:
            with source.owner.reader(role, revision=revision) as reader:
                fields = reader.profile()["schema"]
        except (ValueError, sqlite3.Error) as error:
            st.warning(str(error) if isinstance(error, ValueError) else "The revision schema could not be opened.")
            return
        measures = columns if operation in {"count", "distinct"} else tuple(
            name for name in columns if fields[name].formats.keys() & {"Integer", "Decimal", "Zero-padded digits"}
        )
        horizontal = kind.endswith("Bar")
        axis_labels = kind not in (*SHARE_CHARTS, "Data Table")
        category_label = f"Category dimension / {'Y' if horizontal else 'X'}-axis" if axis_labels else "Category dimension"
        measure_label = f"Chart measure / {'X' if horizontal else 'Y'}-axis" if axis_labels else "Chart measure"
        category = st.selectbox(category_label, ("", *columns), format_func=lambda item: item or "Choose a column",
                                key=f"{draft}:dimension")
        supports_series = kind.startswith(("Grouped", "Stacked")) or kind == "Data Table"
        series = st.selectbox("Series", ("", *(name for name in columns if name != category)),
                              format_func=lambda item: item or "Choose a column", key=f"{draft}:series:{kind}") if supports_series else ""
        measure = st.selectbox(measure_label, measures, index=None, placeholder="Choose a measure",
                               key=f"{draft}:measure:{operation}")
        name = st.text_input("Visualization title", max_chars=120, key=f"{draft}:title")
        filters = []
        with st.expander("Visualization filters"):
            for index in (1, 2):
                left, middle, right = st.columns(3)
                column = left.selectbox(f"Chart filter {index} column", ("", *columns), format_func=lambda name: name or "None", key=f"{draft}:filter-field:{index}")
                operator = middle.selectbox(f"Chart filter {index} condition", CONDITIONS, key=f"{draft}:filter-operator:{index}")
                value = right.text_input(f"Chart filter {index} value", max_chars=500, key=f"{draft}:filter-value:{index}")
                if column:
                    filters.append(Condition(column, operator, value))
        suggestion = guidance(kind, category, series, operation)
        if suggestion:
            st.caption(suggestion)
        elif not measures:
            st.info("Choose COUNT or DISTINCT COUNT for text, or select a revision with a usable plain-decimal measure.")
        elif not measure:
            st.caption("Choose the measure to aggregate for each category or series.")
        if st.button("Generate Visualization", type="primary", disabled=bool(suggestion) or not measure):
            recipe = Recipe(name.strip() or f"{AGGREGATIONS[operation]} · {measure}", operation, measure, category, series)
            candidate = GroupIndex()
            try:
                with st.spinner("Aggregating the complete selected revision…"):
                    with source.owner.reader(role, revision=revision, include_profile=False) as reader:
                        spec = Visualization(source.identity, role, int(reader.info.revision), kind, recipe,
                                             tuple(filters), reader.info.source_records)
                        candidate.build(revision_scan(reader, recipe, filters))
                lease.publish(spec, candidate)
                st.session_state.pop("disk-visualization-download", None)
            except (ValueError, OSError, sqlite3.Error) as error:
                candidate.close()
                st.error(str(error) if isinstance(error, ValueError) else "The complete result could not be prepared.")
        if lease.spec is not None and (lease.spec.role, lease.spec.revision) == (role, int(revision)):
            _display(source, lease.spec, lease.index, customize=True)


def _display(source, spec, index, *, customize=False):
    recipe, summary = spec.recipe, index.summary
    st.text(f"{spec.kind} · {recipe.name} · {VERSIONS[spec.role]} · Revision {spec.revision}")
    st.caption(TEMPLATES[recipe.operation].expression)
    for slot, (label, count) in zip(st.columns(5), (
        ("Source records", spec.source_records), ("Version records", summary.records),
        ("Analyzed records", summary.included), ("Filtered out", summary.records - summary.matched),
        ("Total groups", summary.groups),
    )):
        slot.metric(label, f"{count:,}")
    if recipe.group:
        st.caption(f"{index.categories:,} unique categories. Each group is a category and series pair.")
    if spec.conditions:
        st.text("Analytical filters · " + " · ".join(f"{item.column} {item.operator} {item.value}".rstrip() for item in spec.conditions))
    if summary.exclusions:
        st.caption("Excluded after filtering · " + " · ".join(
            f"{label}: {count:,}" for label, count in sorted(summary.exclusions.items())))
    mode = st.selectbox("Group display", MODES, key="disk-chart-display-mode")
    top_n = st.number_input("Number of ranked groups", min_value=1, max_value=max(1, summary.groups),
                           value=min(25, max(1, summary.groups)), step=1, key="disk-chart-top-n") if mode != "All groups" else 25
    order = tuple(ORDERS)
    sort = st.selectbox("Group sort", order, index=MODES.index(mode), key=f"disk-group-sort:{mode}")
    search = st.text_input("Search groups", max_chars=256, key="disk-chart-search")
    exact = st.text_input("Go to exact category", max_chars=32767, key="disk-chart-exact")
    display_key = sha256(json.dumps([repr(spec), mode, top_n, sort, search, exact]).encode()).hexdigest()[:20]
    key = f"disk-chart-page:{display_key}"
    requested = st.session_state.get(f"{key}:page", 1)
    page = index.page(mode=mode, top_n=top_n, sort=sort, search=search, exact=exact, position=requested)
    st.caption(f"Showing groups {page.first:,}–{page.last:,} of {page.records:,} display matches · "
               f"Page {page.page:,} of {page.pages:,} · {len(page.points):,} displayed groups")
    st.caption("Ranking uses all groups in the analytical scope. Group search and navigation affect display only.")
    colour_key = "disk-chart-appearance:" + sha256(repr((source.identity, spec.key)).encode()).hexdigest()
    style = st.session_state.get(colour_key)
    if style is None:
        style = Style(colour=COLOURS[DISPLAY.get()["colour"]],
                      label_position="Best Fit" if spec.kind in SHARE_CHARTS else "None")
        conditions = [asdict(item) for item in spec.conditions]
        for receipt in (() if customize and st.session_state.get("disk-chart-cleared") else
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
    if page.points:
        page_controls(key, page.page, page.pages)
        if recipe.group and (page.records != summary.groups or len(page.points) != summary.groups):
            st.caption("Only the category and series pairs shown in this view contribute bars to this chart page.")
        if spec.kind != "Data Table" and share_available:
            try:
                if spec.kind in SHARE_CHARTS:
                    points, hidden = index.share_points(page)
                    st.caption(f"Shares use all {summary.groups:,} analytical groups. "
                               f"{hidden:,} groups outside this display are combined when their total is positive.")
                else:
                    points = tuple((x, value, series, None) for x, value, series, _ in page.points)
                projection = ChartPage(recipe, points)
                if customize:
                    component = Component(colour_key, projection, (), spec.kind, style)
                    style = chart_controls(component, display_scoped=True).style
                else:
                    style = colour_overrides(style, spec.kind, recipe, points, colour_key, display_scoped=True)
                st.session_state[colour_key] = style
                chart = build_chart(spec.kind, projection, style)
                st.plotly_chart(chart, key=f"disk-chart:{display_key}", width="stretch")
            except ValueError as error:
                st.warning(str(error))
        st.dataframe([
            {recipe.dimension: category, **({recipe.group: series} if recipe.group else {}),
             "Exact result": format(value, "f"), "Analyzed records": analyzed}
            for category, value, series, analyzed in page.points
        ], hide_index=True)
    else:
        st.info("No groups match this display or there are no usable inputs.")
    if st.button("Add visualization to Report", disabled=not share_available or not summary.included):
        add_report(source, title=_report_label(spec.key), section="General Visualization", role=spec.role,
                   revision=spec.revision, recipe=spec.recipe, conditions=spec.conditions, kind=spec.kind, presentation=asdict(style))
    _evidence(source, spec, "visualization")


def _evidence(source, spec, scope):
    link_key = f"disk-{scope}-download"
    if st.button("Prepare complete visualization evidence", key=f"{scope}:prepare"):
        st.session_state.pop(link_key, None)
        try:
            lease = download_lease()
            lease.close()
            with TemporaryDirectory(prefix="metricverity-visualization-evidence-") as temp:
                path = Path(temp) / "evidence"
                with source.owner.reader(spec.role, revision=spec.revision, include_profile=False) as reader:
                    with path.open("x", encoding="utf-8") as output:
                        revision_scan(reader, spec.recipe, spec.conditions).write_evidence(output, spec.recipe, visualization=spec.kind)
                link, revoke = issue(path, safe_filename(f"{spec.recipe.name}-revision-{spec.revision}", "jsonl"))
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
