"""Bind analytical scopes and calculate results with source-row eligibility."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext
import re

import pandas as pd

from metricverity.analysis_questions import valid_day
from metricverity.cleaning import duplicate_peers
from metricverity.formula_library import ENGINE_TEMPLATES
from metricverity.formulas import divide, group_results, previous_period, scalar_result
from metricverity.impact import sum_precision
from metricverity.questions import EMPLOYEE_IDS, METRIC_ALIASES, SALARY_COLUMNS, column_key, route_question


FINANCIAL = {
    "profit": "profit", "net profit": "profit", "munafa": "profit",
    "loss": "loss", "losses": "loss", "nuksan": "loss", "nuksaan": "loss",
    "margin": "margin", "profit margin": "margin",
    "profit and loss": "profit and loss",
}
PAIRED = {"profit", "loss", "margin", "profit and loss"}
AGGREGATIONS = {
    "sum": "sum", "total": "sum", "kul": "sum", "average": "mean", "mean": "mean",
    "min": "min", "minimum": "min", "max": "max", "maximum": "max",
    "count": "count", "count populated": "count", "count distinct": "distinct",
}
DIMENSIONS = {
    "regions": "region", "products": "product", "categories": "category",
    "departments": "department", "warehouses": "warehouse", "items": "item", "teams": "team",
}
EXPENSES = {"expense", "expenses", "kharcha", "kharche"}


@dataclass(frozen=True)
class AnalysisSpec:
    key: str
    columns: tuple[str, ...]
    category: str | None
    date_column: str | None
    formula: str
    issues: tuple[str, ...]
    ambiguous: bool

    @property
    def percent(self):
        return self.key == "margin"


def bind_analysis(request, inputs, *, resolver=None):
    frame, mapping = inputs.frame, inputs.mapping
    issues = []
    ambiguous = False

    def select(label, matches, *, instruction=""):
        nonlocal ambiguous
        if len(matches) == 1:
            return matches[0]
        if matches:
            ambiguous = True
            issues.append(f"Choose the column for {label} from {', '.join(matches)}.")
        else:
            issues.append(f"Required input · {label}. {instruction}".strip())
        return None

    def exact(name):
        return [column for column in frame if column_key(column) == column_key(name)]

    def resolve(term, *, numeric=False):
        nonlocal ambiguous
        column, issue = resolver.resolve(term, numeric=numeric)
        if issue:
            issues.append(issue)
            ambiguous |= issue.startswith("Ambiguous")
        return column

    measure = request.measure.removeprefix("the ")
    paired = measure.endswith(" from mapped revenue and cost")
    if paired:
        measure = measure.removesuffix(" from mapped revenue and cost")
        if measure not in FINANCIAL:
            issues.append("The paired mapping qualifier is available for profit, loss and margin.")
    verb = re.fullmatch(r"(count distinct|count populated|average|mean|minimum|maximum|min|max|sum|total|kul|count)(?: of)? (.+)", measure)
    key, name = (AGGREGATIONS[verb[1]], verb[2]) if verb else ("sum", measure)
    columns = ()
    formula = ENGINE_TEMPLATES[key].expression
    if measure in {"count", "record count", "row count", "transaction count"} or (key == "count" and name in {"rows", "records", "transactions"}):
        key, formula = "rows", "Count of eligible source records"
    elif measure in {"employee count", "headcount", "count employees", "how many employees", "employees kitne hain", "kitne employees hain"}:
        key, formula = "distinct", "Count of distinct nonblank employee IDs"
        columns = (select("Employee ID", [c for c in frame if column_key(c) in EMPLOYEE_IDS]),)
    elif name in FINANCIAL and (paired or not resolver or name not in resolver.confirmed):
        key = FINANCIAL[name]
        formula = {
            "profit": "Σ(Revenue − Cost) across paired rows",
            "loss": "Σ max(Cost − Revenue, 0) across paired rows",
            "profit and loss": "Profit = Σ(Revenue − Cost); loss = Σ max(Cost − Revenue, 0) across paired rows",
            "margin": "100 × Σ(Revenue − Cost) ÷ Σ Revenue across the same paired rows",
        }[key]
        if verb and (AGGREGATIONS[verb[1]] != "sum" or key == "margin"):
            ambiguous = True
            issues.append("Specify a named column for this aggregation, or ask for the paired financial measure.")
        if not paired and exact(name):
            ambiguous = True
            issues.append(f"Specify “column {name}” for the named field or “{name} from mapped revenue and cost” for the paired measure.")
        columns = tuple(resolve(role, numeric=True) if resolver else
                        select(f"confirmed {role}", [mapping[role]] if mapping.get(role) in frame else [],
                               instruction="Confirm the corresponding source column in Profile & Validate Data.")
                        for role in ("Revenue", "Cost"))
    elif resolver and (
        name.startswith(('"', "column ")) or resolver.candidates(name)
        or not (name in EXPENSES or name in {"salary", "salaries", "inventory", "inventory quantity",
                                            "inventory units", "stock", "stock quantity", "inventory units on hand"}
                or any(name in values for values in METRIC_ALIASES.values()))
    ):
        if name.startswith("column "):
            name = name.removeprefix("column ")
        columns = (resolve(name, numeric=key not in {"count", "distinct"}),)
    else:
        direct = name.startswith("column ")
        matches = exact(name.removeprefix("column "))
        if not direct and name in EXPENSES:
            expense_matches = [c for c in frame if column_key(c) in {"expense", "expenses", "expense amount", "total expense", "total expenses"}]
            matches = list(dict.fromkeys([*expense_matches, *([mapping["Cost"]] if mapping.get("Cost") in frame else [])]))
        elif not direct and any(name in values for values in METRIC_ALIASES.values()):
            role = next(role for role, values in METRIC_ALIASES.items() if name in values)
            confirmed = mapping.get(role)
            if confirmed not in frame:
                matches = []
            else:
                matches = list(dict.fromkeys([confirmed, *matches]))
            name = f"confirmed {role}"
        elif not direct and name in {"salary", "salaries"}:
            matches = [c for c in frame if column_key(c) in SALARY_COLUMNS]
        elif not direct and name in {"inventory", "inventory quantity", "inventory units", "stock", "stock quantity", "inventory units on hand"}:
            matches = inputs.inventory_columns("Quantity", include_invalid=True)
        columns = (select(name, matches, instruction="Name an available source column or confirm the business mapping, where applicable."),)

    category = None
    if request.category:
        if resolver:
            term = request.category
            if not term.startswith('"') and not resolver.candidates(term):
                term = DIMENSIONS.get(term, "Chart category" if term == "category" else term)
            category = resolve(term)
        else:
            matches = exact(request.category) or exact(DIMENSIONS.get(request.category, request.category))
            if not matches and request.category == "category" and mapping.get("Chart category") in frame:
                matches = [mapping["Chart category"]]
            category = select(f"grouping column {request.category}", matches)
    date_column = None
    if request.grain or request.start or request.date_column:
        if resolver and (request.date_column or resolver.candidates("Transaction date")):
            date_column = resolve(request.date_column or "Transaction date")
            if date_column and date_column not in inputs.date_columns():
                issues.append(f"{date_column} has no usable ISO dates. "
                              f"Compatible date columns: {', '.join(inputs.date_columns()) or 'none'}.")
        else:
            mapped_date = mapping.get("Transaction date")
            dates = exact(request.date_column) if request.date_column else (
                [mapped_date] if mapped_date in frame else inputs.date_columns())
            date_column = select("date column", dates, instruction="Provide ISO dates (YYYY-MM-DD) or name a column with “using date <column>”.")
    if request.start and (not valid_day(request.start) or not valid_day(request.end) or request.start > request.end):
        issues.append("Use an inclusive ISO date range with a valid start date on or before the end date.")
    if request.periods and (request.start or request.periods[0] == request.periods[1] or any(
            len(label) != len(request.periods[0]) or not valid_day(label + ("-01" if len(label) == 7 else "-01-01"))
            for label in request.periods)):
        issues.append("Choose two different valid months or years of the same grain with no additional date range.")
    if request.direction and (key == "profit and loss" or request.limit == 0):
        issues.append("Rank a single measure and use a positive limit.")
    if request.records and key in {"rows", "count", "distinct", "profit and loss"}:
        issues.append("Choose a numeric measure for individual source-row rankings.")
    bound = tuple(c for c in (*columns, category, date_column) if c is not None)
    if len(set(bound)) != len(bound):
        issues.append("Use different source columns for each measure, grouping and date input.")
    if request.comparison and key == "profit and loss":
        issues.append("Choose profit or loss as the single measure for this period comparison.")
    return AnalysisSpec(key, tuple(c for c in columns if c is not None), category, date_column, formula,
                        tuple(issues), ambiguous)


@dataclass(frozen=True)
class Bucket:
    label: str
    value: Decimal | None
    rows: int
    rejected: int = 0
    rank: int | None = None
    loss: Decimal | None = None
    baseline: str = ""
    prior: Decimal | None = None
    change: Decimal | None = None
    note: str = ""


@dataclass
class AnalyticalAnswer:
    buckets: list[Bucket]
    evidence: pd.DataFrame
    excluded: int
    unknown_dates: int
    included: int


def period_key(day, grain):
    if grain == "quarter":
        return f"{day[:4]}-Q{(int(day[5:7]) - 1) // 3 + 1}"
    return day[:{"day": 10, "month": 7, "year": 4}[grain]]


def period_start(label):
    if "-Q" in label:
        return date(int(label[:4]), (int(label[-1]) - 1) * 3 + 1, 1)
    return date.fromisoformat(label + {4: "-01-01", 7: "-01", 10: ""}[len(label)])


def period_bounds(label, grain):
    start = period_start(label)
    if grain == "day" or start == date.max:
        return start.isoformat(), start.isoformat()
    months = {"month": 1, "quarter": 3, "year": 12}[grain]
    year, month = divmod(start.month - 1 + months, 12)
    end = date.max if start.year + year > 9999 else date(start.year + year, month + 1, 1) - timedelta(days=1)
    return start.isoformat(), end.isoformat()


def aggregate(key, rows):
    if key == "rows":
        return Decimal(len(rows)), None
    if key in PAIRED:
        value = group_results("profit" if key == "profit and loss" else key, ((*row, "") for row in rows))[0][1]
        loss = group_results("loss", ((*row, "") for row in rows))[0][1] if key == "profit and loss" else None
        return value, loss
    return scalar_result(key, rows, 50), None


def rank_buckets(buckets, request):
    # Stable sorting preserves source or category order inside each exact tie.
    ranked = sorted((item for item in buckets if item.value is not None),
                    key=lambda item: item.value, reverse=request.direction == "top")
    previous = None
    rank = 0
    for position, item in enumerate(ranked, 1):
        if item.value != previous:
            rank, previous = position, item.value
        if request.limit is not None and rank > request.limit:
            break
        yield Bucket(item.label, item.value, item.rows, item.rejected, rank=rank, note=item.note)


def compare_buckets(buckets, request, unknown_dates):
    by_label = {item.label: item for item in buckets}
    if request.periods:
        labels = request.periods
    else:
        labels = tuple(by_label)
    for label in labels:
        item = by_label.get(label, Bucket(label, None, 0, note="No observed records"))
        if request.periods and label == labels[0]:
            yield item
            continue
        baseline = labels[0] if request.periods else previous_period(label, request.comparison)
        if baseline.startswith("0000"):
            baseline = ""
        prior = by_label.get(baseline)
        if item.value is None:
            note = item.note
        elif prior is None:
            note = "No observed baseline"
        elif prior.value is None:
            note = "Baseline has no usable result"
        elif item.note or prior.note or unknown_dates:
            note = "Incomplete input coverage in one or both periods"
        elif request.comparison != "pair" and not prior.value:
            note = "Zero baseline; percentage undefined"
        else:
            delta = item.value - prior.value
            change = delta if request.comparison == "pair" else divide(delta, prior.value, percent=True)
            yield Bucket(label, item.value, item.rows, item.rejected, baseline=baseline, prior=prior.value, change=change)
            continue
        details = " · ".join(dict.fromkeys(part for part in (item.note, note) if part))
        yield Bucket(label, item.value, item.rows, item.rejected, baseline=baseline,
                     prior=prior.value if prior else None, note=details)


def analyze(raw, inputs, plan, spec):
    request = plan.analysis
    frame = inputs.frame
    peers = duplicate_peers(frame.loc[:, raw.columns]) if plan.exclude_duplicates else {}
    columns = tuple(c for c in (*spec.columns, spec.category, spec.date_column) if c is not None)
    measure_kind = "Source column" if spec.key in {"count", "distinct"} else "Decimal"
    amounts = [inputs.parsed(c, measure_kind) for c in spec.columns]
    groups = inputs.parsed(spec.category, "Category") if spec.category else {}
    dates = inputs.parsed(spec.date_column, "Transaction date") if spec.date_column else {}
    members = defaultdict(list)
    rejected = defaultdict(int)
    evidence = []
    excluded = unknown_dates = included = 0

    for row in raw.index:
        retained = row in frame.index
        day, date_status = dates.get(row, (None, "Missing"))
        category, group_status = groups.get(row, (None, "Missing"))
        label = str(row) if request.records else category if spec.category else (
            period_key(day, request.grain) if day and request.grain else "Selected records" if not request.grain else None)
        if not retained:
            status = "Removed by review"
        elif row in peers:
            status = "Exact duplicate"
        elif spec.date_column and day is None:
            status = f"{spec.date_column}: {date_status}"
            excluded += 1
            unknown_dates += 1
        elif (request.start and not request.start <= day <= request.end) or (request.periods and label not in request.periods):
            status = "Outside requested dates"
        else:
            parsed = [values[row] for values in amounts]
            reasons = [f"{c}: {reason}" for c, (value, reason) in zip(spec.columns, parsed, strict=True) if value is None]
            if spec.category and category is None:
                reasons.append(f"{spec.category}: {group_status}")
            if reasons:
                status = "; ".join(reasons)
                excluded += 1
                if label is not None:
                    rejected[label] += 1
            else:
                status = "Included"
                members[label].append(tuple(value for value, _ in parsed))
                included += 1
        values = {f"Original · {c}": raw.at[row, c] if c in raw else "" for c in columns}
        values.update({f"Selected · {c}": frame.at[row, c] if retained else "" for c in columns})
        evidence.append({**values, "Group or period": label or "", "Status": status,
                         "Matches source row": str(peers.get(row, ""))})

    labels = dict.fromkeys((*members, *rejected))
    if not request.records:
        labels = sorted(labels)
    buckets = []
    with localcontext() as context:
        context.prec = sum_precision(100, len(frame))
        for label in labels:
            rows = members[label]
            value, loss = aggregate(spec.key, rows) if rows else (None, None)
            note = "Missing or invalid inputs" if rejected[label] else ""
            if rows and value is None:
                note = "Zero paired revenue; margin undefined"
            if request.grain and request.start:
                first, last = period_bounds(label, request.grain)
                if request.start > first or request.end < last:
                    note = "Date range clips this calendar period" + (f"; {note}" if note else "")
            buckets.append(Bucket(label, value, len(rows), rejected[label], loss=loss, note=note))
        if request.comparison:
            buckets = list(compare_buckets(buckets, request, unknown_dates))
        elif request.direction:
            buckets = [*rank_buckets(buckets, request), *(b for b in buckets if b.value is None)]

    ledger = pd.DataFrame(evidence, index=raw.index.rename("Source row"),
                          columns=[*(f"Original · {c}" for c in columns), *(f"Selected · {c}" for c in columns),
                                   "Group or period", "Status", "Matches source row"])
    return AnalyticalAnswer(buckets, ledger, excluded, unknown_dates, included)


def analytical_suggestions(inputs, original_columns):
    """Offer only questions with usable selected-version inputs for the requested scope."""
    frame = inputs.frame
    numeric = [c for c in inputs.numeric_columns()
               if column_key(c) != "id" and not column_key(c).endswith((" id", " code"))]
    categories = [c for c in inputs.category_columns() if column_key(c) not in EMPLOYEE_IDS
                  and not column_key(c).endswith((" id", " code"))]
    dimensions = {"category", "department", "product", "region", "warehouse"}
    categories = [c for c in categories if column_key(c) in dimensions] + [
        c for c in categories if column_key(c) not in dimensions]
    categories = categories[:6]
    measures = [(f"column {column}", (column,), "sum") for column in numeric[:8]]
    for role in ("Revenue", "Cost"):
        column = inputs.mapping.get(role)
        if column in frame:
            alias = "sales" if role == "Revenue" else "cost"
            measures.insert(0, (alias, (column,), "sum"))
    for phrase, aliases, key in [("salary", SALARY_COLUMNS, "mean"), ("expense", {"expense amount", "expenses", "expense"}, "sum")]:
        matching = [c for c in numeric if column_key(c) in aliases]
        if len(matching) == 1:
            measures.insert(0, (phrase, tuple(matching), key))
    quantities = inputs.inventory_columns("Quantity")
    if len(quantities) == 1:
        measures.insert(0, ("inventory quantity", tuple(quantities), "sum"))
    ids = [c for c in frame if column_key(c) in EMPLOYEE_IDS]
    if len(ids) == 1:
        measures.insert(0, ("employee count", tuple(ids), "distinct"))
    paired = tuple(inputs.mapping.get(role) for role in ("Revenue", "Cost"))
    if all(c in frame for c in paired) and len(set(paired)) == 2:
        suffix = " from mapped revenue and cost" if any(column_key(c) == "profit" for c in frame) else ""
        measures.insert(0, (f"profit{suffix}", paired, "profit"))
    usable = {}
    for _, columns, key in measures:
        if (columns, key) not in usable:
            sets = [inputs.usable(c) if key != "distinct" else {
                row for row, (value, _) in inputs.parsed(c, "Source column").items() if value is not None
            } for c in columns]
            usable[columns, key] = set.intersection(*sets)

    options = []

    def offer(text, *, growth=False):
        plan = route_question(text, inputs.mapping, frame.columns)
        if not plan or not plan.analysis:
            return
        spec = bind_analysis(plan.analysis, inputs)
        if spec.issues:
            return
        if growth:
            # Use the same eligibility rules for gaps, zero baselines and undated records.
            result = analyze(frame.loc[:, original_columns], inputs, plan, spec)
            if not any(b.change is not None for b in result.buckets):
                return
        options.append(text)

    for category in categories:
        group_rows = {row for row, (value, _) in inputs.parsed(category, "Category").items() if value is not None}
        offer(f"Count records by column {category}")
        for name, columns, key in measures:
            if category in columns or group_rows.isdisjoint(usable[columns, key]):
                continue
            label = f"average {name}" if key == "mean" else name
            phrase = f"Sum of {label}" if label.startswith("column ") else label[0].upper() + label[1:]
            offer(f"{phrase} by column {category}")
            if key != "distinct":
                offer(f"Top 5 column {category} by {label}")
                if not name.startswith("column "):
                    offer(f"Bottom 5 column {category} by {label}")

    mapped = inputs.mapping.get("Transaction date")
    dates = [mapped] if mapped in frame else inputs.date_columns()[:3]
    growth_checks = 0
    for column in dates:
        date_rows = {row for row, (value, _) in inputs.parsed(column, "Transaction date").items() if value is not None}
        for name, columns, key in measures:
            if key not in {"sum", "profit"} or column in columns or date_rows.isdisjoint(usable[columns, key]):
                continue
            offer(f"Monthly {name} totals using date {column}")
            if growth_checks < 6 and not name.startswith("column "):
                growth_checks += 1
                offer(f"Month-over-month growth in {name} using date {column}", growth=True)
                offer(f"Year-over-year growth in {name} using date {column}", growth=True)
    return options
