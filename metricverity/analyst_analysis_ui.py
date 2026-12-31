"""Render analytical previews with exact evidence and shared chart formatting."""

import json

import streamlit as st

from metricverity.workspace_download import download_button
from metricverity.analyst_analysis import analyze, bind_analysis, period_bounds, period_start
from metricverity.exports import cleaned_csv
from metricverity.formula_library import ENGINE_TEMPLATES
from metricverity.formatting import count, money, number, percentage, percentage_points
from metricverity.formula_charts import ChartOptions, build_chart
from metricverity.reports import ReportScope
from metricverity.reports_ui import add_analysis_report


def exact(value):
    return format(value, "f") if value is not None else None


def label_and_formatter(spec):
    if spec.percent:
        return "Profit margin", percentage
    if spec.key in {"profit", "loss", "profit and loss"}:
        return {"profit": "Profit", "loss": "Loss", "profit and loss": "Profit"}[spec.key], money
    if spec.key in {"rows", "count", "distinct"}:
        return "Count", lambda value: count(int(value)) if value is not None else "N/A"
    return "Result", number


def show_chart(buckets, request, spec, title, formatter):
    axis = spec.category or ("Calendar period" if request.grain else "Source row ID")
    primary = [(bucket.label, bucket.value) for bucket in buckets]
    unit = "%" if spec.percent else "records" if title == "Count" else "source units"
    series = [(title, primary, unit, formatter)]
    if spec.key == "profit and loss":
        series.append(("Loss", [(b.label, b.loss) for b in buckets], "source units", money))
    if request.comparison:
        growth = request.comparison != "pair"
        series.append(("Growth" if growth else "Change", [(b.label, b.change) for b in buckets],
                       "%" if growth else "percentage points" if spec.percent else "source units",
                       percentage if growth else percentage_points if spec.percent else formatter))
    if any(sum(value is not None for _, value in points) > 40 for _, points, _, _ in series) and not request.grain:
        st.caption("The complete table is available. The chart supports up to 40 ranked or grouped results.")
        return
    for series_title, points, unit, display in series:
        defined = sum(value is not None for _, value in points)
        if not defined:
            continue
        kind = "Ranked values" if request.direction else "Bar chart"
        if request.grain and request.comparison != "pair" and defined >= 2:
            kind = "Time-series line"
            # Insert a plotting break across an unobserved interval. Dates remain observed in the table.
            calendar = []
            previous = None
            for label, value in points:
                start = period_start(label).isoformat()
                if previous and (period_start(label) - period_start(period_bounds(previous, request.grain)[1])).days > 1:
                    calendar.append((period_bounds(previous, request.grain)[1], None))
                calendar.append((start, value))
                previous = label
            points = calendar
        labels, values = zip(*points, strict=True)
        if request.grain and kind == "Bar chart":
            labels = tuple(period_start(label).isoformat() for label in labels)
        chart = build_chart(ChartOptions(labels, values, (kind,), axis, unit), kind, series_title, display)
        if chart is None:
            st.caption("The chart could not preserve the distinction between exact values. See the result table and evidence.")
        else:
            st.plotly_chart(chart)


def show_analysis(raw, inputs, plan, version, question, review):
    """Return whether a supported alternative would help the reader continue."""
    request = plan.analysis
    spec = bind_analysis(request, inputs)
    dimensions = [name for name in (spec.category, spec.date_column) if name]
    columns = ", ".join((*spec.columns, *dimensions)) or "Source row IDs"
    scope = spec.category or ("Source row ID" if request.records else
                             f"Calendar {request.grain}" if request.grain else "Selected records")
    method = {"rows": "Record count", "profit and loss": "Paired profit and loss"}.get(spec.key)
    if not method:
        method = ENGINE_TEMPLATES[spec.key].name
    st.text(f"Interpreted as · {method} · {scope} · {version}")
    st.text(f"Selected columns · {columns}")
    conditions = []
    if request.direction:
        direction = "highest first" if request.direction == "top" else "lowest first"
        limit = (f" · first {request.limit} {'place' if request.limit == 1 else 'places'} including cutoff ties"
                 if request.limit else "")
        conditions.append(f"Rank {direction}{limit}")
    if request.start:
        conditions.append(f"Inclusive dates {request.start} through {request.end}")
    if request.periods:
        conditions.append(f"Compare {request.periods[1]} against {request.periods[0]}")
    elif request.comparison:
        conditions.append("Month-over-month growth" if request.comparison == "mom" else "Year-over-year growth")
    conditions.append("Exclude exact duplicate source records" if plan.exclude_duplicates else "Include retained repeats")
    st.text(" · ".join(conditions))
    st.code(spec.formula, language=None)
    if request.comparison:
        st.code("Change = current result − baseline result" if request.comparison == "pair" else
                "Growth = 100 × (current result − baseline result) ÷ baseline result", language=None)
    if spec.issues:
        st.subheader("Clarification Required" if spec.ambiguous else "Additional Data Required")
        for issue in spec.issues:
            st.text(issue)
        st.text("Available columns · " + ", ".join(inputs.frame.columns))
        if spec.key in {"profit", "loss", "profit and loss", "margin"}:
            st.caption("Hypothetical example · In one category, revenue of 100 and cost of 60 yield a profit of 40 and a margin of 40%.")
        return True

    answer = analyze(raw, inputs, plan, spec)
    buckets = answer.buckets
    title, formatter = label_and_formatter(spec)
    ranked = bool(request.direction)
    compare = bool(request.comparison)
    percent_change = compare and request.comparison != "pair"
    change_formatter = percentage if percent_change else percentage_points if spec.percent else number
    change_label = "Growth" if percent_change else "Change"
    defined = sum((b.change if compare else b.value) is not None for b in buckets)
    partial = answer.excluded or any(b.note for b in buckets)
    if not defined:
        st.subheader("Additional Data Required")
        st.info("No requested result is defined. Check the required inputs, dates, available periods and source-row evidence.")
    else:
        st.subheader("Partial Result" if partial else "Verified Result")
    result_label = "comparison" if compare else "result"
    if defined != 1:
        result_label += "s"
    coverage_label = "source rows across ranking candidates" if ranked else "contributing source rows"
    st.caption(f"{count(defined)} {result_label} · {count(answer.included)} {coverage_label}"
               f" · {count(answer.excluded)} rows with unusable inputs")
    if ranked and defined:
        leaders = [b for b in buckets if b.rank == 1]
        names = ", ".join(b.label for b in leaders[:3])
        st.metric(f"{names}{f' and {len(leaders) - 3} more' if len(leaders) > 3 else ''}", formatter(leaders[0].value))
        st.caption("Equal calculated values share a competition rank. The next rank skips the tied places.")
    elif len(buckets) == 1 and not compare and defined:
        st.metric(buckets[0].label, formatter(buckets[0].value))
    counts = answer.evidence["Status"].value_counts()
    scope_counts = [f"{count(counts[status])} {status.lower()}" for status in
                    ("Exact duplicate", "Removed by review", "Outside requested dates") if status in counts]
    if scope_counts:
        st.caption("Other exclusions · " + " · ".join(scope_counts))
    if request.grain:
        st.caption("Periods use observed records. Unobserved periods have no total. A recorded zero is a valid total. "
                   "Completeness beyond the available records cannot be established.")
        if answer.unknown_dates:
            st.caption(f"{count(answer.unknown_dates)} retained rows have missing or invalid dates and could not be assigned to a period.")
    if buckets:
        label = spec.category or ("Period" if request.grain else "Source row" if request.records else "Scope")
        table = []
        for bucket in buckets:
            row = {label: bucket.label, title: formatter(bucket.value), "Included rows": count(bucket.rows),
                   "Unusable rows": count(bucket.rejected)}
            if spec.key == "profit and loss":
                row["Loss"] = money(bucket.loss)
            if ranked:
                row = {"Rank": bucket.rank, **row}
            if compare:
                row.update({"Baseline": bucket.baseline, "Baseline value": formatter(bucket.prior),
                            change_label: change_formatter(bucket.change)})
            table.append({**row, "Coverage note": bucket.note})
        st.dataframe(table, hide_index=True, width="stretch")
        if request.grain or spec.category or request.records:
            show_chart(buckets, request, spec, title, formatter)
    with st.expander("Show Analytical Evidence"):
        st.caption("The ledger includes all original source IDs, selected inputs and exclusions. "
                   "For rankings it also includes contributors to candidates outside the displayed places.")
        st.dataframe(answer.evidence, width="stretch", alt="Source values and analytical eligibility")
        download_button("Download source-row CSV", lambda: cleaned_csv(answer.evidence), "analytical-source-rows.csv",
                           "text/csv", on_click="ignore", frame=answer.evidence)
        _, filename, digest, worksheet = st.session_state.active_dataset
        payload = {
            "source_file": filename, "source_sha256": digest, "source_worksheet": worksheet,
            "active_review_batches": [batch.number for batch in review.active()],
            "question": question, "version": version, "scope": vars(request),
            "measure_columns": spec.columns, "category_column": spec.category, "date_column": spec.date_column,
            "duplicate_match_columns": list(raw) if plan.exclude_duplicates else [],
            "aggregation": spec.key, "formula": spec.formula, "exclude_duplicates": plan.exclude_duplicates,
            "results": [{**vars(b), **{key: exact(getattr(b, key)) for key in ("value", "loss", "prior", "change")}}
                        for b in buckets],
        }
        download_button("Download exact analytical results JSON", json.dumps(payload, ensure_ascii=False, indent=2),
                           "analytical-results.json", "application/json", on_click="ignore")
    if defined:
        formula = spec.formula
        if compare:
            formula += ("; Change = current − baseline" if request.comparison == "pair" else
                        "; Growth = 100 × (current − baseline) ÷ baseline")
        limitations = ["The source-row ledger records exclusions and contributors, including ranking candidates."]
        if request.grain:
            limitations.append("Calendar periods use observed records. Completeness beyond the dataset is unknown.")
        report_scope = ReportScope(
            f"{method} · {scope}", (*spec.columns, *dimensions), formula=formula, question=question,
            duplicate_policy=conditions[-1], filters=vars(request), limitations=tuple(limitations),
        )
        add_analysis_report(f"{method} · {spec.category or ('Calendar ' + request.grain if request.grain else 'Selected records')}",
                            "Ask AI Analyst", version, review, inputs.mapping, report_scope, {
                                **payload, "included_rows": answer.included,
                                "unusable_rows": answer.excluded, "unknown_dates": answer.unknown_dates,
                            }, answer.evidence, key="ask-analytical")
    return not defined or bool(partial)
