"""Calculate financial results from confirmed, same-row decimal inputs."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_EVEN, localcontext

import pandas as pd

from metricverity.cleaning import duplicate_peers
from metricverity.impact import read_amount, sum_precision

FINANCIAL_ROLES = ("Revenue", "Cost")
ROW_PROFIT = "Row profit = Revenue − Cost"
FORMULAS = {
    "Profit": "Total profit = sum of eligible row profits",
    "Loss": "Total loss = sum of absolute eligible row profits below zero",
    "Margin": "Overall profit margin = 100 × sum of eligible row profits ÷ sum of eligible revenue",
    "Profitable records": "Profitable records = count of eligible rows with profit above zero",
    "Loss-making records": "Loss-making records = count of eligible rows with profit below zero",
}


@dataclass
class ProfitAnalysis:
    evidence: pd.DataFrame
    unmapped: tuple[str, ...]
    eligible: int
    incomplete: int
    revenue: Decimal
    profit: Decimal
    loss: Decimal
    profitable: int
    loss_making: int

    def result(self, operation):
        if not self.eligible:
            return None
        if operation == "Margin":
            if not self.revenue:
                return None
            with localcontext() as context:
                context.prec = 28
                context.rounding = ROUND_HALF_EVEN
                digits = self.profit.as_tuple()
                numerator = Decimal((digits.sign, digits.digits, digits.exponent + 2))
                return numerator / self.revenue
        return {
            "Profit": self.profit,
            "Loss": self.loss,
            "Profitable records": self.profitable,
            "Loss-making records": self.loss_making,
        }[operation]


def analyze_profit(raw, frame, mapping, exclude_duplicates=False):
    columns = {role: mapping[role] for role in FINANCIAL_ROLES if mapping.get(role) in frame}
    unmapped = tuple(role for role in FINANCIAL_ROLES if role not in columns)
    peers = duplicate_peers(frame.loc[:, raw.columns]) if exclude_duplicates else {}
    widths = (frame[column].str.len().max() for column in columns.values() if not frame.empty)
    revenue = profit = loss = Decimal(0)
    eligible = incomplete = profitable = loss_making = 0
    records = []
    with localcontext() as context:
        context.prec = sum_precision(max(widths, default=0), len(frame))
        for row in raw.index:
            retained = row in frame.index
            fields = {}
            amounts = {}
            for role in FINANCIAL_ROLES:
                column = columns.get(role)
                original = raw.at[row, column] if column in raw else ""
                selected = frame.at[row, column] if retained and column is not None else None
                amount, status = read_amount(selected)
                amounts[role] = amount
                fields[f"Original {role}"] = original
                fields[f"Selected {role}"] = selected if selected is not None else ""
                fields[f"{role} status"] = "Mapping required" if column is None else status

            row_profit = None
            outcome = ""
            if not retained:
                reason = "Removed by review"
            elif row in peers:
                reason = "Exact duplicate"
            elif any(amount is None for amount in amounts.values()):
                reason = "Required inputs unavailable"
                incomplete += 1
            else:
                reason = "Included"
                eligible += 1
                row_profit = amounts["Revenue"] - amounts["Cost"]
                revenue += amounts["Revenue"]
                profit += row_profit
                if row_profit < 0:
                    outcome = "Loss-making"
                    loss += row_profit.copy_abs()
                    loss_making += 1
                elif row_profit > 0:
                    outcome = "Profitable"
                    profitable += 1
                else:
                    outcome = "Break-even"
            records.append({
                **fields, "Status": reason, "Matches source row": str(peers.get(row, "")),
                "Row profit": "" if row_profit is None else format(row_profit, "f"),
                "Outcome": outcome,
            })
    evidence = pd.DataFrame(records, index=raw.index.rename("Source row"))
    return ProfitAnalysis(evidence, unmapped, eligible, incomplete, revenue, profit, loss, profitable, loss_making)
