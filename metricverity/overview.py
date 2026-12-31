"""Recommend revenue charts from the evidence in one dataset version."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, localcontext
from math import isfinite

import pandas as pd

from metricverity.cleaning import CATEGORIES, DATE, valid_value
from metricverity.impact import sum_precision


@dataclass(frozen=True)
class ChartChoice:
    column: str
    daily: bool = False

    @property
    def label(self) -> str:
        return f"Daily revenue by {self.column}" if self.daily else f"Revenue by {self.column}"


def group_keys(series: pd.Series, daily: bool) -> pd.Series:
    """Preserve exact category labels. Apply the cleaning date rule to observed days."""
    trimmed = series.str.strip()
    if daily:
        return trimmed.where(trimmed.map(lambda value: valid_value(value, DATE)))
    return series.where(trimmed.ne(""))


def recommend_charts(frame, mapping, evidence):
    choices, reasons = [], []
    categories = [name for name in frame if name == mapping.get("Chart category")
                  or (name.strip().casefold() in CATEGORIES and name not in mapping.values())]
    if not categories:
        reasons.append("Confirm a Chart category in Business impact, or use a region, product, category, department or country column.")
    candidates = [ChartChoice(name) for name in categories]
    date_column = mapping.get("Transaction date")
    if date_column in frame:
        candidates.append(ChartChoice(date_column, daily=True))
    else:
        reasons.append("Confirm a Transaction date column in Business impact to see a daily trend.")

    included = evidence["Revenue status"].eq("Included")
    for choice in candidates:
        distinct = group_keys(frame.loc[included, choice.column], choice.daily).nunique()
        if distinct < 2:
            dimension = "valid dates" if choice.daily else "nonblank categories"
            reasons.append(f"{choice.column} needs at least two {dimension} on rows with usable revenue.")
        elif not choice.daily and distinct > 20:
            reasons.append(f"{choice.column} has {distinct:,} eligible categories. The comparison supports up to 20.")
        else:
            choices.append(choice)
    return choices, reasons


@dataclass
class ChartResult:
    totals: dict[str, Decimal]
    subtotal: Decimal
    evidence: pd.DataFrame


def group_revenue(frame: pd.DataFrame, evidence: pd.DataFrame, choice: ChartChoice) -> ChartResult:
    rows = evidence.copy()
    dimension = frame[choice.column]
    keys = group_keys(dimension, choice.daily)
    rows["Grouping value"] = dimension
    status = rows["Revenue status"].copy()
    missing_key = keys.isna() & status.eq("Included")
    status.loc[missing_key] = "Missing group"
    if choice.daily:
        status.loc[missing_key & dimension.str.strip().ne("")] = "Invalid ISO date"
    rows["Chart status"] = status
    included = status.eq("Included")
    values = rows.loc[included, "Revenue value"]
    totals = defaultdict(Decimal)
    with localcontext() as context:
        context.prec = sum_precision(max(map(len, values), default=0), len(rows))
        for key, value in zip(keys[included], values, strict=True):
            totals[key] += Decimal(value.strip())
        subtotal = sum(totals.values(), Decimal(0))
    return ChartResult(dict(sorted(totals.items())), subtotal, rows)


def plot_values(totals: dict[str, Decimal]) -> list[float] | None:
    values = [float(amount) for amount in totals.values()]
    if any(not isfinite(value) or (value == 0 and exact != 0)
           for value, exact in zip(values, totals.values(), strict=True)):
        return None
    if len(set(values)) < len(set(totals.values())):
        return None
    return values
