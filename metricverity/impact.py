"""Revenue reconciliation over stable source rows and active review decisions."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING

import pandas as pd

from metricverity.cleaning import NUMBER, valid_value

if TYPE_CHECKING:
    from metricverity.review import Review


@dataclass
class RevenueImpact:
    original: Decimal | None
    cleaned: Decimal | None
    difference: Decimal | None
    percent_change: Decimal | None
    evidence: pd.DataFrame


def read_amount(text: str | None) -> tuple[Decimal | None, str]:
    if text is None:
        return None, "Removed by review"
    stripped = text.strip()
    if not stripped:
        return None, "Missing"
    if not valid_value(stripped, NUMBER):
        return None, "Invalid decimal"
    return Decimal(stripped), "Included"


def sum_precision(max_text_width: int, row_count: int) -> int:
    # Integer and fractional digits can come from different rows. Allow for carry.
    return max(28, 2 * int(max_text_width) + len(str(row_count)) + 6)


def revenue_impact(raw: pd.DataFrame, mapping: dict[str, str], review: "Review", *, cleaned=None) -> RevenueImpact:
    column = mapping.get("Revenue")
    if cleaned is None:
        cleaned, _ = review.materialize(raw)
    if column not in cleaned and column not in raw:
        raise ValueError("Confirm a Revenue column in Business impact to calculate impact.")

    original = raw[column] if column in raw else pd.Series("", index=raw.index)
    retained = cleaned[column].to_dict() if column in cleaned else dict.fromkeys(cleaned.index, "")
    references = defaultdict(list)
    for batch in review.active():
        if batch.calculated and batch.calculated.name == column:
            for row in retained:
                references[row].append(f"#{batch.number} · Calculated column")
    for (event, _), change in review.decision_entries():
        if change.action == "Reject":
            continue
        if change.column is None:
            references[change.finding.row].append(f"#{event} · Excluded repeat of row {change.finding.peer}")
        elif change.column == column:
            references[change.finding.row].append(f"#{event} · {change.action}")

    # A sum needs room for integer and fractional digits from different rows,
    # plus carry digits for the row count. Never round individual source amounts.
    rows = raw.index.union(cleaned.index, sort=False)
    width = max(max(original.str.len(), default=0), max(map(len, retained.values()), default=0))
    with localcontext() as ctx:
        ctx.prec = sum_precision(width, len(rows))
        original_total = cleaned_total = Decimal(0)
        original_count = cleaned_count = 0
        records = []
        for row in rows:
            original_text = original.get(row)
            cleaned_text = retained.get(row)
            before, original_status = read_amount(original_text)
            if column not in raw:
                original_status = "Column unavailable in Original"
            after, cleaned_status = read_amount(cleaned_text)
            if column not in cleaned and row in retained:
                cleaned_status = "Column unavailable in Cleaned"
            if before is not None:
                original_total += before
                original_count += 1
            if after is not None:
                cleaned_total += after
                cleaned_count += 1
            change_text = ""
            if column in raw and column in cleaned and (before is not None or after is not None):
                change = (after if after is not None else Decimal(0)) - (
                    before if before is not None else Decimal(0)
                )
                change_text = format(change, "f")
            records.append({
                "Original value": original_text or "", "Cleaned value": cleaned_text or "",
                "Contribution change": change_text, "Review decision": " / ".join(references[row]),
                "Original status": original_status, "Cleaned status": cleaned_status,
            })
        difference = percent = None
        if original_count and cleaned_count:
            difference = cleaned_total - original_total
            if original_total:
                percent = difference * 100 / original_total

    return RevenueImpact(
        original_total if original_count else None, cleaned_total if cleaned_count else None,
        difference, percent, pd.DataFrame(records, index=rows.rename("Source row")),
    )
