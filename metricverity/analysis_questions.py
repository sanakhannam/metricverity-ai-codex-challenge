"""Recognize full grouped, ranked and calendar question shapes."""

from dataclasses import dataclass, replace
from datetime import date
import re


@dataclass(frozen=True)
class AnalysisRequest:
    measure: str
    category: str = ""
    date_column: str = ""
    grain: str = ""
    direction: str = ""
    limit: int | None = None
    records: bool = False
    comparison: str = ""
    start: str = ""
    end: str = ""
    periods: tuple[str, str] | None = None


GRAINS = {"daily": "day", "monthly": "month", "quarterly": "quarter", "yearly": "year", "annual": "year"}
GRAIN_PATTERN = "|".join(GRAINS)
ISO_DAY = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
PERIOD = r"[0-9]{4}(?:-[0-9]{2})?"
RECORDS = {"row", "rows", "record", "records", "transaction", "transactions"}
KEYWORDS = {"highest", "lowest", "top", "bottom", "growth", "monthly", "daily", "quarterly", "yearly"}


def parse_analysis(text):
    """Keep all requested conditions in the shape or in a literal column binding."""
    date_column = ""
    if match := re.fullmatch(r"(.+) using date (.+)", text):
        text, date_column = match.groups()
    start = end = ""
    if match := re.fullmatch(rf"(.+) (?:from|between) ({ISO_DAY}) (?:to|through|and) ({ISO_DAY})", text):
        # A date range can qualify a calendar series, a ranking, a group or a single total.
        text, start, end = match.groups()
    scope = AnalysisRequest("", date_column=date_column, start=start, end=end)
    if match := re.fullmatch(rf"compare (.+) (?:in |between )({PERIOD}) (?:vs\.?|versus|and|to) ({PERIOD})", text):
        measure, first, second = match.groups()
        grain = "month" if len(first) == 7 else "year"
        return replace(scope, measure=measure, grain=grain, comparison="pair", periods=(first, second))
    if match := re.fullmatch(r"(month[- ]over[- ]month|year[- ]over[- ]year) (?:growth|change)(?: (?:of|in|for))? (.+)", text):
        mode, measure = match.groups()
        if mode.startswith("month"):
            return replace(scope, measure=measure, grain="month", comparison="mom")
        monthly = measure.startswith("monthly ")
        return replace(scope, measure=measure.removeprefix("monthly "), grain="month" if monthly else "year",
                       comparison="yoy")
    if match := re.fullmatch(r"(.+) (month[- ]over[- ]month|year[- ]over[- ]year) (?:growth|change)", text):
        return parse_analysis(f"{match[2]} growth in {match[1]}"
                              + (f" from {start} to {end}" if start else "")
                              + (f" using date {date_column}" if date_column else ""))

    ranked = re.fullmatch(r"(top|bottom) ([0-9]{1,3}) (.+?) by (.+)", text)
    if ranked:
        direction, limit, dimension, measure = ranked.groups()
        return ranked_request(scope, dimension, measure, direction, int(limit))
    ranked = re.fullmatch(r"which (.+?) (?:has|have) (?:the )?(highest|lowest) (.+)", text)
    if ranked:
        dimension, direction, measure = ranked.groups()
        return ranked_request(scope, dimension, measure, "top" if direction == "highest" else "bottom", 1)
    ranked = re.fullmatch(r"(?:kis|kaunse|kaunsi) (.+?) (?:ka|ki|ke) (.+?) sabse (zyada|jada|adhik|kam|kum)(?: hai[n]?)?", text)
    if ranked:
        dimension, measure, direction = ranked.groups()
        return ranked_request(scope, dimension, measure, "bottom" if direction in {"kam", "kum"} else "top", 1)
    ranked = re.fullmatch(r"sabse (zyada|jada|adhik|kam|kum) (.+?) kis (.+?) mein(?: hai[n]?)?", text)
    if ranked:
        direction, measure, dimension = ranked.groups()
        return ranked_request(scope, dimension, measure, "bottom" if direction in {"kam", "kum"} else "top", 1)
    if match := re.fullmatch(r"(?:rank|ranking of) (.+?) by (.+?)(?: (ascending|descending))?", text):
        dimension, measure, order = match.groups()
        return ranked_request(scope, dimension, measure, "bottom" if order == "ascending" else "top", None)

    if match := re.fullmatch(rf"({GRAIN_PATTERN}) (.+?)(?: totals| summary)?", text):
        if text not in {"monthly expense", "monthly expenses"}:
            return replace(scope, measure=match[2], grain=GRAINS[match[1]])
    if match := re.fullmatch(r"(.+?) (?:by|per|for each) (?:calendar )?(day|month|quarter|year)", text):
        return replace(scope, measure=match[1], grain=match[2])
    if match := re.fullmatch(r"(highest|lowest) (?:row|record|transaction) by (.+)", text):
        return ranked_request(scope, "record", match[2], "top" if match[1] == "highest" else "bottom", 1)
    if match := re.fullmatch(r"(highest|lowest) (.+?) (?:by|across) (.+)", text):
        return ranked_request(scope, match[3], match[2], "top" if match[1] == "highest" else "bottom", 1)
    if match := re.fullmatch(r"(.+?) (?:by|per|for each|grouped by) (.+)", text.removeprefix("compare ")):
        if match[2] in RECORDS:
            return None
        measure, category = match.groups()
        return replace(scope, measure=measure, category=category.removeprefix("column "))
    if match := re.fullmatch(r"(?:har (din|mahine|quarter|saal) (?:ka|ki|ke)|(din|mahine|quarter|saal) ke hisaab se) (.+)", text):
        grain = {"din": "day", "mahine": "month", "quarter": "quarter", "saal": "year"}[match[1] or match[2]]
        return replace(scope, measure=match[3], grain=grain)
    if match := re.fullmatch(r"(.+?) (?:ke hisaab se|wise) (.+)", text):
        return replace(scope, measure=match[2], category=match[1])
    if match := re.fullmatch(r"(highest|lowest) (?:individual |row )?value (?:of|in) (.+)", text):
        return ranked_request(scope, "record", match[2], "top" if match[1] == "highest" else "bottom", 1)
    if start or date_column or re.fullmatch(r"(?:minimum|maximum|min|max) (?:value )?(?:of )?.+", text):
        return replace(scope, measure=text)
    return None


def ranked_request(scope, dimension, measure, direction, limit):
    records = dimension in RECORDS
    return replace(scope, measure=measure, category="" if records else dimension.removeprefix("column "),
                   direction=direction, limit=limit, records=records)


def valid_day(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False
