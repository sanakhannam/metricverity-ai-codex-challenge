"""Present local analytical questions, eligibility guidance and calculation evidence."""

import json
import re

import streamlit as st

from metricverity.workspace_download import download_button
from metricverity.dataset_state import resolve_dataset
from metricverity.analyst import QUESTION_LIMIT, discovery_questions, route_question, scalar_answer
from metricverity.analyst_analysis_ui import show_analysis
from metricverity.calculated_columns import Calculation
from metricverity.exports import cleaned_csv
from metricverity.formula_library import ENGINE_TEMPLATES
from metricverity.formula_ui import preview
from metricverity.formulas import FormulaInputs, calculate
from metricverity.ingestion import MAX_RECORDS
from metricverity.reports import ReportScope, impact_payload, impact_scope
from metricverity.reports_ui import add_analysis_report
from metricverity.formatting import count, money
from metricverity.impact import revenue_impact
from metricverity.impact_ui import revenue_chart, revenue_metrics, revenue_verification
from metricverity.questions import interpretation, unsupported_reason
from metricverity.profit import FORMULAS
from metricverity.profit_ui import show_profit
from metricverity.workspace_ui import data_version


def request_mapping(raw, role, formula="Subtotal = sum of eligible decimal amounts"):
    st.code(formula, language=None)
    st.subheader("Clarification Required")
    st.info(f"Open Profile & Validate Data, select the source column for {role} and choose Confirm mapping.")
    st.text("Available columns · " + ", ".join(raw.columns))
    st.write(f"Choose a column that represents {role.lower()} per record in one unit or currency. "
             "If the file lacks this measure, supply the amounts in a new CSV. "
             "You can count records with the current file.")


def show_scalar(raw, frame, plan, mapping, version, review):
    role = plan.operation
    column = mapping.get(role)
    if role != "Rows" and column not in frame:
        request_mapping(frame, role)
        return
    answer = scalar_answer(raw, frame, plan, mapping)
    st.subheader(answer.status)
    if role == "Rows":
        st.metric("Record count", count(answer.value), border=True)
    else:
        st.metric(f"{role} subtotal", money(answer.value), border=True)
        st.text(f"Confirmed {role.lower()} column · {column}")
    counts = answer.evidence["Status"].value_counts()
    included = counts.get("Included", 0)
    st.write(f"{version} data · {included:,} included · {len(raw) - included:,} excluded "
             f"across {len(raw):,} source records.")
    if plan.exclude_duplicates:
        repeats = answer.evidence[answer.evidence["Status"].eq("Exact duplicate")]
        if len(repeats) == 1:
            row = repeats.index[0]
            peer = repeats.at[row, "Matches source row"]
            st.write(f"Source row {row} repeats row {peer} across all fields. Only the first copy is eligible.")
        else:
            st.write(f"Exact repeats excluded · {len(repeats):,}. The first copy of each full record is eligible.")
    if removed := counts.get("Removed by review", 0):
        st.write(f"{removed:,} source records were removed by approved cleaning decisions.")
    if answer.status != "Verified Result":
        for status in ("Missing", "Invalid decimal"):
            affected = answer.evidence.index[answer.evidence["Status"].eq(status)]
            if len(affected):
                examples = ", ".join(map(str, affected[:5]))
                label = "Source row" if len(affected) == 1 else "Source rows"
                remainder = f" and {len(affected) - 5:,} more" if len(affected) > 5 else ""
                st.text(f"{status} · {column} · {label} {examples}{remainder}")
        st.write("Check these records against your source and supply plain decimal amounts in one unit. "
                 "Only usable amounts contribute to the subtotal.")
    with st.expander("Show Calculation Evidence"):
        st.text(f"Version · {version} | Active review batches applied · "
                f"{len(review.active()):,}")
        if plan.exclude_duplicates:
            st.text("Exact-match columns · " + ", ".join(raw.columns))
        if role == "Rows":
            st.code("Record count = count of rows with Status = Included", language=None)
        else:
            st.code("Subtotal = sum of Source value where Status = Included", language=None)
            st.text(f"Unrounded subtotal · {format(answer.value, 'f') if answer.value is not None else 'N/A'}")
        st.dataframe(answer.evidence, width="stretch", alt="Source values and row eligibility")
        download_button("Download calculation evidence CSV", lambda: cleaned_csv(answer.evidence),
                           "analyst-evidence.csv", "text/csv", on_click="ignore", frame=answer.evidence)
        _, filename, digest, worksheet = st.session_state.active_dataset
        submitted = st.session_state.submitted_analyst_question
        batches = [b.number for b in review.active()]

        payload = {
            "source_file": filename, "source_sha256": digest, "version": version,
            **({"source_worksheet": worksheet} if worksheet is not None else {}),
            "active_review_batches": batches,
            "question": submitted, "operation": role,
            "amount_column": column, "duplicate_match_columns": list(raw) if plan.exclude_duplicates else [],
            "duplicate_policy": "Keep first retained exact record" if plan.exclude_duplicates else "Include repeats",
            "aggregation": "Count included records" if role == "Rows" else "Sum included decimal amounts",
            "result_status": answer.status,
            "exact_result": None if answer.value is None else str(answer.value),
        }

        def receipt():
            return json.dumps({
                **payload,
                "rows": [{"source_row": row, **fields} for row, fields in answer.evidence.to_dict("index").items()],
            }, ensure_ascii=False, indent=2)

        download_button("Download result and evidence JSON", receipt, "analyst-result.json",
                           "application/json", on_click="ignore")
    if answer.value is not None and not answer.evidence.empty:
        scope = ReportScope(
            payload["aggregation"], (column,) if column else (), ((role, column),) if column else (),
            payload["aggregation"], submitted, payload["duplicate_policy"],
            filters={"duplicate_match_columns": payload["duplicate_match_columns"]},
            limitations=("Missing or invalid inputs are recorded in the source-row evidence.",),
        )
        add_analysis_report("Record count" if role == "Rows" else f"{role} subtotal", "Ask AI Analyst",
                            version, review, mapping, scope, payload, answer.evidence, key="ask-scalar")



def row_sources(inputs, plan, template, scope):
    if template.business:
        columns = tuple(inputs.mapping.get(role) for role in template.roles)
        missing = [role for role, column in zip(template.roles, columns) if column not in inputs.frame]
        if missing:
            st.info("Required mappings · " + ", ".join(missing) + ". Confirm these fields in Profile & Validate Data. "
                    "If a measure is absent, supply it for each transaction in the source file.")
            return
        if len(set(columns)) != len(columns):
            st.info("Confirm distinct revenue and cost columns in Profile & Validate Data.")
            return
        return columns
    if plan.column:
        return (plan.column,)
    inventory = {}
    if plan.formula in {"inventory_item", "inventory_value"}:
        inventory = {role: inputs.inventory_columns(role, include_invalid=True) for role in template.roles}
        missing = [role for role, candidates in inventory.items() if not candidates]
        if missing:
            st.info("Missing source column · " + ", ".join(missing) + ". Inventory valuation requires "
                    "stock quantity and a unit cost in the same currency for each item.")
            return
    columns = []
    for role in template.roles:
        if inventory:
            candidates = inventory[role]
        elif plan.formula == "change":
            # Allow explicit bindings even when every value in one measure fails numeric validation.
            candidates = [column for column in inputs.frame if column not in columns]
        else:
            candidates = inputs.numeric_columns()
        if not candidates:
            st.info(f"Required input · {role}. Supply a distinct numeric column for this measure.")
            return
        # The user identifies current and prior measures even when only one candidate remains.
        index = 0 if len(candidates) == 1 and plan.formula != "change" else None
        column = st.selectbox(role, candidates, index=index, key=f"{scope}:{role}:{tuple(columns)}")
        if column is None:
            st.caption(f"Select {role.lower()} to validate the source rows.")
            return
        columns.append(column)
    return tuple(columns)


def show_row_calculation(raw, inputs, plan, review, version, scope):
    template = ENGINE_TEMPLATES[plan.formula]
    st.subheader(template.name)
    st.write(template.explanation)
    st.text(f"{version} dataset · Required inputs · " + " · ".join(template.roles))
    columns = row_sources(inputs, plan, template, scope)
    if columns is None:
        st.code(template.expression, language=None)
        st.caption("Available columns · " + ", ".join(inputs.frame.columns))
        if plan.formula in {"inventory_item", "inventory_value"}:
            st.caption("Hypothetical example · 4 units × 2.50 per unit = 10.00.")
        st.write("You can ask “How many records are there?” for this dataset.")
        return
    window = 3
    if plan.formula == "moving":
        window = st.number_input("Trailing observations", 2, MAX_RECORDS, 3, key=f"{scope}:window")
    calculation = Calculation(plan.formula, columns, window=window)
    result = calculate(plan.formula, inputs, columns, window=window)
    if version == "Original":
        st.text_input("Calculated column name", value=template.name, max_chars=100, key=f"{scope}:name")
        st.code(calculation.expression, language=None)
        st.text(f"{result.values.notna().sum():,} eligible records · {result.values.isna().sum():,} excluded in Original")
    if not result.values.notna().all():
        st.caption("Ask “How many records are there?” to count records independently of numeric inputs.")
    preview(raw, inputs, columns, template.roles, result, review if version == "Cleaned" else None,
            label=template.name, version=version, widget_key=scope, percent=template.percent,
            key=plan.formula, calculation=calculation,
            question=st.session_state.submitted_analyst_question,
            settings={"window": window} if plan.formula == "moving" else None)


def show_column_summary(raw, inputs, plan, review, version, scope):
    template = ENGINE_TEMPLATES[plan.formula]
    st.code(template.expression, language=None)
    columns = row_sources(inputs, plan, template, scope)
    if columns is None:
        st.caption("Available columns · " + ", ".join(inputs.frame.columns))
        if plan.formula == "inventory_value":
            st.caption("Hypothetical example · 4 units × 2.50 per unit = 10.00.")
        st.write("You can ask “How many records are there?” with the available inputs.")
        return
    result = calculate(plan.formula, inputs, columns)
    if result.contributors < len(inputs.frame):
        st.caption("Check the source rows and exclusions below. You can also ask “How many records are there?”")
    preview(raw, inputs, columns, template.roles, result, review if version == "Cleaned" else None,
            label=f"{template.name} · {', '.join(columns)}", version=version, widget_key=scope, key=plan.formula,
            question=st.session_state.submitted_analyst_question)


def offer_alternatives(options, question, widget_key):
    words = set(re.findall(r"[a-z]+", question.casefold())) - {
        "what", "is", "are", "the", "my", "how", "of", "a", "for", "by", "in", "per", "and", "total",
    }
    def relevance(option):
        return sum(word in option.casefold() for word in words)

    def select(option):
        st.session_state[widget_key] = option
        st.session_state.submitted_analyst_question = option

    st.caption("Questions available for this dataset version")
    ranked = sorted(options, key=relevance, reverse=True)
    for option in dict.fromkeys([*ranked[:3], "How many records are there?"]):
        st.button(option, key=f"{widget_key}:alternative:{option}", on_click=select, args=(option,))


def analyst_workspace(raw, mapping, review, dataset_key):
    if notice := st.session_state.pop("column_notice", None):
        st.success(notice)
    version = data_version("analyst-version", f"{dataset_key}:analyst_ui.py:version")
    selected = resolve_dataset(st.session_state, version)
    frame = selected.frame
    mapping = dict(selected.mapping)
    inputs = FormulaInputs(frame, mapping)
    options = discovery_questions(inputs, raw.columns)
    prior = st.session_state.get("submitted_analyst_question")
    if prior and prior not in options:
        options = [prior, *options]
    st.caption("Search by keyword and select a question, or type your own and press Enter. "
               "Ask about totals, grouped comparisons, rankings, calendar periods or calculations per source row.")
    results = st.container(height=390, border=False, key="analyst-conversation")
    key = f"analyst_question:{dataset_key}"
    if key not in st.session_state:
        st.session_state[key] = st.session_state.get("submitted_analyst_question")

    def submit():
        st.session_state.submitted_analyst_question = st.session_state[key]

    question = st.selectbox("Ask a question", options, index=None, key=key, accept_new_options=True,
                            on_change=submit, placeholder="Type a question or search suggestions")
    if st.button("Ask", type="primary", disabled=not question):
        submit()
    submitted = st.session_state.get("submitted_analyst_question")
    if not submitted:
        results.info("Ask a question to see the answer and its supporting evidence here.")
        return
    with results:
        st.text(submitted[:QUESTION_LIMIT])
        render_answer(raw, mapping, review, dataset_key, version, frame, inputs, options, submitted, key)


def render_answer(raw, mapping, review, dataset_key, version, frame, inputs, options, submitted, key):
    plan = route_question(submitted, mapping, frame.columns)
    if plan is None:
        st.subheader("Unsupported Analysis")
        st.info(unsupported_reason(submitted))
        offer_alternatives(options, submitted, key)
        return
    if plan.operation != "Revenue change":
        versions = st.session_state["dataset_versions"]
        raw = versions.fork_frame() if version == "Cleaned" else versions.raw.frame()
        if version == "Original":
            review = versions.original_review
    if plan.operation == "Analytical preview":
        if show_analysis(raw, inputs, plan, version, submitted, review):
            offer_alternatives(options, submitted, key)
        return
    if plan.operation == "Explore questions":
        st.subheader("Choose an analysis")
        if submitted.strip().casefold() == "salary" and not any("salary" in q.casefold() for q in options):
            st.info("A salary summary requires a numeric salary column. Available columns · " + ", ".join(frame.columns))
        offer_alternatives(options, submitted, key)
        return
    if plan.operation == "Clarify financial outcome":
        st.subheader("Clarification Required")
        st.info("Do you want net profit across eligible records or total losses from loss-making records?")
        offer_alternatives(options, "profit loss", key)
        return
    if plan.operation == "Clarify monthly expense":
        st.subheader("Clarification Required")
        st.info("Do you want one expense total across all records, or a subtotal for each month? "
                "Try “Monthly expense totals” for a calendar breakdown.")
        offer_alternatives(options, "expense", key)
        return
    if plan.operation == "Mapping required":
        request_mapping(frame, plan.column, ENGINE_TEMPLATES[plan.formula].expression)
        offer_alternatives(options, submitted, key)
        return
    if plan.operation in {"Employee ID required", "Salary required", "Column required"}:
        st.subheader("Additional Data Required")
        if plan.operation == "Employee ID required":
            st.info("Employee headcount requires a stable Employee ID for each person.")
            st.code("Headcount = count of distinct nonblank employee IDs", language=None)
        elif plan.operation == "Column required":
            st.text(f"Required source column · {plan.column} · missing in {version}")
            st.code(ENGINE_TEMPLATES[plan.formula].expression, language=None)
        else:
            st.info("The requested calculation requires a salary column with amounts in comparable units.")
            st.code(ENGINE_TEMPLATES[plan.formula].expression, language=None)
        st.text("Available columns · " + ", ".join(frame.columns))
        offer_alternatives(options, submitted, key)
        return
    if plan.operation != "Clarify column":
        st.caption("Interpreted as · " + interpretation(plan, mapping, version))
    if plan.operation == "Column summary":
        show_column_summary(raw, inputs, plan, review, version, f"{dataset_key}:ask:{submitted}")
        return
    if plan.operation == "Calculated column":
        show_row_calculation(raw, inputs, plan, review, version, f"{dataset_key}:ask:{submitted}")
        return
    if plan.operation == "Clarify column":
        st.subheader("Clarification Required")
        st.info("This wording could refer to a source column or a different confirmed business measure. "
                "Check the mappings in Profile & Validate Data or choose a suggestion naming the intended column.")
        offer_alternatives(options, submitted, key)
        for role, name in mapping.items():
            if role in {"Revenue", "Cost"}:
                st.text(f"Confirmed {role.lower()} column · {name}")
        return
    if plan.operation in FORMULAS:
        show_profit(raw, frame, plan, mapping, version, review, submitted)
        return
    if plan.operation != "Revenue change":
        show_scalar(raw, frame, plan, mapping, version, review)
        return
    column = mapping.get("Revenue")
    if column in review.calculated_columns():
        st.info("This calculated revenue column exists only in Cleaned. Comparing both versions requires an Original revenue column.")
        return
    if column not in raw:
        request_mapping(raw, "Revenue")
        return
    st.caption("This comparison uses both Original and Cleaned data.")
    show_revenue_change(raw, mapping, review, column)


def show_revenue_change(raw, mapping, review, column):
    impact = revenue_impact(raw, mapping, review)
    evidence = impact.evidence
    incomplete = evidence[["Original status", "Cleaned status"]].isin(["Missing", "Invalid decimal"]).any().any()
    if impact.difference is None:
        status = "Additional Data Required"
    else:
        status = "Partial Result" if incomplete else "Verified Result"
    st.subheader(status)
    if impact.difference is None:
        st.info("At least one version has no usable revenue amounts. The revenue change is unavailable.")
    elif impact.difference == 0:
        st.write("The revenue subtotal was unchanged after applying the current review decisions.")
    else:
        direction = "increased" if impact.difference > 0 else "decreased"
        magnitude = money(impact.difference.copy_abs())
        st.write(f"The revenue subtotal {direction} by {magnitude} after applying the current review decisions.")
    st.text(f"Confirmed revenue column · {column}")
    revenue_metrics(impact, show_absolute=True)
    if impact.original == 0:
        st.caption("The original subtotal is zero, so percentage change is undefined.")
    revenue_chart(impact.original, impact.cleaned)

    original = evidence["Original status"].value_counts()
    cleaned = evidence["Cleaned status"].value_counts()
    removed = cleaned.get("Removed by review", 0)
    st.subheader("Coverage and exclusions")
    st.write(f"Included {original.get('Included', 0):,} of {len(raw):,} original rows and "
             f"{cleaned.get('Included', 0):,} of {len(evidence) - removed:,} retained rows.")
    st.write(f"Original: {original.get('Missing', 0):,} missing, {original.get('Invalid decimal', 0):,} invalid. "
             f"Cleaned: {cleaned.get('Missing', 0):,} missing, {cleaned.get('Invalid decimal', 0):,} invalid, "
             f"{removed:,} removed by review.")

    st.subheader("Source rows and audit decisions")
    relevant = evidence[evidence["Review decision"].ne("") | evidence["Original status"].ne("Included")
                        | evidence["Cleaned status"].ne("Included")]
    view = st.radio("Source rows", ["Reviewed or excluded rows", "All source rows"], horizontal=True)
    rows = relevant if view == "Reviewed or excluded rows" else evidence
    if rows.empty:
        st.caption("No rows have an active revenue decision or an exclusion.")
    else:
        st.dataframe(rows, hide_index=False, width="stretch", alt="Analyst answer source rows and audit decisions")
    st.caption("Review decision numbers reference active changes. Open Step-by-Step Cleaning Explanation in Clean & Transform Data for "
               "the chronological decision history, including reversals.")
    download_button("Download full evidence CSV", lambda: cleaned_csv(evidence),
                       "revenue-evidence.csv", "text/csv", on_click="ignore", frame=evidence)

    with st.expander("Calculation and verification"):
        revenue_verification()
    st.caption("The comparison uses available plain decimal amounts in one source unit. "
               "It measures the effect of current review decisions on the imported records. "
               "It cannot establish actual revenue or verify the source amounts independently.")
    if impact.difference is not None:
        scope = impact_scope(column, st.session_state.submitted_analyst_question)
        add_analysis_report("Revenue change after review", "Ask AI Analyst", "Original and Cleaned",
                            review, mapping, scope, impact_payload(impact), evidence, key="ask-revenue-change")
