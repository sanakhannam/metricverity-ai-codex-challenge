"""Validated definitions and approval evidence for source-row calculated columns."""

from dataclasses import dataclass

import pandas as pd

from metricverity.aligned_columns import decode_aligned
from metricverity.formula_custom import calculate_custom, parse_expression
from metricverity.formula_library import ENGINE_TEMPLATES, GROUP_KEYS, SCALAR_KEYS
from metricverity.formulas import FormulaInputs, FormulaResult, calculate
from metricverity.sql_scalar import scalar_definition


ROW_TEMPLATES = frozenset({"profit", "loss", "margin", "roi", "change", "rank", "running", "moving",
                           "cumulative", "inventory_item"})


@dataclass(frozen=True)
class Calculation:
    key: str
    columns: tuple[str, ...]
    custom: str = ""
    window: int = 3
    mode: str = "row"
    percentile: int = 50

    @property
    def expression(self):
        if self.key == "custom":
            return self.custom
        if self.key == "captured_sql_scalar":
            expression, _, row = scalar_definition(self.custom)
            return f"{expression}, applied only to source row {row}" if row is not None else expression
        if self.key == "captured_aligned":
            return decode_aligned(self.custom)[0]
        expression = ENGINE_TEMPLATES[self.key].expression
        if self.key == "moving":
            return f"{expression} (window = {self.window})"
        if self.key == "percentile":
            expression = f"{expression} (percentile = {self.percentile})"
        if self.mode == "group":
            if self.key == "margin":
                expression = "100 × Σ(Revenue − Cost) ÷ Σ(Revenue)"
            return f"{expression} per category, mapped by exact category key"
        if self.mode == "broadcast":
            return f"{expression}, broadcast to every retained row"
        return expression

    @property
    def bindings(self):
        if self.key == "captured_sql_scalar" and len(self.columns) > 1:
            return {f"Input field {index}": column for index, column in enumerate(self.columns, 1)}
        if self.key in {"captured_sql_scalar", "captured_aligned"}:
            return {"Input field": self.columns[0]} if len(self.columns) == 1 else {}
        roles = parse_expression(self.custom).aliases if self.key == "custom" else ENGINE_TEMPLATES[self.key].roles
        if self.mode == "group":
            roles += ("Category",)
        return dict(zip(roles, self.columns, strict=True))

    def evaluate(self, frame):
        if any(column not in frame for column in self.columns):
            raise ValueError("The editable destination does not contain all mapped input columns.")
        if self.key == "captured_sql_scalar" and self.mode == "broadcast" and self.columns:
            _, amount, row = scalar_definition(self.custom)
            if row is not None:
                values = pd.Series("", index=frame.index, dtype=object)
                values[:] = None
                statuses = pd.Series("Outside selected scalar row", index=frame.index, dtype=object)
                if row in frame.index:
                    values.at[row] = amount
                    statuses.at[row] = "Included"
                return FormulaResult(values, statuses, summary=amount)
            return FormulaResult(pd.Series(amount, index=frame.index, dtype=object),
                                 pd.Series("Broadcast from captured scalar", index=frame.index, dtype=object),
                                 summary=amount)
        if self.key == "captured_aligned" and self.mode == "row":
            _, cells = decode_aligned(self.custom)
            values = pd.Series([cells.get(str(index)) for index in frame.index], index=frame.index, dtype=object)
            statuses = pd.Series(["Included" if value not in (None, "") else "No result for source row"
                                  for value in values], index=frame.index, dtype=object)
            return FormulaResult(values, statuses)
        if self.mode == "row":
            if self.key == "custom":
                return calculate_custom(parse_expression(self.custom), FormulaInputs(frame, {}), self.bindings)
            if self.key in ROW_TEMPLATES:
                return calculate(self.key, FormulaInputs(frame, self.bindings), self.columns, window=self.window)
        elif self.mode == "broadcast" and self.key in SCALAR_KEYS:
            result = calculate(self.key, FormulaInputs(frame, self.bindings), self.columns,
                               percentile=self.percentile)
            result.values[:] = result.summary
            return result
        elif self.mode == "group" and self.key in GROUP_KEYS:
            group = self.columns[-1]
            inputs = FormulaInputs(frame, self.bindings)
            result = calculate(self.key, inputs, self.columns[:-1], group=group)
            values = dict(result.groups)
            for row, (category, _) in inputs.parsed(group, "Category").items():
                value = values.get(category)
                result.values.at[row] = value
                if value is None and result.statuses.at[row] == "Included":
                    result.statuses.at[row] = "Contributed to the calculation; category result is undefined"
            return result
        raise ValueError("This result cannot be represented as a calculated column.")


def column_name_error(name, frame):
    return column_name_error_for(name, (frame.index.name, *frame.columns))


def column_name_error_for(name, existing):
    if not name.strip() or len(name) > 100 or any(ord(char) < 32 for char in name):
        return "Enter a nonblank column name of up to 100 printable characters."
    if any(str(column).strip().casefold() == name.strip().casefold() for column in existing):
        return "Enter a unique calculated column name. Existing columns cannot be overwritten."
    return ""


def exact_values(result):
    return result.values.map(lambda value: "" if value is None else value if isinstance(value, str) else format(value, "f"))


@dataclass(frozen=True)
class ApprovedColumn:
    name: str
    formula: Calculation
    dataset: str
    revision: int
    contributors: tuple[int, ...]
    values: dict
    exclusions: dict

    def evidence(self):
        return {
            "column": self.name, "formula": self.formula.expression, "template": self.formula.key,
            "source_columns": self.formula.bindings, "dataset_identity": self.dataset,
            "data_version": "Cleaned", "input_revision": self.revision, "user_approved": True,
            "contributing_source_rows": self.contributors, "exact_results": self.values,
            "excluded_records": self.exclusions,
        }
