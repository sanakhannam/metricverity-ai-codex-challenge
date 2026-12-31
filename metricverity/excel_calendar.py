"""Excel-compatible calendar and TEXT formatting over pinned revision rows."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext
from functools import lru_cache
import json
import re

from metricverity.excel_text import PREVIEW_LIMIT, SCALAR_COLUMNS, TextResult, text_value
from metricverity.formulas import numeric_input


PARAMETERS = {
    "TODAY": (), "NOW": (), "DATE": ("Year", "Month", "Day"),
    "YEAR": ("Date",), "MONTH": ("Date",), "DAY": ("Date",),
    "HOUR": ("Time",), "MINUTE": ("Time",), "SECOND": ("Time",),
    "DATEDIF": ("Start date", "End date"), "EDATE": ("Start date", "Month offset"),
    "EOMONTH": ("Start date", "Month offset"),
    "NETWORKDAYS": ("Start date", "End date", "Holidays"),
    "WORKDAY": ("Start date", "Working-day offset", "Holidays"),
    "WEEKDAY": ("Date",), "WEEKNUM": ("Date",),
}
TEXT_FORMAT = "TEXT formatting"
CLOCK_OPERATIONS = ("TODAY", "NOW")
INTERVALS = ("Y", "M", "D", "YM", "YD", "MD")
WEEKDAY_CODES = (1, 2, 3, *range(11, 18))
WEEKNUM_CODES = (1, 2, *range(11, 18), 21)
DATE_MASKS = ("yyyy-mm-dd", "dd/mm/yyyy", "mm/dd/yyyy", "dd-mmm-yyyy", "mmmm d, yyyy",
              "hh:mm", "hh:mm:ss", "h:mm AM/PM", "yyyy-mm-dd hh:mm:ss")
NUMBER_MASK = re.compile(r"(?P<whole>0{1,16}|#,##0)(?:\.(?P<fraction>0{1,12}))?(?P<percent>%)?")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
ISO_TIME = re.compile(r"[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})?")
MIN_DAY = date(1900, 1, 1)
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")


class CalendarError(ValueError):
    """A function error attached to one source record."""


@dataclass(frozen=True)
class CalendarOperand:
    field: str | None = None
    literal: str = ""

    def display(self):
        if self.field is not None:
            return f"Dataset[{json.dumps(self.field, ensure_ascii=False)}]"
        return json.dumps(self.literal, ensure_ascii=False)


@dataclass(frozen=True)
class CalendarPlan:
    operation: str
    operands: tuple[CalendarOperand, ...] = ()
    option: str = ""
    format_type: str = "Number"

    @property
    def fields(self):
        return tuple(dict.fromkeys(arg.field for arg in self.operands if arg.field is not None))

    @property
    def formula(self):
        arguments = [arg.display() for arg in self.operands]
        if self.option:
            arguments.append(json.dumps(self.option))
        operation = "TEXT" if self.operation == TEXT_FORMAT else self.operation
        return f"={operation}({', '.join(arguments)})"


def _check_date(day):
    if day < MIN_DAY:
        raise CalendarError("#NUM! Date is outside 1900–9999")
    return day


@lru_cache(maxsize=256)
def _parse_temporal(value):
    if ISO_DATE.fullmatch(value):
        try:
            return _check_date(date.fromisoformat(value))
        except CalendarError:
            raise
        except ValueError as error:
            raise CalendarError("#VALUE! Invalid ISO date") from error
    if ISO_TIME.fullmatch(value):
        try:
            parsed = time.fromisoformat(value)
            if parsed.tzinfo is not None:
                parsed = datetime.combine(MIN_DAY, parsed).astimezone(UTC).time()
            return parsed
        except ValueError as error:
            raise CalendarError("#VALUE! Invalid ISO time") from error
    if len(value) > 11 and value[10] in "T " and ISO_DATE.fullmatch(value[:10]) and ISO_TIME.fullmatch(value[11:]):
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(UTC).replace(tzinfo=None)
            _check_date(parsed.date())
            return parsed
        except CalendarError:
            raise
        except (ValueError, OverflowError) as error:
            raise CalendarError("#VALUE! Invalid ISO datetime") from error
    raise CalendarError("#VALUE! Use an ISO date, time, or datetime")


def temporal(raw):
    value = text_value(raw).strip()
    if not value:
        raise CalendarError("Missing input")
    return _parse_temporal(value)


def date_value(raw):
    value = temporal(raw)
    if isinstance(value, time):
        raise CalendarError("#VALUE! A calendar date is required")
    return value.date() if isinstance(value, datetime) else value


def time_value(value):
    if isinstance(value, datetime):
        return value.time()
    return value if isinstance(value, time) else time()


def decimal_value(raw):
    value = text_value(raw).strip()
    if not value:
        raise CalendarError("Missing input")
    number, _ = numeric_input(value)
    if number is None:
        raise CalendarError("#VALUE! Use a plain decimal number")
    return number


def _shift_month(year, month, offset):
    year, month = divmod(year * 12 + month - 1 + offset, 12)
    if not 1 <= year <= 9999:
        raise CalendarError("#NUM! Date is outside the supported range")
    return year, month + 1


def _make_date(year, month, day):
    if not 0 <= year <= 9999:
        raise CalendarError("#NUM! Invalid DATE year")
    if year < 1900:
        year += 1900
    year, month = _shift_month(year, 1, month - 1)
    try:
        return _check_date(date(year, month, 1) + timedelta(days=day - 1))
    except OverflowError as error:
        raise CalendarError("#NUM! Date is outside the supported range") from error


def datedif(start, end, unit):
    if start > end:
        raise CalendarError("#NUM! Start date must not follow end date")
    months = (end.year - start.year) * 12 + end.month - start.month - (end.day < start.day)
    if unit == "D":
        return (end - start).days
    if unit == "M":
        return months
    if unit == "Y":
        return months // 12
    if unit == "YM":
        return months % 12
    if unit == "MD":
        remainder = end.day - start.day
        if remainder < 0:
            previous_year, previous_month = _shift_month(end.year, end.month, -1)
            remainder += monthrange(previous_year, previous_month)[1]
        if remainder < 0:
            raise CalendarError("#NUM! Legacy MD calculation is undefined for these month ends")
        return remainder
    if unit == "YD":
        anniversary_year = end.year - ((end.month, end.day) < (start.month, start.day))
        anniversary = date(anniversary_year, start.month,
                           min(start.day, monthrange(anniversary_year, start.month)[1]))
        return (end - anniversary).days
    raise CalendarError("#NUM! Unsupported DATEDIF unit")


@lru_cache(maxsize=128)
def holiday_dates(value):
    if not value.strip():
        return frozenset()
    items = value.split(",")
    if len(items) > 128 or any(not ISO_DATE.fullmatch(item.strip()) for item in items):
        raise CalendarError("#VALUE! Enter up to 128 comma-separated ISO holiday dates")
    return frozenset(date_value(item) for item in items)


def networkdays(start, end, holidays):
    sign = 1
    if start > end:
        start, end, sign = end, start, -1
    weeks, remainder = divmod((end - start).days + 1, 7)
    weekdays = weeks * 5 + sum((start.weekday() + day) % 7 < 5 for day in range(remainder))
    excluded = sum(start <= holiday <= end and holiday.weekday() < 5 for holiday in holidays)
    return sign * (weekdays - excluded)


def workday(start, offset, holidays):
    if not offset:
        return start
    sign = 1 if offset > 0 else -1
    origin = start.toordinal()
    low = 1
    limit = date.max.toordinal() - origin if sign > 0 else origin - MIN_DAY.toordinal()
    high = min(limit, 2 * abs(offset) + 2 * len(holidays) + 7)

    def count(distance):
        target = date.fromordinal(origin + sign * distance)
        adjacent = date.fromordinal(origin + sign)
        return abs(networkdays(adjacent, target, holidays))

    if high < 1 or count(high) < abs(offset):
        raise CalendarError("#NUM! Result is outside the supported calendar")
    while low < high:
        middle = (low + high) // 2
        if count(middle) < abs(offset):
            low = middle + 1
        else:
            high = middle
    return date.fromordinal(origin + sign * low)


def _week_start(code):
    return {1: 6, 2: 0}.get(code, code - 11)


def format_text(raw, mask, format_type):
    if format_type == "Number":
        expression = NUMBER_MASK.fullmatch(mask)
        if expression is None:
            raise CalendarError("#VALUE! Unsupported numeric format")
        value = decimal_value(raw)
        whole, fraction, percent = expression.groups()
        places = len(fraction or "")
        with localcontext() as context:
            context.prec = 120
            if percent:
                value *= 100
            rounded = value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
        negative = rounded < 0
        unsigned = rounded.copy_abs()
        formatted = format(unsigned, f",.{places}f" if whole == "#,##0" else f".{places}f")
        if whole != "#,##0":
            before, dot, final = formatted.partition(".")
            formatted = before.zfill(len(whole)) + dot + final
        return ("-" if negative else "") + formatted + ("%" if percent else "")

    if mask not in DATE_MASKS:
        raise CalendarError("#VALUE! Unsupported date or time format")
    value = temporal(raw)
    clock = time_value(value)
    clocks = {"hh:mm": f"{clock.hour:02}:{clock.minute:02}",
              "hh:mm:ss": f"{clock.hour:02}:{clock.minute:02}:{clock.second:02}",
              "h:mm AM/PM": f"{clock.hour % 12 or 12}:{clock.minute:02} {'AM' if clock.hour < 12 else 'PM'}"}
    if mask in clocks:
        return clocks[mask]
    if isinstance(value, time):
        raise CalendarError("#VALUE! A calendar date is required for this format")
    day = value.date() if isinstance(value, datetime) else value
    year, month, day_num = day.year, day.month, day.day
    return {
        "yyyy-mm-dd": day.isoformat(), "dd/mm/yyyy": f"{day_num:02}/{month:02}/{year:04}",
        "mm/dd/yyyy": f"{month:02}/{day_num:02}/{year:04}",
        "dd-mmm-yyyy": f"{day_num:02}-{MONTHS[month - 1][:3]}-{year:04}",
        "mmmm d, yyyy": f"{MONTHS[month - 1]} {day_num}, {year:04}",
        "yyyy-mm-dd hh:mm:ss": f"{day.isoformat()} {clocks['hh:mm:ss']}",
    }[mask]


def calculate_calendar(plan, raw, stamp):
    operation = plan.operation
    if operation == TEXT_FORMAT:
        return format_text(raw[0], plan.option, plan.format_type)
    if operation == "TODAY":
        return stamp.date()
    if operation == "NOW":
        return stamp
    if operation == "DATE":
        return _make_date(*(int(decimal_value(item)) for item in raw))
    if operation in ("HOUR", "MINUTE", "SECOND"):
        return getattr(time_value(temporal(raw[0])), operation.lower())
    start = date_value(raw[0])
    if operation in ("YEAR", "MONTH", "DAY"):
        return getattr(start, operation.lower())
    if operation == "DATEDIF":
        return datedif(start, date_value(raw[1]), plan.option)
    if operation in ("EDATE", "EOMONTH"):
        year, month = _shift_month(start.year, start.month, int(decimal_value(raw[1])))
        last = monthrange(year, month)[1]
        return _check_date(date(year, month, min(last, start.day) if operation == "EDATE" else last))
    if operation in ("NETWORKDAYS", "WORKDAY"):
        holidays = holiday_dates(text_value(raw[2]))
        if operation == "NETWORKDAYS":
            return networkdays(start, date_value(raw[1]), holidays)
        return workday(start, int(decimal_value(raw[1])), holidays)
    if operation in ("WEEKDAY", "WEEKNUM"):
        codes = WEEKDAY_CODES if operation == "WEEKDAY" else WEEKNUM_CODES
        if not plan.option.isdecimal() or int(plan.option) not in codes:
            raise CalendarError("#NUM! Unsupported week numbering convention")
        code = int(plan.option)
        if operation == "WEEKDAY":
            if code == 3:
                return start.weekday()
            return (start.weekday() - _week_start(code)) % 7 + 1
        if code == 21:
            return start.isocalendar().week
        first = date(start.year, 1, 1)
        return ((start - first).days + (first.weekday() - _week_start(code)) % 7) // 7 + 1
    raise ValueError("Choose a supported date, time, or formatting function.")


def evaluate_calendar(plan, fields, records, *, evidence=None, stamp=None):
    stamp = (stamp or datetime.now(UTC)).astimezone(UTC).replace(microsecond=0)
    positions = tuple(fields.index(arg.field) if arg.field is not None else None for arg in plan.operands)
    preview = []
    count = included = 0
    for row_id, values in records:
        count += 1
        raw = tuple(values[index] if index is not None else operand.literal
                    for index, operand in zip(positions, plan.operands, strict=True))
        try:
            value = calculate_calendar(plan, raw, stamp)
        except CalendarError as error:
            status = str(error)
            row = int(row_id), None, "Missing" if status == "Missing input" else "Error", status
        else:
            included += 1
            if isinstance(value, datetime):
                value, kind = value.isoformat(), "DateTime"
            elif isinstance(value, date):
                value, kind = value.isoformat(), "Date"
            else:
                kind = "Number" if isinstance(value, int) else "Text"
            row = int(row_id), value, kind, "Included"
        if count <= PREVIEW_LIMIT:
            preview.append(row)
        if evidence is not None:
            evidence(dict(zip(SCALAR_COLUMNS, row, strict=True)) | {"kind": "calendar_result", "inputs": raw})
    return TextResult(SCALAR_COLUMNS, tuple(preview), count, count, included, writable=included)
