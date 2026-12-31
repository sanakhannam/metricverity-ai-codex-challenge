"""Run a business objective using existing analytical operations and row evidence."""

from dataclasses import asdict, dataclass, replace
from decimal import localcontext
import re

import pandas as pd

from metricverity.analyst_analysis import DIMENSIONS, AnalysisSpec, analyze, bind_analysis, period_start, rank_buckets
from metricverity.analysis_questions import AnalysisRequest
from metricverity.analytics import AGGREGATIONS, Recipe, Result, evaluate
from metricverity.business_diagnostics import describe
from metricverity.business_dispatch import dispatch
from metricverity.business_plan import BusinessPlan, answer_text, execute_complete, grouped_comparison, ordering
from metricverity.business_questions import QuestionPlan as AnalyticalQuestion, build_plan
from metricverity.formatting import number, percentage
from metricverity.formula_library import ENGINE_TEMPLATES
from metricverity.formulas import FormulaInputs, divide
from metricverity.impact import sum_precision
from metricverity.objectives import ColumnResolver, Roadmap, analyse_question, normalized, suggested_questions, usable_columns
from metricverity.questions import QuestionPlan, route_question


OBJECTIVE_KEYS = {
    "Sum numeric values": "sum", "Calculate the arithmetic mean": "mean",
    "Count distinct nonblank values": "distinct", "Sum numeric values by calendar month": "sum",
    "Count dataset records": "rows",
}
ADDITIVE_FIELDS = {
    "salary", "annual salary", "base salary", "revenue", "sales", "sales amount", "cost", "total cost",
    "expense", "expenses", "expense amount", "quantity", "units", "units sold", "units on hand",
    "production", "production quantity", "output quantity", "units produced", "downtime",
    "downtime hours", "downtime minutes", "shipment quantity", "order quantity",
}
ADDITIVE_ROLES = ("Revenue", "Cost", "Quantity", "salary", "production", "downtime")
WHY = re.compile(r"why (?:is|was) (.+?) (.+?) (higher|lower) than (.+)", re.I)
COMPARISON = re.compile(r"why (?:is|was) (.+?) (higher|lower) (?:for|in) (.+?) than (?:for |in )?(.+)", re.I)


@dataclass(frozen=True)
class Plan:
    roadmap: Roadmap
    request: QuestionPlan | None = None
    spec: AnalysisSpec | None = None
    pair: tuple[str, str] = ()
    direction: str = ""
    required: tuple = ("Validate source inputs and reconcile eligible records",)
    optional: tuple = ("Visualize compatible results", "Investigate verified contributing factors")


@dataclass(frozen=True)
class Insight:
    plan: Plan
    answer: str
    evidence: pd.DataFrame
    metrics: tuple = ()
    diagnostics: tuple = ()
    factors: tuple = ()
    verified: tuple = ()
    status: str = "A causal conclusion is unavailable."
    impact: tuple = ()
    impact_text: str = "A quantified impact is unavailable for this objective."
    recommendations: tuple = ()
    limitations: tuple = ()
    exact_results: tuple = ()
    business_plan: BusinessPlan | None = None
    findings: tuple = ()
    analytical_question: AnalyticalQuestion | None = None
    diagnostic_notes: tuple[str, ...] = ()


def additive(measure, aliases):
    return normalized(measure) in ADDITIVE_FIELDS or any(aliases.get(role) == measure for role in ADDITIVE_ROLES)


def quote(value):
    return '"' + value.replace('"', '""') + '"'


def suggestions(formats, aliases, frame):
    base = suggested_questions(formats, aliases)
    grouped = next((q for q in base if q.startswith("Average ") and '" by "' in q), "")
    if not grouped:
        average = next((question for question in base if question.startswith("Average ")), "")
        category = next((column for column, kind in formats.items()
                         if kind == "Text or mixed" and 1 < frame[column].nunique() <= 20 and
                         not re.search(r"(?:^| )(?:id|name|code|identifier)(?: |$)", normalized(column))), "")
        if average and category:
            grouped = f"{average} by {quote(category)}"
            base.append(grouped)
        elif category:
            base.append(f"Count records by {quote(category)}")
    if grouped:
        if (measure := next((c for c in formats if grouped.startswith(f"Average {quote(c)} by ")), "")) and additive(measure, aliases):
            base.insert(1, grouped.replace("Average ", "Total ", 1))
        group = next((column for column in formats if grouped.endswith(f" by {quote(column)}")), "")
        if group:
            base.insert(2, f"Count records by {quote(group)}")
    return tuple(dict.fromkeys(base))


def comparison_plan(text, frame, formats, aliases, resolver):
    body, delimiter, group = text.rpartition(" by ")
    if not delimiter:
        body, group = text, ""
    if match := COMPARISON.fullmatch(body):
        term, direction, first, second = match.groups()
    elif match := WHY.fullmatch(body):
        first, term, direction, second = match.groups()
    else:
        return Plan(Roadmap(issue="Specify a measurable comparison, for example “Why is total Amount higher for A than B by Category?”"))

    metric = re.sub(r"^total\s+", "", term, flags=re.I)
    if normalized(metric) == "salary expenditure":
        metric = "salary"
    measure, issue = resolver.resolve(metric, numeric=True)
    if issue:
        return Plan(Roadmap(issue=issue))
    first, second = (value.strip().strip('"') for value in (first, second))
    if first.casefold() == second.casefold():
        return Plan(Roadmap(issue="Choose two different group values."))
    needed = {first.casefold(), second.casefold()}
    dimension = None
    candidates = [column for column in frame if column != measure and formats[column] != "Empty"]
    if group:
        dimension, issue = resolver.resolve(group)
        if issue:
            return Plan(Roadmap(issue=issue))
        candidates = [dimension]
    matches = []
    for column in candidates:
        labels = [value for value in frame[column].unique() if value.casefold() in needed]
        if len(labels) == 2 and {value.casefold() for value in labels} == needed:
            matches.append((column, tuple(next(value for value in labels if value.casefold() == label.casefold())
                                          for label in (first, second))))
    if not matches:
        issue = f"Both group values ({first}, {second}) must exist as unambiguous labels in one grouping column."
    elif len(matches) != 1:
        issue = "Ambiguous grouping column. Specify the exact grouping column after ‘by’."
    elif matches[0][0] == measure:
        issue = "Choose a grouping column different from the measure."
    elif not additive(measure, aliases):
        issue = f"A total-based explanation requires an additive measure. Confirm the units and meaning of {measure}."
    if issue:
        return Plan(Roadmap(issue=issue))
    dimension, pair = matches[0]
    request = AnalysisRequest(metric, category=dimension)
    spec = AnalysisSpec("sum", (measure,), dimension, None, ENGINE_TEMPLATES["sum"].expression, (), False)
    return Plan(Roadmap("Compare group totals", (measure, dimension)), QuestionPlan("Analytical preview", analysis=request),
                spec, pair, direction.lower())


def plan_for(question, inputs, formats, aliases, *, resolver=None):
    resolver = resolver or frame_resolver(inputs)
    text = question.strip().rstrip("?").strip()
    if re.match(r"why\b", text, re.I):
        return comparison_plan(text, inputs.frame, formats, aliases, resolver)
    distribution_match = re.fullmatch(r"how are (employees|rows|records) distributed (?:across|by) (.+)", text, re.I)
    grouped_count = re.fullmatch(r"(?:count (?:rows|records)|record count) by (.+)", text, re.I)
    if distribution_match or grouped_count:
        population, group = distribution_match.groups() if distribution_match else ("records", grouped_count[1])
        category, issue = resolver.resolve(group)
        if issue and not resolver.candidates(group) and normalized(group) in DIMENSIONS:
            category, issue = resolver.resolve(DIMENSIONS[normalized(group)])
        employees = population.lower() == "employees"
        columns = ()
        if employees and not issue:
            identity, issue = resolver.resolve("employees")
            if identity == category:
                issue = "Choose a grouping column different from the employee identifier."
            columns = (identity,) if identity else ()
        label = "Distinct employees by group" if employees else "Count dataset records by group"
        roadmap = Roadmap(label, (*columns, *((category,) if category else ())), issue)
        request = AnalysisRequest(label, category=category or "")
        formula = ENGINE_TEMPLATES["distinct"].expression if employees else "Count of eligible source records"
        spec = AnalysisSpec("distinct" if employees else "rows", columns, category, None, formula, (), False)
        return Plan(roadmap, QuestionPlan("Analytical preview", analysis=request), spec)
    roadmap = analyse_question(question, formats, aliases, resolver=resolver)
    if not roadmap.issue and roadmap.operation.startswith("Summarize the numeric distribution"):
        if len(roadmap.columns) != 1:
            roadmap = replace(roadmap, issue="Grouped distributions are unavailable here. Choose a single numeric column.")
        return Plan(roadmap)
    if not roadmap.issue:
        key = OBJECTIVE_KEYS[roadmap.operation.removesuffix(" by group")]
        monthly = roadmap.operation.startswith("Sum numeric values by calendar month")
        measure, secondary = (*roadmap.columns, None, None)[:2]
        category, date_column = (None, secondary) if monthly else (secondary, None)
        request = AnalysisRequest(measure or "records", category=category or "", grain="month" if monthly else "")
        formula = ENGINE_TEMPLATES[key].expression if key != "rows" else "Count of eligible source records"
        return Plan(roadmap, QuestionPlan("Analytical preview", analysis=request),
                    AnalysisSpec(key, (measure,) if measure else (), category, date_column, formula, (), False))

    alias_text = re.sub(r"(?i)(?<= )salary expenditure(?=$|\?)", "salary", question) if aliases.get("salary") else question
    routed = route_question(alias_text, inputs.mapping, inputs.frame.columns, preserve_columns=True)
    if routed is None:
        return Plan(roadmap)
    if routed.analysis:
        # Explicit roadmap errors, including quoted fields and ambiguous aliases, take precedence.
        if roadmap.operation and not routed.exclude_duplicates and not (
            routed.analysis.grain or routed.analysis.start or routed.analysis.direction
        ):
            return Plan(roadmap)
        mapping = {**aliases, **inputs.mapping}
        spec = bind_analysis(routed.analysis, FormulaInputs(inputs.frame, mapping), resolver=resolver)
        issue = " ".join(spec.issues)
        columns = (*spec.columns, *(c for c in (spec.category, spec.date_column) if c))
        return Plan(Roadmap(spec.formula, columns, issue), routed, spec)
    if routed.operation == "Rows":
        spec = AnalysisSpec("rows", (), None, None, "Count of eligible source records", (), False)
    elif routed.operation == "Column summary" and routed.column and routed.formula in AGGREGATIONS:
        spec = AnalysisSpec(routed.formula, (routed.column,), None, None,
                            ENGINE_TEMPLATES[routed.formula].expression, (), False)
    elif routed.operation in {"Revenue", "Cost", "Profit", "Loss", "Margin", "Profit and loss"}:
        measure = routed.operation.lower()
        if measure in {"profit", "loss", "margin", "profit and loss"}:
            measure += " from mapped revenue and cost"
        spec = bind_analysis(AnalysisRequest(measure), FormulaInputs(inputs.frame, {**aliases, **inputs.mapping}),
                             resolver=resolver)
    else:
        return Plan(roadmap)
    request = replace(routed, analysis=AnalysisRequest(routed.operation))
    return Plan(Roadmap(spec.formula, spec.columns, " ".join(spec.issues)), request, spec)


def metric_name(key, measure):
    prefix = {"sum": "Total", "mean": "Average", "distinct": "Distinct", "count": "Populated",
              "min": "Minimum", "max": "Maximum", "median": "Median"}
    if key == "rows":
        return "Records"
    return f"{prefix[key]} {measure}" if key in prefix else key.capitalize()


def diagnostic(key, measure, dimension, buckets, evidence, *, grain="", composition=False, change=False):
    name = f"{metric_name(key, measure)} by {dimension}" if not change else f"{metric_name(key, measure)} change by {dimension}"
    points = []
    for bucket in buckets:
        value = bucket.change if change else bucket.value
        if value is not None:
            label = period_start(bucket.label).isoformat() if grain else bucket.label
            points.append((label, value, "", None))
    if not points:
        return None
    # Grouped non-additive results use comparison renderers, with composition gated separately.
    operation = key if key in AGGREGATIONS else "count" if key == "rows" else "mean"
    recipe = Recipe(name, operation, measure or "Records", dimension, temporal=bool(grain))
    result = Result(recipe, evidence.rename(columns={"Status": "Analysis status"}), tuple(points))
    values = [point[1] for point in points]
    total = sum(values) if composition and not change and min(values) >= 0 else 0
    highest = max(values)
    leaders = [point[0] for point in points if point[1] == highest]
    leader_text = ", ".join(leaders[:3]) + (f" and {len(leaders) - 3} more" if len(leaders) > 3 else "")
    finding = f"Highest plotted value: {number(highest)} at {leader_text}."
    shares = ()
    if total:
        shares = tuple((label, divide(value, total, percent=True)) for label, value, _, _ in points)
        finding += " Share of plotted total: " + ", ".join(f"{label} {percentage(share)}" for label, share in
                                                          sorted(shares, key=lambda item: -item[1])[:4]) + "."
    return result, finding, shares


def ledger_with_original(result, raw):
    ledger = result.evidence.reindex(raw.index, fill_value="")
    ledger.loc[~raw.index.isin(result.evidence.index), "Analysis status"] = "Removed by review"
    for column in result.recipe.columns:
        if column in raw:
            ledger[f"Original · {column}"] = raw[column]
    return ledger


def blocked(plan, issue, evidence):
    text = "Review the requested scope and name any required source fields explicitly."
    if "unsupported" in issue.lower() or "measurable comparison" in issue:
        text = "Use a suggested question or specify a supported total, average, count, distribution, comparison or calendar trend."
    return Insight(plan, issue, evidence, status="Contributing factors are unavailable until the required inputs can be verified.",
                   recommendations=(("Resolve the analysis requirement", text),), limitations=(issue,))


def distribution(plan, raw, inputs):
    measure = plan.roadmap.columns[0]
    recipe = Recipe(f"Distribution of {measure}", "observations", measure)
    try:
        result = evaluate(inputs, recipe)
    except ValueError as error:
        status = pd.Series("No usable observation", index=raw.index, dtype="str")
        status.loc[~raw.index.isin(inputs.frame.index)] = "Removed by review"
        return blocked(plan, str(error), status.to_frame("Status"))
    evidence = ledger_with_original(result, raw)
    result = replace(result, evidence=evidence)
    values = [point[1] for point in result.points]
    sentence = f"{measure} ranges from {number(min(values))} to {number(max(values))} across {len(values):,} usable records."
    exclusions = len(inputs.frame) - len(values)
    return Insight(plan, sentence, evidence, (("Usable records", len(values)),), ((result, sentence, ()),),
                   status="Root cause investigation is outside this descriptive objective.",
                   impact_text="The observed range summarizes the selected records. A measurable business impact requires a relevant benchmark or comparison.",
                   recommendations=(("Review the observed range", f"Compare {measure} with a relevant threshold or comparable period before deciding on action."),),
                   limitations=((f"{exclusions:,} active records have missing or invalid {measure}.",) if exclusions else ()) +
                               ("The observed range provides no evidence of an underlying cause.",),
                   exact_results=({"minimum": min(values), "maximum": max(values)},))


def group_explanation(plan, result, eligible, primary, measure, category, means, counts, aliases):
    first, second = plan.pair
    values = {bucket.label: bucket.value for bucket in result.buckets}
    left, right = values.get(first), values.get(second)
    if left is None or right is None:
        return None
    averages, counts = ({bucket.label: bucket.value for bucket in buckets} for buckets in (means, counts))
    delta = left - right
    observed = "higher" if delta > 0 else "lower" if delta < 0 else "equal"
    claim = (f"{first} and {second} have equal {measure} totals of {number(left)}." if delta == 0 else
             f"{first} totals {number(left)} and {second} totals {number(right)}. "
             f"{first} is {observed} by {number(abs(delta))} in source units.")
    if observed != plan.direction:
        claim += " The requested direction is unsupported by the observed totals."
    factors = (("Usable records", counts[first], counts[second]),
               (f"Average {measure} per usable record", averages[first], averages[second]),
               (f"Total {measure}", left, right))
    verified = ["Each total equals the number of usable records multiplied by its unrounded arithmetic mean."]
    if counts[first] == counts[second]:
        verified.append("The groups have equal usable record counts. Their average values account for the entire difference in totals.")
    elif left * counts[second] == right * counts[first]:
        verified.append("The groups have equal average values. Their usable record counts account for the difference in totals.")
    else:
        verified.append("Usable record counts and average values both differ. Comparing these factors describes the arithmetic behind the totals.")
    population = eligible[aliases["employees"]].str.strip() if aliases.get("employees") in eligible else None
    if (measure == aliases.get("salary") and population is not None and
            population.ne("").all() and population.is_unique):
        factors = (("Employee count (eligible salary records)", counts[first], counts[second]), *factors[1:])
    impact = [(f"{measure} difference ({first} − {second})", delta, "number")]
    shares = dict(primary[2])
    if first in shares:
        impact.append((f"{first} share of plotted total", shares[first], "percent"))
    impact_text = f"The difference of {number(abs(delta))} is measured across eligible records in {category}. "
    if shares:
        impact_text += f"Shares use the {measure} total across plotted groups with valid inputs."
    else:
        impact_text += "A contribution share requires nonnegative group totals and a positive denominator."
    return claim, factors, tuple(verified), tuple(impact), impact_text


def frame_resolver(inputs, *, alternates=None, temporary=None):
    def compatible_columns(columns, *, dates=False):
        rows = inputs.frame.loc[:, list(columns)].itertuples(index=False, name=None)
        return usable_columns(columns, rows, dates=dates)

    return ColumnResolver(inputs.frame.columns, inputs.mapping, compatible_columns,
                          lambda columns: compatible_columns(columns, dates=True),
                          alternates=alternates, temporary=temporary)


def generate(question, raw, inputs, formats, aliases, *, previous=None, scope="", resolver=None, context=None):
    resolver = resolver or frame_resolver(inputs)

    def distinct(column):
        values = inputs.frame[column].drop_duplicates()
        if len(values) > 100:
            raise ValueError(f'Too many distinct values in "{column}" to infer a category. Specify an explicit filter.')
        return tuple(values)

    planned = build_plan(question, resolver, scope=context, role=scope, previous=previous,
                         distinct_values=distinct,
                         legacy=lambda text: plan_for(text, inputs, formats, aliases, resolver=resolver))
    if not planned.executable:
        issue = planned.explanation()
        result = blocked(Plan(Roadmap(issue=issue)), issue,
                         pd.DataFrame({"Status": "Not evaluated"}, index=raw.index))
        return replace(result, analytical_question=planned)

    results = dispatch(planned, streaming=lambda item: execute_business_objective(item, inputs),
                       legacy=lambda item: execute_objective(item, raw, inputs, aliases))
    if len(results) == 1:
        return replace(results[0], analytical_question=planned)

    columns = tuple(dict.fromkeys(column for item in planned.objectives for column in item.fields))
    heading = tuple(f"{item.identifier}. {item.text}" for item in planned.objectives)
    answers = [f"{title}\n{result.answer}" for title, result in zip(heading, results, strict=True)]
    ledgers = [result.evidence.add_prefix(f"Objective {item.identifier} · ")
               for item, result in zip(planned.objectives, results, strict=True)]
    evidence = pd.concat(ledgers, axis=1).fillna("")
    formulas = "\n".join(f"{item.identifier}. {result.plan.roadmap.operation}"
                         for item, result in zip(planned.objectives, results, strict=True))
    return Insight(Plan(Roadmap(formulas, columns)), "\n\n".join(answers), evidence,
                   exact_results=tuple({"objective": item.identifier, "results": result.exact_results}
                                       for item, result in zip(planned.objectives, results, strict=True)),
                   findings=tuple(f"Objective {item.identifier} · {finding}"
                                  for item, result in zip(planned.objectives, results, strict=True)
                                  for finding in result.findings),
                   limitations=("Each objective has its own calculation and source-row eligibility.",),
                   diagnostic_notes=tuple(f"Objective {item.identifier} · {note}"
                                          for item, result in zip(planned.objectives, results, strict=True)
                                          for note in diagnostic_notes(result)) or
                                    ("A combined diagnostic chart is unavailable for these objectives.",),
                   analytical_question=planned)


def diagnostic_notes(insight):
    if insight.diagnostic_notes:
        return insight.diagnostic_notes
    if insight.plan.roadmap.issue:
        return ()
    if insight.diagnostics:
        return ()
    if insight.findings:
        return ("Additional diagnostic charts are unavailable for this result.",)
    if insight.metrics:
        return ("Group or period data is needed to compare this result in a chart.",)
    return ("No additional diagnostic chart is available for this objective. See Business Answer for its result.",)


def execute_business_objective(objective, inputs):
    business = objective.business
    frame = inputs.frame.loc[:, list(business.columns)]
    if order := ordering(business):
        frame = frame.sort_values(list(order), kind="stable")
    def records():
        return ((row[0], tuple(row[1:])) for row in frame.itertuples())

    ledger = {}
    results, coverage, count = execute_complete(
        business, records, len(frame), diagnostics=True, emit=lambda row, values, statuses: ledger.update({
            row: ("Included" if "Included" in statuses else "Excluded", " · ".join(statuses))
        }),
    )
    evidence = frame.assign(**{
        "Status": [ledger[row][0] for row in frame.index],
        "Aggregate input statuses": [ledger[row][1] for row in frame.index],
    })
    plan = Plan(Roadmap(business.formula, business.columns))
    limitations = ("Each aggregate uses its own eligible inputs. Repeated records contribute unless the calculation counts distinct identifiers.",
                   *((business.note,) if business.note else ()))
    metrics = tuple((business.label, percentage(value) if business.percent else value)
                    for group, values in results if not group for value in values if value is not None)
    diagnostics = ()
    if finding := grouped_comparison(business, results, count):
        measure = business.terms[0][1]
        points = tuple((group, values[0], None, None) for group, values in results)
        recipe = Recipe(business.label, "sum", measure, business.group)
        diagnostics = ((Result(recipe, evidence, points), finding, ()),)
    findings, root, impact, actions = describe(business, results, coverage, count)
    included = coverage["Included"]
    limitations += (f"{included:,} of {len(frame):,} records contributed inputs.",)
    return Insight(plan, answer_text(business, results, coverage, count), evidence, metrics=metrics,
                   diagnostics=diagnostics, findings=tuple(findings), status=root,
                   recommendations=tuple(("Follow-up action", action) for action in actions),
                   limitations=limitations, exact_results=tuple(results),
                   impact_text=impact or "No separate business impact was measured for this question.",
                   business_plan=business,
                   diagnostic_notes=(("No source records contributed usable values for diagnostics.",)
                                     if coverage.get("No eligible inputs") and not included else ()))


def execute_objective(objective, raw, inputs, aliases):
    plan = objective.legacy
    if plan.request is None:
        return distribution(plan, raw, inputs)

    request, spec = plan.request.analysis, plan.spec
    evaluation_request = replace(plan.request, analysis=replace(request, direction="", limit=None))
    result = analyze(raw, inputs, evaluation_request, spec)
    known = [bucket for bucket in result.buckets if bucket.value is not None]
    if not known:
        return blocked(plan, "No eligible records support the requested calculation. Review required inputs and exclusions.",
                       result.evidence)
    if len(known) > 200 and (request.category or request.records or request.grain):
        if request.records and request.direction and request.limit is not None:
            known = list(rank_buckets(known, request))
        if len(known) > 200:
            return blocked(plan, "The analysis has more than 200 results. Use a narrower grouping or date scope.", result.evidence)
    measure = spec.columns[0] if spec.columns and spec.key not in {"profit", "loss", "margin", "profit and loss"} else ""
    label = metric_name(spec.key, measure)
    eligible = inputs.frame.loc[result.evidence.index[result.evidence["Status"].eq("Included")]]
    exclusions = result.evidence["Status"].value_counts().drop("Included", errors="ignore")
    limitations = [f"{n:,} records · {reason}" for reason, n in exclusions.head(5).items()]
    if len(exclusions) > 5:
        limitations.append("Additional exclusion reasons are retained in the source-row evidence.")
    if spec.category and spec.key == "distinct":
        limitations.append("Distinct counts can overlap across groups. Group counts cannot be summed to obtain a unique total.")
    if note := next((item.note for item in result.buckets if item.note), ""):
        limitations.append(f"Coverage note: {note}.")
    heading = spec.category or (f"calendar {request.grain}" if request.grain else "source record" if request.records else "")
    metrics = [(label, known[0].value)] if not heading else [("Usable records", result.included)]
    diagnostics = []
    impact, factors, verified = (), (), ()
    impact_text = "The result measures the selected records. Quantifying a wider business effect requires a relevant baseline or target."
    status = "Root cause investigation is outside this descriptive objective."
    recommendations = []
    numeric = spec.key in {"sum", "mean", "min", "max", "median"} and measure
    with localcontext() as context:
        context.prec = sum_precision(100, len(inputs.frame))
        primary = None
        if heading:
            shareable = bool(spec.category and (spec.key == "rows" or
                                               (spec.key == "sum" and additive(measure, aliases))))
            primary = diagnostic(spec.key, measure, heading, known, result.evidence,
                                 grain=request.grain, composition=shareable)
            diagnostics.append(primary)
            overall = eval_totals(inputs, eligible, measure, aliases) if numeric else ()
            metrics = overall or metrics
            if numeric and spec.category and not request.records:
                means, counts = grouped_factors(raw, inputs, eligible, evaluation_request, spec)
                for key, buckets in (("mean", means), ("rows", counts)):
                    if key != spec.key:
                        point = diagnostic(key, measure, heading, buckets, result.evidence, composition=key == "rows")
                        if point:
                            diagnostics.append(point)
            if request.comparison:
                changes = diagnostic(spec.key, measure, heading, known, result.evidence, grain=request.grain, change=True)
                if changes:
                    diagnostics.append(changes)
                    latest = next(bucket for bucket in reversed(known) if bucket.change is not None)
                    change_label = "Measured period difference" if request.comparison == "pair" else "Measured period change"
                    impact = ((change_label, latest.change, "number" if request.comparison == "pair" else "percent"),)
                    impact_text = f"{latest.label} compared with {latest.baseline}, using eligible source records."
                    answer = f"{impact_text} {change_label}: {number(latest.change) if request.comparison == 'pair' else percentage(latest.change)}."
                else:
                    answer = "The observed period values are available. The requested change requires usable, comparable baseline coverage."
            elif request.direction:
                ranked = list(rank_buckets(known, request))
                top = [item.label for item in ranked if item.rank == 1]
                answer = f"{', '.join(top[:5])}{' and others' if len(top) > 5 else ''} {'tie for' if len(top) > 1 else 'has'} the {'highest' if request.direction == 'top' else 'lowest'} {label.lower()}: {number(ranked[0].value)}."
                if len(ranked) > len(top):
                    visible = ", ".join(f"{item.label} ({number(item.value)})" for item in ranked[:10])
                    answer += f" Requested ranking: {visible}{' and more' if len(ranked) > 10 else ''}."
                ranked_chart = diagnostic(spec.key, measure, heading, ranked, result.evidence, grain=request.grain)
                if ranked_chart and request.records:
                    diagnostics[0] = ranked_chart
            else:
                shown = ", ".join(f"{bucket.label} {number(bucket.value)}" for bucket in known[:4])
                answer = f"{label} by {heading}: {shown}{' and more' if len(known) > 4 else ''}."
            if plan.pair:
                explanation = group_explanation(plan, result, eligible, primary, measure, heading, means, counts, aliases)
                if explanation is None:
                    issue = "Both requested groups need at least one usable measure value to compare contributing factors."
                    status = issue
                    limitations.append(issue)
                    answer = issue
                else:
                    answer, factors, verified, impact, impact_text = explanation
                    status = "The arithmetic factors are verified. Underlying causes remain unconfirmed. This comparison establishes neither causal effects nor adjusted associations."
                    recommendations.append(("Compare like-for-like records",
                                            f"Review {measure} within comparable {heading} subgroups and periods, using the same units and eligibility rules."))
                    if measure == aliases.get("salary"):
                        fields = {normalized(column) for column in inputs.frame}
                        missing = [name for name, names in {
                            "job grade": {"job grade", "grade", "pay grade", "job level"},
                            "experience or seniority": {"experience", "experience years", "years experience",
                                                        "years of experience", "seniority", "tenure", "hire date"},
                            "employment type": {"employment type", "contract type", "employee type", "worker type"},
                        }.items() if fields.isdisjoint(names)]
                        if missing:
                            missing_context = "Missing context for comparable salary analysis: " + ", ".join(missing) + "."
                            limitations.append(missing_context)
                            status += " " + missing_context
                            recommendations.append(("Collect comparable workforce details",
                                                    "Add " + ", ".join(missing) + " before interpreting salary differences."))
            elif primary[2]:
                biggest = max(primary[2], key=lambda item: item[1])
                impact = ((f"{biggest[0]} share of plotted total", biggest[1], "percent"),)
                impact_text = "The share measures concentration within the plotted groups and eligible records."
            elif not request.comparison and len(known) >= 2:
                low, high = min(known, key=lambda item: item.value), max(known, key=lambda item: item.value)
                unit = "percentage points" if spec.percent else "number"
                impact = ((f"{label} spread", high.value - low.value, unit),)
                impact_text = (f"The measured spread is the difference between the highest and lowest available "
                               f"{label.lower()} across the selected {heading} values.")
        else:
            value = known[0].value
            display = percentage(value) if spec.percent else number(value)
            answer = f"{label}: {display}."
            if known[0].loss is not None:
                answer = f"Profit: {display}. Loss: {number(known[0].loss)}."
                metrics = [("Profit", value), ("Loss", known[0].loss)]
            elif spec.percent:
                metrics = [(label, display)]
            impact = tuple((name, value if isinstance(metric, str) else metric, "percent" if spec.percent else "number")
                           for name, metric in metrics)
            impact_text = "This result is measured across eligible source records in the active dataset version."
            if numeric:
                observed = evaluate(FormulaInputs(eligible, inputs.mapping), Recipe(f"Distribution of {measure}", "observations", measure))
                observed = replace(observed, evidence=result.evidence.rename(columns={"Status": "Analysis status"}))
                values = [point[1] for point in observed.points]
                finding = f"{measure} ranges from {number(min(values))} to {number(max(values))} in the calculation scope."
                diagnostics.append((observed, finding, ()))

    if not recommendations:
        recommendations.append(("Choose a comparable baseline",
                                f"Use the same definition and scope for {label.lower()} when comparing another period, group or approved target."))
    if spec.key == "distinct" and spec.columns == (aliases.get("employees"),) and spec.category:
        answer = answer.replace(f"Distinct {measure}", "Distinct employees", 1)
    if result.excluded or result.unknown_dates:
        recommendations.append(("Review input coverage",
                                f"Validate missing or unusable values in {', '.join(plan.roadmap.columns) or 'the source records'} before generalizing the findings."))
    limitations.append("Results describe recorded values and do not establish underlying causal effects.")
    return Insight(plan, answer, result.evidence, tuple(metrics), tuple(diagnostics), factors, verified,
                   status, impact, impact_text, tuple(recommendations), tuple(limitations),
                   tuple(asdict(bucket) for bucket in (ranked if request.direction else result.buckets)))


def grouped_factors(raw, inputs, eligible, evaluation_plan, spec):
    group_inputs = FormulaInputs(eligible, inputs.mapping)
    means = analyze(raw, group_inputs, evaluation_plan, replace(spec, key="mean")).buckets
    counts = analyze(raw, group_inputs, evaluation_plan, replace(spec, key="rows", columns=())).buckets
    return means, counts


def eval_totals(inputs, eligible, measure, aliases):
    context = FormulaInputs(eligible, inputs.mapping)
    metrics = []
    if additive(measure, aliases):
        total = evaluate(context, Recipe(f"Total {measure}", "sum", measure)).value
        metrics.append((f"Total {measure}", total))
    identity = aliases.get("employees")
    if identity in eligible and eligible[identity].str.strip().ne("").all() and eligible[identity].str.strip().is_unique:
        metrics.append(("Employees", len(eligible)))
    else:
        metrics.append(("Usable records", len(eligible)))
    metrics.append((f"Average {measure}", evaluate(context, Recipe(f"Average {measure}", "mean", measure)).value))
    return tuple(metrics)
