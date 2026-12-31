"""Row-local Excel mathematical operations over a pinned revision."""

from dataclasses import dataclass
from decimal import (
    Decimal, DecimalException, ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR,
    ROUND_HALF_UP, ROUND_UP, localcontext,
)
import json

from metricverity.custom_analytics import CustomResult
from metricverity.formulas import numeric_input


ARGUMENTS = {
    "ABS": ("Number",),
    "ROUND": ("Number", "Number of digits"),
    "ROUNDUP": ("Number", "Number of digits"),
    "ROUNDDOWN": ("Number", "Number of digits"),
    "MOD": ("Number", "Divisor"),
    "POWER": ("Base", "Exponent"),
    "SQRT": ("Number",),
    "INT": ("Number",),
    "TRUNC": ("Number", "Number of digits"),
    "CEILING": ("Number", "Significance"),
    "FLOOR": ("Number", "Significance"),
}
ROUNDING = {"ROUND": ROUND_HALF_UP, "ROUNDUP": ROUND_UP, "ROUNDDOWN": ROUND_DOWN, "TRUNC": ROUND_DOWN}
DIGIT_LIMIT = 308
PREVIEW_LIMIT = 25


class MathCellError(ValueError):
    """A user-visible error for an individual source row."""


@dataclass(frozen=True)
class Operand:
    field: str | None
    constant: Decimal | None = None

    @property
    def label(self):
        if self.field is not None:
            return f"Dataset[{json.dumps(self.field, ensure_ascii=False)}]"
        return decimal_text(self.constant)


def decimal_text(value):
    if not value:
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def math_value(operation, values):
    number = values[0]
    with localcontext() as context:
        # Input operands have at most 100 digits. Quantizing may add 308 places.
        context.prec = 420
        context.Emax = 308
        context.Emin = -308
        try:
            result = _calculate(operation, number, values[1:], context)
            if result and not -308 <= result.adjusted() <= 308:
                raise MathCellError("#NUM! Result exceeds the supported decimal range")
            return result
        except DecimalException as error:
            raise MathCellError("#NUM! Result exceeds the supported decimal range") from error


def _calculate(operation, number, remaining, context):
    if operation == "ABS":
        return number.copy_abs()
    if operation == "INT":
        return number.to_integral_value(rounding=ROUND_FLOOR)
    if operation == "SQRT":
        if number < 0:
            raise MathCellError("#NUM! Square root requires a nonnegative number")
        context.prec = 34
        return number.sqrt()
    second, = remaining
    if operation in ROUNDING:
        digits = second.to_integral_value(rounding=ROUND_DOWN)
        if abs(digits) > DIGIT_LIMIT:
            raise MathCellError("#NUM! Number of digits must be between -308 and 308")
        return number.quantize(Decimal(1).scaleb(-int(digits)), rounding=ROUNDING[operation])
    if operation == "POWER":
        if not number and second <= 0:
            if not second:
                raise MathCellError("#NUM! Zero raised to zero is undefined")
            raise MathCellError("#DIV/0! Zero cannot have a negative exponent")
        if number < 0 and second != second.to_integral_value():
            raise MathCellError("#NUM! Negative bases require an integer exponent")
        context.prec = 34
        result = context.power(number, second)
        if number and not result:
            raise MathCellError("#NUM! Result exceeds the supported decimal range")
        return result
    if operation == "MOD":
        if not second:
            raise MathCellError("#DIV/0! Divisor must be nonzero")
        remainder = number % second
        if remainder and remainder.is_signed() != second.is_signed():
            remainder += second
        return remainder
    if operation in {"CEILING", "FLOOR"}:
        if not number or (operation == "CEILING" and not second):
            return Decimal(0)
        if not second:
            raise MathCellError("#DIV/0! Significance must be nonzero")
        if number > 0 and second < 0:
            raise MathCellError("#NUM! Positive numbers require positive significance")
        # Dividing by signed significance gives the Excel direction for both signs.
        rounding = ROUND_CEILING if operation == "CEILING" else ROUND_FLOOR
        return (number / second).to_integral_value(rounding=rounding) * second
    raise ValueError("Choose a supported Excel mathematical operation.")


def evaluate_math(operation, operands, fields, records, *, evidence=None):
    """Read all rows once, retaining only a bounded preview and optional streamed evidence."""
    if operation not in ARGUMENTS or len(operands) != len(ARGUMENTS[operation]):
        raise ValueError("Select the required mathematical operands.")
    positions = tuple(fields.index(arg.field) if arg.field is not None else None for arg in operands)
    preview = []
    total = eligible = 0
    for row_id, row in records:
        total += 1
        raw = tuple(row[position] if position is not None else arg.label
                    for position, arg in zip(positions, operands, strict=True))
        parsed = tuple(numeric_input(item) if position is not None and item is not None else
                       (arg.constant, "Included") if position is None else (None, "Missing")
                       for item, position, arg in zip(raw, positions, operands, strict=True))
        values, statuses = zip(*parsed, strict=True)
        value = None
        invalid = [status for status in statuses if status != "Included" and status != "Missing"]
        if invalid:
            status = f"#VALUE! {', '.join(dict.fromkeys(invalid))}"
        elif None in values:
            status = "Missing input"
        else:
            try:
                value = decimal_text(math_value(operation, values))
            except MathCellError as error:
                status = str(error)
            else:
                eligible += 1
                status = "Included"
        if len(preview) < PREVIEW_LIMIT:
            preview.append((int(row_id), value, status))
        if evidence is not None:
            inputs = [{"argument": label, "field": arg.field, "value": item, "status": input_status}
                      for label, arg, item, input_status in zip(
                          ARGUMENTS[operation], operands, raw, statuses, strict=True)]
            evidence({"kind": "source", "row": int(row_id), "inputs": inputs, "value": value, "status": status})
    return CustomResult(("Source Row ID", "Result", "Status"), tuple(preview), total, total, eligible)
