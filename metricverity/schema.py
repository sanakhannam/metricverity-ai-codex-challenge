"""Read-only schema and semantic-role evidence for the Profile workspace."""

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time
import re

from metricverity.cleaning import DATE, NUMBER
from metricverity.profiling import BUSINESS_COLUMNS


NUMBER_FORMAT = r"[+-]?(?:(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
MONEY_FORMAT = r"(?:[+-]?(?:[$€£¥₹]|USD |EUR |GBP |INR )|[+-]?)(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
CLOCK = r"[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?(?:Z|[+-][0-9]{2}:[0-9]{2})?"
DAY = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
BOOLEAN = {"true", "false", "yes", "no"}
NUMERIC = {"Integer", "Decimal", "Scientific notation"}
EXPECTED_BY_ROLE = {
    "Transaction ID": "Identifier",
    "Transaction date": "Date",
    "Revenue": "Currency / monetary measure",
    "Cost": "Currency / monetary measure",
    "Chart category": "Category",
}
ROLE_ALIASES = {
    "Employee ID": ("staff id", "employee number", "worker id"),
    "Product ID": ("sku", "item id", "product code"),
    "Equipment ID": ("asset id", "machine id", "device id"),
    "Customer ID": ("client id", "account customer id"),
    "Patient ID": ("patient number", "medical record number", "mrn"),
    "Designation": ("job title", "job designation"),
    "Stock Level": ("units on hand", "on hand quantity", "inventory level"),
    "Reorder Level": ("reorder point", "reorder threshold"),
    "Salary": ("base pay", "base salary", "annual salary"),
    "Latitude": ("lat",),
    "Longitude": ("lon", "lng"),
    "Location": ("site", "site name"),
}


def label_key(label):
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", label)
    return " ".join(re.findall(r"[^\W_]+", spaced.casefold()))


def valid_role_name(role):
    return (isinstance(role, str) and 1 <= len(role) <= 120 and role == role.strip()
            and role.isprintable() and any(character.isalnum() for character in role))


def value_kind(value):
    if value.casefold() in BOOLEAN:
        return "Boolean"
    for pattern, label, parse in (
        (DAY, "Date", date.fromisoformat),
        (f"{DAY}[T ]{CLOCK}", "DateTime", datetime.fromisoformat),
        (CLOCK, "Time", time.fromisoformat),
    ):
        if re.fullmatch(pattern, value):
            try:
                parse(value)
            except ValueError:
                return f"Invalid {label}"
            return label
    if re.fullmatch(r"[+-]?0[0-9]+", value):
        return "Zero-padded digits"
    if re.fullmatch(r"[+-]?[0-9]+", value):
        return "Integer"
    if re.fullmatch(NUMBER_FORMAT, value):
        return "Scientific notation" if "e" in value.lower() else "Decimal"
    if value.endswith("%") and re.fullmatch(NUMBER_FORMAT, value[:-1].strip()):
        return "Percentage"
    if re.fullmatch(MONEY_FORMAT, value) and re.search(r"[$€£¥₹,A-Z]", value):
        return "Currency" if re.search(r"[$€£¥₹A-Z]", value) else "Grouped number"
    return "Text"


def header_type(name):
    words = set(name.split())
    if words & {"id", "identifier", "sku", "mrn", "uuid", "guid", "isbn", "barcode", "zip", "postal", "phone"}:
        return "Identifier"
    if name.endswith((" code", " identifier")) or re.fullmatch(r"(?:order|invoice|employee|patient|account|ticket|tracking|serial) number", name):
        return "Identifier"
    if words & {"datetime", "timestamp"} or "date time" in name:
        return "DateTime"
    if "duration" in words or re.search(r"\b(?:seconds|minutes|hours|elapsed)\b", name):
        return "Decimal"
    if "date" in words or name in {"dob", "month start", "month end"}:
        return "Date"
    if name == "time" or name.endswith(" time"):
        return "Time"
    if words & {"salary", "revenue", "cost", "price", "profit", "expense"} and not words & {"date", "status", "type", "region", "stage", "quantity", "count", "rate"}:
        return "Currency / monetary measure"
    if name in {"sales", "sales amount", "net sales", "total sales", "turnover", "sales revenue"}:
        return "Currency / monetary measure"
    if words & {"percentage", "percent", "pct"}:
        return "Percentage"
    if words & {"quantity", "count", "stock", "reorder"} or name.startswith("units "):
        return "Integer"
    if words & {"latitude", "longitude", "rating", "temperature", "weight", "length", "pressure", "voltage"} or name in {"lat", "lon", "lng"}:
        return "Decimal"
    if words & {"department", "category", "designation", "warehouse", "location", "status", "region", "country", "city", "grade", "channel"}:
        return "Category"
    if name.startswith(("is ", "has ")) or name in {"active", "enabled"}:
        return "Boolean"
    if words & {"description", "notes", "comments", "message", "name"}:
        return "Text"
    return None


def compatible(kind, expected):
    if expected == "Identifier":
        return kind in {"Text", "Integer", "Zero-padded digits"}
    if expected in {"Category", "Text"}:
        return not kind.startswith("Invalid ")
    if expected == "Currency / monetary measure":
        return kind in NUMERIC | {"Currency", "Grouped number"}
    if expected == "Decimal":
        return kind in NUMERIC | {"Grouped number"}
    if expected == "Percentage":
        return kind in NUMERIC | {"Percentage"}
    return kind == expected


@dataclass(frozen=True)
class Field:
    expected: str
    formats: Counter
    binary_digits: int = 0

    def matching(self, expected):
        count = sum(count for kind, count in self.formats.items() if compatible(kind, expected))
        return count + self.binary_digits if expected == "Boolean" else count

    @property
    def observed(self):
        if not self.formats:
            return "Empty"
        kinds = set(self.formats)
        if kinds <= NUMERIC:
            label = " and ".join(sorted(kinds))
        elif len(kinds) == 1:
            label = next(iter(kinds))
        else:
            label = "Mixed · " + ", ".join(sorted(kinds))
        if self.expected != "Not confirmed":
            invalid = sum(self.formats.values()) - self.matching(self.expected)
            if invalid:
                label += f" · {invalid} incompatible"
        return label


def field_from_formats(name, counts, binary_digits, *, rule=None, declared=None):
    """Apply shared schema precedence to complete observed kind counts."""
    named = header_type(label_key(name))
    kinds = set(counts)
    expected_rule = {DATE: "Date", NUMBER: "Decimal"}.get(rule)
    if named == "Identifier":
        expected = named
    elif expected_rule:
        expected = named if expected_rule == "Decimal" and named == "Currency / monetary measure" else expected_rule
    elif declared:
        expected = declared
    elif named:
        expected = named
    elif kinds == {"Zero-padded digits"}:
        expected = "Identifier"
    elif kinds and kinds <= NUMERIC:
        expected = "Integer" if kinds == {"Integer"} else "Decimal"
    elif kinds == {"Currency"}:
        expected = "Currency / monetary measure"
    elif len(kinds) == 1 and not next(iter(kinds)).startswith("Invalid "):
        expected = next(iter(kinds))
    else:
        expected = "Not confirmed"
    return Field(expected, counts, binary_digits)


def infer_schema(frame, rules):
    fields = {}
    metadata = frame.attrs.get("source_types", {})
    for name, column in frame.items():
        values = column.dropna().astype(str).str.strip()
        counts = Counter()
        for value, count in values[values.ne("")].value_counts().items():
            counts[value_kind(value)] += count
        fields[name] = field_from_formats(name, counts, int(values.isin({"0", "1"}).sum()),
                                          rule=rules.get(name), declared=metadata.get(name))
    return fields


@dataclass(frozen=True)
class Role:
    expected: str
    candidates: tuple[str, ...]
    suggestion: str | None


def schema_roles(fields):
    aliases = {alias: role for role, names in {**BUSINESS_COLUMNS, **ROLE_ALIASES}.items()
               for alias in (*names, label_key(role))}
    candidates = {}
    for name, field in fields.items():
        key = label_key(name)
        role = aliases.get(key) or " ".join(
            word.upper() if word in {"id", "sku", "url", "ip"} else word.capitalize() for word in key.split()
        )
        if not aliases.get(key) and (len(key) < 3 or re.fullmatch(r"(?:col(?:umn)?|field|var) ?[0-9]+", key)):
            role = f"{field.expected if field.expected != 'Not confirmed' else 'Unclassified'} field · {name}"
        if valid_role_name(role):
            candidates.setdefault(role, []).append(name)
    roles = {}
    for name, columns in candidates.items():
        expected = EXPECTED_BY_ROLE.get(name, header_type(label_key(name)))
        if expected is None:
            types = {fields[column].expected for column in columns}
            expected = types.pop() if len(types) == 1 else None
        expected = expected or "Not confirmed"
        suggestion = None
        if len(columns) == 1:
            field = fields[columns[0]]
            if expected != "Not confirmed" and field.formats and 5 * field.matching(expected) >= 4 * sum(field.formats.values()):
                suggestion = columns[0]
        roles[name] = Role(expected, tuple(columns), suggestion)
    return roles
