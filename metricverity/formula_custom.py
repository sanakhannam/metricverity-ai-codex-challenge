"""Evaluate a bounded arithmetic grammar over mapped numeric input aliases."""

import ast
from dataclasses import dataclass
from decimal import Decimal, DecimalException, DivisionByZero, Underflow, localcontext
from operator import add, mul, sub, truediv
import re

import pandas as pd

from metricverity.formulas import FormulaInputs, FormulaResult, numeric_input


ALIASES = ("a", "b", "c", "d")
OPERATORS = {ast.Add: add, ast.Sub: sub, ast.Mult: mul, ast.Div: truediv}
GRAMMAR = "Use a–d, plain decimal constants, parentheses, and the +, −, *, / operators (type - for subtraction)."


@dataclass(frozen=True)
class Expression:
    tree: ast.expr
    aliases: tuple[str, ...]
    literals: dict[ast.Constant, Decimal]


def parse_expression(source: str) -> Expression:
    source = source.strip()
    if len(source) > 160 or not re.fullmatch(r"[a-d0-9.()+*/\- \t]+", source):
        raise ValueError("Enter up to 160 characters. " + GRAMMAR)
    try:
        tree = ast.parse(source, mode="eval").body
    except SyntaxError as error:
        raise ValueError("Enter a valid arithmetic expression. " + GRAMMAR) from error

    aliases, literals = set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in ALIASES:
            aliases.add(node.id)
        elif isinstance(node, ast.Constant) and type(node.value) in (int, float):
            amount, _ = numeric_input(ast.get_source_segment(source, node))
            if amount is None:
                raise ValueError("Enter plain decimal constants with at most 100 digits.")
            literals[node] = amount
        elif not (isinstance(node, ast.BinOp) and type(node.op) in OPERATORS
                  or isinstance(node, ast.UnaryOp) and type(node.op) in (ast.UAdd, ast.USub)
                  or type(node) in (*OPERATORS, ast.UAdd, ast.USub, ast.Load)):
            raise ValueError(GRAMMAR)
    if not aliases:
        raise ValueError("Reference at least one mapped input alias (a–d).")
    return Expression(tree, tuple(sorted(aliases)), literals)


def evaluate(node, values, literals) -> Decimal:
    if isinstance(node, ast.Name):
        return values[node.id]
    if isinstance(node, ast.Constant):
        return literals[node]
    if isinstance(node, ast.UnaryOp):
        amount = evaluate(node.operand, values, literals)
        return amount if isinstance(node.op, ast.UAdd) else amount.copy_negate()
    left = evaluate(node.left, values, literals)
    right = evaluate(node.right, values, literals)
    if isinstance(node.op, ast.Div) and right == 0:
        raise DivisionByZero
    return OPERATORS[type(node.op)](left, right)


def evaluate_row(expression, parsed):
    reasons = [f"{alias}: {parsed[alias][1].lower()}" for alias in expression.aliases if parsed[alias][0] is None]
    if reasons:
        return None, "; ".join(reasons)
    with localcontext() as context:
        context.prec = 28
        context.Emax, context.Emin = 200, -200
        context.traps[Underflow] = True
        try:
            return +evaluate(expression.tree, {alias: parsed[alias][0] for alias in expression.aliases},
                             expression.literals), "Included"
        except DivisionByZero:
            return None, "Zero denominator"
        except DecimalException:
            return None, "Arithmetic exceeds supported range"


def calculate_custom(expression: Expression, inputs: FormulaInputs, mapping: dict[str, str]) -> FormulaResult:
    if set(mapping) != set(expression.aliases) or any(column not in inputs.frame for column in mapping.values()):
        raise ValueError("Map every referenced alias to an available numeric column.")
    parsed = {alias: inputs.parsed(mapping[alias], "Decimal") for alias in expression.aliases}
    values, statuses = [], []
    for row in inputs.frame.index:
        value, status = evaluate_row(expression, {alias: items[row] for alias, items in parsed.items()})
        values.append(value)
        statuses.append(status)
    return FormulaResult(pd.Series(values, index=inputs.frame.index, dtype=object),
                         pd.Series(statuses, index=inputs.frame.index, dtype="str"),
                         contributors=statuses.count("Included"))
