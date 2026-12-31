"""Bind business questions to constrained aggregate arithmetic over a selected revision."""

from collections import Counter
from dataclasses import dataclass, replace
from decimal import Decimal, DecimalException, DivisionByZero, localcontext
from itertools import groupby
import re

from metricverity.disk_analysis import comparison_predicate
from metricverity.formula_custom import evaluate, parse_expression
from metricverity.formulas import ScalarReduction, numeric_input
from metricverity.impact import sum_precision
from metricverity.objectives import ColumnResolver, normalized, quote_column


QUOTED = r'"(?:[^"]|"")*"'
CALL = re.compile(rf'\b(SUM|AVG|MIN|MAX|COUNT|COUNT_DISTINCT)\s*\(\s*({QUOTED}|[^()"]+?)\s*\)', re.I)
FILTER_LITERAL = rf"{QUOTED}|(?<!\w)'(?:[^']|'')*'(?!\w)"
WHERE = re.compile(rf'{FILTER_LITERAL}|(\s+where\s+)', re.I)
FILTER_OPERATOR = re.compile(
    rf'({QUOTED}|.+?)(?:\s*(>=|<=|!=|=|>|<)\s*|'
    r'\s+(is not|is|equals|greater than|less than|at least|at most)\s+)(.+)', re.I,
)


def filter_value(value):
    value = value.strip()
    if re.fullmatch(FILTER_LITERAL, value):
        return value[1:-1].replace(value[0] * 2, value[0])
    if not value or value.startswith(('"', "'")) or '"' in value:
        raise ValueError("Specify a complete filter value. Quote values that contain punctuation or spaces.")
    return value


def filter_clauses(text):
    masked = re.sub(FILTER_LITERAL, lambda match: "\x01" * len(match[0]), text)
    start = 0
    for match in re.finditer(r"\s+and\s+", masked, re.I):
        yield text[start:match.start()].strip()
        start = match.end()
    yield text[start:].strip()


COUNT_OPS = {"COUNT", "COUNT_DISTINCT"}
SCALAR_OPERATIONS = {"SUM": "sum", "AVG": "mean", "MIN": "min", "MAX": "max",
                     "COUNT": "count", "COUNT_DISTINCT": "distinct", "ROWS": "count"}


@dataclass(frozen=True)
class BusinessPlan:
    label: str
    formula: str
    terms: tuple
    columns: tuple
    group: str = ""
    highest: bool = False
    percent: bool = False
    note: str = ""
    arithmetic: str = ""
    values_filter: tuple = ()
    lowest: bool = False
    share: bool = False
    conditions: tuple = ()
    above_average: bool = False
    classified_entities: bool = False
    scope: str = ""
    extra_groups: tuple[str, ...] = ()

    @property
    def groups(self):
        return (self.group, *self.extra_groups) if self.group else ()


def suggested_plans(columns, mapping, sample):
    """Offer only operations the shared executor can bind to the observed schema."""
    usable = [column for column in columns if '"' not in column]
    sample = [dict(zip(columns, row)) for row in sample]
    if not usable:
        return ("How many records are there?",)
    populated = {column: [row[column] for row in sample if row[column].strip()] for column in usable}
    identifiers = [column for column in usable if re.search(r"\b(?:id|identifier|code)\b", normalized(column))]
    preferred = dict.fromkeys((*mapping.values(), *usable))
    numeric = [column for column in preferred if column in populated and column not in identifiers
               and populated[column] and all(numeric_input(value)[0] is not None for value in populated[column])]
    groups = [column for column in usable if column not in numeric and column not in identifiers
              and 1 < len(set(populated[column])) <= 25]
    questions = [f'What is the total "{column}"?' for column in numeric[:2]]
    if numeric:
        questions.append(f'What is the average "{numeric[0]}"?')
        if groups:
            questions.append(f'Which "{groups[0]}" has the highest average "{numeric[0]}"?')
    if identifiers:
        questions.append(f'How many distinct values are in "{identifiers[0]}"?')
    if groups:
        questions.append(f'Count records by "{groups[0]}"')
    return tuple(question for question in (*questions, "How many records are there?")
                 if bind(question, columns, mapping, generic=True))


def grouped_comparison(plan, points, count):
    from metricverity.formatting import number, percentage, percentage_points

    if not plan.group or plan.extra_groups or plan.highest or not 1 < count == len(points):
        return ""
    if any(len(values) != 1 or values[0] is None for _, values in points):
        return ""
    low, high = min(points, key=lambda item: item[1][0]), max(points, key=lambda item: item[1][0])
    display = percentage if plan.percent else number
    gap = (percentage_points if plan.percent else number)(high[1][0] - low[1][0])
    return f"{plan.label} spans {display(low[1][0])} ({low[0]}) to {display(high[1][0])} ({high[0]}), a difference of {gap}."


STATUS_SYNONYMS = (
    {"active", "employed", "current", "working"},
    {"exit", "exited", "left", "departed", "separated", "terminated", "have exited", "have left"},
    {"inactive", "not active"},
    {"return", "returned", "returns"},
    {"sale", "sales", "sold"},
)


def entity_fields(entity, columns, aliases):
    name = normalized(entity)
    names = {name, name.removesuffix("s"), name.removesuffix("es")}
    identifiers = {f"{word} {suffix}" for word in names for suffix in ("id", "identifier", "number", "code")}
    confirmed = {column for role, column in aliases.items()
                 if column in columns and normalized(role) in names | identifiers}
    matches = confirmed or {column for column in columns if normalized(column) in identifiers}
    if len(matches) != 1:
        raise ValueError(f"Specify the identifier column for {entity}; found {', '.join(sorted(matches)) or 'no matching field'}.")
    status_roles = {f"{word} {suffix}" for word in names for suffix in ("status", "state", "type")}
    if names & {"employee", "staff"}:
        status_roles.add("employment status")
    statuses = {column for role, column in aliases.items()
                if column in columns and normalized(role) in status_roles}
    statuses = statuses or {column for column in columns if normalized(column) in status_roles}
    statuses = statuses or {column for column in columns if normalized(column) in {"status", "active", "type"}}
    return matches.pop(), tuple(sorted(statuses))


def observed_status(term, choices, column):
    name = normalized(term.strip('"'))
    exact = [value for value in choices if normalized(value) == name]
    equivalents = next((words for words in STATUS_SYNONYMS if name in words), {name})
    if normalized(column) == "active" and name in {"active", "inactive", "not active"}:
        equivalents = {"yes", "true", "1"} if name == "active" else {"no", "false", "0"}
    matched = exact or [value for value in choices if normalized(value) in equivalents]
    if len(matched) != 1:
        detail = ", ".join(matched or [value for value in choices if value.strip()][:8]) or "none"
        raise ValueError(f'Specify an exact value for "{column}". Matching or observed values: {detail}.')
    return matched[0]


def natural_entity_plan(text, columns, aliases, resolver, distinct_values):
    field = resolver.require
    explicit_count = re.fullmatch(r'how many (?:distinct|unique) values are (?:there )?in (.+)', text)
    if explicit_count:
        identifier = field(explicit_count[1])
        return BusinessPlan(f"Distinct {identifier} count", f'COUNT_DISTINCT("{identifier}")',
                            (("COUNT_DISTINCT", identifier),), (identifier,),
                            note="Counts distinct nonblank values across the selected revision.")
    count = re.fullmatch(r"(?:how many|count) (?:(unique|distinct) )?(.+?)(?: are there)?", text)
    percent = re.fullmatch(r"(?:what )?(?:percentage|percent|share) of (.+)", text)
    salary_shape = re.fullmatch(r"(compare )?(total|sum|average|mean|minimum|maximum) (.+?) (?:of|for) (.+) (\S+)", text)
    classified = re.fullmatch(r"(.+?) (?:are |have |were )(.+)", (percent[1] if percent else count[2]) if percent or count else "")
    if salary_shape and distinct_values:
        compare, operation, measure, states, entity = salary_shape.groups()
        # Only split an aggregate suffix when the entity can bind to a real ID.
        try:
            _, status_fields = entity_fields(entity, columns, aliases)
        except ValueError:
            return None
        column = field(measure, numeric=True)
        if len(status_fields) != 1:
            raise ValueError(f"Specify the status field for {entity}.")
        status = status_fields[0]
        choices = distinct_values(status)
        parts = re.split(r"\s+(?:and|versus|vs\.?)\s+", states) if compare else [states]
        selected = tuple(dict.fromkeys(observed_status(part, choices, status) for part in parts))
        if compare and len(selected) < 2:
            raise ValueError("Specify at least two different status values to compare.")
        op = {"total": "SUM", "sum": "SUM", "average": "AVG", "mean": "AVG", "minimum": "MIN", "maximum": "MAX"}[operation]
        label = f"{operation.capitalize()} {column}"
        formula = f'{op}("{column}")'
        if compare:
            return BusinessPlan(label, f'{formula} by "{status}" for {", ".join(selected)}',
                                ((op, column),), (column, status), status,
                                note="Each qualifying record contributes once. Status is taken from that record.",
                                values_filter=tuple(value.strip().casefold() for value in selected))
        return BusinessPlan(f"{label} for {selected[0]}", f'{formula} where "{status}" = {selected[0]}',
                            ((op, column),), (column, status),
                            note="Each qualifying record contributes once. Status is taken from that record.",
                            conditions=((status, "Equals", selected[0]),))
    if not percent and not (count and (count[1] or not text.startswith("count ") or classified)):
        return None
    if classified is None and (percent or (count and count[2] in {"rows", "records"})):
        return None
    if classified is None:
        entity = count[2]
        try:
            identifier = field(entity)
        except ValueError:
            if entity.startswith('"') or resolver.candidates(entity):
                raise
            identifier = entity_fields(entity, columns, aliases)[0]
        return BusinessPlan(f"Distinct {identifier} count", f'COUNT_DISTINCT("{identifier}")',
                            (("COUNT_DISTINCT", identifier),), (identifier,),
                            note="Counts distinct nonblank identifiers across the selected revision.")
    if distinct_values is None:
        return None
    entity, state = classified.groups()
    identifier, status_fields = entity_fields(entity, columns, aliases)
    if len(status_fields) != 1:
        raise ValueError(f"Specify the status field for {entity}.")
    status = status_fields[0]
    value = observed_status(state, distinct_values(status), status)
    formula = f'Count distinct "{identifier}" with one recorded "{status}" equal to {value}'
    if percent:
        formula = f"100 × ({formula}) ÷ distinct identifiers with one nonblank recorded status"
    return BusinessPlan(f"{value} {entity}" + (" percentage" if percent else " count"),
                        formula, (), (status, identifier), percent=bool(percent),
                        values_filter=(value.strip().casefold(),), classified_entities=True,
                        note="Counts distinct IDs with one nonblank status. IDs with conflicting statuses or no classified status are excluded.")


def bind(question, columns, mapping, *, generic=False, previous=None, distinct_values=None, scope="", resolver=None):
    resolver = resolver or ColumnResolver(columns, mapping)
    requested_scope = re.search(r"\s+(?:in|on|from) (?:the )?(original(?: dataset)?|working copy|selected revision)[?.]?\s*$", question, re.I)
    if requested_scope:
        requested = requested_scope[1].casefold()
        role = "Original" if requested.startswith("original") else "Cleaned"
        if requested != "selected revision" and scope and role != scope:
            raise ValueError(f"Switch to the {requested_scope[1]} to run this question on that dataset scope.")
        question = question[:requested_scope.start()]
        plan = bind(question, columns, mapping, generic=generic, previous=previous,
                    distinct_values=distinct_values, scope=scope, resolver=resolver)
        return replace(plan, scope=requested) if plan else None
    text = " ".join(question.casefold().strip().rstrip("?.").split())
    text = re.sub(r"^(?:what is|calculate|show me|compute) (?:the )?", "", text)
    literal_text = re.sub(r"^(?:what is|calculate|show me|compute) (?:the )?", "",
                          question.strip().rstrip("?").strip(), flags=re.I)
    quoted = iter(re.findall(QUOTED, literal_text))
    text = re.sub(QUOTED, lambda match: next(quoted), text)
    intent = re.sub(QUOTED, '""', text)
    field = resolver.require

    if where := next((match for match in WHERE.finditer(question) if match[1]), None):
        plan = bind(question[:where.start()], columns, mapping, generic=True, previous=previous,
                    distinct_values=distinct_values, scope=scope, resolver=resolver)
        if plan is None:
            raise ValueError("Specify a supported calculation before the filters.")
        tests = []
        for clause in filter_clauses(question[where.end():].strip().rstrip("?")):
            match = FILTER_OPERATOR.fullmatch(clause)
            if not match:
                raise ValueError('Use filters such as type = "Sale" and cost > 0.')
            column, symbol, phrase, value = match.groups()
            if re.match(r"(?:not|in|like|between|contains)\b", value.strip(), re.I):
                raise ValueError("Unsupported filter value or operator. Use a supported comparison and quote exact text values.")
            value = filter_value(value)
            operator = ({"is": "Equals", "equals": "Equals", "is not": "Does not equal", "greater than": ">",
                         "less than": "<", "at least": ">=", "at most": "<="}[phrase.casefold()] if phrase else
                        {"=": "Equals", "!=": "Does not equal"}.get(symbol, symbol))
            comparison_predicate(operator, value)
            tests.append((field(column, numeric=operator in {">", ">=", "<", "<="}), operator, value))
        combined = (*plan.conditions, *tests)
        if len(combined) > 8:
            raise ValueError("Use up to eight filters per question.")
        return replace(plan, columns=tuple(dict.fromkeys((*plan.columns, *(column for column, _, _ in tests)))),
                       conditions=combined)

    if not re.search(r"(?:percentage|percent|share).*transactions.*returns", intent):
        if natural := natural_entity_plan(text, columns, mapping, resolver, distinct_values):
            return natural

    group, highest, percent, note = "", False, False, ""
    values_filter, lowest = (), False
    label = "Calculation"
    expression = question.strip().rstrip("?").strip()
    if not CALL.search(expression):
        if re.fullmatch(r"what percentage of employees are active", text):
            status, identifier = field("employee status"), field("employee")
            active_values = ("active", "yes", "true", "1") if normalized(status) == "active" else ("active",)
            return BusinessPlan("Active employee percentage", "100 × distinct active employee IDs ÷ distinct classified employee IDs",
                                (), (status, identifier), percent=True, values_filter=active_values,
                                note="Employees are counted by distinct ID. An employee qualifies as active if any classified record has an active status. Blank IDs and statuses are excluded.")
        if re.fullmatch(r"what percentage of total downtime does (?:it|that category) contribute", text):
            if previous is None or previous.label != "Highest recorded downtime":
                raise ValueError("First ask which category has the most downtime so its share can be calculated on this revision.")
            share = make_rank("Share of recorded downtime", previous.group, *previous.terms, share=True)
            return replace(share, columns=previous.columns, conditions=previous.conditions,
                           values_filter=previous.values_filter)
        if re.search(r"(?:explain|caus|factors).*unusually high .*hours", intent):
            raise ValueError("Investigating high working hours requires explanatory evidence such as shift schedules, overtime, staffing or workload. The highest weekly hours and department averages can be measured separately.")
        if re.search(r"\b(?:reasons?|why|causes?)\b.*\breturns?\b", intent):
            explanatory = [c for c in columns if re.search(r"reason|defect|feedback", normalized(c))]
            if not explanatory:
                raise ValueError("Return reasons, defect information or customer feedback are needed to investigate causes. Ask what percentage of transactions are returns to measure frequency.")
            raise ValueError("To investigate reported return causes, specify which explanatory field to summarize: " + ", ".join(explanatory) + ".")
        if "profit" in intent and "category" in intent and "profit" not in resolver.confirmed:
            if not any("category" in normalized(c) for c in columns):
                raise ValueError("A product category field is needed to rank profit by category. Total profit or profit by transaction type can be calculated when those inputs are available.")
            if "highest" in text:
                return make_rank("Highest profit by product category", field("product category"),
                                 ("SUM", field("revenue", numeric=True)), ("SUM", field("cost", numeric=True)), arithmetic="a-b")
            return None
        if "revenue" in intent and "month" in intent and re.search(r"highest|top|most", intent):
            date_field, _ = resolver.resolve("Transaction date")
            if not date_field and not any(re.search(r"\b(?:date|month|timestamp)\b", normalized(c)) for c in columns):
                raise ValueError("A transaction date or month field is needed to rank monthly revenue. You can ask for total revenue on the selected revision.")
            return None
        if re.search(r"(?:percentage|percent|share).*transactions.*returns", intent):
            group = field("transaction type")
            identifier = field("transaction id")
            return BusinessPlan("Return transaction percentage", "100 × distinct return IDs ÷ distinct classified transaction IDs",
                                (), (group, identifier), percent=True,
                                note="IDs are counted once. A transaction is a return if any classified row for that ID is labelled Return or Returns. Blank IDs and types are excluded.",
                                values_filter=("return", "returns"))
        if "profit" in intent and ("margin" in intent or "net profit" in intent or
                                     "revenue minus cost" in intent or "revenue - cost" in intent or
                                     "by transaction type" in intent or
                                     generic and intent == "total profit" and "profit" not in resolver.confirmed):
            percent = "margin" in text
            label = "Profit margin" if percent else "Revenue minus available cost"
            expression = "(SUM(revenue) - SUM(cost))"
            if percent:
                expression += " / SUM(revenue) * 100"
            if "by transaction type" in text:
                group = field("transaction type")
            note = "This calculation uses recorded revenue and cost. Accounting net profit requires confirmation that all applicable expenses and taxes are included."
        elif re.fullmatch(r"(?:total )?revenue (?:from|for) sales and returns", text):
            label, expression, group = "Revenue by transaction type", "SUM(revenue)", field("transaction type")
            values_filter = ("sale", "sales", "return", "returns")
        elif re.fullmatch(r"which transaction type (?:generates|has|has generated) the highest revenue", text):
            label, expression, group, highest = "Highest revenue by transaction type", "SUM(revenue)", field("transaction type"), True
        elif re.fullmatch(r"which transaction has (?:the )?highest revenue", text):
            label, expression, group, highest = "Highest transaction revenue", "SUM(revenue)", field("transaction id"), True
            note = "Revenue is summed across all records with the same transaction identifier."
        elif re.fullmatch(r"which employee(?:s)? (?:has|have) (?:the )?(?:highest|higher|most) weekly (?:working |work )?hours", text):
            return make_rank("Highest weekly working hours", field("employee"),
                             ("MAX", field("weekly working hours", numeric=True)))
        elif re.fullmatch(r"which employees? (?:has|have) above[- ]average (?:weekly )?(?:working |work )?hours", text):
            group, measure = field("employee"), field("weekly working hours", numeric=True)
            formula = f'MAX("{measure}") by "{group}" > AVG("{measure}") across identified employee records'
            return BusinessPlan("Employees above average working hours", formula, (("MAX", measure),),
                                (measure, group), group, arithmetic="a", above_average=True,
                                note="An employee qualifies when at least one of their recorded weekly-hour values exceeds the average across eligible identified records.")
        elif re.fullmatch(r"which department (?:has|records) (?:the )?highest average (?:weekly )?working hours", text):
            return make_rank("Highest average weekly working hours", field("department"),
                             ("AVG", field("weekly working hours", numeric=True)))
        elif re.fullmatch(r"which category (?:causes|has|accounts for) (?:the )?most downtime", text):
            return make_rank("Highest recorded downtime", field("downtime category"), ("SUM", field("downtime", numeric=True)))
        elif generic and (rows := re.fullmatch(
            r'(?:how many (?:rows|records)(?: are there)?|count (?:rows|records))(?: by (.+))?', text
        )):
            group = field(rows[1]) if rows[1] else ""
            column = group or columns[0]
            return BusinessPlan("Record count", "Count eligible source records", (("ROWS", column),),
                                (column,), group)
        elif generic and (share := re.fullmatch(r"(?:percentage|share|contribution) of (?:total )?(.+?) by (.+)", text)):
            measure, group = field(share[1], numeric=True), field(share[2])
            return BusinessPlan(f"{measure} contribution by {group}", f'100 × group SUM("{measure}") ÷ total group SUM("{measure}")',
                                (("SUM", measure),), tuple(dict.fromkeys((measure, group))), group,
                                percent=True, share=True)
        elif generic and (rank := re.fullmatch(r"which (.+?) (?:has|have|generates|records) (?:the )?(highest|lowest) (?:(average|total|recorded) )?(.+)", text)):
            dimension, direction, aggregation, measure = rank.groups()
            try:
                dimension, measure = field(dimension), field(measure, numeric=True)
            except ValueError:
                if generic:
                    raise
                return None
            return make_rank(f"{direction.capitalize()} {aggregation + ' ' if aggregation in {'average', 'total'} else ''}{measure}", dimension,
                             ("AVG" if aggregation == "average" else "SUM" if aggregation == "total" else "MIN" if direction == "lowest" else "MAX", measure),
                             lowest=direction == "lowest")
        elif text == "average transaction revenue":
            label, expression = "Average transaction record revenue", "AVG(revenue)"
            note = "The average uses eligible revenue records. Repeated transaction IDs contribute one value per record."
        elif re.fullmatch(r"compare sales and returns by revenue,? cost and transaction count", text):
            group = field("transaction type")
            terms = (("SUM", field("revenue", numeric=True)), ("SUM", field("cost", numeric=True)), ("COUNT_DISTINCT", field("transaction id")))
            return BusinessPlan("Revenue, cost and distinct transactions by type", "SUM(revenue); SUM(cost); COUNT_DISTINCT(transaction_id)",
                                terms, tuple(dict.fromkeys((group, *(column for _, column in terms)))), group,
                                note="Distinct transaction counts are calculated separately within each type and can overlap across types.",
                                values_filter=("sale", "sales", "return", "returns"))
        elif generic and (match := re.fullmatch(rf"(total|sum|average|mean|minimum|maximum|count distinct|count) (?:of )?({QUOTED}|.+?)(?: by (.+))?",
                                                       literal_text, re.I)):
            operation, measure, dimension = match.groups()
            opcode = {"total": "SUM", "sum": "SUM", "average": "AVG", "mean": "AVG", "minimum": "MIN",
                      "maximum": "MAX", "count distinct": "COUNT_DISTINCT", "count": "COUNT"}[operation.casefold()]
            group = field(dimension) if dimension else ""
            expression = f"{opcode}({quote_column(field(measure, numeric=opcode not in COUNT_OPS))})"
            label = text.capitalize()
        else:
            return None

    terms = []
    rendered = []

    def substitute(match):
        op = match[1].upper()
        term = op, field(match[2], numeric=op not in COUNT_OPS)
        rendered.append(f"{op}({quote_column(term[1])})")
        if term not in terms:
            terms.append(term)
        if len(terms) > 4:
            raise ValueError("Use up to four distinct aggregates per calculation.")
        return "abcd"[terms.index(term)]

    arithmetic = CALL.sub(substitute, expression.replace("−", "-"))
    parse_expression(arithmetic)
    if sum(op == "COUNT_DISTINCT" for op, _ in terms) > 1:
        raise ValueError("Use one distinct-count field per expression.")
    calls = iter(rendered)
    formula = CALL.sub(lambda match: next(calls), expression)
    columns = tuple(dict.fromkeys((*(column for _, column in terms), *((group,) if group else ()))))
    return BusinessPlan(label, formula, tuple(terms), columns, group, highest, percent, note, arithmetic, values_filter, lowest)


def make_rank(label, group, *terms, arithmetic="a", lowest=False, share=False):
    formula = " − ".join(f"{op}({quote_column(column)})" for op, column in terms)
    columns = tuple(dict.fromkeys((*(column for _, column in terms), group)))
    if share:
        formula = f"100 × leading eligible group {formula} ÷ total across eligible groups"
    return BusinessPlan(label, formula, terms, columns, group, True, percent=share,
                        arithmetic=arithmetic, lowest=lowest, share=share)


def execute_complete(plan, rows_factory, record_count, *, emit=None, diagnostics=False):
    if not plan.above_average:
        return execute(plan, rows_factory(), record_count, emit=emit, diagnostics=diagnostics)
    # Keep both passes pinned to the same reader. Missing identifiers are excluded from the baseline.
    group_position = plan.columns.index(plan.group)
    baseline = replace(plan, terms=(("AVG", plan.terms[0][1]),), group="", above_average=False)
    points, _, _ = execute(baseline, (
        (row, values) for row, values in rows_factory() if values[group_position].strip()
    ), record_count)
    threshold = points[0][1][0] if points else None
    results, coverage, count = execute(plan, rows_factory(), record_count, emit=emit, threshold=threshold, diagnostics=diagnostics)
    if threshold is not None:
        coverage["Baseline records average"] = str(threshold)
    return results, coverage, count


def classify_entities(plan, rows, coverage, emit):
    target = plan.values_filter[0]
    matched = eligible = conflicting = unclassified = 0
    distribution = Counter()
    for identifier, records in groupby(rows, key=lambda row: row[1][1]):
        first = ""
        conflict = False
        for row_id, values in records:
            status = values[0].strip().casefold()
            usable = bool(identifier.strip() and status)
            if usable:
                conflict |= bool(first and first != status)
                first = first or status
            detail = "Status observed; see entity-level coverage" if usable else "Missing identifier or status"
            coverage["Included" if usable else detail] += 1
            if emit:
                emit(row_id, values, ("Included", detail) if usable else (detail,))
        if identifier.strip():
            conflicting += conflict
            unclassified += not first
            eligible += bool(first and not conflict)
            matched += first == target and not conflict
            if first and not conflict and distribution is not None:
                distribution[first] += 1
                if len(distribution) > 25:
                    distribution = None
    coverage.update({"Matched IDs": matched, "Other classified IDs": eligible - matched,
                     "Classified IDs": eligible, "Conflicting IDs": conflicting,
                     "Unclassified IDs": unclassified})
    if distribution:
        coverage["Diagnostic: Status distribution"] = dict(sorted(distribution.items()))
    result = ((Decimal(matched) * 100 / eligible if eligible else None)
              if plan.percent else Decimal(matched))
    return [("", (result,))], coverage, 1


class NumericSummary:
    """Keep exact moments and an exact median when the value histogram fits."""
    def __init__(self):
        self.total = Decimal(0)
        self.count = 0
        self.low = self.high = None
        self.frequencies = Counter()

    def add(self, value):
        self.low = value if self.low is None else min(value, self.low)
        self.high = value if self.high is None else max(value, self.high)
        self.count += 1
        self.total += value
        if self.frequencies is not None:
            self.frequencies[value] += 1
            if len(self.frequencies) > 2048:
                self.frequencies = None

    def metrics(self):
        if not self.count:
            return {}
        result = {"Mean": self.total / self.count, "Minimum": self.low, "Maximum": self.high}
        if self.frequencies is not None:
            lower = (self.count + 1) // 2
            upper = self.count // 2 + 1
            seen = 0
            lower_value = None
            for value, frequency in sorted(self.frequencies.items()):
                seen += frequency
                if lower_value is None and seen >= lower:
                    lower_value = value
                if seen >= upper:
                    result["Median"] = (lower_value + value) / 2
                    break
        return {f"Diagnostic: {label}": str(value) for label, value in result.items()}


def execute(plan, rows, record_count, *, emit=None, threshold=None, diagnostics=False):
    """Consume rows ordered by the plan's grouping column or return ID."""
    coverage = Counter()
    results = []
    result_count = 0
    if plan.conditions:
        predicates = [(plan.columns.index(column), comparison_predicate(op, value))
                      for column, op, value in plan.conditions]

        def accepted(source_rows):
            for row, values in source_rows:
                if all(predicate(values[index]) for index, predicate in predicates):
                    yield row, values
                else:
                    coverage["Filtered out"] += 1
                    if emit:
                        emit(row, values, ("Filtered out",) * max(len(plan.terms), 1))

        rows = accepted(rows)
    if plan.classified_entities:
        return classify_entities(plan, rows, coverage, emit)
    if not plan.terms:
        total = matched = 0
        accepted = set(plan.values_filter)
        for identifier, records in groupby(rows, key=lambda row: row[1][1]):
            classified = set()
            for row_id, values in records:
                kind = values[0]
                status = "Included" if identifier.strip() and kind.strip() else "Missing transaction ID or type"
                coverage[status] += 1
                if status == "Included":
                    classified.add(kind.strip().casefold())
                if emit:
                    emit(row_id, values, (status,))
            total += bool(classified)
            matched += bool(classified & accepted)
        if not total:
            coverage["Calculation: No classified identifiers"] += 1
        return [("", (Decimal(matched) * 100 / total if total else None,))], coverage, 1

    expression = parse_expression(plan.arithmetic) if plan.arithmetic else None
    group_positions = tuple(plan.columns.index(column) for column in plan.groups)

    def group_key(row):
        return tuple(row[1][position] for position in group_positions)

    term_positions = tuple(plan.columns.index(column) for _, column in plan.terms)
    with localcontext() as context:
        context.prec = sum_precision(100, record_count)
        overall = Decimal(0)
        summary = (NumericSummary() if diagnostics and len(plan.terms) == 1 and
                   plan.terms[0][0] in {"SUM", "AVG", "MIN", "MAX"} else None)
        eligible_groups = 0
        group_low = group_high = None
        group_total = Decimal(0)
        compare_records = plan.highest and len(plan.terms) == 1 and plan.terms[0][0] in {"MIN", "MAX"}
        baseline_total, baseline_count = Decimal(0), 0
        for key, records in groupby(rows, key=group_key):
            group = key[0] if len(key) == 1 else key if key else ""
            missing_group = any(not value.strip() for value in key)
            reductions = [ScalarReduction(SCALAR_OPERATIONS[op], ordered_distinct=True)
                          for op, _ in plan.terms]
            for row_id, values in records:
                if plan.values_filter and group.strip().casefold() not in plan.values_filter:
                    coverage["Filtered out"] += 1
                    if emit:
                        emit(row_id, values, ("Filtered out",) * len(plan.terms))
                    continue
                statuses = []
                for (op, _), pos, reduction in zip(plan.terms, term_positions, reductions, strict=True):
                    raw = values[pos]
                    if missing_group:
                        statuses.append("Missing group")
                        continue
                    if op == "ROWS":
                        value, status = 1, "Included"
                    elif op in {"COUNT", "COUNT_DISTINCT"}:
                        value, status = (raw, "Included") if raw.strip() else (None, "Missing")
                    else:
                        value, status = numeric_input(raw)
                    statuses.append(status)
                    if value is None:
                        continue
                    if summary is not None:
                        summary.add(value)
                    if compare_records:
                        baseline_total += value
                        baseline_count += 1
                    reduction.add(value)
                coverage["Included" if "Included" in statuses else "No eligible inputs"] += 1
                if emit:
                    emit(row_id, values, statuses)
            values = tuple(reduction.result(mean_in_context=True) for reduction in reductions)
            values = tuple(Decimal(0) if value is None and op in {*COUNT_OPS, "ROWS"} else value
                           for (op, _), value in zip(plan.terms, values, strict=True))
            if expression:
                value = None
                if None in values:
                    status = "Missing aggregate inputs"
                else:
                    try:
                        value = evaluate(expression.tree, dict(zip("abcd", values)), expression.literals)
                    except DivisionByZero:
                        status = "Zero denominator"
                    except DecimalException:
                        status = "Arithmetic exceeds supported range"
                if value is None:
                    coverage[f"Calculation: {status}"] += 1
                values = (value,)
            if missing_group or plan.values_filter and group.strip().casefold() not in plan.values_filter:
                continue
            if plan.above_average and (threshold is None or values[0] is None or values[0] <= threshold):
                continue
            if diagnostics and plan.group and len(values) == 1 and values[0] is not None:
                point = group, values[0]
                group_low = point if group_low is None or point[1] < group_low[1] else group_low
                group_high = point if group_high is None or point[1] > group_high[1] else group_high
                eligible_groups += 1
                group_total += values[0]
            if plan.share and values[0] is not None:
                overall += values[0]
            if plan.highest:
                if values[0] is None:
                    continue
                if results and values[0] != results[0][1][0]:
                    better = values[0] < results[0][1][0] if plan.lowest else values[0] > results[0][1][0]
                    if not better:
                        continue
                    results.clear()
                    result_count = 0
            result_count += 1
            if len(results) < 200:
                results.append((group, values))
        if summary is not None:
            for key, value in summary.metrics().items():
                coverage[key] = value
        if eligible_groups > 1 and not plan.share:
            coverage["Diagnostic: Groups"] = eligible_groups
            for direction, (label, amount) in (("Low", group_low), ("High", group_high)):
                coverage[f"Diagnostic: {direction} group"] = display_group(label)
                coverage[f"Diagnostic: {direction} value"] = str(amount)
            if plan.terms[0][0] == "SUM" and len(plan.terms) == 1 and group_low[1] >= 0 and group_total > 0:
                coverage["Diagnostic: Leading contribution"] = str(group_high[1] * 100 / group_total)
        if baseline_count:
            coverage["Baseline records average"] = str(baseline_total / baseline_count)
        if plan.share:
            if not overall:
                coverage["Calculation: Zero denominator"] += 1
            results = [(label, (value * 100 / overall if overall and value is not None else None,)) for label, (value,) in results]
    return results, coverage, result_count


def ordering(plan):
    if not plan.terms:
        return (plan.columns[1],)
    return tuple(dict.fromkeys(column for column in (
        *plan.groups, *(column for op, column in plan.terms if op == "COUNT_DISTINCT")
    ) if column))


def display_group(group):
    return " / ".join(map(quote_column, group)) if isinstance(group, tuple) else group


def answer_text(plan, results, coverage, count):
    from metricverity.formatting import number, percentage

    lines = []
    for group, values in results:
        display = " · ".join(
            "Unavailable" if value is None else percentage(value) if plan.percent else number(value)
            for value in values
        )
        if len(values) > 1:
            labels = {"SUM": "total", "COUNT_DISTINCT": "distinct count"}
            display = " · ".join(f"{column} ({labels[op]}) {value}"
                                 for (op, column), value in zip(plan.terms, display.split(" · ")))
        lines.append(f"{display_group(group) or plan.label}: {display}.")
    if plan.highest and len(results) == count == 1 and plan.terms[0][0] == "AVG":
        group, (value,) = results[0]
        lines = [f"{group} has the {plan.label.casefold()}: {number(value)}."]
    elif plan.group and lines:
        lines.insert(0, f"{plan.label} by {', '.join(plan.groups)}.")
    if count > len(results):
        lines.append(f"Showing {len(results):,} of {count:,} results from the complete calculation.")
    if plan.conditions and coverage.get("Filtered out") and not coverage.get("Included") and not coverage.get("No eligible inputs"):
        lines.append("No records match the exact filter values.")
    if not lines:
        lines.append("No employee exceeds the eligible record average." if plan.above_average and
                     "Baseline records average" in coverage else "No usable records support this calculation.")
    if plan.classified_entities:
        lines.append(f"{coverage['Matched IDs']:,} matching distinct IDs out of {coverage['Classified IDs']:,} "
                     f"with one recorded status. Excluded {coverage['Conflicting IDs']:,} conflicting IDs and "
                     f"{coverage['Unclassified IDs']:,} IDs without a recorded status.")
    if baseline := coverage.get("Baseline records average"):
        lines.append(f"Average across eligible records: {number(Decimal(baseline))}.")
    lines.extend(f"{key.removeprefix('Calculation: ')}." for key in coverage if key.startswith("Calculation: "))
    return "\n".join(lines)
