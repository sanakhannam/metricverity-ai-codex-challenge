"""Present the five sections of the active business objective."""

from dataclasses import asdict, replace

import pandas as pd
import streamlit as st

from metricverity.business_questions import objective_metadata
from metricverity.business_binding_ui import bindings_for, field_clarification
from metricverity.business_plan import suggested_plans
from metricverity.dataset_state import resolve_dataset
from metricverity.analytics import SHARE, SUPPORTED, TEMPORAL, compatible
from metricverity.analytics_charts import Style, build_chart, data_table
from metricverity.formatting import number, percentage, percentage_points
from metricverity.insights import diagnostic_notes, frame_resolver, generate, plan_for, suggestions
from metricverity.objectives import schema_for
from metricverity.formulas import FormulaInputs
from metricverity.questions import QUESTION_LIMIT
from metricverity.report_configuration import SECTIONS as REPORT_SECTIONS
from metricverity.reports import (
    INSIGHTS_ORIGIN, DatasetRevision, ReportScope, evidence_files, snapshot, store_reports,
)


SECTIONS = (
    "Business Question Analysis", "Key Findings & Diagnostic Analysis", "Root Cause Analysis",
    "Business Impact", "Recommendations & Action Plan",
)
INPUT = "business-question-input"


def set_question(question=None):
    state = st.session_state
    if question is not None:
        state[INPUT] = question
    state.pop("business-field-request", None)
    state["business-question"] = state[INPUT]
    state.pop("insights-replay", None)


def question_input(key, questions, select, *, on_change=None):
    suggestion_key = f"{key}-suggestion"

    def choose_suggestion():
        suggestion = st.session_state[suggestion_key]
        if suggestion is not None:
            select(suggestion)
            st.session_state[suggestion_key] = None

    def clear_question():
        select("")
        st.session_state[suggestion_key] = None

    with st.container(key="business-question-control"):
        question = st.text_area("Business Question or Analytical Objective", key=key, height=134,
                                placeholder=" ", max_chars=QUESTION_LIMIT, on_change=on_change)
        st.button("", icon=":material/close:", help="Clear business question",
                  key="clear-business-question", on_click=clear_question, type="tertiary")
        st.html("""
            <style>
            .st-key-business-question-control {
                position: relative;
                --question-height: 6.5rem;
            }
            .st-key-business-question-control textarea {
                height: var(--question-height);
                padding: .75rem 3.5rem 1.8rem .75rem;
                resize: none;
            }
            .st-key-business-question-control .st-key-clear-business-question {
                position: absolute;
                right: .5rem;
                bottom: calc(var(--question-height) - 2.35rem);
                width: auto;
            }
            .st-key-business-question-control:has(textarea:placeholder-shown)
                .st-key-clear-business-question {
                display: none;
            }
            .st-key-clear-business-question button {
                border-radius: 50%;
                width: 1.8rem;
                height: 1.8rem;
                min-height: 0;
                padding: 0;
                background: color-mix(in srgb, currentColor 8%, transparent);
            }
            .st-key-business-question-control [data-testid="InputInstructions"],
            .st-key-business-question-control [data-testid="stTextAreaRootElement"]::after {
                position: absolute;
                right: .75rem;
                bottom: .4rem;
                font-size: .75rem;
                pointer-events: none;
            }
            .st-key-business-question-control [data-testid="InputInstructions"] span:not(:last-child),
            .st-key-business-question-control [data-testid="InputInstructions"] span::before,
            .st-key-business-question-control:has([data-testid="InputInstructions"])
                [data-testid="stTextAreaRootElement"]::after {
                display: none;
            }
            </style>
        """)
        # Streamlit shows the live count while editing. Keep it visible when focus leaves.
        st.html(f'''
            <style>
            .st-key-business-question-control [data-testid="stTextAreaRootElement"]::after {{
                content: "{len(question.encode('utf-16-le', errors='surrogatepass')) // 2}/{QUESTION_LIMIT}";
            }}
            </style>
        ''')
    st.selectbox("Suggested Business Questions", tuple(dict.fromkeys(questions)), index=None,
                 placeholder="Search suggested questions", key=suggestion_key, on_change=choose_suggestion)
    return question


def question_actions():
    with st.container(key="insights-question-actions"):
        return st.columns(2)


def report_actions():
    with st.container(key="insights-report-actions"):
        return st.columns(2)


def present_metrics(metrics):
    if metrics:
        for card, (name, value) in zip(st.columns(len(metrics)), metrics):
            card.metric(name, value if isinstance(value, str) else number(value), border=True)


def chart_choices(result, shares, inputs):
    if len(result.points) < 2:
        return ("Data Table",)
    return tuple(kind for kind in SUPPORTED if
                 (kind not in SHARE or shares) and
                 (kind not in TEMPORAL or result.recipe.temporal) and compatible(kind, result, inputs))


def default_chart(choices):
    return next(kind for kind in ("Line", "Bar", "Histogram", "Data Table") if kind in choices)


def chart_style(result, kind):
    if result.recipe.operation == "observations":
        return Style()
    axis = result.recipe.name.rpartition(" by ")[0]
    return replace(Style(), x_title=axis if kind == "Bar" else "", y_title="" if kind == "Bar" else axis)


def diagnostic_ui(insight, inputs, serial):
    if not insight.diagnostics:
        for note in diagnostic_notes(insight):
            st.caption(note)
        return None
    names = [item[0].recipe.name for item in insight.diagnostics]
    with st.container(key="insights-diagnostic-controls"):
        metric_field, chart_field = st.columns(2)
        index = metric_field.selectbox("Analysis Metric", range(len(names)), format_func=names.__getitem__,
                                       key=f"insights-metric:{serial}")
        result, finding, shares = insight.diagnostics[index]
        choices = chart_choices(result, shares, inputs)
        chart_key = f"insights-chart:{serial}"
        if st.session_state.get(chart_key) not in choices:
            st.session_state[chart_key] = default_chart(choices)
        kind = chart_field.selectbox("Chart Type", choices, key=chart_key)
    style = chart_style(result, kind)
    chart = None
    if kind != "Data Table":
        try:
            chart = build_chart(kind, result, style)
        except ValueError as error:
            st.info(str(error))
            kind = "Data Table"
            style = chart_style(result, kind)
        else:
            st.plotly_chart(chart, width="stretch", key="insights-diagnostic-chart")
    if kind == "Data Table":
        st.text(result.recipe.name)
        table = data_table(result)
        if shares:
            table["Share of plotted total"] = [percentage(share) for _, share in shares]
        st.dataframe(table, width="stretch", hide_index=True)
    if kind in SHARE:
        finding = "Contribution view. " + finding
    elif kind == "Line" and len(result.points) >= 2:
        first, last = result.points[0], result.points[-1]
        finding = f"From {first[0]} to {last[0]}, the plotted value moved from {number(first[1])} to {number(last[1])}. " + finding
    st.text(finding)
    method = (insight.plan.spec.formula if insight.plan.spec and index == 0 else
              insight.plan.roadmap.operation if insight.plan.spec is None and insight.exact_results else result.method)
    if result.recipe.operation == "observations":
        method = result.method
    elif result.recipe.name.startswith("Records by "):
        method = "Count of eligible source records by group"
    if " change by " in result.recipe.name:
        method = ("Requested period value − baseline" if insight.plan.request.analysis.comparison == "pair" else
                  "100 × (Current value − baseline) ÷ baseline")
    from metricverity.report_charts import capture_chart
    return {**capture_chart(kind, result, style, chart), "metric": result.recipe.name, "method": method,
            "shares_percent": shares, "finding": finding}


def report_for(index, insight, question, revision, version, diagnostic, review):
    titles = ("Business Answer", *SECTIONS[1:])
    plan = insight.plan
    requested = asdict(plan.request.analysis) if plan.request else {}
    filters = {**requested, "compared_groups": plan.pair}
    if business := insight.business_plan:
        filters.update({"conditions": business.conditions, "group_values": business.values_filter,
                        "group_by": business.group, "ranked": business.highest})
    if insight.analytical_question:
        filters["objectives"] = tuple(map(objective_metadata, insight.analytical_question.objectives))
    if index == 1 and diagnostic:
        filters.update({"analysis_metric": diagnostic["metric"], "chart_type": diagnostic["chart_type"]})
    scope = ReportScope(
        plan.roadmap.operation or "Question validation", plan.roadmap.columns, revision.mappings,
        diagnostic["method"] if index == 1 and diagnostic else
        plan.spec.formula if plan.spec else plan.roadmap.operation,
        question, "Exact repeats are excluded for this question." if plan.request and plan.request.exclude_duplicates else
        "Each retained record is eligible once. Approved exclusions apply to the selected version.",
        filters, insight.limitations,
    )
    ledger = insight.evidence
    lineage = {}
    if review and review.history:
        decisions = {}
        for (batch, position), change in review.decision_entries():
            if change.column is None or change.column in plan.roadmap.columns:
                decisions.setdefault(change.finding.row, []).append(f"{batch}.{position + 1}")
        if decisions:
            ledger = ledger.assign(**{"Review decisions": [", ".join(decisions.get(row, ())) for row in ledger.index]})
        lineage = {
            name: {"approval_batch": batch.number, "input_revision": batch.calculated.revision,
                   "formula": batch.calculated.formula.expression, "source_columns": batch.calculated.formula.bindings}
            for name, batch in review.calculated_columns().items() if name in plan.roadmap.columns
        }
    status_key = next((key for key in ("Status", "Analysis status") if key in ledger), None)
    coverage = ledger[status_key].value_counts().to_dict() if status_key else {}
    payload = {
        "section": titles[index], "section_key": REPORT_SECTIONS[(1, 8, 8, 9, 10)[index]], "question": question, "required_stages": plan.required,
        "optional_stages": plan.optional, "source_records": len(ledger), "coverage": coverage,
        "calculated_column_lineage": lineage,
    }
    payload.update((
        {"answer": insight.answer, "exact_metrics": insight.metrics,
         "exact_results": insight.exact_results},
        {"metrics": insight.metrics, "diagnostic": diagnostic, "finding": "\n".join(insight.findings),
         "diagnostic_notes": () if diagnostic else diagnostic_notes(insight)},
        {"comparison_groups": plan.pair, "factors": insight.factors, "verified": insight.verified, "root_cause_status": insight.status},
        {"measured_impact": insight.impact, "explanation": insight.impact_text},
        {"recommendations": insight.recommendations, "limitations": insight.limitations},
    )[index])
    return snapshot(titles[index], INSIGHTS_ORIGIN, version, revision, scope, evidence_files(payload, ledger, scope))


def collect_sections(indices, insight, question, revision, version, diagnostic, review):
    state = st.session_state
    try:
        reports = [report_for(index, insight, question, revision, version, diagnostic, review) for index in indices]
        added = store_reports(state.setdefault("report_collections", {}), state.active_dataset, reports)
        from metricverity.report_collection import reinclude
        restored = reinclude(state, state.active_dataset, (report.key for report in reports))
        if restored and not added:
            added = 1
    except ValueError as error:
        st.error(str(error))
    else:
        if added:
            st.success(f"Added {added} {'section' if added == 1 else 'sections'} to Reports & Export.")
        else:
            st.info("These results are already collected in Reports & Export.")


def insights_workspace(name, raw, mapping, review):
    state = st.session_state
    version = state.get("active-version", "Original")
    frame = resolve_dataset(state, version).frame
    revision = DatasetRevision.from_state(state, review, mapping)
    if version == "Original":
        review = state["dataset_versions"].original_review
    context = (state.active_dataset, version, revision.token(version, True))
    inputs = FormulaInputs(frame, mapping)
    resolver = frame_resolver(inputs)
    formats, aliases = schema_for(frame, mapping, resolver=resolver)

    with st.container(border=True, key="workspace-card-insights-dataset"):
        st.text(name)
        label = "Original Dataset" if version == "Original" else f"Working Copy · Revision {revision.review_number}"
        st.caption(f"{label} · Active Dataset")

    with st.container(border=True, key="workspace-card-insights-question"):
        st.subheader(SECTIONS[0], anchor=False)
        if INPUT not in state:
            state[INPUT] = state.get("business-question", "")
        shared = suggested_plans(tuple(frame.columns), mapping, frame.head(100).itertuples(index=False, name=None))
        legacy = tuple(question for question in suggestions(formats, aliases, frame)
                       if not plan_for(question, inputs, formats, aliases, resolver=resolver).roadmap.issue)
        question = question_input(INPUT, (*shared, *legacy), set_question,
                                  on_change=set_question)
        actions = question_actions()
        requested = actions[0].button("Generate Insights", type="primary", width="stretch")
        replay = state.pop("insights-replay", None) == (context, question)
        pin = context
        versions = state["dataset_versions"]
        active = versions.original if version == "Original" else versions.working
        binding_scope = (state.active_dataset, version, active.version_id)
        remembered, temporary = bindings_for(state, binding_scope, pin, question)
        if remembered or temporary:
            context = (*pin, tuple(sorted(remembered.items())), tuple(sorted(temporary.items())))
            resolver = frame_resolver(inputs, alternates=remembered, temporary=temporary)
        resume = state.pop("business-field-resume", None) == (pin, question)
        saved = state.get("insights-result")
        if (requested or replay or resume) and question.strip():
            versions = state["dataset_versions"]
            base = versions.fork_frame() if version == "Cleaned" else versions.raw.frame()
            previous = saved[2].business_plan if saved and saved[0] == context else None
            insight = generate(question, base, inputs, formats, aliases, previous=previous, scope=version, resolver=resolver, context=context)
            state["insights-result"] = saved = (context, question, insight)
            state["business-question"] = question
            state["business-roadmap"] = (context, question, insight.plan.roadmap)
            state["insights-serial"] = state.get("insights-serial", 0) + 1
        elif requested:
            st.warning("Enter a business question or analytical objective.")
        current = saved is not None and saved[:2] == (context, question)
        add_answer = actions[1].button("Add to Report", key="insights-add:0", width="stretch", disabled=not current or bool(saved[2].analytical_question and
                                                                            not saved[2].analytical_question.executable))
        if current:
            insight = saved[2]
            with st.container(border=True):
                st.markdown("**Business Answer**")
                st.text(insight.answer)
                if insight.analytical_question and not insight.analytical_question.executable:
                    field_clarification(insight.analytical_question, binding_scope, pin, question)
                if insight.plan.roadmap.columns:
                    with st.expander("View Calculation"):
                        st.text(insight.plan.roadmap.operation)
                        if insight.analytical_question:
                            for item in insight.analytical_question.objectives:
                                for column, operator, value in item.filters:
                                    st.text(f"{item.identifier}. {column} · {operator} · {value!r}")
                    with st.expander("View Evidence"):
                        st.caption(f"{len(insight.evidence):,} source records from the selected revision. "
                                   "Add to Report to retain the full evidence.")
                        st.text(insight.evidence.head(10).to_string())
            if add_answer:
                collect_sections((0,), insight, question, revision, version, None, review)
        elif saved and saved[0] != context:
            st.info("The active dataset or mapping has changed. Generate insights to refresh the analysis.")

    if not current:
        return
    blocked = bool(insight.analytical_question and not insight.analytical_question.executable)

    with st.container(border=True, key="workspace-card-insights-diagnostic"):
        st.subheader(SECTIONS[1], anchor=False)
        present_metrics(insight.metrics)
        for finding in insight.findings:
            st.text(finding)
        diagnostic = diagnostic_ui(insight, inputs, state["insights-serial"])
        if st.button("Add to Report", key="insights-add:1", disabled=blocked):
            collect_sections((1,), insight, question, revision, version, diagnostic, review)

    with st.container(border=True, key="workspace-card-insights-root"):
        st.subheader(SECTIONS[2], anchor=False)
        if insight.plan.pair:
            first, second = insight.plan.pair
            st.text(f"Contributing factors for {first} and {second}")
        if insight.factors:
            group_headers = [label if label != "Contributing Factor" else f"Group · {label}" for label in insight.plan.pair]
            st.dataframe(pd.DataFrame([(name, number(first), number(second)) for name, first, second in insight.factors],
                                      columns=["Contributing Factor", *group_headers]),
                         hide_index=True, width="stretch")
        st.markdown("**Verified Contributing Factors**")
        for item in insight.verified or ("No contributing factors were verified for this objective.",):
            st.text(item)
        with st.container(border=True):
            st.markdown("**Root Cause Status**")
            st.text(insight.status)
        if st.button("Add to Report", key="insights-add:2", disabled=blocked):
            collect_sections((2,), insight, question, revision, version, diagnostic, review)

    with st.container(border=True, key="workspace-card-insights-impact"):
        st.subheader(SECTIONS[3], anchor=False)
        formatters = {"percent": percentage, "percentage points": percentage_points, "number": number}
        present_metrics(tuple((label, formatters[unit](value)) for label, value, unit in insight.impact))
        st.text(insight.impact_text)
        if st.button("Add to Report", key="insights-add:3", disabled=blocked):
            collect_sections((3,), insight, question, revision, version, diagnostic, review)

    with st.container(border=True, key="workspace-card-insights-actions"):
        st.subheader(SECTIONS[4], anchor=False)
        for title, action in insight.recommendations:
            with st.container(border=True):
                st.markdown(f"**{title}**")
                st.text(action)
        st.markdown("**Analysis Limitations**")
        for item in insight.limitations:
            st.text(item)
        left, right = report_actions()
        if left.button("Add to Report", key="insights-add:4", width="stretch", disabled=blocked):
            collect_sections((4,), insight, question, revision, version, diagnostic, review)
        if right.button("Add All to Report", key="insights-add-all", width="stretch", type="primary", disabled=blocked):
            collect_sections(range(5), insight, question, revision, version, diagnostic, review)
