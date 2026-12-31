"""Customize and preview consolidated reports inside Export & Reports."""

from decimal import Decimal
import re

import pandas as pd
from reportlab.graphics import renderSVG
import streamlit as st

from metricverity.executive_pdf import CHART_FALLBACK, comparison_chart


def plain_heading(text):
    return re.sub(r"([\\`*_{}\[\]<>#!|~$])", r"\\\1", text)


def show_table(item):
    if item.rows:
        if item.title:
            st.markdown(f"**{plain_heading(item.title)}**")
        st.dataframe(pd.DataFrame(item.rows, columns=item.headers), hide_index=True, width="stretch",
                     alt=item.title or "Report details")
    if item.note:
        st.caption(item.note)


def render_preview(report):
    st.markdown(f"#### {plain_heading(report.title)}")
    for name, value in report.metadata:
        st.text(f"{name} · {value}")
    show_table(report.summary)
    for section in report.sections:
        if section.subsection:
            st.markdown(f"###### {plain_heading(section.title)}")
        else:
            st.markdown(f"##### {plain_heading(section.title)}")
        for line in section.context:
            st.text(line)
        for note in section.notes:
            st.text(note)
        if section.metrics:
            for metric, value in section.metrics:
                st.metric(metric, str(value))
        if section.chart_values:
            if chart := comparison_chart(section.chart_values):
                st.markdown("**Revenue comparison | Source units**")
                st.image(renderSVG.drawToString(chart), width=400)
            else:
                st.text(CHART_FALLBACK)
        displayed = render_captured_charts(section)
        if not displayed:
            for asset in section.charts:
                st.image(asset.png, caption=asset.title, width="stretch")
        for item in section.tables:
            if not (section.metrics and item.title == "Metrics"):
                show_table(item)


def render_captured_charts(section):
    from types import SimpleNamespace

    from metricverity.analytics import Recipe
    from metricverity.analytics_charts import Style, build_chart

    if not section.interactive:
        return False
    displayed = False
    columns = st.columns(2) if section.dashboard_layout == "Two Columns" else (st,)
    for index, component in enumerate(section.interactive):
        kind = component.get("chart_type")
        target = columns[index % len(columns)]
        if kind == "KPI" and component.get("exact_result") is not None:
            target.metric(component["name"], str(component["exact_result"]) + component.get("result_unit", ""))
            displayed = True
            continue
        if spec := component.get("chart_spec"):
            from plotly.graph_objects import Figure
            target.plotly_chart(Figure(spec), key=f"captured-report:{section.title}:{index}:{id(section)}")
            displayed = True
            continue
        points = component.get("observations", ())
        if not points:
            continue
        if kind == "Data Table":
            target.dataframe(pd.DataFrame(points[:80], columns=("Category", "Value", "Series", "Size")))
            target.caption(f"Showing 1–{min(80, len(points))} of {len(points):,} captured observations.")
            displayed = True
            continue
        try:
            recipe = Recipe(**component["recipe"])
            style = Style.from_saved(kind, component.get("style", {}))
            data = tuple((x, Decimal(str(y)), group, Decimal(str(size)) if size is not None else None)
                         for x, y, group, size in points)
            chart = build_chart(kind, SimpleNamespace(recipe=recipe, points=data), style)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            target.caption("This captured chart cannot be rendered interactively. Its evidence stays available.")
            continue
        if chart is not None:
            target.plotly_chart(chart, key=f"captured-report:{section.title}:{index}:{id(section)}")
            if component.get("captured_details", {}).get("total_groups", 0) > len(points):
                target.caption(f"Showing {len(points)} of {component['captured_details']['total_groups']:,} captured groups.")
            displayed = True
    return displayed
