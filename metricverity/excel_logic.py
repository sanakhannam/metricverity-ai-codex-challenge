"""Bounded Excel-compatible logical calculations on revision rows."""

from dataclasses import dataclass
from decimal import Decimal
from functools import cached_property
import json
from operator import eq, ge, gt, le, lt, ne

from metricverity.custom_analytics import CustomResult
from metricverity.formula_custom import Expression, evaluate_row
from metricverity.formulas import numeric_input


OPERATIONS = ("IF", "IFS", "AND", "OR", "NOT", "XOR", "SWITCH", "IFERROR", "IFNA")
COMPARISONS = {"=": eq, "<>": ne, "<": lt, "<=": le, ">": gt, ">=": ge}
ERROR_CODES = frozenset(("#N/A", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#NULL!"))
PREVIEW_LIMIT = 25
PAIR_LIMIT = 8


@dataclass(frozen=True)
class CellError:
    code: str


@dataclass(frozen=True)
class Operand:
    field: str | None = None
    literal: str = ""
    text_field: bool = False

    def display(self):
        if self.field is not None:
            label = f"Dataset[{json.dumps(self.field, ensure_ascii=False)}]"
            return f"TEXT_FIELD({label})" if self.text_field else label
        return self.literal or '""'

    @cached_property
    def constant(self):
        return parse_literal(self.literal)

    def read(self, row):
        if self.field is None:
            return self.constant
        raw = row[self.field]
        if self.text_field or raw is None:
            return raw
        return parse_cell(raw)

    def fields(self):
        return () if self.field is None else (self.field,)


def parse_cell(raw):
    token = raw.strip()
    if not token:
        return ""
    if token in ERROR_CODES:
        return CellError(token)
    if token.upper() in ("TRUE", "FALSE"):
        return token.upper() == "TRUE"
    number, _ = numeric_input(raw)
    return number if number is not None else raw


def parse_literal(raw):
    token = raw.strip()
    if not token:
        return ""
    if token.startswith('"'):
        try:
            decoded = json.loads(token)
        except ValueError as error:
            raise ValueError("Enter text in double quotes and escape embedded quotes with a backslash.") from error
        if isinstance(decoded, str):
            return decoded
    value = parse_cell(token)
    if isinstance(value, str):
        raise ValueError('Use a decimal, TRUE, FALSE, an Excel error token, or text in double quotes.')
    return value


@dataclass(frozen=True)
class Condition:
    left: Operand
    operator: str
    right: Operand | None = None

    def display(self):
        if self.right is None:
            return self.left.display()
        return f"{self.left.display()} {self.operator} {self.right.display()}"

    def fields(self):
        return self.left.fields() + (self.right.fields() if self.right else ())

    def read(self, row, *, ignore_blank=False):
        left = self.left.read(row)
        if self.right is None:
            return truth(left, ignore_blank=ignore_blank)
        right = self.right.read(row)
        return compare(left, right, self.operator)


@dataclass(frozen=True)
class Arithmetic:
    source: str
    expression: Expression
    bindings: tuple

    def display(self):
        fields = ", ".join(f"{alias}={operand.display()}" for alias, operand in self.bindings)
        return f"ARITHMETIC({json.dumps(self.source)}, {fields})"

    def fields(self):
        return tuple(operand.field for _, operand in self.bindings)

    def read(self, row):
        inputs = {alias: operand.read(row) for alias, operand in self.bindings}
        for value in inputs.values():
            if isinstance(value, CellError):
                return value
        if any(value is None or value == "" for value in inputs.values()):
            return None
        if any(not isinstance(value, Decimal) for value in inputs.values()):
            return CellError("#VALUE!")
        number, status = evaluate_row(self.expression, {key: (value, "Included") for key, value in inputs.items()})
        if number is not None:
            return number
        return CellError("#DIV/0!" if status == "Zero denominator" else "#NUM!")


def truth(value, *, ignore_blank=False):
    if value is None or isinstance(value, (CellError, bool)):
        return value
    if isinstance(value, Decimal):
        return bool(value)
    if value == "":
        return None if ignore_blank else False
    return CellError("#VALUE!")


def compare(left, right, operation):
    for value in (left, right):
        if isinstance(value, CellError):
            return value
    if left is None or right is None:
        return None
    if type(left) is not type(right):
        if operation in ("=", "<>"):
            return operation == "<>"
        return CellError("#VALUE!")
    if isinstance(left, str):
        left, right = left.casefold(), right.casefold()
    return COMPARISONS[operation](left, right)


@dataclass(frozen=True)
class LogicPlan:
    operation: str
    arguments: tuple

    @property
    def formula(self):
        return f"={self.operation}({', '.join(argument.display() for argument in self.arguments)})"

    @property
    def fields(self):
        return tuple(dict.fromkeys(field for argument in self.arguments for field in argument.fields()))

    def read(self, row, *, handled_errors=None):
        operation, args = self.operation, self.arguments
        if operation == "IF":
            condition = args[0].read(row)
            return args[1 if condition else 2].read(row) if isinstance(condition, bool) else condition
        if operation == "IFS":
            for condition, result in zip(args[::2], args[1::2], strict=True):
                value = condition.read(row)
                if value is True:
                    return result.read(row)
                if value is None or isinstance(value, CellError):
                    return value
            return CellError("#N/A")
        if operation == "SWITCH":
            sought = args[0].read(row)
            if sought is None or isinstance(sought, CellError):
                return sought
            cases = args[1:]
            pairs = cases[:-1] if len(cases) % 2 else cases
            for match, result in zip(pairs[::2], pairs[1::2], strict=True):
                equal = compare(sought, match.read(row), "=")
                if equal is True:
                    return result.read(row)
                if isinstance(equal, CellError):
                    return equal
            return cases[-1].read(row) if len(cases) % 2 else CellError("#N/A")
        if operation in ("IFERROR", "IFNA"):
            value = args[0].read(row)
            if isinstance(value, CellError) and (operation == "IFERROR" or value.code == "#N/A"):
                if handled_errors is not None:
                    handled_errors.append(value.code)
                return args[1].read(row)
            return value
        if operation == "NOT":
            value = args[0].read(row)
            return not value if isinstance(value, bool) else value
        if operation in ("AND", "OR", "XOR"):
            values = [arg.read(row, ignore_blank=True) for arg in args]
            error = next((value for value in values if isinstance(value, CellError)), None)
            if error is not None:
                return error
            applicable = [value for value in values if value is not None]
            if not applicable:
                return CellError("#VALUE!")
            if operation == "AND":
                return all(applicable)
            if operation == "OR":
                return any(applicable)
            return sum(applicable) % 2 == 1
        raise ValueError("Choose a supported Excel logical operation.")


def result_details(value):
    if isinstance(value, CellError):
        return None, value.code, "Error"
    if value is None:
        return None, "Missing input", "Missing"
    if value == "":
        return "", "Blank result", "Blank"
    if isinstance(value, bool):
        return ("TRUE" if value else "FALSE"), "Included", "Boolean"
    if isinstance(value, Decimal):
        return format(value, "f"), "Included", "Number"
    return value, "Included", "Text"


def evaluate_logic(plan, fields, records, *, evidence=None):
    selected = plan.fields
    if not selected:
        raise ValueError("Select at least one dataset field.")
    positions = tuple(fields.index(field) for field in selected)
    preview = []
    total = included = 0
    for row_id, raw in records:
        total += 1
        inputs = {field: raw[position] for field, position in zip(selected, positions, strict=True)}
        handled = [] if evidence is not None else None
        value, status, kind = result_details(plan.read(inputs, handled_errors=handled))
        included += status == "Included"
        if len(preview) < PREVIEW_LIMIT:
            preview.append((int(row_id), value, status, kind))
        if evidence is not None:
            record = {"kind": "source", "row": int(row_id), "inputs": inputs, "value": value,
                      "status": status, "result_type": kind}
            if handled:
                record["handled_errors"] = handled
            evidence(record)
    return CustomResult(("Source Row ID", "Result", "Status", "Type"), tuple(preview), total, total, included)
