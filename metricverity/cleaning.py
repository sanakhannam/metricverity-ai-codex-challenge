"""Deterministic cleaning rules and applicable trust-score denominators."""

from dataclasses import dataclass
from datetime import date
import json
import re

import pandas as pd


DUPLICATE = "Exact duplicate"
SPACE = "Outer whitespace"
MISSING = "Missing value"
DATE = "Invalid ISO date"
NUMBER = "Invalid decimal"
ISO_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
DECIMAL_PATTERN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")
CATEGORIES = {"region", "product", "category", "department", "country"}


@dataclass(frozen=True, slots=True)
class Finding:
    row: int
    column: str | None
    kind: str
    value: str
    proposed: str | None = None
    peer: int | None = None
    safe: bool = False
    detail: str = ""

    @property
    def reason(self) -> str:
        if self.detail:
            return self.detail
        if self.kind == DUPLICATE:
            return f"Every field in this record currently matches source row {self.peer}."
        return {
            SPACE: "The value has leading or trailing whitespace.",
            MISSING: "The field is empty or contains only whitespace.",
            DATE: "The value does not represent a calendar date in YYYY-MM-DD format.",
            NUMBER: "The mapped amount is not a plain signed or unsigned decimal.",
        }[self.kind]

    @property
    def explanation(self) -> str:
        if self.kind == DUPLICATE:
            return f"Verify that both rows represent the same real-world record before excluding this copy. Source row {self.peer} will remain."
        if self.kind == SPACE:
            if self.safe:
                return "Remove outer spaces to match an existing label in this category."
            return "Trim the surrounding whitespace after verifying it has no business meaning."
        if self.proposed is not None:
            return "Confirm the proposed value against the source or the applicable rule."
        return "Check the source record and enter a verified value, or leave this issue unresolved."


def valid_value(value: str, rule: str | None) -> bool:
    if rule == NUMBER:
        return bool(DECIMAL_PATTERN.fullmatch(value))
    if rule == DATE:
        if not ISO_PATTERN.fullmatch(value):
            return False
        try:
            date.fromisoformat(value)
        except ValueError:
            return False
    return True


def validation_rules(raw: pd.DataFrame, mapping: dict[str, str]) -> dict[str, str]:
    """Choose scope once from the original data for comparable before/after scores."""
    rules = {}
    for name, series in raw.items():
        if name in (mapping.get("Cost"), mapping.get("Revenue")):
            rules[name] = NUMBER
        elif name == mapping.get("Transaction date"):
            rules[name] = DATE
        elif name not in mapping.values():
            nonblank = {v.strip() for v in series if v.strip()}
            if nonblank and all(ISO_PATTERN.fullmatch(v) for v in nonblank):
                rules[name] = DATE
    return rules


def row_text(frame: pd.DataFrame, row: int) -> str:
    return json.dumps(frame.loc[row].to_dict(), ensure_ascii=False)


@dataclass
class Inspection:
    issues: list[Finding]
    dimensions: dict[str, tuple[int, int]]

    @property
    def score(self) -> float | None:
        ratios = [ok / total for ok, total in self.dimensions.values() if total]
        return 100 * sum(ratios) / len(ratios) if ratios else None


def duplicate_peers(frame: pd.DataFrame) -> dict[int, int]:
    """Map every repeated full record to the first matching source ID."""
    seen = {}
    peers = {}
    for row, values in zip(frame.index, frame.itertuples(index=False, name=None), strict=True):
        if values in seen:
            peers[row] = seen[values]
        else:
            seen[values] = row
    return peers


def inspect(frame: pd.DataFrame, rules: dict[str, str], mapping: dict[str, str]) -> Inspection:
    findings = []
    peers = duplicate_peers(frame)
    duplicates = len(peers)
    missing = padded = tested = invalid = 0
    for row, first in peers.items():
        findings.append(Finding(row, None, DUPLICATE, row_text(frame, row), peer=first))

    for column, series in frame.items():
        rule = rules.get(column)
        category = column.strip().casefold() in CATEGORIES and (
            column not in mapping.values() or column == mapping.get("Chart category")
        )
        labels = set(series) if category else set()
        for row, value in series.items():
            trimmed = value.strip()
            if not trimmed:
                missing += 1
                findings.append(Finding(row, column, MISSING, value))
                continue
            if value != trimmed:
                padded += 1
                safe = trimmed in labels and value.strip(" ") == trimmed
                findings.append(Finding(row, column, SPACE, value, trimmed, safe=safe))
            if rule:
                tested += 1
                if not valid_value(trimmed, rule):
                    invalid += 1
                    findings.append(Finding(row, column, rule, value))
    cells = frame.size
    present = cells - missing
    return Inspection(findings, {
        "Completeness": (present, cells),
        "Uniqueness": (len(frame) - duplicates, len(frame)),
        "Validity": (tested - invalid, tested),
        "Consistency": (present - padded, present),
    })
