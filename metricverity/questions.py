"""Interpret complete analytical questions against a selected schema."""

from dataclasses import dataclass
import re

from metricverity.analysis_questions import AnalysisRequest, KEYWORDS, parse_analysis
from metricverity.formula_library import ENGINE_TEMPLATES


REVENUE_CHANGE_QUESTION = "How much did reviewed corrections change total revenue?"
QUESTION_LIMIT = 200


def _normalize(question):
    return " ".join(question.casefold().replace("’", "'").split()).rstrip("?.!").strip()


CHANGE_PHRASES = {
    _normalize(q) for q in (
        REVENUE_CHANGE_QUESTION, "What was the impact of reviewed corrections on total revenue?",
        "How did approved corrections affect total revenue?", "Compare original and cleaned revenue.",
        "What is the difference between original and cleaned revenue?", "How did data cleaning affect my revenue?",
    )
}

METRIC_ALIASES = {
    "Revenue": {"revenue", "revenu", "revenue amount", "reveneu", "sales", "sales amount", "total sales", "turnover", "sale", "bikri"},
    "Cost": {"cost", "costs", "expense", "expenses", "total cost", "kharcha", "kharche"},
}
FINANCIAL_QUESTIONS = {
    "Profit": {"profit", "munafa", "net profit", "profit amount", "profit did we make", "profit did i make"},
    "Loss": {"loss", "nuksan", "nuksaan", "losses", "loss amount", "did we lose", "did i lose"},
    "Margin": {"margin", "profit margin", "overall margin", "overall profit margin",
               "profit percentage", "profit margin percentage"},
    "Profitable records": {"profitable records", "profitable rows", "profitable transactions",
                           "records are profitable", "rows are profitable", "transactions were profitable",
                           "records made a profit", "rows made a profit"},
    "Loss-making records": {"loss-making records", "loss-making rows", "loss-making transactions",
                            "loss making records", "loss making rows", "loss making transactions",
                            "records are loss-making", "rows are loss-making", "records made a loss",
                            "rows made a loss", "records lost money", "rows lost money"},
}
FINANCIAL_LABELS = {
    "Profit": "Total profit", "Loss": "Total loss", "Margin": "Overall profit margin",
    "Profitable records": "Count profitable records", "Loss-making records": "Count loss-making records",
}
FINANCIAL_SUGGESTIONS = {
    "Profit": "What is the total profit?",
    "Loss": "What is the total loss?",
    "Margin": "What is the overall profit margin?",
    "Profitable records": "Which records are profitable?",
    "Loss-making records": "Which records are loss-making?",
}
FINANCIAL_PHRASES = {phrase: operation for operation, phrases in FINANCIAL_QUESTIONS.items() for phrase in phrases}


FINANCIAL_SPELLINGS = {
    "proift": "profit", "proft": "profit", "proffit": "profit", "profitt": "profit",
    "prfoit": "profit", "pofit": "profit", "profits": "profit",
    "los": "loss", "losss": "loss",
    "margn": "margin", "margine": "margin", "marign": "margin", "marging": "margin",
    "margins": "margin", "profitble": "profitable", "profitabel": "profitable",
    "loss-makng": "loss-making", "recrods": "records", "reveneu": "revenue",
    "revenu": "revenue", "revnue": "revenue", "expence": "expense", "expences": "expenses",
}


ROW_QUESTIONS = {"count rows", "count records", "how many rows", "how many records",
                 "how many rows are there", "how many records are there", "row count", "record count",
                 "number of rows", "total rows", "total records"}
DUPLICATE_FILTER = re.compile(
    r" (?:excluding|exclude|without|ignoring) (?:the )?(?:exact )?(?:duplicate|repeat(?:ed)?)"
    r"s?(?: rows?| records?)?$"
)


@dataclass(frozen=True)
class QuestionPlan:
    operation: str
    exclude_duplicates: bool = False
    formula: str = ""
    column: str = ""
    analysis: AnalysisRequest | None = None


ROW_MEASURES = {
    "profit": ("profit", "net profit", "revenue minus cost", "revenue less cost", "revenue - cost"),
    "loss": ("loss", "loss amount"),
    "margin": ("profit margin", "margin", "profit margin percentage"),
    "roi": ("return on cost", "roi"),
    "inventory_item": ("inventory value", "stock value"),
    "change": ("percentage change", "percent change", "percentage difference from prior value"),
    "rank": ("rank", "ranking"),
    "running": ("running total",),
    "moving": ("moving average",),
    "cumulative": ("cumulative percentage",),
}
ROW_SCOPE = r"(?:per (?:transaction|row|record|item)|(?:for|on) (?:each|every) (?:transaction|row|record|item))"


def row_question(text, columns):
    phrase = re.sub(r"^(?:what is|what's|show me|show|calculate|compute|find|add|create|give me) (?:the |a )?", "", text)
    hinglish = re.fullmatch(r"har (transaction|row|record|item) (?:ka|ki) (.+)", phrase)
    if hinglish:
        phrase = f"{hinglish[2]} per {hinglish[1]}"
    normalized = correct_spelling(phrase)
    for key, aliases in ROW_MEASURES.items():
        for alias in aliases:
            measure = re.escape(alias)
            if (re.fullmatch(measure + " " + ROW_SCOPE, normalized)
                    or normalized in {f"{alias} column", f"column for {alias}", f"row-level {alias}",
                                  f"transaction-level {alias}"}):
                return QuestionPlan("Calculated column", formula=key)
    if phrase in {"percentage change", "percent change"}:
        return QuestionPlan("Calculated column", formula="change")
    if phrase in {"revenue minus cost", "revenue less cost", "revenue - cost"}:
        return QuestionPlan("Calculated column", formula="profit")
    named = re.fullmatch(r"(rank|ranking|running total|moving average|cumulative percentage) (?:of |by )?(.+)", phrase)
    if named:
        matches = [column for column in columns if column_key(column) == column_key(named[2])]
        if len(matches) == 1:
            key = next(key for key, aliases in ROW_MEASURES.items() if named[1] in aliases)
            return QuestionPlan("Calculated column", formula=key, column=matches[0])
    return None


def correct_spelling(phrase):
    return " ".join(FINANCIAL_SPELLINGS.get(word, word) for word in phrase.split())


def column_key(name):
    return re.sub(r"[\s_-]+", " ", name.casefold()).strip()


EMPLOYEE_IDS = {"employee id", "employee number", "employee code", "staff id"}
SALARY_COLUMNS = {"salary", "annual salary", "monthly salary", "base salary", "salaries"}

# Only remove wrappers with no analytical meaning. Operation-specific verbs are parsed separately.
INTRO = re.compile(r"^(?:what (?:is|are|was|were)|what's|show me|show|calculate|compute|"
                   r"tell me|give me|find|mujhe|batao) ")
TOTAL = re.compile(r"^(?:sum of|sum|total|kul) ")
STOCK_COLUMNS = {"stock on hand", "units on hand", "quantity on hand", "stock quantity"}
COUNT_ROWS = re.compile(r"(?:count (?:the )?(?:rows?|records?|transactions?)|"
                        r"(?:how many|number of|total) (?:rows?|records?|transactions?)(?: are there)?|"
                        r"(?:rows?|records?) (?:kitne|kitni)(?: hai[n]?)?|kitne records hai[n]?)")
EMPLOYEES = re.compile(r"(?:how many (?:employees|staff members)(?: are there)?|"
                       r"(?:count|number of|total) employees|employee count|headcount|"
                       r"(?:employees? kitne|kitne employees?)(?: hai[n]?)?)")


def summary_plan(formula, name, columns):
    matches = [c for c in columns if column_key(c) == column_key(name)]
    if len(matches) == 1:
        return QuestionPlan("Column summary", formula=formula, column=matches[0])
    return QuestionPlan("Clarify column") if matches else None


def route_question(question, mapping=None, columns=(), *, preserve_columns=False):
    if len(question) > QUESTION_LIMIT:
        return None
    mapping = mapping or {}
    if preserve_columns:
        # Keep exact quoted column spelling while normalizing the surrounding prose.
        parts = re.split(r'("(?:[^"]|"")*")', question)
        text = "".join(part if index % 2 else re.sub(r"\s+", " ", part.casefold().replace("’", "'"))
                       for index, part in enumerate(parts)).strip().rstrip("?.!").strip()
    else:
        text = _normalize(question)
    text = re.sub(r"^(?:please[, ]+|can you |could you )", "", text)
    text = re.sub(r",? please$| (?:batao|bataiye)$", "", text)
    if text in CHANGE_PHRASES or text in {
        "cleaning ke baad revenue kitna badla", "compare cleaned and original revenue",
    }:
        return QuestionPlan("Revenue change")
    if row_plan := row_question(text, columns):
        return row_plan

    # The Hinglish suffix applies to the whole question before an exact-repeat policy.
    text = re.sub(r" (kitn[ai] hai[n]?)$", "", text)
    base, excluded = DUPLICATE_FILTER.subn("", text)
    if base.startswith("duplicates ke bina "):
        base = base.removeprefix("duplicates ke bina ")
        excluded = True
    base = INTRO.sub("", base)
    base = re.sub(r"^(?:my|our|the|mera|meri|mere) ", "", base)
    base = re.sub(r" (?:kitn[ai](?: hai[n]?)?)$", "", base)
    if base in ROW_QUESTIONS or COUNT_ROWS.fullmatch(base):
        return QuestionPlan("Rows", bool(excluded))
    if not excluded and EMPLOYEES.fullmatch(base):
        ids = [c for c in columns if column_key(c) in EMPLOYEE_IDS]
        if len(ids) == 1:
            return QuestionPlan("Column summary", formula="distinct", column=ids[0])
        return QuestionPlan("Employee ID required" if not ids else "Clarify column")

    if not excluded and base == "total inventory units on hand":
        stock = [c for c in columns if column_key(c) in STOCK_COLUMNS]
        if len(stock) == 1:
            return QuestionPlan("Column summary", formula="sum", column=stock[0])
        return QuestionPlan("Clarify column") if stock else None

    exact_scalar = re.fullmatch(r"(?:sum of column|average(?: of)?|mean(?: of)?|count populated|count distinct) (.+)", base)
    if not (exact_scalar and any(column_key(c) == column_key(exact_scalar[1]) for c in columns)):
        if analysis := parse_analysis(base):
            return QuestionPlan("Analytical preview", bool(excluded), analysis=analysis)

    if base.endswith(" from mapped revenue and cost"):
        name = TOTAL.sub("", base.removesuffix(" from mapped revenue and cost"))
        operation = FINANCIAL_PHRASES.get(name)
        return QuestionPlan(operation, bool(excluded)) if operation else None

    # Explicit column requests can disambiguate an approved column named Profit or Margin.
    summary = re.fullmatch(r"(sum of column|average(?: of)?|mean(?: of)?|count populated|count distinct) (.+)", base)
    if summary and not excluded:
        verb, name = summary.groups()
        key = {"sum": "sum", "average": "mean", "mean": "mean", "count": "count"}[verb.split()[0]]
        if verb == "count distinct":
            key = "distinct"
        if key == "count" and name.startswith("date entries in "):
            name = name.removeprefix("date entries in ")
        if verb in {"average", "mean"}:
            roles = [role for role, aliases in METRIC_ALIASES.items() if name in aliases]
            if roles:
                if any(column_key(c) == name and c != mapping.get(roles[0]) for c in columns):
                    return QuestionPlan("Clarify column")
                col = mapping.get(roles[0])
                if col in columns:
                    return QuestionPlan("Column summary", formula=key, column=col)
                return QuestionPlan("Mapping required", formula=key, column=roles[0])
        if plan := summary_plan(key, name, columns):
            return plan
        if name in {"salary", "salaries"}:
            salaries = [c for c in columns if column_key(c) in SALARY_COLUMNS]
            if len(salaries) == 1:
                return QuestionPlan("Column summary", formula=key, column=salaries[0])
            return QuestionPlan("Clarify column" if salaries else "Salary required", formula=key)

        if verb == "sum of column" and not re.search(r"\b(by|where|for|in|and|last|between|without)\b", name):
            return QuestionPlan("Column required", formula=key, column=name)
    if base in {"total monthly expense", "total monthly expenses", "monthly expense", "monthly expenses"}:
        return QuestionPlan("Clarify monthly expense") if not excluded else None
    if not excluded and base in {"total inventory value", "total stock value", "inventory value", "stock value"}:
        return QuestionPlan("Column summary", formula="inventory_value")
    # Preserve meaningful verbs. Counting a measure is different from summing it.
    metric = re.sub(r"^how much(?: is| was)? (?:the |my |our )?", "", base)
    earned = re.fullmatch(r"(.+) did (?:i|we) make", metric)
    if earned and correct_spelling(earned[1]) in METRIC_ALIASES["Revenue"] | {"profit"}:
        metric = earned[1]
    metric = TOTAL.sub("", metric)
    meaning = correct_spelling(metric)
    roles = [role for role, aliases in METRIC_ALIASES.items()
             if meaning in aliases or (mapping.get(role) and column_key(metric) in
                 {column_key(mapping[role]), column_key(f"{role} ({mapping[role]})")})]
    named = [c for c in columns if column_key(c) == column_key(metric)]
    financial = FINANCIAL_PHRASES.get(meaning)
    if roles:
        if len(roles) > 1 or financial or (mapping.get(roles[0]) and any(c != mapping[roles[0]] for c in named)):
            return QuestionPlan("Clarify column")
        return QuestionPlan(roles[0], bool(excluded))
    outcome = re.sub(r"^(?:which|how many|count|list|number of) (?:the )?", "", metric)
    outcome = re.sub(r"^(?:which|how many) ", "", outcome)
    counted = FINANCIAL_PHRASES.get(correct_spelling(outcome))
    if counted in {"Profitable records", "Loss-making records"}:
        financial = counted
    if meaning == "profit or loss":
        return QuestionPlan("Clarify financial outcome")
    if financial:
        if named:
            return QuestionPlan("Clarify column")
        return QuestionPlan(financial, bool(excluded))
    if not excluded and TOTAL.match(base):
        if plan := summary_plan("sum", metric, columns):
            return plan
        if metric in {"salary", "salaries"}:
            return route_question(f"sum of column {metric}", mapping, columns)
    if not excluded and base in ({"average", "date", "salary", "employee", "inventory", "count", "department"} | KEYWORDS):
        return QuestionPlan("Explore questions")
    return None


def unsupported_reason(question):
    text = _normalize(question)
    if len(question) > QUESTION_LIMIT:
        return f"Questions can contain up to {QUESTION_LIMIT} characters."
    if re.search(r"\b(forecast|predict|prediction)\b", text):
        return "Forecasts require validated historical periods and a baseline. Ask currently answers observed-data questions."
    if re.search(r"\baverage\b.*\bmargin\b", text):
        return ("An average of row margins needs a separate per-row calculation and mean. "
                "Overall profit margin divides total paired profit by total paired revenue. "
                "To average row margins, preview and approve a profit margin column in Cleaned, then ask for its average.")
    if re.search(r"\b(duplicate|duplicates|repeats?)\b", text):
        return ("Ask can exclude exact full-record repeats from supported counts, financial totals and analytical previews. "
                "The requested combination or duplicate key has no verified plan.")
    if re.search(r"\b(by|group|grouped|per month|each month|per department|top|bottom|best)\b", text):
        return "Name a measure and grouping column, or ask for top or bottom results by a named measure."
    if re.search(r"\b(in|where|for|since|before|after|last|between|only|during|from|over|under)\b", text):
        return "Ask could not apply the requested scope or condition to a verified operation."
    return f'Ask could not match the full wording “{question}” to an operation and its inputs.'


def interpretation(plan, mapping, version):
    if plan.operation == "Revenue change":
        return f"Compare the Original and Cleaned revenue subtotals using the reviewed records · {mapping.get('Revenue', 'Revenue mapping required')}."
    if plan.operation in {"Calculated column", "Column summary"}:
        template = ENGINE_TEMPLATES[plan.formula]
        scope = "Per source row" if plan.operation == "Calculated column" else "Across selected records"
        sources = plan.column or ", ".join(mapping.get(r, r) for r in template.roles)
        label = f"{scope} · {template.name} · {sources}"
    elif plan.operation in METRIC_ALIASES:
        label = f"Total {plan.operation.lower()} · {mapping.get(plan.operation, plan.operation + ' mapping required')}"
    elif plan.operation == "Rows":
        label = "Count source records"
    else:
        sources = ", ".join(mapping.get(r, r + " mapping required") for r in ("Revenue", "Cost"))
        label = f"{FINANCIAL_LABELS[plan.operation]} · {sources}"
    duplicates = "exclude exact duplicate records" if plan.exclude_duplicates else "include retained repeats"
    return f"{label} · {version} · {duplicates}."
