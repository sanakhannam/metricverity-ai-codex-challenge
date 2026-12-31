"""Function-specific controls for Excel calendar and formatting operations."""

import streamlit as st

from metricverity.excel_calendar import (
    CLOCK_OPERATIONS, DATE_MASKS, INTERVALS, PARAMETERS, TEXT_FORMAT, WEEKDAY_CODES, WEEKNUM_CODES,
    CalendarOperand, CalendarPlan, evaluate_calendar,
)
from metricverity.excel_text_ui import operand_control, row_output_control


INTERVAL_LABELS = {
    "Y": "Y · Complete years", "M": "M · Complete months", "D": "D · Days",
    "YM": "YM · Months excluding complete years", "YD": "YD · Days since anniversary",
    "MD": "MD · Days excluding months and years",
}
WEEK_START = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def week_label(code):
    if code == 21:
        return "21 · ISO week, Monday start"
    if code == 3:
        return "3 · Monday = 0"
    day = {1: "Sunday", 2: "Monday"}.get(code, WEEK_START[(code - 11) % 7])
    return f"{code} · {day} start"


def configure_calendar(operation, fields, scope):
    option = ""
    format_type = "Number"
    if operation == TEXT_FORMAT:
        labels = ("Value",)
        format_type = st.selectbox("Input interpretation", ("Number", "Date or time"), key=f"{scope}:input-type")
        if format_type == "Number":
            option = st.text_input("Number format", value="#,##0.00", max_chars=35, key=f"{scope}:format",
                                   help="Examples: 0, 00000, #,##0.00, 0.0%.")
        else:
            option = st.selectbox("Date or time format", DATE_MASKS, key=f"{scope}:format-date")
    else:
        labels = PARAMETERS[operation]
        if operation == "DATEDIF":
            option = st.selectbox("Interval unit", INTERVALS, format_func=INTERVAL_LABELS.get, key=f"{scope}:interval")
        elif operation in ("WEEKDAY", "WEEKNUM"):
            codes = WEEKDAY_CODES if operation == "WEEKDAY" else WEEKNUM_CODES
            option = str(st.selectbox("Week convention", codes, format_func=week_label, key=f"{scope}:week"))

    if operation in CLOCK_OPERATIONS:
        st.caption("The execution timestamp is pinned in UTC when you validate.")
    elif operation != TEXT_FORMAT or format_type != "Number":
        st.caption("Use ISO dates (YYYY-MM-DD), times (HH:MM:SS), or ISO date-times where applicable.")
    if "Holidays" in labels:
        st.caption("Holidays are optional comma-separated ISO dates. Saturday and Sunday are excluded.")

    operands = []
    for label in labels:
        item = operand_control(label, fields, f"{scope}:{label}", from_column=label != "Holidays")
        if item is None:
            return None
        operands.append(CalendarOperand(item.field, item.literal or ""))
    if operation == TEXT_FORMAT and not option:
        return None
    return CalendarPlan(operation, tuple(operands), option, format_type)


def excel_calendar_control(operation, table, *, pin, role, revision, scope):
    row_output_control(operation, table, pin=pin, role=role, revision=revision, scope=scope,
                       configure_plan=configure_calendar, evaluate=evaluate_calendar,
                       pin_clock=operation in CLOCK_OPERATIONS)
