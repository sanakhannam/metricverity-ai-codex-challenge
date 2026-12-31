from contextlib import ExitStack
from datetime import UTC, date, datetime

import pandas as pd
import pytest

from metricverity.disk_relationship_ui import ColumnSource
from metricverity.excel_calendar import (
    PARAMETERS, TEXT_FORMAT, CalendarError, CalendarOperand, CalendarPlan, calculate_calendar, evaluate_calendar,
)
from metricverity.operation_catalog import NAMED_OPERATIONS
from metricverity.table_integration_ui import _records
from test_disk_relationships import stage


STAMP = datetime(2024, 12, 31, 23, 59, 59, tzinfo=UTC)


@pytest.mark.parametrize(("operation", "raw", "option", "expected"), [
    ("TODAY", (), "", date(2024, 12, 31)), ("NOW", (), "", STAMP),
    ("DATE", ("2024", "3", "0"), "", date(2024, 2, 29)),
    ("DATE", ("124", "14", "1"), "", date(2025, 2, 1)),
    ("DATE", ("2024", "0", "-1"), "", date(2023, 11, 29)),
    ("YEAR", ("2023-12-31T23:30:00-02:00",), "", 2024),
    ("MONTH", ("2024-02-29",), "", 2), ("DAY", ("2024-02-29",), "", 29),
    ("HOUR", ("00:15:01+02:00",), "", 22),
    ("MINUTE", ("13:45:00",), "", 45), ("SECOND", ("2024-02-29T09:56:42.987",), "", 42),
    ("DATEDIF", ("2020-02-29", "2024-02-28"), "Y", 3),
    ("DATEDIF", ("2023-10-31", "2024-02-29"), "M", 3),
    ("DATEDIF", ("2024-02-28", "2024-03-01"), "D", 2),
    ("DATEDIF", ("2020-02-29", "2024-02-28"), "YM", 11),
    ("DATEDIF", ("2020-05-20", "2024-06-02"), "YD", 13),
    ("DATEDIF", ("2024-01-22", "2024-03-02"), "MD", 9),
    ("EDATE", ("2024-03-31", "-1.9"), "", date(2024, 2, 29)),
    ("EOMONTH", ("2023-12-01", "2"), "", date(2024, 2, 29)),
    ("NETWORKDAYS", ("2024-12-24", "2024-12-30", "2024-12-25,2024-12-28,2024-12-25"), "", 4),
    ("NETWORKDAYS", ("2024-12-30", "2024-12-24", "2024-12-25"), "", -4),
    ("WORKDAY", ("2024-12-24", "3", "2024-12-25"), "", date(2024, 12, 30)),
    ("WORKDAY", ("2024-12-30", "-3", "2024-12-25"), "", date(2024, 12, 24)),
    ("WORKDAY", ("2024-12-29", "0", ""), "", date(2024, 12, 29)),
    ("WEEKDAY", ("2024-12-29",), "1", 1),
    ("WEEKDAY", ("2024-12-29",), "3", 6),
    ("WEEKDAY", ("2024-12-29",), "17", 1),
    ("WEEKNUM", ("2021-01-01",), "21", 53),
    ("WEEKNUM", ("2021-01-03",), "1", 2),
    ("WEEKNUM", ("2021-01-03",), "2", 1),
])
def test_independent_calendar_values(operation, raw, option, expected):
    assert calculate_calendar(CalendarPlan(operation, option=option), raw, STAMP) == expected


@pytest.mark.parametrize(("operation", "raw", "option", "error"), [
    ("YEAR", ("03/04/2024",), "", "#VALUE!"),
    ("DAY", ("2023-02-29",), "", "#VALUE!"),
    ("SECOND", ("12:00:60",), "", "#VALUE!"),
    ("MONTH", ("13:14:00",), "", "#VALUE!"),
    ("MONTH", ("",), "", "Missing input"),
    ("DATE", ("9999", "12", "32"), "", "#NUM!"),
    ("DATE", ("-1", "1", "1"), "", "#NUM!"),
    ("DATEDIF", ("2024-03-01", "2024-02-29"), "D", "#NUM!"),
    ("DATEDIF", ("2024-01-31", "2024-03-01"), "MD", "#NUM!"),
    ("DATEDIF", ("2024-02-01", "2024-02-29"), "W", "#NUM!"),
    ("EDATE", ("2024-01-01", "bad"), "", "#VALUE!"),
    ("WORKDAY", ("9999-12-31", "1", ""), "", "#NUM!"),
    ("WORKDAY", ("2024-12-24", "1", "12/25/2024"), "", "#VALUE!"),
    ("WEEKDAY", ("2024-01-01",), "21", "#NUM!"),
    ("WEEKNUM", ("2024-01-01",), "3", "#NUM!"),
])
def test_date_errors(operation, raw, option, error):
    with pytest.raises(CalendarError, match=error):
        calculate_calendar(CalendarPlan(operation, option=option), raw, STAMP)


@pytest.mark.parametrize(("kind", "mask", "value", "expected"), [
    ("Number", "#,##0.00", "-1234.505", "-1,234.51"),
    ("Number", "00000", "23", "00023"),
    ("Number", "0.0%", "0.1255", "12.6%"),
    ("Date or time", "dd-mmm-yyyy", "2024-02-29", "29-Feb-2024"),
    ("Date or time", "yyyy-mm-dd hh:mm:ss", "2023-12-31T23:30:03-02:00", "2024-01-01 01:30:03"),
    ("Date or time", "h:mm AM/PM", "00:19", "12:19 AM"),
])
def test_supported_text_masks(kind, mask, value, expected):
    assert calculate_calendar(CalendarPlan(TEXT_FORMAT, option=mask, format_type=kind), (value,), STAMP) == expected


def test_invalid_text_mask_and_missing_data_have_distinct_statuses():
    field = ("Surface tension",)
    invalid = CalendarPlan(TEXT_FORMAT, (CalendarOperand(field[0]),), "[Red]0.00")
    assert evaluate_calendar(invalid, field, [(1, ("12.5",))]).rows[0][2:] == ("Error", "#VALUE! Unsupported numeric format")
    valid = CalendarPlan(TEXT_FORMAT, (CalendarOperand(field[0]),), "000")
    result = evaluate_calendar(valid, field, [(8, ("",)), (12, ("oops",)), (27, ("4",))])
    assert result.rows == ((8, None, "Missing", "Missing input"),
                           (12, None, "Error", "#VALUE! Use a plain decimal number"), (27, "004", "Text", "Included"))


def plans(fields):
    clock, end, year, month, day, adjustment, holidays, amount = map(CalendarOperand, fields)
    return {
        "TODAY": ((), ""), "NOW": ((), ""), "DATE": ((year, month, day), ""),
        "YEAR": ((clock,), ""), "MONTH": ((clock,), ""), "DAY": ((clock,), ""),
        "HOUR": ((clock,), ""), "MINUTE": ((clock,), ""), "SECOND": ((clock,), ""),
        "DATEDIF": ((clock, end), "D"), "EDATE": ((clock, adjustment), ""), "EOMONTH": ((clock, adjustment), ""),
        "NETWORKDAYS": ((clock, end, holidays), ""), "WORKDAY": ((clock, adjustment, holidays), ""),
        "WEEKDAY": ((clock,), "2"), "WEEKNUM": ((clock,), "21"), TEXT_FORMAT: ((amount,), "#,##0.00"),
    }


def test_all_new_formulas_on_renamed_full_revisions(tmp_path):
    fields = ("Exposure instant", "Cutoff", "Calendar year", "Month setting", "Day setting",
              "Stepper offset", "Shutdown list", "Sensor index")
    renamed = ("Observed clock", "After limit", "Cycle number", "Arc number", "Tick count",
               "Step modifier", "Off duty", "Gauge reading")
    count = 100_001
    first = ("2024-01-01", "2024-01-02", "2024", "1", "1", "1", "", "0")
    tail = ("2024-02-29T12:34:56", "2024-03-04", "2024", "3", "0", "-1", "2024-03-01", "1234.565")
    frame = pd.DataFrame([first] * (count - 1) + [tail], columns=fields, index=range(1, count + 1))
    expected = ("2024-12-31", "2024-12-31T23:59:59+00:00", "2024-02-29", 2024, 2, 29, 12, 34, 56,
                4, "2024-01-29", "2024-01-31", 2, "2024-02-28", 4, 9, "1,234.57")
    assert tuple(plans(fields)) == (*PARAMETERS, TEXT_FORMAT)
    with ExitStack() as stack:
        source = stage(stack, tmp_path / "synthetic-exposure-clock.csv", frame.set_axis(renamed, axis=1).to_csv(index=False).encode())
        disk = ColumnSource(source, "Original", 0, renamed)
        for operation, final in zip(plans(fields), expected, strict=True):
            results = []
            for table, schema in ((frame, fields), (disk, renamed)):
                operands, option = plans(schema)[operation]
                evidence = []
                result = evaluate_calendar(CalendarPlan(operation, operands, option), schema, _records(table), stamp=STAMP,
                                           evidence=lambda row: evidence.append(row) if row["Source Row ID"] == count else None)
                assert len(result.rows) == 25 and result.source_records == result.writable == count
                assert evidence[0]["Result"] == final
                if operation in ("TODAY", "NOW"):
                    assert all(row[1] == final for row in result.rows)
                results.append(result)
            assert results[0] == results[1]
    assert NAMED_OPERATIONS["Excel", "Date and Time"] == tuple(PARAMETERS)
    assert NAMED_OPERATIONS["Excel", "Text Functions"].count(TEXT_FORMAT) == 1


def test_pinned_calendar_values_use_existing_revision_writes_and_undo(tmp_path):
    from hashlib import sha256

    from metricverity.aligned_columns import aligned_payload
    from metricverity.calculated_columns import Calculation
    from metricverity.dataset_state import DatasetVersions, ProtectedRawSource
    from metricverity.workspace import WorkspaceSource

    data = b"Radiometer timestamp,Label\n2024-03-31,good\n2023-02-29,invalid\n2024-01-31,year boundary\n"
    identity = (("Upload File", "radiometer"), "radiometer.csv", sha256(data).hexdigest(), None)
    source = WorkspaceSource(identity, data)
    raw = source.read()
    fields = tuple(raw.columns)
    plan = CalendarPlan("EDATE", (CalendarOperand(fields[0]), CalendarOperand(literal="-1")))
    evidence = []
    evaluate_calendar(plan, fields, _records(raw), evidence=evidence.append)
    payload = aligned_payload(plan.formula, [(row["Source Row ID"], row["Result"])
                                            for row in evidence if row["Status"] == "Included"])
    name = "Previous month reading date"
    expected = ["2024-02-29", "", "2023-12-31"]
    review = DatasetVersions.initialize(ProtectedRawSource.capture(source, raw)).original_review
    review.approve_column(raw, Calculation("captured_aligned", fields[:1], payload), name,
                          dataset=review.dataset, revision=0, approved=True)
    assert review.materialize(raw)[0][name].tolist() == expected
    review.undo()
    assert name not in review.materialize(raw)[0]
    review.redo()
    assert review.materialize(raw)[0][name].tolist() == expected

    with ExitStack() as stack:
        disk = stage(stack, tmp_path / "synthetic-radiometer.csv", data)
        versions = disk.owner.versions
        revision = versions.transform("Original", 0, {"name": name, "operation": "Captured aligned values",
                                      "arguments": {"column": fields[0], "capture": payload}}, "Confirmed")
        with disk.owner.reader(include_profile=False) as reader:
            assert [(record.source_id, record.values[-1]) for record in reader.iter_records()] == list(zip(raw.index, expected))
        versions.move("Original", revision, "Undo")
        with disk.owner.reader(include_profile=False) as reader:
            assert name not in reader.info.columns
        versions.move("Original", 0, "Redo")
        with disk.owner.reader(include_profile=False) as reader:
            assert [record.values[-1] for record in reader.iter_records()] == expected
