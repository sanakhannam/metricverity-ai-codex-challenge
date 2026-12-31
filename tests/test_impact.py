from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from metricverity.cleaning import DUPLICATE, inspect, validation_rules
from metricverity.formatting import percentage
from metricverity.impact import revenue_impact
from metricverity.ingestion import read_csv
from metricverity.review import Review, approve, manual, reject


SAMPLE = Path(__file__).resolve().parents[1] / "data/synthetic_sales.csv"
MAPPING = {"Revenue": "Sales Amount"}


def test_sample_reconciles_with_sql_and_active_audit():
    raw = read_csv(SAMPLE.name, SAMPLE.read_bytes())
    issues = inspect(raw, validation_rules(raw, MAPPING), MAPPING).issues
    duplicate = next(i for i in issues if i.kind == DUPLICATE)
    review = Review()
    review.record((reject(duplicate),))
    assert revenue_impact(raw, MAPPING, review).difference == 0
    review.record(tuple(approve(i) for i in issues if i.safe), bulk=True)
    review.record((approve(duplicate),))
    impact = revenue_impact(raw, MAPPING, review)
    with duckdb.connect() as db:
        db.register("original", raw.reset_index())
        before, after = db.execute("""
            SELECT SUM(TRY_CAST("Sales Amount" AS DECIMAL(12,2))),
                   SUM(TRY_CAST("Sales Amount" AS DECIMAL(12,2))) FILTER (WHERE "Source row" <> 5)
            FROM original
        """).fetchone()
    assert (before, after) == (Decimal("964.00"), Decimal("844.00"))
    assert (impact.original, impact.cleaned) == (before, after)
    assert (impact.difference, percentage(impact.percent_change)) == (Decimal("-120.00"), "-12.45%")
    ledger = impact.evidence
    assert ledger.index.tolist() == raw.index.tolist()
    assert ledger.loc[5].tolist() == ["120.00", "", "-120.00", "#3 · Excluded repeat of row 4",
                                      "Included", "Removed by review"]
    assert ledger.loc[8, "Original status"] == "Missing"
    assert ledger.loc[6, "Review decision"] == ""
    assert sum(Decimal(v) for v in ledger["Contribution change"] if v) == impact.difference
    review.undo()
    restored = revenue_impact(raw, MAPPING, review)
    assert (restored.cleaned, restored.difference, restored.percent_change) == (before, 0, 0)
    assert restored.evidence.loc[5, "Review decision"] == ""


def test_mapped_revenue_required_even_when_header_looks_right():
    raw = read_csv("x.csv", b"Revenue\n1\n")
    for mapping in [{}, {"Cost": "Revenue"}, {"Revenue": "missing"}]:
        with pytest.raises(ValueError, match="Confirm a Revenue column"):
            revenue_impact(raw, mapping, Review())


@pytest.mark.parametrize(("amounts", "expected", "rate"), [
    (["  ", "NaN", "$1", "1,000", "2e3"], None, None),
    (["0.00", "-1.01", "+1.01", "unknown"], Decimal("0.00"), None),
    (["-.10", " +.30 ", "-.01"], Decimal(".19"), 0),
    (["9" * 40, ".00000000000000000001"], Decimal("9" * 40 + ".00000000000000000001"), 0),
])
def test_amount_coverage_precision_and_zero_baseline(amounts, expected, rate):
    import pandas as pd

    raw = pd.DataFrame({"Revenue": amounts}, index=range(1, len(amounts) + 1))
    result = revenue_impact(raw, {"Revenue": "Revenue"}, Review())
    assert result.original == result.cleaned == expected
    assert result.percent_change == rate
    if expected is None:
        assert result.difference is None
        assert result.evidence["Original status"].tolist() == ["Missing"] + ["Invalid decimal"] * 4


def test_first_usable_amount_does_not_create_an_original_total():
    raw = read_csv("x.csv", b"ID,Sales Amount\n001,missing\n")
    rule = validation_rules(raw, MAPPING)
    issue, = inspect(raw, rule, MAPPING).issues
    review = Review()
    review.record((manual(issue, raw, rule, "Sales Amount", "0.25", "Verified fixture"),))
    impact = revenue_impact(raw, MAPPING, review)
    assert (impact.original, impact.cleaned, impact.difference, impact.percent_change) == (
        None, Decimal(".25"), None, None
    )
    assert impact.evidence.loc[1, "Contribution change"] == "0.25"
    assert impact.evidence.loc[1, "Review decision"] == "#1 · Manual edit"


def test_negative_baseline_uses_signed_original_and_exact_half_even_rounding():
    raw = read_csv("x.csv", b"ID,Sales Amount\n001,-32\n002,\n")
    rules = validation_rules(raw, MAPPING)
    issue, = inspect(raw, rules, MAPPING).issues
    review = Review()
    review.record((manual(issue, raw, rules, "Sales Amount", "1", "Verified fixture"),))
    impact = revenue_impact(raw, MAPPING, review)
    assert impact.difference == 1 and impact.percent_change == Decimal("-3.125")
    assert percentage(impact.percent_change) == "-3.12%"
