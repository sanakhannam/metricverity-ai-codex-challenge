"""Global display preferences with bounded portable values."""

from contextvars import ContextVar
from datetime import datetime
from zoneinfo import ZoneInfo, available_timezones

PRECISIONS = (0, 1, 2, 3, 4, 6)
DATES = {"DD/MM/YYYY": "%d/%m/%Y", "MM/DD/YYYY": "%m/%d/%Y", "YYYY-MM-DD": "%Y-%m-%d", "DD MMM YYYY": "%d %b %Y"}
ROWS = (25, 50, 100, 500)
GROUPINGS = ("Indian grouping", "International grouping", "European formatting", "No grouping")
TIMES = {"12-hour": "%I:%M:%S %p", "24-hour": "%H:%M:%S"}
CURRENCIES = ("No default currency", "INR", "USD", "GBP", "EUR", "AED")
MODES = ("Auto", "Guided", "Expert")
MISSING = {"NULL": "NULL", "N/A": "N/A", "Blank": "", "Em dash": "—"}
THEMES = ("Light", "Dark", "System")
COLOURS = {"Teal": "#21858A", "Blue": "#2563EB", "Green": "#15803D", "Purple": "#9333EA", "Orange": "#C55314"}
EXPORTS = {"Excel": "Excel (.xlsx)", "PDF": "PDF (.pdf)", "Word": "Word (.docx)", "CSV": "CSV (.csv)"}
ZONES = tuple(sorted(available_timezones()))
DEFAULTS = {
    "precision": 2, "date": "YYYY-MM-DD", "rows": 25, "zone": "Asia/Kolkata",
    "grouping": "International grouping", "time": "24-hour", "currency": "No default currency",
    "mode": "Guided", "missing": "N/A", "theme": "Light", "colour": "Teal", "export": "PDF",
}
DISPLAY = ContextVar("display_preferences", default=DEFAULTS)


def validate_preferences(data):
    if (not isinstance(data, dict) or not {"precision", "date", "rows", "zone"} <= data.keys() <= DEFAULTS.keys()
            or type(data["precision"]) is not int or data["precision"] not in PRECISIONS
            or type(data["rows"]) is not int or data["rows"] not in ROWS):
        raise ValueError("Invalid display preferences.")
    validated = {**DEFAULTS, **data}
    choices = {"date": DATES, "grouping": GROUPINGS, "time": TIMES, "currency": CURRENCIES,
               "mode": MODES, "missing": MISSING, "theme": THEMES, "colour": COLOURS, "export": EXPORTS}
    if any(not isinstance(validated[key], str) or validated[key] not in options for key, options in choices.items()):
        raise ValueError("Invalid display preferences.")
    try:
        if not isinstance(data["zone"], str) or data["zone"] not in ZONES:
            raise ValueError("Choose a valid IANA time zone.")
        ZoneInfo(data["zone"])
    except (ValueError, KeyError) as error:
        raise ValueError("Choose a valid IANA time zone.") from error
    return validated


def timestamp_label(value):
    settings = DISPLAY.get()
    stamp = datetime.fromisoformat(value).astimezone(ZoneInfo(settings["zone"]))
    return stamp.strftime(f"{DATES[settings['date']]} {TIMES[settings['time']]} %Z")
