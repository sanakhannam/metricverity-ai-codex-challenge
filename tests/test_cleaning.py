import csv
import io
import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from metricverity.cleaning import DATE, DUPLICATE, MISSING, NUMBER, SPACE, inspect, validation_rules
from metricverity.exports import audit_json, cleaned_csv, cleaned_excel, excel_compatible
from metricverity.ingestion import read_csv
from metricverity.review import Review, approve, manual, reject


SAMPLE = Path(__file__).resolve().parents[1] / "data/synthetic_sales.csv"


def test_sample_decisions_and_reversal_have_reconstructible_evidence():
    raw = read_csv(SAMPLE.name, SAMPLE.read_bytes())
    original = raw.copy()
    mapping = {"Cost": "Total Cost", "Revenue": "Sales Amount", "Transaction date": "Order Date"}
    rules = validation_rules(raw, mapping)
    initial = inspect(raw, rules, mapping)
    assert initial.dimensions == {"Completeness": (69, 72), "Uniqueness": (11, 12),
                                  "Validity": (33, 34), "Consistency": (68, 69)}
    assert len(initial.issues) == 6
    review = Review()
    safe = [i for i in initial.issues if i.safe]
    assert [(i.row, i.column) for i in safe] == [(6, "Region")]
    review.record(tuple(approve(i) for i in safe))
    duplicate = next(i for i in initial.issues if i.kind == DUPLICATE)
    assert (duplicate.row, duplicate.peer) == (5, 4)
    review.record((approve(duplicate),))
    date_issue = next(i for i in initial.issues if i.kind == DATE)
    review.record((manual(date_issue, raw, rules, "Order Date", "2026-11-30", "Fixture record checked"),))
    clean, _ = review.materialize(raw)
    result = inspect(clean, rules, mapping)
    assert 5 not in clean.index and clean.at[4, "Order ID"] == "0004"
    assert clean.at[6, "Region"] == "West"
    assert result.dimensions == {"Completeness": (63, 66), "Uniqueness": (11, 11),
                                 "Validity": (31, 31), "Consistency": (63, 63)}
    assert result.score == pytest.approx(98.86363636)
    assert [i.kind for i in result.issues] == [MISSING] * 3
    review.undo()
    review.undo()
    review.undo()
    review.undo()
    assert review.materialize(raw)[0].equals(original)
    assert raw.equals(original)
    audit = json.loads(audit_json(review, raw, "sample.csv", "digest"))["events"]
    assert [e["undo_of"] for e in audit] == [None, None, None, 3, 2, 1]
    assert json.loads(audit[1]["before"])["Order ID"] == "0004"
    assert audit[1]["after"] is None and audit[4]["after"] == audit[1]["before"]
    assert audit[-1]["original"] == audit[-1]["after"] == " West "


def test_bulk_reject_new_duplicate_manual_duplicate_and_undo():
    raw = read_csv("a.csv", b"Region,ID\nWest,01\n West ,01\n East ,02\nEast,03\n")
    rules = {}
    issues = inspect(raw, rules, {}).issues
    assert len(issues) == 2 and all(i.safe for i in issues)
    review = Review()
    review.record(tuple(approve(i) for i in issues))
    clean, _ = review.materialize(raw)
    duplicate, = inspect(clean, rules, {}).issues
    review.record((reject(duplicate),))
    kept, rejected = review.materialize(raw)
    assert kept.equals(clean) and duplicate in rejected
    review.record((manual(duplicate, kept, rules, "ID", "04", "Checked source"),))
    assert inspect(review.materialize(raw)[0], rules, {}).issues == []
    review.undo()
    review.undo()
    assert not review.materialize(raw)[1]
    review.undo()
    assert review.materialize(raw)[0].equals(raw)
    assert [row["source_row"] for row in review.audit_rows(raw) if row["undo_of"] == 1] == [2, 3]


def test_uncertain_and_significant_spaces_never_enter_bulk_fixes():
    raw = read_csv("x.csv", b"Region,ID,Amount,Date\nWest,001,2,2026-12-01\n South , 001 ,xxx,31/11/2026\n")
    mapping = {"Revenue": "Amount", "Transaction date": "Date"}
    rules = validation_rules(raw, mapping)
    issues = inspect(raw, rules, mapping).issues
    assert {i.kind for i in issues} == {SPACE, NUMBER, DATE} and not any(i.safe for i in issues)
    for issue in issues:
        if issue.kind in (DATE, NUMBER):
            with pytest.raises(ValueError):
                approve(issue)
            with pytest.raises(ValueError):
                manual(issue, raw, rules, issue.column, "invalid", "checked")
    invalid = next(i for i in issues if i.kind == NUMBER)
    with pytest.raises(ValueError):
        manual(invalid, raw, rules, "Amount", "10.00", "")
    assert manual(invalid, raw, rules, "Amount", "-10.00", "Checked").after == "-10.00"


def test_empty_denominators_and_constant_validation_scope():
    raw = read_csv("x.csv", b"A,B\n,\n")
    result = inspect(raw, validation_rules(raw, {}), {})
    assert result.dimensions == {"Completeness": (0, 2), "Uniqueness": (1, 1),
                                 "Validity": (0, 0), "Consistency": (0, 0)}
    assert result.score == 50
    dates = read_csv("x.csv", b"Code,When\n2026-12-65,2026-02-30\n")
    assert validation_rules(dates, {"Transaction ID": "Code"}) == {"When": DATE}


def test_export_preserves_source_ids_and_literal_text():
    raw = read_csv("x.csv", b"ID,=header,Amount\n0001,=abc,-15.20\n")
    csv_rows = list(csv.reader(io.StringIO(cleaned_csv(raw).decode("utf-8-sig"))))
    assert csv_rows == [["Source row", "ID", "'=header", "Amount"], ["1", "0001", "'=abc", "-15.20"]]
    assert excel_compatible(raw)
    book = load_workbook(io.BytesIO(cleaned_excel(raw)), read_only=True)
    sheet = book.active
    assert list(sheet.values)[1] == (1, "0001", "=abc", "-15.20")
    assert sheet["C2"].data_type == "s" and sheet["C1"].data_type == "s"
    book.close()
    raw.at[1, "ID"] = "x" * 32768
    assert not excel_compatible(raw)
