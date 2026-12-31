"""Present version-specific quality, verified revenue and compatible charts."""

from collections import Counter
from html import escape

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from metricverity.cleaning import inspect, validation_rules
from metricverity.impact import revenue_impact
from metricverity.formatting import approximate_percentage, count, money, percentage
from metricverity.overview import group_revenue, plot_values, recommend_charts
from metricverity.profiling import profile_columns
from metricverity.workspace_ui import data_version


def render_chart(choice, result):
    amounts = list(result.totals.values())
    labels = list(result.totals)
    values = plot_values(result.totals)
    if values is None:
        st.info("The chart cannot distinguish these amounts at display precision. See the exact group totals below.")
    else:
        # Keep padded and numeric-looking category labels distinct on the visual axis.
        show_spacing = any(label != label.strip() for label in labels)
        x = [escape(repr(label) if show_spacing else label) for label in labels]
        trace = dict(x=x, y=values, customdata=[money(amount) for amount in amounts],
                     hovertemplate="%{x}<br>Revenue %{customdata}<extra></extra>")
        if choice.daily:
            series = go.Scatter(**trace, mode="lines+markers", line_color="#8BAEC5")
        else:
            series = go.Bar(**trace, marker_color="#21858A")
        chart = go.Figure(series)
        chart.update_layout(height=290, margin=dict(l=5, r=10, t=12, b=4),
                            xaxis=dict(type="date" if choice.daily else "category", title=escape(choice.column)),
                            yaxis=dict(title="Revenue in source units", rangemode="tozero"))
        st.plotly_chart(chart, width="stretch", config={"displayModeBar": False})

    included = result.evidence["Chart status"].eq("Included")
    st.write(f"Chart subtotal {money(result.subtotal)} · "
             f"{included.sum():,} of {len(included):,} rows in this version.")
    with st.expander("Chart totals and source rows", expanded=values is None):
        st.caption("Sum included revenue values for each grouping value to reproduce the plotted points.")
        st.dataframe(pd.DataFrame({"Group": labels, "Revenue": [format(a, "f") for a in amounts]}),
                     hide_index=True, width="stretch", alt="Exact chart group totals")
        st.dataframe(result.evidence, hide_index=False, width="stretch", alt="Chart source rows and inclusion status")


def overview_workspace(raw, mapping, review):
    dataset_key = repr(st.session_state.active_dataset)
    version = data_version("overview-version", f"{dataset_key}:overview-version")
    frame = review.materialize(raw)[0] if version == "Cleaned" else raw
    inspection = inspect(frame.loc[:, raw.columns], validation_rules(raw, mapping), mapping)
    if version == "Cleaned":
        st.caption(f"Cleaned view · {len(review.active()):,} active review batches applied to the original records.")
    else:
        st.caption("Original view · Source values as imported.")
    stats = st.columns(4)
    stats[0].metric("Records", count(len(frame)), border=True)
    stats[1].metric("Columns", count(len(frame.columns)), border=True)
    stats[2].metric("Current findings", count(len(inspection.issues)), border=True)
    stats[3].metric("Data trust score", percentage(inspection.score), border=True,
                    help="Equal-weight average of applicable completeness, uniqueness, validity and consistency percentages.")
    if hint := approximate_percentage(inspection.score):
        stats[3].caption(hint)
    with st.expander("Column profile and current findings"):
        counts = Counter(issue.kind for issue in inspection.issues)
        st.text(" · ".join(f"{name} ({count:,})" for name, count in sorted(counts.items()))
                or "No findings under the current rules.")
        st.dataframe(profile_columns(frame), hide_index=True, width="stretch", alt=f"{version} column profile")

    st.markdown("#### Verified revenue")
    if mapping.get("Revenue") not in frame:
        st.info("Confirm a Revenue column in Profile & Validate Data to see its subtotal and compatible charts.")
        return
    impact = revenue_impact(raw, mapping, review)
    evidence = impact.evidence.loc[frame.index, [f"{version} value", f"{version} status"]].copy()
    evidence.columns = ["Revenue value", "Revenue status"]
    amount = impact.cleaned if version == "Cleaned" else impact.original
    included = int(evidence["Revenue status"].eq("Included").sum())
    st.metric(f"{version} revenue", money(amount))
    st.text(f"{mapping['Revenue']} · {included:,} of {len(frame):,} records with valid revenue")
    with st.expander("Revenue formula and source rows"):
        st.write("Sum the valid decimal amounts in the confirmed Revenue column. Each included source row "
                 "contributes once. All amounts must share one unit or currency.")
        st.dataframe(evidence, hide_index=False, width="stretch", alt=f"{version} revenue values and inclusion status")
    if amount is None:
        st.info("This version has no valid revenue amounts for a chart.")
        return

    st.markdown("#### Chart recommendations")
    choices, reasons = recommend_charts(frame, mapping, evidence)
    if choices:
        choice = st.selectbox("Compatible charts", choices, format_func=lambda item: item.label)
        if choice.daily:
            st.caption("Compare daily revenue across observed dates. Missing days have no plotted value.")
        else:
            st.caption("Compare revenue across exact category labels. Reviewed label corrections affect the cleaned view.")
        render_chart(choice, group_revenue(frame, evidence, choice))
    if reasons:
        with st.expander("Chart requirements", expanded=not choices):
            for reason in reasons:
                st.text(reason)
