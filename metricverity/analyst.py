"""Resolve complete local question intents and reconcile scalar answers to source rows."""

from dataclasses import dataclass
from decimal import Decimal, localcontext

import pandas as pd

from metricverity.analyst_analysis import analytical_suggestions
from metricverity.cleaning import duplicate_peers
from metricverity.formula_library import ENGINE_TEMPLATES
from metricverity.impact import read_amount, sum_precision
from metricverity.questions import (
    EMPLOYEE_IDS, STOCK_COLUMNS, FINANCIAL_SUGGESTIONS, METRIC_ALIASES, QUESTION_LIMIT, REVENUE_CHANGE_QUESTION,
    ROW_MEASURES, QuestionPlan, column_key, route_question,
)
from metricverity.profit import FINANCIAL_ROLES, analyze_profit


def row_suggestions(inputs):
    questions = []
    revenue, cost = (inputs.mapping.get(role) for role in ("Revenue", "Cost"))
    if revenue in inputs.frame and cost in inputs.frame and revenue != cost:
        paired = inputs.usable(revenue) & inputs.usable(cost)
        for key in ("profit", "loss", "margin", "roi"):
            template = ENGINE_TEMPLATES[key]
            if paired and (template.denominator is None or
                           not paired.isdisjoint(inputs.usable((revenue, cost)[template.denominator], nonzero=True))):
                questions.append(f"Calculate {ROW_MEASURES[key][0]} per transaction")
    if inputs.selection_options("inventory_value"):
        questions.append("Calculate inventory value per item")
    numeric = inputs.numeric_columns()
    if any(not inputs.usable(current).isdisjoint(inputs.usable(prior, nonzero=True))
           for current in numeric for prior in numeric if prior != current):
        questions.append("Calculate percentage change per row")
    if numeric:
        questions.extend(["Calculate rank per row", "Calculate running total per row"])
    return questions


def suggested_questions(frame, mapping):
    questions = []
    for role in METRIC_ALIASES:
        column = mapping.get(role)
        if column in frame and any(read_amount(v)[0] is not None for v in frame[column]):
            name = role.lower()
            label = f"{name} ({column})" if column.casefold() != name else name
            question = f"What is my total {label}?"
            if route_question(question, mapping, frame.columns) != QuestionPlan(role):
                question = f"What is my total {name}?"
            duplicate_question = f"Total {name} excluding duplicate rows"
            if route_question(duplicate_question, mapping, frame.columns) != QuestionPlan(role, True):
                duplicate_question = f"Total {label} excluding duplicate rows"
            for candidate in [question, duplicate_question]:
                if route_question(candidate, mapping, frame.columns) in (QuestionPlan(role), QuestionPlan(role, True)):
                    questions.append(candidate)
            if role == "Revenue":
                questions.append(REVENUE_CHANGE_QUESTION)
    if all(mapping.get(role) in frame for role in FINANCIAL_ROLES):
        analysis = analyze_profit(frame, frame, mapping)
        if analysis.eligible:
            for operation, question in FINANCIAL_SUGGESTIONS.items():
                if analysis.result(operation) is None:
                    continue
                if route_question(question, mapping, frame.columns) != QuestionPlan(operation):
                    question = f"{operation} from mapped revenue and cost"
                if route_question(question, mapping, frame.columns) == QuestionPlan(operation):
                    questions.append(question)
    return [*questions, "How many records are there?", "Count rows excluding duplicates"]


@dataclass
class ScalarAnswer:
    value: Decimal | int | None
    status: str
    evidence: pd.DataFrame


def scalar_answer(raw, frame, plan, mapping):
    role = plan.operation
    count_rows = role == "Rows"
    if not count_rows and (role not in METRIC_ALIASES or mapping.get(role) not in frame):
        raise ValueError("A confirmed source column is required for this operation.")
    peers = duplicate_peers(frame.loc[:, raw.columns]) if plan.exclude_duplicates else {}
    column = None if count_rows else mapping[role]
    records = []
    total = Decimal(0)
    included = unusable = 0
    width = 0 if count_rows or frame.empty else int(frame[column].str.len().max())
    with localcontext() as context:
        context.prec = sum_precision(width, len(frame))
        for row in raw.index:
            value = frame.at[row, column] if column is not None and row in frame.index else ""
            if row not in frame.index:
                status = "Removed by review"
            elif row in peers:
                status = "Exact duplicate"
            elif count_rows:
                included += 1
                status = "Included"
            else:
                amount, status = read_amount(value)
                if amount is None:
                    unusable += 1
                else:
                    included += 1
                    total += amount
            records.append((value, status, str(peers.get(row, ""))))
    evidence = pd.DataFrame(records, index=raw.index, columns=["Source value", "Status", "Matches source row"])
    if count_rows:
        evidence = evidence.drop(columns="Source value")
    if not included and not count_rows:
        return ScalarAnswer(None, "Additional Data Required", evidence)
    return ScalarAnswer(included if count_rows else total, "Partial Result" if unusable else "Verified Result", evidence)


def discovery_questions(inputs, original_columns):
    """Bind every suggested question to the selected schema and verified operation."""
    frame = inputs.frame
    mapping = inputs.mapping
    options = row_suggestions(inputs) + suggested_questions(frame, mapping)
    if mapping.get("Revenue") not in original_columns and REVENUE_CHANGE_QUESTION in options:
        options.remove(REVENUE_CHANGE_QUESTION)

    def offer(text, plan):
        if route_question(text, mapping, frame.columns) == plan:
            options.append(text)

    for column in inputs.numeric_columns():
        if column_key(column) == "id" or column_key(column).endswith((" id", " code")):
            continue
        offer(f"Average of {column}", QuestionPlan("Column summary", formula="mean", column=column))
        offer(f"Sum of column {column}", QuestionPlan("Column summary", formula="sum", column=column))
        if column_key(column) in STOCK_COLUMNS:
            offer("Total inventory units on hand", QuestionPlan("Column summary", formula="sum", column=column))
    for column in inputs.date_columns():
        name = column if "date" in column.casefold() else f"date entries in {column}"
        offer(f"Count populated {name}", QuestionPlan("Column summary", formula="count", column=column))
    for column in inputs.text_columns():
        if column_key(column) in EMPLOYEE_IDS:
            offer("How many employees are there?", QuestionPlan("Column summary", formula="distinct", column=column))
    if inputs.selection_options("inventory_value"):
        offer("What is the total inventory value?", QuestionPlan("Column summary", formula="inventory_value"))
    return list(dict.fromkeys([*options, *analytical_suggestions(inputs, original_columns)]))
