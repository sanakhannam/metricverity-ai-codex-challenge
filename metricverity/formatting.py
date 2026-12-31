"""Display analytical values without changing their calculation or export precision."""

from decimal import Decimal, ROUND_HALF_EVEN, localcontext
import re


from metricverity.preferences import DISPLAY, MISSING


def regional(text, grouping):
    integer, dot, fraction = text.partition(".")
    if grouping == "No grouping":
        integer = integer.replace(",", "")
    elif grouping == "European formatting":
        integer, dot = integer.replace(",", "."), "," if dot else ""
    elif grouping == "Indian grouping":
        plain = integer.replace(",", "")
        sign = "-" if plain.startswith("-") else ""
        digits = plain.removeprefix("-")
        if len(digits) > 3:
            prefix = re.sub(r"(?<=\d)(?=(?:\d{2})+$)", ",", digits[:-3])
            integer = sign + prefix + "," + digits[-3:]
    return integer + dot + fraction


def _label(value, places, *, fixed=False, ratio=False, suffix="", settings=None):
    settings = DISPLAY.get() if settings is None else settings
    if value is None:
        return MISSING[settings["missing"]]
    amount = Decimal(str(value))
    if not amount.is_finite():
        return MISSING[settings["missing"]]
    with localcontext() as context:
        context.prec = max(len(amount.as_tuple().digits), amount.adjusted() + places + 5, 28)
        if ratio:
            amount = amount.scaleb(2)
        unit = Decimal(1).scaleb(-places)
        rounded = amount.quantize(unit, rounding=ROUND_HALF_EVEN)
        if amount and not rounded:
            limit = regional(format(unit, "f"), settings["grouping"]) + suffix
            return f"> −{limit}" if amount.is_signed() else f"< {limit}"
        result = format(rounded if rounded else rounded.copy_abs(), ",f")
        if not fixed and "." in result:
            result = result.rstrip("0").rstrip(".")
        return regional(result, settings["grouping"]) + suffix


def illustrative_number(value, settings):
    return _label(value, settings["precision"], fixed=True, settings=settings)


def money(value):
    return _label(value, DISPLAY.get()["precision"], fixed=True)


def number(value, places=None):
    return _label(value, DISPLAY.get()["precision"] if places is None else places)


def count(value):
    settings = DISPLAY.get()
    return regional(f"{value:,d}", settings["grouping"]) if value is not None else MISSING[settings["missing"]]


def percentage(value, *, ratio=False):
    return _label(value, DISPLAY.get()["precision"], ratio=ratio, suffix="%")


def percentage_points(value):
    return _label(value, DISPLAY.get()["precision"], suffix=" pp")


def approximate_percentage(value):
    settings = DISPLAY.get()
    label = _label(value, settings["precision"], settings={**settings, "grouping": "No grouping"})
    if "." in label:
        whole = number(round(Decimal(str(value))), places=0)
        return f"Approximately {whole}%"
    return None
