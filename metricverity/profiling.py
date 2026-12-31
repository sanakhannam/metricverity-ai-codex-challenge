"""Compute descriptive counts without altering the imported records."""

from datetime import date
from decimal import Decimal, localcontext
import re
from statistics import median

import pandas as pd

from metricverity.impact import sum_precision


def value_format(values: pd.Series) -> str:
    if values.empty:
        return "Empty"
    if values.str.fullmatch(r"[+-]?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?").all():
        return "Numeric"
    if values.str.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}").all():
        try:
            for value in values.unique():
                date.fromisoformat(value)
        except ValueError:
            return "Date-like with invalid dates"
        return "ISO date"
    return "Text or mixed"


def profile_columns(raw: pd.DataFrame) -> pd.DataFrame:
    summaries = []
    for name, column in raw.items():
        trimmed = column.str.strip()
        present = trimmed.ne("")
        summaries.append({
            "Column": name,
            "Observed format": value_format(trimmed[present]),
            "Missing cells": int((~present).sum()),
            "Distinct nonblank values": column[present].nunique(),
        })
    return pd.DataFrame(summaries, columns=[
        "Column", "Observed format", "Missing cells", "Distinct nonblank values",
    ])


BUSINESS_COLUMNS = {
    "Transaction ID": ("transaction id", "order id", "invoice id", "order number"),
    "Transaction date": ("transaction date", "order date", "sale date", "sales date", "invoice date"),
    "Revenue": ("revenue", "sales amount", "net sales", "total sales", "turnover", "sales revenue"),
    "Cost": ("cost", "total cost", "cost amount", "expense", "total expense"),
    "Chart category": ("category",),
}


def mapping_candidates(headers: list[str]) -> dict[str, list[str]]:
    normalized = {name: re.sub(r"[\s_-]+", " ", name.strip().casefold()) for name in headers}
    return {
        role: [name for name, label in normalized.items() if label in aliases]
        for role, aliases in BUSINESS_COLUMNS.items()
    }


def suggest_mappings(headers: list[str]) -> dict[str, str | None]:
    return {
        role: matches[0] if len(matches) == 1 else None
        for role, matches in mapping_candidates(headers).items()
    }


def detailed_column_statistics(raw: pd.DataFrame, profile: pd.DataFrame) -> pd.DataFrame:
    """Add descriptive statistics for nonblank values with a reliably observed format."""
    statistics = []
    for name, observed in zip(profile["Column"], profile["Observed format"], strict=True):
        values = raw[name].str.strip()
        values = values[values.ne("")]
        summary = dict.fromkeys(("Minimum", "Maximum", "Mean", "Median", "Mode"), "—")
        if observed == "Numeric":
            numbers = values.map(Decimal)
            with localcontext() as context:
                context.prec = sum_precision(int(values.str.len().max()), len(numbers))
                summary.update({
                    "Minimum": str(min(numbers)),
                    "Maximum": str(max(numbers)),
                    "Mean": str(sum(numbers) / Decimal(len(numbers))),
                    "Median": str(median(numbers)),
                })
            values = numbers
        elif observed == "ISO date":
            summary.update({"Minimum": values.min(), "Maximum": values.max()})
        frequencies = values.value_counts()
        if len(frequencies) and frequencies.iloc[0] > 1:
            modes = frequencies[frequencies.eq(frequencies.iloc[0])]
            summary["Mode"] = str(modes.index[0]) if len(modes) == 1 else "Multiple modes"
        statistics.append(summary)
    return profile.join(pd.DataFrame(statistics, index=profile.index))
