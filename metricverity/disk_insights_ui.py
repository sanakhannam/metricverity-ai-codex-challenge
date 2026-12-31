"""Run Business Insights on the complete selected SQLite revision."""

from contextlib import closing
from dataclasses import asdict
import json
import sqlite3

import pandas as pd

import streamlit as st

from metricverity.business_binding_ui import bindings_for, field_clarification
from metricverity.analytics import Recipe, Result
from metricverity.analytics_charts import Style, build_chart
from metricverity.business_plan import answer_text, execute_complete, grouped_comparison, ordering, suggested_plans
from metricverity.business_dispatch import dispatch
from metricverity.business_questions import build_plan, objective_metadata
from metricverity.dataset_state import confirmed_business_roles
from metricverity.disk_business_reports import business_sections
from metricverity.insights_ui import SECTIONS, question_actions, question_input, report_actions
from metricverity.objectives import ColumnResolver, usable_columns
from metricverity.report_configuration import SECTIONS as REPORT_SECTIONS
from metricverity.reports_ui import save_with_feedback
from metricverity.report_charts import capture_chart
from metricverity.reports import json_bytes


INPUT = "disk-business-question"
RESULT = "disk-business-result"
REPORT_TARGETS = ((0, 1, 6, 12), (8,), (8,), (9,), (10, 11))


def select_question(question):
    st.session_state[INPUT] = question
    st.session_state.pop("business-field-request", None)


def calculate(question, reader, mapping, previous, *, role="Original"):
    planned, results = calculate_question(question, reader, mapping, previous, role=role)
    if len(results) == 1:
        return results[0]
    return planned, results


class UnresolvedBusinessQuestion(ValueError):
    def __init__(self, plan):
        super().__init__(plan.explanation())
        self.plan = plan


def calculate_question(question, reader, mapping, previous, *, role="Original", context=None,
                       alternates=None, temporary=None, expected_revision=None):
    selected_revision = reader.info.version_identity
    if role != reader.info.version or expected_revision is not None and selected_revision != expected_revision:
        raise ValueError("The selected dataset revision has changed. Generate insights for the active revision.")

    def distinct(column):
        values, more = reader.distinct_values(column)
        if more:
            raise ValueError(f'Too many distinct values in "{column}" to infer a category. Specify an explicit filter.')
        return values

    def compatible_columns(columns, *, dates=False):
        with closing(reader.iter_records(columns=columns)) as rows:
            return usable_columns(columns, (row.values for row in rows), dates=dates)

    resolver = ColumnResolver(reader.info.columns, mapping, compatible_columns,
                              lambda columns: compatible_columns(columns, dates=True),
                              alternates=alternates, temporary=temporary)
    planned = build_plan(question, resolver, scope=context or selected_revision, role=role, previous=previous,
                         distinct_values=distinct)
    if not planned.executable:
        raise UnresolvedBusinessQuestion(planned)
    return planned, dispatch(planned, streaming=lambda item: run_objective(item.business, reader))


def run_objective(plan, reader):
    preview = []

    def capture(row, values, statuses):
        if len(preview) < 10:
            preview.append((row, values, statuses))

    return plan, execute_complete(plan, lambda: records(reader, plan), reader.info.records, emit=capture, diagnostics=True), preview


def disk_insights_workspace(source, versions, name):
    state = st.session_state
    role = state.get("active-version", "Original")
    version = versions.original if role == "Original" else versions.working
    try:
        with source.owner.reader(role, include_profile=False) as reader:
            info = reader.info
            mapping = confirmed_business_roles(state, role)
            token = (source.identity, version.version_id, info.revision, tuple(sorted(mapping.items())))
            suggested = state.get("disk-business-suggestions")
            if not suggested or suggested[0] != token:
                sample = reader.page(page_size=100).records
                suggested = token, suggested_plans(info.columns, mapping, (row.values for row in sample))
                state["disk-business-suggestions"] = suggested

            with st.container(border=True, key="workspace-card-insights-dataset"):
                st.text(name)
                label = "Original Dataset" if role == "Original" else f"Working Copy · Revision {info.revision}"
                st.caption(f"{label} · Active Dataset")

            with st.container(border=True, key="workspace-card-insights-question"):
                st.subheader(SECTIONS[0], anchor=False)
                question = question_input(INPUT, suggested[1], select_question)
                actions = question_actions()
                pin = token
                binding_scope = (source.identity, role, version.version_id)
                remembered, temporary = bindings_for(state, binding_scope, pin, question)
                if remembered or temporary:
                    token = (*pin, tuple(sorted(remembered.items())), tuple(sorted(temporary.items())))
                resume = state.pop("business-field-resume", None) == (pin, question)
                saved = state.get(RESULT)
                if actions[0].button("Generate Insights", type="primary", width="stretch") or resume:
                    previous = saved[2] if saved and saved[0] == token else None
                    try:
                        if not question.strip():
                            raise ValueError("Enter a business question or analytical objective.")
                        planned, results = calculate_question(question, reader, mapping, previous, role=role, context=token,
                                                              alternates=remembered, temporary=temporary,
                                                              expected_revision=info.version_identity)
                        analysis = results[0] if len(results) == 1 else (None, results, ())
                        saved = token, question, *analysis, planned
                        state[RESULT] = saved
                        state.pop("disk-business-issue", None)
                    except ValueError as error:
                        state["disk-business-issue"] = token, question, str(error), getattr(error, "plan", None)
                issue = state.get("disk-business-issue")
                issue = issue[2:] if issue and issue[:2] == (token, question) else ()
                current = not issue and saved and saved[:2] == (token, question)
                title = "Add to Report"
                add_answer = actions[1].button(title, key="insights-add:0", width="stretch", disabled=not current)
                if issue:
                    with st.container(border=True):
                        st.markdown("**Business Answer**")
                        st.warning(issue[0])
                        if len(issue) > 1 and issue[1]:
                            field_clarification(issue[1], binding_scope, pin, question)
                        st.caption("Available fields: " + ", ".join(info.columns) +
                                   ". You can count records or use a suggested calculation on these fields.")
                if not current:
                    return

                _, _, plan, result, preview, *_ = saved
                if plan is None:
                    render_compound(source, reader, version, mapping, name, question, saved[5], result, add_answer)
                    return
                points, coverage, count = result
                answer = answer_text(plan, points, coverage, count)
                with st.container(border=True):
                    st.markdown("**Business Answer**")
                    st.text(answer)
                    with st.expander("View Calculation"):
                        st.text(plan.formula)
                        st.text("Each aggregate uses its own eligible inputs. Repeated records contribute to non-distinct aggregates.")
                        if plan.note:
                            st.text(plan.note)
                    with st.expander("View Evidence"):
                        st.caption(f"Revision {info.revision} · {info.records:,} records · {coverage['Included']:,} included · "
                                   f"{info.records - coverage['Included']:,} excluded")
                        st.text("Source fields: " + ", ".join(plan.columns))
                        for column, operator, value in plan.conditions:
                            st.text(f"{column} · {operator} · {value}")
                        st.dataframe(pd.DataFrame(
                            [(row, *values, " · ".join(statuses)) for row, values, statuses in preview],
                            columns=["Stable source row ID", *plan.columns, "Aggregate input statuses"],
                        ), hide_index=True)
                        st.caption("Add to Report to retain the full source-row evidence.")

                def collect(index, diagnostic=None):
                    store = source.owner.evidence
                    before = len(store.receipts)
                    sections = business_sections(plan, answer, coverage, points, info.records, count=count)
                    title = ("Business Answer", *SECTIONS[1:])[index]
                    selected = tuple(REPORT_SECTIONS[target] for target in REPORT_TARGETS[index])
                    sections = {key: value for key, value in sections.items() if key in selected}
                    if index == 0:
                        sections.pop(REPORT_SECTIONS[0], None)
                        sections.pop(REPORT_SECTIONS[12], None)
                        sections.pop(REPORT_SECTIONS[6], None)
                    elif index == 1:
                        sections[selected[0]] = sections[selected[0]][:-1]
                    elif index == 2:
                        sections[selected[0]] = sections[selected[0]][-1:]
                    captured_answer = answer if index == 0 else ""
                    key = store.save_stream(
                        lambda output: write_evidence(output, reader, plan, captured_answer),
                        title=f"{title} · {plan.label}", section="Business Insights", role=role, revision=info.revision,
                        version_id=version.version_id,
                        calculation={**asdict(plan), **({"objective_validation": objective_metadata(saved[5].objectives[0])}
                                                       if len(saved) > 5 else {})},
                        scope={"question": question, "answer": captured_answer, "dataset": name,
                               "worksheet": source.identity[3], "mappings": mapping,
                               "source_records": info.source_records, "revision_records": info.records,
                               "included": coverage["Included"], "business_sections": sections,
                               "section_key": REPORT_SECTIONS[(1, 8, 8, 9, 10)[index]],
                               **({"diagnostic": diagnostic} if diagnostic else {})},
                    )
                    from metricverity.report_collection import reinclude
                    restored = reinclude(state, source.identity, (key,))
                    return len(store.receipts) > before or restored

                if add_answer:
                    save_with_feedback(lambda: collect(0))

            sections = business_sections(plan, answer, coverage, points, info.records, count=count)
            comparison = grouped_comparison(plan, points, count)
            diagnostic = None
            with st.container(border=True, key="workspace-card-insights-diagnostic"):
                st.subheader(SECTIONS[1], anchor=False)
                for finding in sections[REPORT_SECTIONS[8]][:-1]:
                    st.text(finding)
                if comparison:
                    if count <= 25:
                        recipe = Recipe(plan.label, "sum", plan.terms[0][1], plan.group)
                        result = Result(recipe, pd.DataFrame(), tuple((group, values[0], None, None) for group, values in points))
                        style = Style(x_title=plan.label)
                        try:
                            chart = build_chart("Bar", result, style)
                        except ValueError:
                            st.dataframe(pd.DataFrame([(group, str(values[0])) for group, values in points],
                                                      columns=[plan.group, plan.label]), hide_index=True)
                        else:
                            st.plotly_chart(chart, width="stretch")
                            diagnostic = json.loads(json_bytes({
                                **capture_chart("Bar", result, style, chart), "metric": plan.label,
                            }))
                if st.button(title, key="insights-add:1"):
                    save_with_feedback(lambda: collect(1, diagnostic))

            with st.container(border=True, key="workspace-card-insights-root"):
                st.subheader(SECTIONS[2], anchor=False)
                st.markdown("**Verified Contributing Factors**")
                st.text("No contributing factors were verified for this objective.")
                with st.container(border=True):
                    st.markdown("**Root Cause Status**")
                    st.text(sections[REPORT_SECTIONS[8]][-1])
                if st.button(title, key="insights-add:2"):
                    save_with_feedback(lambda: collect(2))

            with st.container(border=True, key="workspace-card-insights-impact"):
                st.subheader(SECTIONS[3], anchor=False)
                for line in sections[REPORT_SECTIONS[9]]:
                    st.text(line)
                if st.button(title, key="insights-add:3"):
                    save_with_feedback(lambda: collect(3))

            with st.container(border=True, key="workspace-card-insights-actions"):
                st.subheader(SECTIONS[4], anchor=False)
                for action in sections[REPORT_SECTIONS[10]]:
                    with st.container(border=True):
                        st.text(action)
                st.markdown("**Analysis Limitations**")
                for line in sections[REPORT_SECTIONS[11]]:
                    st.text(line)
                left, right = report_actions()
                if left.button(title, key="insights-add:4", width="stretch"):
                    save_with_feedback(lambda: collect(4))
                if right.button("Add All to Report", key="insights-add-all", type="primary", width="stretch"):
                    def collect_all():
                        added = False
                        for index in range(len(SECTIONS)):
                            added = collect(index, diagnostic if index == 1 else None) or added
                        return added

                    save_with_feedback(collect_all)
    except (OSError, sqlite3.Error):
        st.error("The selected dataset revision could not be read.")


def render_compound(source, reader, version, mapping, name, question, planned, results, add_answer):
    sections = {}
    answers = []
    formulas = []
    included = {}
    for item, (plan, (points, coverage, count), _) in zip(planned.objectives, results, strict=True):
        answer = answer_text(plan, points, coverage, count)
        heading = f"{item.identifier}. {item.text}"
        answers.append(f"{heading}\n{answer}")
        formulas.append(f"{item.identifier}. {plan.formula}")
        included[item.identifier] = coverage["Included"]
        for section, lines in business_sections(plan, answer, coverage, points, reader.info.records, count=count).items():
            sections.setdefault(section, []).extend(f"{heading}\n{line}" for line in lines)
    answer = "\n\n".join(answers)
    with st.container(border=True):
        st.markdown("**Business Answer**")
        st.text(answer)
        with st.expander("View Calculation"):
            st.text("\n".join(formulas))
        with st.expander("View Evidence"):
            st.caption(f"Revision {reader.info.revision} · {reader.info.records:,} selected records")
            for item, (_, (_, coverage, _), preview) in zip(planned.objectives, results, strict=True):
                st.text(f"{item.identifier}. {', '.join(item.fields)} · {coverage['Included']:,} included")
                st.dataframe(pd.DataFrame(
                    [(row, *values, " · ".join(statuses)) for row, values, statuses in preview],
                    columns=["Stable source row ID", *item.fields, "Aggregate input statuses"],
                ), hide_index=True)
    if add_answer:
        def collect():
            store = source.owner.evidence
            before = len(store.receipts)
            store.save_stream(
                lambda output: write_compound_evidence(output, reader, planned, results),
                title="Business Answer · Multiple objectives", section="Business Insights",
                role=reader.info.version, revision=reader.info.revision, version_id=version.version_id,
                calculation={"objectives": [asdict(item.business) for item in planned.objectives],
                             "objective_validation": [objective_metadata(item) for item in planned.objectives],
                             "columns": list(dict.fromkeys(field for item in planned.objectives for field in item.fields)),
                             "formula": "\n".join(formulas)},
                scope={"question": question, "answer": answer, "dataset": name, "worksheet": source.identity[3],
                       "mappings": mapping, "source_records": reader.info.source_records,
                       "revision_records": reader.info.records, "included_by_objective": included,
                       "business_sections": {REPORT_SECTIONS[1]: sections[REPORT_SECTIONS[1]]},
                       "section_key": REPORT_SECTIONS[1]},
            )
            return len(store.receipts) > before
        save_with_feedback(collect)


def write_compound_evidence(output, reader, planned, results):
    for item, (plan, (points, coverage, count), _) in zip(planned.objectives, results, strict=True):
        write_evidence(output, reader, plan, answer_text(plan, points, coverage, count),
                       objective=item.identifier)


def records(reader, plan):
    for row, _, values in reader.analytical_rows(plan.columns, (), ordering(plan)):
        yield row, values


def write_evidence(output, reader, plan, answer, *, objective=None):
    def write(payload):
        if objective is not None:
            payload["objective"] = objective
        output.write(json.dumps(payload, ensure_ascii=False) + "\n")

    write({"type": "metadata", "source": reader.info.identity[1], "revision": reader.info.revision,
           "calculation": asdict(plan), "answer": answer})

    def emit(row, values, statuses):
        write({"type": "record", "source_row_id": row, "inputs": dict(zip(plan.columns, values)),
               "aggregate_input_statuses": statuses})

    _, coverage, count = execute_complete(plan, lambda: records(reader, plan), reader.info.records, emit=emit, diagnostics=True)
    write({"type": "coverage", "statuses": coverage, "result_count": count})
