"""Present financial results, missing inputs and reproducible row evidence."""

import json

import pandas as pd
import streamlit as st

from metricverity.workspace_download import download_button
from metricverity.exports import cleaned_csv
from metricverity.formatting import count, money, percentage
from metricverity.profit import FINANCIAL_ROLES, FORMULAS, ROW_PROFIT, analyze_profit
from metricverity.reports import ReportScope
from metricverity.reports_ui import add_analysis_report

RESULT_LABELS = {
    "Profit": "Total profit", "Loss": "Total loss", "Margin": "Overall profit margin",
    "Profitable records": "Profitable records", "Loss-making records": "Loss-making records",
}
EXAMPLE_RESULTS = {
    "Profit": "30 + (−10) = 20",
    "Loss": "|−10| = 10",
    "Margin": "100 × 20 ÷ 150 = 13.33% (rounded)",
    "Profitable records": "1 row has profit above zero",
    "Loss-making records": "1 row has profit below zero",
}


def show_profit(raw, frame, plan, mapping, version, review, question):
    operation = plan.operation
    analysis = analyze_profit(raw, frame, mapping, plan.exclude_duplicates)
    evidence = analysis.evidence
    result = analysis.result(operation)
    if result is None:
        status = "Unavailable Result"
    elif analysis.incomplete:
        status = "Partial Result"
    else:
        status = "Verified Result"
    st.subheader(status)
    formatter = percentage if operation == "Margin" else count if operation.endswith("records") else money
    st.metric(RESULT_LABELS[operation], formatter(result), border=True)
    repeats = evidence["Status"].eq("Exact duplicate").sum()
    removed = evidence["Status"].eq("Removed by review").sum()
    st.write(f"{version} data · {analysis.eligible:,} eligible pairs · {analysis.incomplete:,} missing or invalid pairs "
             f"· {repeats:,} exact repeats excluded · {removed:,} removed by review.")
    for role in FINANCIAL_ROLES:
        if role not in analysis.unmapped:
            st.text(f"Confirmed {role.lower()} column · {mapping[role]}")

    if analysis.unmapped:
        st.info(f"Required mappings · {', '.join(analysis.unmapped)}. Confirm the source columns in Profile & Validate Data. "
                "If a required measure is absent, import a file that supplies it for each record.")
        st.text("Available columns · " + ", ".join(frame.columns))
    if analysis.incomplete:
        pending = evidence[evidence["Status"].eq("Required inputs unavailable")]
        for role in FINANCIAL_ROLES:
            for issue in ("Missing", "Invalid decimal", "Mapping required"):
                affected = pending.index[pending[f"{role} status"].eq(issue)]
                if len(affected):
                    source_rows = ", ".join(map(str, affected[:5]))
                    remaining = f" and {len(affected) - 5:,} more" if len(affected) > 5 else ""
                    field = mapping[role] if role not in analysis.unmapped else role
                    st.text(f"{issue} · {field} · Source rows {source_rows}{remaining}")
        st.write("Supply valid plain decimal revenue and cost for the same record in one currency or unit. "
                 "Use the cost attributable to that record. All affected source IDs appear in calculation evidence.")
    if operation == "Margin" and analysis.eligible and not analysis.revenue:
        st.info("Overall profit margin is undefined because eligible revenue totals zero. "
                "A margin requires a nonzero eligible revenue total.")
    if result is None or analysis.incomplete:
        with st.expander("Illustrative example · hypothetical values", expanded=True):
            st.write("Example row A has revenue 100 and cost 70. Example row B has revenue 50 and cost 60.")
            st.code(f"{ROW_PROFIT}\n{FORMULAS[operation]}", language=None)
            st.write(f"Example {RESULT_LABELS[operation].lower()} · {EXAMPLE_RESULTS[operation]}.")

    if result is not None:
        if operation in {"Profitable records", "Loss-making records"}:
            outcome = "Profitable" if operation == "Profitable records" else "Loss-making"
            matching = evidence[evidence["Outcome"].eq(outcome)]
            if not matching.empty:
                st.dataframe(matching[["Selected Revenue", "Selected Cost", "Row profit"]],
                             width="stretch", alt=f"{outcome} source records")
        breakdown = {
            "Profitable": analysis.profitable, "Loss-making": analysis.loss_making,
            "Break-even": analysis.eligible - analysis.profitable - analysis.loss_making,
        }
        if sum(size > 0 for size in breakdown.values()) > 1:
            st.bar_chart(pd.Series(breakdown, name="Eligible records").rename_axis("Outcome"),
                         x_label="Outcome", y_label="Eligible records", height=225)

    with st.expander("Show Calculation Evidence"):
        st.code(f"{ROW_PROFIT}\n{FORMULAS[operation]}", language=None)
        if analysis.eligible:
            st.text(f"Eligible revenue · {format(analysis.revenue, 'f')} | "
                    f"Eligible net profit · {format(analysis.profit, 'f')}")
        st.text(f"Calculation result · {result if result is not None else 'N/A'}")
        if operation == "Margin":
            st.caption("The margin calculation uses up to 28 significant digits. The paired totals retain exact precision.")
        if plan.exclude_duplicates:
            st.text("Exact-match columns · " + ", ".join(raw.columns))
            st.caption("The first exact record in the selected version is eligible. Matching source IDs appear below.")
        st.dataframe(evidence, width="stretch", alt="Financial inputs, row profit and eligibility ledger")
        download_button("Download calculation evidence CSV", lambda: cleaned_csv(evidence),
                           "analyst-financial-evidence.csv", "text/csv", on_click="ignore", frame=evidence)

        _, filename, digest, worksheet = st.session_state.active_dataset
        batches = [batch.number for batch in review.active()]

        payload = {
            "source_file": filename, "source_sha256": digest, "version": version,
            **({"source_worksheet": worksheet} if worksheet is not None else {}),
            "active_review_batches": batches, "question": question, "operation": operation,
            "confirmed_columns": {role: mapping[role] for role in FINANCIAL_ROLES if role not in analysis.unmapped},
            "missing_mappings": analysis.unmapped,
            "duplicate_match_columns": list(raw) if plan.exclude_duplicates else [],
            "duplicate_policy": "Keep first retained exact record" if plan.exclude_duplicates else "Include repeats",
            "formula": FORMULAS[operation], "result_status": status,
            "exact_result": None if result is None else str(result),
            "margin_significant_digits": 28 if operation == "Margin" else None,
            "eligible_revenue": str(analysis.revenue) if analysis.eligible else None,
            "eligible_profit": str(analysis.profit) if analysis.eligible else None,
        }

        def receipt():
            return json.dumps({
                **payload,
                "rows": [{"source_row": row, **fields} for row, fields in evidence.to_dict("index").items()],
            }, ensure_ascii=False, indent=2)

        download_button("Download result and evidence JSON", receipt, "analyst-financial-result.json",
                           "application/json", on_click="ignore")
    if result is not None:
        bindings = tuple(payload["confirmed_columns"].items())
        scope = ReportScope(
            RESULT_LABELS[operation], tuple(column for _, column in bindings), bindings,
            f"{ROW_PROFIT}\n{FORMULAS[operation]}", question, payload["duplicate_policy"],
            filters={"duplicate_match_columns": payload["duplicate_match_columns"]},
            limitations=("Only usable revenue and cost pairs contribute. The ledger identifies missing inputs.",
                         "The margin engine uses up to 28 significant digits."),
        )
        add_analysis_report(RESULT_LABELS[operation], "Ask AI Analyst", version, review, mapping,
                            scope, payload, evidence, key="ask-financial")
