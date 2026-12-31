"""Interpret Business Insights objectives before dispatching revision-bound calculations."""

import ast
from dataclasses import dataclass, field, replace
import re

from metricverity.analysis_questions import AnalysisRequest, parse_analysis, valid_day
from metricverity.business_plan import (CALL, FILTER_LITERAL, FILTER_OPERATOR, QUOTED, BusinessPlan, bind,
                                       filter_clauses, filter_value)
from metricverity.disk_analysis import NUMERIC_CONDITIONS, comparison_predicate
from metricverity.formula_custom import parse_expression
from metricverity.objectives import FieldClarification, FieldResolutionError, quote_column


OPERATIONS = {
    "record count": "record count", "count records": "record count", "count rows": "record count",
    "count populated": "populated count", "count nonblank": "populated count",
    "distinct count": "distinct count", "count distinct": "distinct count",
    "sum": "total", "total": "total", "average": "average", "mean": "average",
    "min": "minimum", "minimum": "minimum", "max": "maximum", "maximum": "maximum",
    "count": "populated count",
}
INTRO = r"(?:(?:what (?:is|are)|show(?: me)?|calculate|compute|find|give me)\s+(?:the\s+)?)?"
VERBS = "|".join(sorted(OPERATIONS, key=len, reverse=True))
BASIC = re.compile(rf"^{INTRO}({VERBS})(?:\s+(?:of\s+)?(.*))?$", re.I)
START = re.compile(
    rf"^{INTRO}(?:{VERBS}|how many|compare|which|rank|top|bottom|share|percentage|ratio|"
    r"distribution|median|percentile|variance|standard deviation|trend|forecast|correlation|relationship|"
    r"explain|why|impact|contribution|contributors|divide|using|use)\b", re.I,
)
UNSUPPORTED = (
    ("relationship", r"\b(?:correlation|correlate|relationship|regression|association)\b"),
    ("statistics", r"\b(?:median|percentile|variance|standard deviation|mode)\b"),
    ("distribution", r"\b(?:distribution|histogram|distributed)\b"),
    ("contributor analysis", r"\b(?:contributors?|contributing factors|drivers?)\b"),
    ("root cause", r"\b(?:why|explain|root causes?)\b"),
    ("business impact", r"\b(?:impact|effect)\b"),
    ("time analysis", r"\b(?:trend|forecast|daily|monthly|quarterly|annual|yearly|over time|"
     r"growth|periods?)\b"),
    ("ranking", r"\b(?:top|bottom|ranking|rank|highest|lowest)\b"),
    ("ratio", r"\b(?:ratio|per)\b"),
    ("share", r"\b(?:share|percentage|percent|contribution)\b"),
    ("comparison", r"\b(?:compare|versus|vs\.?|difference|between)\b"),
    ("derived metric", r"\b(?:derived|weighted|calculate|compute)\b"),
)


@dataclass(frozen=True)
class Objective:
    identifier: int
    text: str
    intent: str
    status: str
    handler: str = field(default="", compare=False)
    issue: str = ""
    business: BusinessPlan | None = None
    request: AnalysisRequest | None = None
    fields: tuple[str, ...] = ()
    groups: tuple[str, ...] = ()
    bindings: tuple[tuple[str, str], ...] = ()
    dependencies: tuple[int, ...] = ()
    measure_set: tuple[int, int] | None = None
    operands: tuple[str, ...] = ()
    numerator: str = ""
    denominator: str = ""
    date_field: str = ""
    filters: tuple[tuple[str, str, str], ...] = ()
    filter_scope: str = ""
    operations: tuple[str, ...] = ()
    expression: str = ""
    clarification: FieldClarification | None = None
    requirements: tuple[tuple[str, str], ...] = ()
    field_resolutions: tuple[tuple[str, str, str], ...] = field(default=(), compare=False)
    legacy: object = field(default=None, compare=False)


@dataclass(frozen=True)
class QuestionPlan:
    question: str
    scope: tuple | None
    objectives: tuple[Objective, ...]

    @property
    def executable(self):
        return bool(self.objectives) and all(
            item.status == "executable" and (
                item.handler == "business" and item.business is not None or
                item.handler == "legacy" and item.legacy is not None
            )
            for item in self.objectives
        )

    def explanation(self):
        if len(self.objectives) == 1:
            return self.objectives[0].issue
        return "\n".join(
            f"{item.identifier}. {item.text} — {item.issue or 'Validated. Execution paused until all objectives are ready.'}"
            for item in self.objectives
        )


def mask(text):
    """Hide quoted identifiers and parenthesized expressions without changing offsets."""
    return re.sub(rf'{FILTER_LITERAL}|\((?:{QUOTED}|[^()"]|\([^()]*\))*\)',
                  lambda match: "\x01" * len(match[0]), text)


def split_words(text, pattern):
    parts = []
    last = 0
    for match in re.finditer(pattern, mask(text), re.I):
        parts.append(text[last:match.start()].strip())
        last = match.end()
    return (*parts, text[last:].strip())


def qualifiers(text):
    visible = mask(text)
    where = re.search(r"\s+where\b", visible, re.I)
    natural = next((match for match in re.finditer(r"\s+(?:for|with)\s+", visible, re.I)
                    if (not where or match.start() < where.start()) and
                    (BASIC.fullmatch(text[:match.start()]) or CALL.match(text) or
                     aggregate_paraphrase(text[:match.start()])) and
                    not (re.search(r"\b\w+ed$", text[:match.start()], re.I) and
                         re.fullmatch(r"[a-z]+ing", text[match.end():].strip())) and
                    not re.match(r"each\s", text[match.end():], re.I)), None)
    restriction = natural or where
    end = restriction.start() if restriction else len(text)
    filters = text[restriction.start():].strip() if restriction else ""
    group = re.search(r"\s+(?:grouped\s+by|by|for\s+each)\s+", visible[:end], re.I)
    if group:
        return text[:group.start()].strip(), text[group.end():end].strip(), filters
    return text[:end].strip(), "", filters


def explicit_filters(restriction, resolver, distinct_values):
    """Translate bounded natural restrictions to the existing exact WHERE grammar."""
    if not restriction:
        return ""
    mode, _, body = restriction.partition(" ")
    if not body.strip():
        raise ValueError("Specify the filter field and value after WHERE, FOR or WITH.")
    body = body.strip()
    syntax = re.sub(FILTER_LITERAL, "", body)
    if re.search(r"\s+(?:grouped\s+by|by|where|for|with)\s+", syntax, re.I):
        raise ValueError("Place grouping before WHERE, and combine conditions in one WHERE clause.")
    if mode.casefold() == "where":
        return " where " + body

    predicates = []
    for clause in filter_clauses(body):
        if FILTER_OPERATOR.fullmatch(clause):
            predicates.append(clause)
            continue
        visible = re.sub(FILTER_LITERAL, lambda match: "\x01" * len(match[0]), clause)
        splits = [(clause[:match.start()], clause[match.end():]) for match in re.finditer(r"\s+", visible)
                  if clause[:match.start()].startswith('"') and clause[:match.start()].endswith('"') or
                  resolver.candidates(clause[:match.start()])]
        if len(splits) != 1:
            raise ValueError(f'Cannot resolve the restriction "{clause}". Use WHERE "field" = "stored value".')
        term, raw_value = splits[0]
        column = resolver.require(term)
        value = filter_value(raw_value)
        if not re.fullmatch(FILTER_LITERAL, raw_value) and distinct_values:
            try:
                observed = distinct_values(column)
            except ValueError as error:
                raise ValueError(f'{error} Use WHERE to specify the exact value for {quote_column(column)}.') from error
            matches = {candidate for candidate in (value, clause) if candidate in observed}
            if len(matches) > 1:
                raise ValueError(f'Ambiguous filter value for {quote_column(column)}. '
                                 f'Use WHERE with one exact stored value: {", ".join(map(quote_column, sorted(matches)))}.')
            if matches:
                value = matches.pop()
        predicates.append(f"{quote_column(column)} = {quote_column(value)}")
    return " where " + " and ".join(predicates)


# Separators are interpreted outside literals and aggregate parentheses.
COORDINATOR = re.compile(r",\s*(?:(?:and(?:\s+(?:then|also))?|then|also|plus|as well as)\s+)?|"
                         r"\s+(?:and(?:\s+(?:then|also))?|then|also|plus|as well as)\s+", re.I)
SEPARATOR = re.compile(r";|\n|[?!](?=\s|$)|\.(?=\s)", re.I)
FILTER_TERM = re.compile(rf"(?:{QUOTED}|[\w ]+?)\s*"
                         r"(?:[<>=!]|\b(?:is(?: not)?|equals|greater than|less than|at least|at most)\s+)",
                         re.I)


def starts_objective(text):
    return bool(START.match(text) or CALL.match(text) or aggregate_paraphrase(qualifiers(text)[0]))


def explicit_segments(text):
    last = 0
    for match in SEPARATOR.finditer(mask(text)):
        tail = text[match.end():].lstrip()
        if match[0] == "." and not starts_objective(tail):
            continue
        segment = text[last:match.start()].strip()
        if segment:
            yield segment
        last = match.end()
    tail = text[last:].strip()
    if tail:
        yield tail


def coordinated_clauses(segment, resolver):
    main, _, conditions = qualifiers(segment)
    simple = BASIC.fullmatch(main)
    if not conditions and simple and simple[2] and resolver.candidates(simple[2].strip()):
        return (segment,)
    if re.match(rf"^{INTRO}(?:compare|ratio|share|percentage|contribution|why|explain)\b", segment, re.I):
        return (segment,)
    clauses = []
    last = 0
    for match in COORDINATOR.finditer(mask(segment)):
        tail = segment[match.end():]
        if not starts_objective(tail):
            continue
        prefix = segment[last:match.start()].strip()
        _, group, filters = qualifiers(prefix)
        if filters and FILTER_TERM.match(tail):
            continue
        if group and not filters:
            trailing_group = qualifiers(tail)[0]
            aggregate = BASIC.fullmatch(trailing_group)
            group_fields = resolver.candidates(trailing_group)
            if aggregate and group_fields and not (resolver.candidates(aggregate[2] or "") - group_fields):
                continue
        clauses.append(prefix)
        last = match.end()
    return (*clauses, segment[last:].strip())


def decompose(question, resolver):
    text = question.strip().rstrip("?.")
    explicit = tuple(explicit_segments(text)) or ("",)
    parts = []
    for sequence, segment in enumerate(explicit, 1):
        segment = re.sub(r"^(?:and(?:\s+also)?|also|then|plus|as well as)\s+", "", segment, flags=re.I) if sequence > 1 else segment
        if not segment:
            parts.append(("", "", "", None, ""))
            continue
        current = coordinated_clauses(segment, resolver)
        scoped = [qualifiers(part) for part in current]
        # A trailing qualifier in a coordinated list applies to the list unless already scoped.
        group = scoped[-1][1] if len(current) > 1 and not any(item[1] for item in scoped[:-1]) else ""
        filters = scoped[-1][2] if len(current) > 1 and not any(item[2] for item in scoped[:-1]) else ""
        for position, (part, (base, own_group, own_filters)) in enumerate(zip(current, scoped, strict=True), 1):
            filter_scope = "shared" if filters else "objective" if own_filters else ""
            match = BASIC.fullmatch(base)
            measures = split_words(match[2], r"\s+and\s+|,\s*(?:and\s+)?") if match and match[2] else ()
            # Whole physical/role names containing 'and' remain available.
            if len(measures) > 1 and not resolver.candidates(match[2]):
                measure_set = (sequence, position)
                parts.extend((f"{match[1]} {measure}", own_group or group, own_filters or filters, measure_set, "shared" if own_filters or filters else "")
                             for measure in measures)
            elif group and not own_group or filters and not own_filters:
                parts.append((base, own_group or group, own_filters or filters, None, filter_scope))
            else:
                parts.append((part, "", "", None, filter_scope))
    return tuple(parts)


def recognized(text):
    visible = mask(text)
    parts = re.split(f"({QUOTED})", text)
    prose = "".join(part if index % 2 else part.casefold() for index, part in enumerate(parts))
    request = parse_analysis(prose.strip())
    if request and (request.grain or request.periods):
        return "time analysis", request
    for intent, pattern in UNSUPPORTED:
        if re.search(pattern, visible, re.I):
            return intent, request
    return "unrecognized", request


def issue_status(message):
    lowered = message.casefold()
    if "ambiguous" in lowered or "specify the identifier" in lowered or "specify the status field" in lowered:
        return "ambiguous"
    if any(word in lowered for word in ("no column", "missing column", "required input", "field is needed")):
        return "missing"
    return "invalid"


def build_plan(question, resolver, *, scope=None, role="", previous=None, distinct_values=None, legacy=None):
    objectives = []
    parts = decompose(question, resolver)
    for identifier, (text, group, filters, measure_set, filter_scope) in enumerate(parts, 1):
        if identifier > 1 and re.match(r"^(?:use|using|divide|compare)\b", text, re.I) and re.search(
            r"\b(?:that|previous|prior|those|these|it)\b", mask(text), re.I
        ):
            objectives.append(Objective(identifier, text, "dependent calculation", "unsupported",
                                        issue="Execution of an objective using a previous objective's output is unsupported.",
                                        dependencies=(identifier - 1,)))
        else:
            resolver.resolutions.clear()
            objective = bind_objective(identifier, text, group, filters, resolver, role,
                                       previous, distinct_values, legacy if len(parts) == 1 else None)
            objectives.append(validate_objective(replace(objective, measure_set=measure_set, filter_scope=filter_scope), resolver))
    return QuestionPlan(question, scope, tuple(objectives))


def validate_objective(objective, resolver):
    """Check the selected handler's physical inputs before dispatch."""
    if objective.status != "executable":
        return objective

    plan = objective.business
    legacy = objective.legacy
    requirements = []
    operations = ()
    if objective.handler == "business" and plan:
        operations = tuple(operation for operation, _ in plan.terms)
        if not operations:
            operations = ("STATUS_COUNT" if plan.classified_entities and not plan.percent else "STATUS_SHARE",)
        requirements.extend((column, "numeric" if operation in {"SUM", "AVG", "MIN", "MAX"} else "source")
                            for operation, column in plan.terms)
        if not plan.terms:
            requirements.extend((column, "source") for column in plan.columns[:2])
        requirements.extend((column, "category") for column in plan.groups)
        requirements.extend((column, "numeric" if operator in NUMERIC_CONDITIONS else "source")
                            for column, operator, _ in plan.conditions)
    elif objective.handler == "legacy" and legacy:
        spec = legacy.spec
        if spec:
            operations = (spec.key,)
            requirements.extend((column, "source" if spec.key in {"rows", "count", "distinct"} else "numeric")
                                for column in spec.columns)
            if spec.category:
                requirements.append((spec.category, "category"))
            if spec.date_column:
                requirements.append((spec.date_column, "date"))
                objective = replace(objective, date_field=spec.date_column)
        else:
            operations = ("distribution",)
            requirements.extend((column, "numeric") for column in objective.fields)
    else:
        return replace(objective, status="unsupported", issue="No calculation handler is available.")

    resolutions = tuple(dict.fromkeys(entry for entry in resolver.resolutions if entry[1] in objective.fields))
    traced = {column for _, column, _ in resolutions}
    resolutions += tuple((column, column, "handler") for column in objective.fields if column not in traced)
    # The equivalent shared and legacy representations use the same public operation names.
    if plan and objective.handler == "legacy":
        operations = tuple(operation for operation, _ in plan.terms) or operations
    objective = replace(objective, operations=operations, requirements=tuple(dict.fromkeys(requirements)),
                        field_resolutions=resolutions)
    schema = set(resolver.columns)
    missing = (set(objective.fields) | {column for column, _ in requirements}) - schema
    if missing:
        return replace(objective, status="missing", issue="Required field missing from this revision: "
                       + ", ".join(map(quote_column, sorted(missing))) + ".")
    if objective.handler == "business" and not {column for column, _ in requirements} <= set(plan.columns):
        return replace(objective, status="invalid", issue="The calculation projection does not include every required field.")
    try:
        if objective.handler == "business":
            for _, operator, value in plan.conditions:
                comparison_predicate(operator, value)
        for column, kind in objective.requirements:
            if kind == "numeric":
                _, issue = resolver.resolve(quote_column(column), numeric=True)
                if issue:
                    return replace(objective, status="invalid", issue=issue)
            elif kind == "date" and resolver.date_columns and not resolver.date_columns((column,)):
                return replace(objective, status="invalid", issue=f"{quote_column(column)} has no usable ISO dates.")
    except ValueError as error:
        return replace(objective, status="invalid", issue=str(error))
    return objective


def objective_metadata(item):
    """Serialize validated inputs without exposing internal executor payloads."""
    return {"id": item.identifier, "text": item.text, "intent": item.intent, "operations": item.operations,
            "status": item.status, "execution_handler": item.handler, "fields": item.fields, "groups": item.groups,
            "filters": item.filters, "filter_scope": item.filter_scope, "bindings": item.bindings,
            "requirements": item.requirements, "field_resolutions": item.field_resolutions}


def aggregate_paraphrase(text):
    """Recognize equivalent operation phrasing after existing objective splitting."""
    match = re.fullmatch(rf"{INTRO}(add up|take the (?:mean|average)|find the (?:smallest|largest) value of) (.+)",
                         text, re.I)
    if match:
        phrase, field = match.groups()
        operation = {
            "add up": "total", "take the mean": "average", "take the average": "average",
            "find the smallest value of": "minimum", "find the largest value of": "maximum",
        }[phrase.casefold()]
        return operation, field
    match = re.fullmatch(r"what (?:do|does) (.+) add up to", text, re.I)
    return ("total", match[1]) if match else None


def bind_objective(identifier, text, shared_group, shared_filters, resolver, role, previous, distinct_values, legacy):
    base, group, filters = qualifiers(text)
    group = group or shared_group
    filters = filters or shared_filters
    full = base + (f" by {group}" if group else "") + (f" {filters}" if filters else "")
    objective = Objective(identifier, full, "unrecognized", "invalid")
    if not base:
        return replace(objective, issue="Specify an analytical objective.")
    group_terms = split_words(group, r"\s+and\s+|,\s*(?:and\s+)?") if group else ()
    if len(group_terms) > 1 and resolver.resolve(group)[0]:
        group_terms = (group,)
    basic = BASIC.fullmatch(base)
    paraphrase = aggregate_paraphrase(base) if not basic else None
    row_count = bool(re.fullmatch(r"how many (?:rows|records)(?: are there)?", base, re.I))
    formula = bool(CALL.match(base) or base.startswith("(") and CALL.search(base))
    intent, request = recognized(base if filters else full)
    explicit_comparison = not (request and request.periods) and bool(
        re.search(r"\s+(?:versus|vs\.?)\s+", mask(base), re.I))
    if basic and not explicit_comparison or row_count:
        intent = "record count" if row_count else OPERATIONS[basic[1].casefold()]
    if paraphrase:
        intent = paraphrase[0]
    if explicit_comparison:
        intent = "comparison"
    if formula and not explicit_comparison:
        intent = "derived metric" if re.search(r"[+*/-]", mask(base)) else "aggregation"
    operands = ()
    if intent in {"ratio", "comparison"}:
        body = re.sub(rf"^{INTRO}(?:compare|ratio of)\s+", "", full, flags=re.I)
        delimiter = r"\s+(?:to|over|divided by)\s+" if intent == "ratio" else r"\s+(?:versus|vs\.?|and)\s+"
        operands = split_words(body, delimiter)
    objective = replace(objective, intent=intent, request=request, operands=operands if len(operands) > 1 else ())
    if intent == "ratio" and len(operands) == 2:
        objective = replace(objective, numerator=operands[0], denominator=operands[1])
    if request and request.limit is not None and request.limit <= 0:
        return replace(objective, issue="A ranking limit must be positive.")
    if re.search(r"\s+(?:and then|then)\s+", mask(base), re.I):
        return replace(objective, status="unsupported", issue="Sequential dependencies cannot execute in Business Insights.")
    if explicit_comparison and objective.operands:
        try:
            objective = bind_requirements(objective, resolver)
        except ValueError as error:
            return replace(objective, status=issue_status(str(error)), issue=str(error))
        return replace(objective, status="unsupported", issue="Execution of these comparison operands is currently unsupported.")
    if re.search(r"\b(?:or|having)\b|[()]", re.sub(FILTER_LITERAL, "", filters), re.I):
        return replace(objective, status="unsupported",
                       issue="OR, HAVING and nested filters cannot execute in Business Insights.")
    try:
        # Keep existing specialized restricted questions only when they supply a real predicate.
        if filters.casefold().startswith("for ") and not shared_filters and not group:
            try:
                specialized = bind(full, resolver.columns, resolver.mapping, previous=previous,
                                   distinct_values=distinct_values, scope=role, resolver=resolver)
            except ValueError:
                specialized = None
            if specialized and (specialized.conditions or specialized.values_filter):
                return executable_business(objective, specialized, resolver)
        restriction = explicit_filters(filters, resolver, distinct_values)
        filter_base = base + (f" by {group}" if group else "")
        candidate = filter_base + restriction
        if legacy and not filters:
            special_rank = bool(re.match(r"which .+? (?:has|have|generates|records) (?:the )?(?:highest|lowest) average ", full, re.I))
            existing = bind(full, resolver.columns, resolver.mapping, generic=special_rank, previous=previous,
                            distinct_values=distinct_values, scope=role, resolver=resolver)
            if existing:
                return executable_business(objective, existing, resolver)
        groups = tuple(resolver.require(term) for term in group_terms) if len(group_terms) > 1 else ()
        if len(set(groups)) != len(groups):
            raise ValueError("Choose different grouping columns.")
        # Normalize distribution-free basic synonyms to existing handlers.
        if paraphrase:
            operation, field = paraphrase
            candidate = f"{operation} {field}" + candidate[len(base):]
        if basic and basic[1].casefold() in {"count populated", "count nonblank", "distinct count", "record count", "min", "max"}:
            verb = {"populated count": "count", "distinct count": "count distinct", "record count": "count records",
                    "minimum": "minimum", "maximum": "maximum"}[intent]
            candidate = re.sub(re.escape(base), lambda _: verb + (f" {basic[2]}" if basic[2] else ""), candidate, count=1)
        if groups:
            if not (basic or row_count or paraphrase) or formula:
                return replace(objective, groups=groups, status="unsupported",
                               issue="Multiple grouping fields currently execute only for basic aggregations.")
            candidate = qualifiers(candidate)[0]
            candidate += f" by {quote_column(groups[0])}" + restriction
        # The original single-objective DataFrame route retains its existing specialized diagnostics.
        bound = None
        if legacy and not filters and not groups and not shared_group and candidate == full:
            bound = legacy(candidate)

        try:
            plan = bind(candidate, resolver.columns, resolver.mapping, generic=True, previous=previous,
                        distinct_values=distinct_values, scope=role, resolver=resolver)
        except ValueError:
            if not bound or bound.roadmap.issue:
                raise
            plan = None
        if bound and not bound.roadmap.issue:
            if plan and (plan.groups == ((bound.spec.category,) if bound.spec and bound.spec.category else ())
                         and set(plan.columns) == set(bound.roadmap.columns)):
                return replace(executable_business(objective, plan, resolver), handler="legacy", legacy=bound)
            return replace(objective, handler="legacy", status="executable", fields=bound.roadmap.columns,
                           groups=(bound.spec.category,) if bound.spec and bound.spec.category else (),
                           request=bound.request.analysis if bound.request else request,
                           bindings=resolver.bindings(bound.roadmap.columns), legacy=bound)
        if plan:
            if filters and not plan.conditions:
                return replace(objective, status="invalid", issue="The requested restriction did not bind to a filter.")
            if groups:
                if not plan.group or plan.highest or plan.share:
                    return replace(objective, groups=groups, status="unsupported",
                                   issue="This operation does not support several grouping fields.")
                plan = replace(plan, extra_groups=groups[1:], columns=tuple(dict.fromkeys((*plan.columns, *groups[1:]))))
            return executable_business(objective, plan, resolver)
        if bound and bound.roadmap.issue and intent != "unrecognized":
            message = bound.roadmap.issue
            if "unsupported" not in message.casefold():
                return replace(objective, status=issue_status(message), issue=message)
    except FieldResolutionError as error:
        return replace(objective, status=issue_status(str(error)), issue=str(error), clarification=error.clarification)
    except ValueError as error:
        return replace(objective, status=issue_status(str(error)), issue=str(error))
    if intent != "unrecognized":
        try:
            objective = bind_requirements(objective, resolver)
        except ValueError as error:
            return replace(objective, status=issue_status(str(error)), issue=str(error))
        return replace(objective, status="unsupported",
                       issue=f"{intent.capitalize()} was interpreted. Execution is currently unsupported on the selected route.")
    return replace(objective, issue="The analytical operation or scope is unclear or unsupported.")

def bind_requirements(objective, resolver):
    """Validate known field slots even when calculation dispatch is unavailable."""
    request = objective.request
    groups = objective.groups
    date = ""
    terms = list(objective.operands)
    if request and objective.intent in {"ranking", "time analysis"}:
        terms.append(request.measure)
        if request.category:
            groups = tuple(resolver.require(field) for field in split_words(request.category, r"\s+and\s+|,\s*"))
        if request.date_column or request.grain or request.start:
            mapped = resolver.candidates("Transaction date")
            if request.date_column or mapped:
                date = resolver.require(request.date_column or "Transaction date")
            if resolver.date_columns and (not date or not resolver.date_columns((date,))):
                choices = sorted(resolver.date_columns(resolver.columns))
                if not date and len(choices) == 1:
                    date = choices[0]
                elif date:
                    raise ValueError(f"{quote_column(date)} has no usable ISO dates. Compatible date fields: "
                                     f"{', '.join(map(quote_column, choices)) or 'none'}.")
                elif choices:
                    raise ValueError(f"Ambiguous date field. Choose one of {', '.join(map(quote_column, choices))}.")
                else:
                    raise ValueError("Required input: an ISO date column.")
        if request.start and (not valid_day(request.start) or not valid_day(request.end) or request.start > request.end):
            raise ValueError("Use a valid date range with the start date on or before the end date.")
    if objective.intent in {"statistics", "distribution", "relationship"}:
        match = re.fullmatch(rf"{INTRO}(?:median|variance|standard deviation|distribution|correlation|regression)"
                             r"\s+(?:(?:of|between)\s+)?(.+)", objective.text, re.I)
        if match:
            terms.extend(split_words(match[1], r"\s+(?:and|versus)\s+"))
    fields = []
    for term in terms:
        basic = BASIC.fullmatch(term)
        if basic and not basic[2]:
            continue
        fields.append(resolver.require(basic[2] if basic else term,
                                       numeric=not basic or OPERATIONS[basic[1].casefold()] not in
                                       {"populated count", "distinct count", "record count"}))
    fields = tuple(dict.fromkeys((*fields, *groups, *((date,) if date else ()))))
    return replace(objective, fields=fields, groups=groups, date_field=date, bindings=resolver.bindings(fields))


def executable_business(objective, plan, resolver):
    intent = objective.intent
    if intent == "unrecognized":
        intent = "aggregation" if plan.terms else "share"
    if plan.arithmetic and "/" in plan.arithmetic:
        tree = parse_expression(plan.arithmetic).tree
        if isinstance(tree, ast.BinOp) and isinstance(tree.op, ast.Div):
            objective = replace(objective, numerator=ast.unparse(tree.left), denominator=ast.unparse(tree.right))
    return replace(objective, intent=intent, handler="business", status="executable", business=plan,
                   fields=plan.columns, groups=plan.groups, filters=plan.conditions,
                   expression=plan.arithmetic, bindings=resolver.bindings(plan.columns))
