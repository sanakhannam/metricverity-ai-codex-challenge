"""Dataset-aware, deterministic Formula Studio calculations."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
import re

import pandas as pd

from metricverity.cleaning import DATE, valid_value
from metricverity.impact import read_amount, sum_precision
from metricverity.ingestion import MAX_RECORDS
from metricverity.profiling import suggest_mappings


from metricverity.formula_library import ENGINE_TEMPLATES, GROUP_KEYS, PERIOD_KEYS, SCALAR_KEYS, TEMPLATES, Template


def numeric_input(text: str) -> tuple[Decimal | None, str]:
    value = text.strip()
    if sum(character.isdigit() for character in value) > 100:
        return None, "Exceeds 100 digits"
    return read_amount(value)


def other_input(text: str, role: str) -> tuple[str | None, str]:
    value = text.strip()
    if not value:
        return None, "Missing"
    if role == "Transaction date":
        return (value, "Included") if valid_value(value, DATE) else (None, "Invalid ISO date")
    return text, "Included"


class FormulaInputs:
    """Parse each selected version's columns once, retaining the source text in the frame."""

    def __init__(self, frame: pd.DataFrame, mapping: dict[str, str]):
        self.frame = frame
        self.mapping = mapping
        self._parsed = {}
        self._valid = {}
        self._nonzero = {}
        self._numeric = None
        self._categories = None
        self._dates = None

    def parsed(self, column: str, role: str):
        kind = role if role in {"Transaction date", "Transaction ID", "Source column", "Category"} else "Decimal"
        key = (column, kind)
        if key not in self._parsed:
            series = self.frame[column]
            values = (series.map(numeric_input) if kind == "Decimal"
                      else series.map(lambda value: other_input(value, kind)))
            self._parsed[key] = values.to_dict()
        return self._parsed[key]

    def usable(self, column: str, *, nonzero: bool = False) -> set[int]:
        cache = self._nonzero if nonzero else self._valid
        if column not in cache:
            cache[column] = {row for row, (value, status) in self.parsed(column, "Decimal").items()
                             if status == "Included" and (not nonzero or value != 0)}
        return cache[column]

    def numeric_columns(self) -> list[str]:
        suggestions = suggest_mappings(list(self.frame))
        dimensions = {self.mapping.get(role, suggestions.get(role))
                      for role in ("Transaction ID", "Transaction date", "Chart category")}
        if self._numeric is None:
            self._numeric = [column for column in self.frame if column not in dimensions and self.usable(column)]
        return self._numeric

    def date_columns(self) -> list[str]:
        if self._dates is None:
            self._dates = [column for column in self.frame if any(value is not None for value, _ in
                                                                 self.parsed(column, "Transaction date").values())]
        return self._dates

    def has_date_amount_pair(self):
        for date in self.date_columns():
            dates = {row for row, (value, _) in self.parsed(date, "Transaction date").items() if value}
            if any(amount != date and not dates.isdisjoint(self.usable(amount)) for amount in self.numeric_columns()):
                return True
        return False

    def text_columns(self) -> list[str]:
        return [column for column in self.frame if self.frame[column].str.strip().ne("").any()]

    def category_columns(self) -> list[str]:
        if self._categories is None:
            identifier = self.mapping.get("Transaction ID", suggest_mappings(list(self.frame)).get("Transaction ID"))
            measures = set(self.numeric_columns()) | set(self.date_columns()) | {identifier}
            mapped = self.mapping.get("Chart category")
            self._categories = []
            for column in self.text_columns():
                if column == mapped or column not in measures:
                    labels = self.frame.loc[self.frame[column].str.strip().ne(""), column].nunique()
                    if 2 <= labels <= 20:
                        self._categories.append(column)
        return self._categories

    def inventory_columns(self, role: str, *, include_invalid=False) -> list[str]:
        aliases = {
            "Quantity": {"quantity", "qty", "stock quantity", "stock on hand", "units on hand", "quantity on hand"},
            "Unit cost": {"unit cost", "cost per unit", "per unit cost", "unit purchase cost"},
        }
        columns = self.frame.columns if include_invalid else self.numeric_columns()
        return [column for column in columns
                if re.sub(r"[\s_-]+", " ", column.strip().casefold()) in aliases[role]]

    def change_options(self, columns: list[str]) -> dict[str, list[str]]:
        return {current: priors for current in columns if (priors := [
            prior for prior in columns
            if prior != current and not self.usable(current).isdisjoint(self.usable(prior, nonzero=True))
        ])}

    def eligible_rows(self, template: Template, columns: tuple[str, ...]):
        if len(columns) != len(template.roles) or any(column not in self.frame for column in columns):
            raise ValueError("Map every required input to an available source column.")
        if len(set(columns)) != len(columns):
            raise ValueError("Map each required input to a different source column.")
        parsed = [self.parsed(column, role) for column, role in zip(columns, template.roles, strict=True)]
        for row in self.frame.index:
            inputs = tuple(item[row][0] for item in parsed)
            reasons = [f"{role}: {item[row][1].lower()}" for role, item in zip(template.roles, parsed, strict=True)
                       if item[row][0] is None]
            if "Weight" in template.roles and inputs[1] is not None and inputs[1] <= 0:
                reasons.append("Weight: must be positive")
            if template.denominator is not None and inputs[template.denominator] == 0:
                reasons.append(f"{template.roles[template.denominator]}: zero denominator")
            yield row, inputs, "; ".join(reasons) or "Included"

    def selection_options(self, key: str, *, grain: str = "month", first_only: bool = False) -> dict[str, list[str]]:
        """Return usable source columns and, for pair templates, their compatible partners."""
        template = TEMPLATES[key]
        numeric = self.numeric_columns()
        if template.business:
            columns = tuple(self.mapping.get(role) for role in template.roles)
            if any(column not in self.frame for column in columns) or len(set(columns)) != len(columns):
                return {}
            if key == "margin":
                if next(self._eligible(template, columns), None) is not None:
                    return {columns[0]: list(columns[1:])}
                if self.grouping_options(key, columns):
                    return {columns[0]: list(columns[1:])}
                return {}
            elif key == "growth":
                pairs = self._eligible(template, columns)
                if not any(item[-1] is not None for item in period_results(key, pairs, grain)):
                    return {}
            elif next(self._eligible(template, columns), None) is None:
                return {}
            return {columns[0]: list(columns[1:])}
        if key == "change":
            return self.change_options(numeric)
        if key == "inventory_value":
            costs = self.inventory_columns("Unit cost")
            return {quantity: partners for quantity in self.inventory_columns("Quantity") if (partners := [
                cost for cost in costs if not self.usable(quantity).isdisjoint(self.usable(cost))
            ])}
        if key in {"correlation", "slope"}:
            return {column: partners for column in numeric if (partners := [
                other for other in numeric if other != column
                and len(self.usable(column) & self.usable(other)) >= 2
            ])}
        if key == "weighted":
            weights = {column: {row for row, (value, _) in self.parsed(column, "Decimal").items()
                                if value is not None and value > 0} for column in numeric}
            return {column: partners for column in numeric if (partners := [
                weight for weight, rows in weights.items() if weight != column and not rows.isdisjoint(self.usable(column))
            ])}
        if key in PERIOD_KEYS or key == "contribution":
            candidates = self.category_columns() if key == "contribution" else self.date_columns()
            options = {}
            for column in numeric:
                partners = []
                for other in candidates:
                    if column == other:
                        continue
                    if key == "contribution":
                        compatible = bool(group_results(key, self._eligible(template, (column, other), grouped=True)))
                    else:
                        compatible = any(item[-1] is not None for item in
                                         period_results(key, self._eligible(template, (column, other)), grain))
                    if compatible:
                        if first_only:
                            return {column: [other]}
                        partners.append(other)
                if partners:
                    options[column] = partners
            return options
        if key in {"count", "distinct"}:
            return dict.fromkeys(self.text_columns(), [])
        if key == "moving":
            numeric = [column for column in numeric if len(self.usable(column)) >= 2]
        if key in {"mode", "cumulative"}:
            numeric = [column for column in numeric if self._supports_distribution(key, column)]
        return dict.fromkeys(numeric, [])

    def _supports_distribution(self, key, column):
        values = [value for value, _ in self.parsed(column, "Decimal").values() if value is not None]
        if key == "mode":
            return len(set(values)) < len(values)
        return min(values) >= 0 and max(values) > 0

    def _eligible(self, template, columns, *, grouped=False):
        if grouped:
            template = replace(template, roles=template.roles + ("Category",))
        return (values for _, values, status in self.eligible_rows(template, columns) if status == "Included")

    def recommend(self) -> list[str]:
        return [key for key in TEMPLATES if self.selection_options(key, first_only=True)
                or (key == "period" and self.selection_options(key, grain="year", first_only=True))]

    def grouping_options(self, key, columns):
        template = replace(TEMPLATES[key], denominator=None)
        return [category for category in self.category_columns() if category not in columns and
                any(value is not None for _, value in
                    group_results(key, self._eligible(template, columns + (category,), grouped=True)))]


@dataclass
class FormulaResult:
    values: pd.Series
    statuses: pd.Series
    summary: Decimal | None = None
    periods: tuple[tuple[str, Decimal, str | None, Decimal | None, Decimal | None], ...] = ()
    contributors: int = 0
    groups: tuple[tuple[str, Decimal | None], ...] = ()
    modes: tuple[tuple[Decimal, int], ...] = ()
    row_groups: dict[int, str] | None = None
    issue: str = ""
    share_of_nonnegative_total: bool = False


def has_formula_result(result, key, row_result):
    return (
        result.summary is not None or bool(result.modes)
        or any(value is not None for _, value in result.groups)
        or any((total if key == "monthly" else change) is not None
               for _, total, _, _, change in result.periods)
        or (row_result and result.values.notna().any())
    )


def divide(numerator: Decimal, denominator: Decimal, *, percent: bool = False) -> Decimal:
    # Apply the multiplier before rounding the quotient.
    scaled = numerator * 100 if percent else numerator
    with localcontext() as context:
        context.prec = 28
        return scaled / denominator


def daily_totals(pairs) -> dict[str, Decimal]:
    totals = defaultdict(Decimal)
    # Formula inputs are bounded to 100 digits, including fractional digits.
    with localcontext() as context:
        context.prec = sum_precision(100, MAX_RECORDS)
        for amount, day in pairs:
            totals[day] += amount
    return dict(sorted(totals.items()))


def period_label(key: str, date: str, grain: str) -> str:
    if key in {"growth", "growth_rate"}:
        return date
    return date[:4 if key == "period" and grain == "year" else 7]


def previous_period(label: str, key: str) -> str:
    year = int(label[:4])
    if len(label) == 4:
        return f"{year - 1:04d}"
    month = int(label[5:])
    if key == "yoy":
        return f"{year - 1:04d}-{month:02d}"
    return f"{year:04d}-{month - 1:02d}" if month > 1 else f"{year - 1:04d}-12"


def period_results(key, pairs, grain):
    totals = daily_totals((amount, period_label(key, date, grain)) for amount, date in pairs)
    periods = []
    observed = None
    with localcontext() as context:
        context.prec = sum_precision(100, MAX_RECORDS)
        for label, total in totals.items():
            baseline = observed if key in {"growth", "growth_rate", "monthly"} else previous_period(label, key)
            prior = totals.get(baseline)
            change = None
            if prior is not None:
                if key == "period":
                    change = total - prior
                elif prior:
                    change = divide(total - prior, prior, percent=True)
            periods.append((label, total, baseline, prior, change))
            observed = label
    return tuple(periods)


def group_results(key, rows):
    sums = defaultdict(Decimal)
    revenues = defaultdict(Decimal)
    counts = Counter()
    with localcontext() as context:
        context.prec = sum_precision(100, MAX_RECORDS)
        for *values, category in rows:
            amount = values[0]
            if key in {"profit", "loss", "margin"}:
                revenue, cost = values
                amount = revenue - cost
                revenues[category] += revenue
                if key == "loss":
                    amount = max(-amount, Decimal(0))
            sums[category] += amount
            counts[category] += 1
        if key == "contribution":
            denominator = sum(sums.values(), Decimal(0))
            if len(sums) < 2 or not denominator:
                return ()
        else:
            denominator = None
        return tuple((category, (
            divide(amount, denominator, percent=True) if key == "contribution" else
            divide(amount, Decimal(counts[category])) if key == "mean" else
            (divide(amount, revenues[category], percent=True) if revenues[category] else None) if key == "margin"
            else amount
        )) for category, amount in sorted(sums.items()))


STREAMING_SCALARS = frozenset({"sum", "count", "distinct", "mean", "min", "max"})


class ScalarReduction:
    """Accumulate eligible values under the caller's Decimal context."""

    def __init__(self, key, *, ordered_distinct=False):
        self.key = key
        self.count = 0
        self.total = Decimal(0)
        self.extreme = None
        self.seen = set() if key == "distinct" and not ordered_distinct else None
        self.previous = None

    def add(self, value):
        if self.key == "distinct":
            if self.seen is not None:
                self.seen.add(value)
            elif value != self.previous:
                self.count += 1
                self.previous = value
            return
        self.count += 1
        if self.key in {"sum", "mean"}:
            self.total += value
        elif self.key == "min":
            self.extreme = value if self.extreme is None else min(self.extreme, value)
        elif self.key == "max":
            self.extreme = value if self.extreme is None else max(self.extreme, value)

    def result(self, *, mean_in_context=False):
        count = len(self.seen) if self.seen is not None else self.count
        if not count:
            return None
        if self.key in {"count", "distinct"}:
            return Decimal(count)
        if self.key in {"min", "max"}:
            return self.extreme
        if self.key == "mean":
            # Business expressions consume the full-precision mean. Formula Studio
            # retains its existing 28-digit quotient contract.
            return self.total / Decimal(count) if mean_in_context else divide(self.total, Decimal(count))
        return self.total


def reduce_scalar(key, values, *, row_count, ordered_distinct=False):
    """Exact shared scalar reduction. Ordered distinct scans retain only the last value."""
    reduction = ScalarReduction(key, ordered_distinct=ordered_distinct)
    with localcontext() as context:
        context.prec = sum_precision(100, row_count)
        for value in values:
            reduction.add(value)
    return reduction.result()


def scalar_result(key, rows, percentile):
    if key in STREAMING_SCALARS:
        return reduce_scalar(key, (values[0] for values in rows), row_count=len(rows))
    first = [values[0] for values in rows]
    count = len(first)
    if key == "range":
        return max(first) - min(first)
    if key in {"median", "percentile"}:
        ordered = sorted(first)
        offset = (count - 1) * Decimal(50 if key == "median" else percentile) / 100
        lower = int(offset)
        return ordered[lower] + (ordered[min(lower + 1, count - 1)] - ordered[lower]) * (offset - lower)
    total = sum(first, Decimal(0))
    if key in {"variance", "std", "weighted"}:
        # Squaring/products can double the required significant digits.
        with localcontext() as context:
            context.prec = sum_precision(200, count)
            if key == "weighted":
                return divide(sum(value * weight for value, weight in rows), sum(weight for _, weight in rows))
            numerator = count * sum(value * value for value in first) - total * total
            denominator = Decimal(count * count)
            if key == "variance":
                return divide(numerator, denominator)
            standard_deviation = (numerator / denominator).sqrt()
        with localcontext() as context:
            context.prec = 28
            return +standard_deviation
    divisor = len({order for _, order in rows}) if key == "aov" else count
    return divide(total, Decimal(divisor))


def calculate(key: str, inputs: FormulaInputs, columns: tuple[str, ...], *, group: str | None = None,
              percentile: int = 50, window: int = 3, grain: str = "month") -> FormulaResult:
    template = ENGINE_TEMPLATES[key]
    if template.business and tuple(inputs.mapping.get(role) for role in template.roles) != columns:
        raise ValueError("Use the confirmed business column mappings for this template.")
    if group is not None and key not in GROUP_KEYS:
        raise ValueError("This formula does not support categories.")
    if key == "contribution" and group is None:
        raise ValueError("Select a category column to calculate percentage contribution.")
    if key == "percentile" and not 0 <= percentile <= 100:
        raise ValueError("Choose a percentile between 0 and 100.")
    if key == "moving" and not 2 <= window <= MAX_RECORDS:
        raise ValueError("Choose a window between 2 and 20,000 observations.")
    if key == "period" and grain not in {"month", "year"}:
        raise ValueError("Choose calendar months or years.")
    if group is not None:
        template = replace(template, roles=template.roles + ("Category",), denominator=None)
        columns += (group,)
    rows = list(inputs.eligible_rows(template, columns))
    included = {row: values for row, values, status in rows if status == "Included"}
    result = FormulaResult(
        pd.Series([None] * len(rows), index=inputs.frame.index, dtype=object),
        pd.Series([status for _, _, status in rows], index=inputs.frame.index, dtype="str"),
        contributors=len(included),
    )
    if not included:
        result.issue = "There are no records with usable inputs on the same row."
        return result

    with localcontext() as context:
        context.prec = sum_precision(100, len(rows))
        if group is not None:
            result.groups = group_results(key, included.values())
            result.row_groups = {row: values[-1] for row, values in included.items()}
            if key == "contribution":
                totals = group_results("sum", included.values())
                result.share_of_nonnegative_total = all(amount >= 0 for _, amount in totals)
            if not result.groups:
                result.issue = "Percentage contribution needs two usable categories and a nonzero signed total."
            elif any(value is None for _, value in result.groups):
                result.issue = "Categories with zero paired revenue have undefined margins."
        elif key in PERIOD_KEYS:
            result.periods = period_results(key, included.values(), grain)
            result.row_groups = {row: period_label(key, values[1], grain) for row, values in included.items()}
            if any(item[-1] is None for item in result.periods):
                result.issue = "Some periods have a missing or zero comparison baseline."
        elif key == "rank":
            ranks = {}
            for rank, amount in enumerate(sorted((values[0] for values in included.values()), reverse=True), 1):
                ranks.setdefault(amount, Decimal(rank))
            for row, (amount,) in included.items():
                result.values.at[row] = ranks[amount]
        elif key in {"inventory_item", "inventory_value"}:
            context.prec = sum_precision(200, len(rows))
            products = {row: quantity * cost for row, (quantity, cost) in included.items()}
            if key == "inventory_value":
                result.summary = sum(products.values())
            else:
                result.values.update(pd.Series(products, dtype=object))
        elif key in {"correlation", "slope"}:
            pairs = tuple(included.values())
            with localcontext() as precise:
                precise.prec = sum_precision(410, len(pairs))
                n = len(pairs)
                sx = sum(x for x, _ in pairs)
                sy = sum(y for _, y in pairs)
                xx = n * sum(x * x for x, _ in pairs) - sx * sx
                yy = n * sum(y * y for _, y in pairs) - sy * sy
                xy = n * sum(x * y for x, y in pairs) - sx * sy
                if n < 2 or not xx or (key == "correlation" and not yy):
                    result.issue = ("Select at least two paired records with variation in "
                                    + ("both columns." if key == "correlation" else "X."))
                else:
                    result.summary = divide(xy, xx if key == "slope" else (xx * yy).sqrt())
        elif key in SCALAR_KEYS:
            result.summary = scalar_result(key, list(included.values()), percentile)
        elif key == "mode":
            counts = Counter(value for value, in included.values())
            most = max(counts.values())
            result.modes = tuple((value, most) for value in sorted(counts) if most > 1 and counts[value] == most)
            if not result.modes:
                result.issue = "No usable numeric value occurs more than once."
        elif key in {"running", "moving", "cumulative"}:
            accumulate(key, included, result, window)
        else:
            for row, (left, right) in included.items():
                difference = left - right
                if key == "loss":
                    result.values.at[row] = max(-difference, Decimal(0))
                else:
                    result.values.at[row] = (difference if template.denominator is None else
                                             divide(difference, (left, right)[template.denominator], percent=True))
    return result


def accumulate(key, included, result, window):
    ordered = list(included.items())
    total = sum(value for _, (value,) in ordered)
    if key == "cumulative" and (total <= 0 or any(value < 0 for _, (value,) in ordered)):
        result.issue = "Cumulative percentage needs nonnegative values and a positive total."
        return
    running = Decimal(0)
    for index, (row, (value,)) in enumerate(ordered):
        running += value
        if key == "running":
            result.values.at[row] = running
        elif key == "cumulative":
            result.values.at[row] = divide(running, total, percent=True)
        elif index + 1 < window:
            result.statuses.at[row] = "Contributes to the window; no result yet"
        else:
            if index >= window:
                running -= ordered[index - window][1][0]
            result.values.at[row] = divide(running, Decimal(window))
    if key == "moving":
        result.issue = f"The first {min(window - 1, len(ordered))} usable observations lack a full trailing window."
