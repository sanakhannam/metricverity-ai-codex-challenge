"""Exact Excel-compatible reductions over streamed dataset revisions."""

from contextlib import closing
from decimal import Decimal, localcontext
from itertools import islice
from fnmatch import fnmatchcase
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from metricverity.custom_analytics import CustomResult
from metricverity.formulas import numeric_input


EXCEL_OPERATIONS = {
    "Mathematical Functions": ("PRODUCT", "SUMPRODUCT"),
    "Statistical Functions": ("MEDIAN", "MODE", "PERCENTILE", "QUARTILE", "CORREL", "LARGE", "SMALL", "RANK"),
    "Counting Functions": ("COUNTA", "COUNTBLANK", "distinct count", "COUNTIF", "COUNTIFS"),
    "Conditional Aggregation": ("SUMIF", "SUMIFS", "AVERAGEIF", "AVERAGEIFS", "MAXIFS", "MINIFS"),
}
SORTED = frozenset(("MEDIAN", "MODE", "PERCENTILE", "QUARTILE", "LARGE", "SMALL", "RANK"))
COUNTING = frozenset(("COUNTA", "COUNTBLANK", "distinct count"))
CRITERIA = frozenset(EXCEL_OPERATIONS["Conditional Aggregation"]) | {"COUNTIF", "COUNTIFS"}
SINGLE_CRITERION = frozenset(("COUNTIF", "SUMIF", "AVERAGEIF"))
CRITERIA_OPERATORS = ("=", "<>", "<", "<=", ">", ">=")
PAIRED = frozenset(("CORREL", "SUMPRODUCT"))


def evaluate_excel(operation, columns, records, *, parameter=None, evidence=None):
    if operation not in SORTED | COUNTING | PAIRED | {"PRODUCT"}:
        raise ValueError("Choose a supported Excel operation.")
    if len(columns) != (2 if operation in PAIRED else 1):
        raise ValueError("Select the required input fields.")
    with TemporaryDirectory(prefix="metricverity-excel-") as directory, closing(
        sqlite3.connect(Path(directory) / "values.sqlite3")
    ) as db, localcontext() as context:
        context.prec = 230
        db.execute("PRAGMA temp_store=FILE")
        db.execute("PRAGMA cache_size=-4096")
        if operation in SORTED:
            db.create_collation("decimal_order", decimal_order)
            db.execute("CREATE TABLE vals (source_id INTEGER PRIMARY KEY, amount TEXT COLLATE decimal_order)")
        if operation == "distinct count":
            db.execute("CREATE TABLE distinct_values (value TEXT PRIMARY KEY) WITHOUT ROWID")

        total = eligible = amount = 0
        product, sx, sy, sxx, syy, sxy = (Decimal(value) for value in (1, 0, 0, 0, 0, 0))
        origin = None
        for source_id, values in records:
            total += 1
            if operation in COUNTING:
                blank = values[0] is None or not values[0].strip()
                included = blank if operation == "COUNTBLANK" else not blank
                eligible += included
                if included and operation == "distinct count":
                    db.execute("INSERT OR IGNORE INTO distinct_values VALUES (?)", (values[0],))
            else:
                parsed = tuple(numeric_input(value)[0] if value is not None else None for value in values)
                included = all(value is not None for value in parsed)
                if included:
                    eligible += 1
                    x = parsed[0]
                    if operation in SORTED:
                        db.execute("INSERT INTO vals VALUES (?, ?)", (source_id, str(x)))
                    elif operation == "PRODUCT":
                        product *= x
                        if product and abs(product.adjusted()) > 300:
                            raise ValueError("The running product exceeds the supported decimal magnitude (10^-300 to 10^301).")
                    elif operation == "SUMPRODUCT":
                        sxy += x * parsed[1]
                    else:
                        y = parsed[1]
                        if origin is None:
                            origin = x, y
                        x, y = x - origin[0], y - origin[1]
                        sx += x
                        sy += y
                        sxx += x * x
                        syy += y * y
                        sxy += x * y
            if evidence is not None:
                evidence({"kind": "source", "row": int(source_id), "values": values,
                          "status": "Included" if included else "Excluded"})

        if operation in SORTED:
            return sorted_result(db, operation, total, eligible, parameter, evidence)
        if operation == "CORREL":
            xx, yy = eligible * sxx - sx * sx, eligible * syy - sy * sy
            if eligible < 2 or xx <= 0 or yy <= 0:
                raise ValueError("CORREL needs at least two complete pairs and nonconstant fields.")
            amount = (eligible * sxy - sx * sy) / (xx * yy).sqrt()
        elif operation == "distinct count":
            amount, = db.execute("SELECT count(*) FROM distinct_values").fetchone()
        elif operation in COUNTING:
            amount = eligible
        elif operation == "PRODUCT":
            amount = product if eligible else 0
        else:
            amount = sxy
        return CustomResult(("Result",), ((format(amount, "f"),),), total, 1, eligible)


def decimal_order(first, second):
    left, right = Decimal(first), Decimal(second)
    return (left > right) - (left < right)


def sorted_result(db, operation, total, count, parameter, evidence):
    if not count:
        raise ValueError("The selected revision contains no eligible numeric values.")
    if operation == "RANK":
        ranked = db.execute("""
            SELECT source_id, amount, position FROM (
                SELECT source_id, amount, rank() OVER (ORDER BY amount DESC) AS position FROM vals
            ) ORDER BY source_id
        """)
        preview = tuple(islice(ranked, 25))
        if evidence is not None:
            for row in preview:
                evidence({"kind": "rank_result", "row": row[0], "value": row[1], "rank": row[2]})
            for row in ranked:
                evidence({"kind": "rank_result", "row": row[0], "value": row[1], "rank": row[2]})
        return CustomResult(("Source row ID", "Input", "Rank"), preview, total, count, count)
    if operation == "MODE":
        row = db.execute("""
            SELECT amount, count(*) AS frequency FROM vals GROUP BY amount
            ORDER BY frequency DESC, amount ASC LIMIT 1
        """).fetchone()
        if row[1] < 2:
            raise ValueError("MODE needs at least one repeated numeric value.")
        amount = Decimal(row[0])
    else:
        db.execute("CREATE INDEX vals_amount ON vals(amount)")
        if operation in {"LARGE", "SMALL"}:
            if type(parameter) is not int or not 1 <= parameter <= count:
                raise ValueError("The requested position must be between 1 and the eligible record count.")
            offset = Decimal(parameter - 1 if operation == "SMALL" else count - parameter)
        else:
            if operation == "MEDIAN":
                fraction = Decimal("0.5")
            elif operation == "QUARTILE":
                if type(parameter) is not int or not 0 <= parameter <= 4:
                    raise ValueError("Choose a quartile from 0 through 4.")
                fraction = Decimal(parameter) / 4
            else:
                fraction = Decimal(str(parameter))
                if not fraction.is_finite() or not 0 <= fraction <= 1:
                    raise ValueError("Choose a percentile fraction from 0 through 1.")
            offset = fraction * (count - 1)
        start = int(offset)
        neighbors = db.execute("SELECT amount FROM vals ORDER BY amount LIMIT 2 OFFSET ?", (start,)).fetchall()
        low = Decimal(neighbors[0][0])
        amount = low if len(neighbors) == 1 else low + (Decimal(neighbors[1][0]) - low) * (offset - start)
    return CustomResult(("Result",), ((format(amount, "f"),),), total, 1, count)


def criterion(operator, literal):
    if operator not in CRITERIA_OPERATORS:
        raise ValueError("Choose a supported comparison operator.")
    expected, _ = numeric_input(literal)
    if operator not in ("=", "<>"):
        if expected is None:
            raise ValueError("Ordered criteria require a decimal threshold.")
        def ordered(raw):
            actual, _ = numeric_input(raw or "")
            return actual is not None and {
                "<": actual < expected, "<=": actual <= expected,
                ">": actual > expected, ">=": actual >= expected,
            }[operator]
        return ordered

    pattern = []
    tokens = iter(literal)
    for character in tokens:
        if character == "~":
            escaped = next(tokens, None)
            if escaped not in ("~", "*", "?"):
                raise ValueError("Use ~ only to escape ~, * or ? in a criterion.")
            pattern.append({"*": "[*]", "?": "[?]", "~": "~"}[escaped])
        else:
            pattern.append("[[]" if character == "[" else character)
    wildcard = "".join(pattern).casefold()

    def exact(raw):
        if expected is None:
            matches = fnmatchcase((raw or "").casefold(), wildcard)
        else:
            matches = numeric_input(raw or "")[0] == expected
        return matches if operator == "=" else not matches

    return exact


def evaluate_criteria(operation, columns, records, *, conditions, evidence=None):
    if operation not in CRITERIA or not conditions or len(conditions) > 8 or (
        operation in SINGLE_CRITERION and len(conditions) != 1
    ):
        raise ValueError("Choose an operation and its required number of conditions.")
    predicates = tuple((columns.index(field), criterion(operator, literal))
                       for field, operator, literal in conditions)
    count_only = operation.startswith("COUNT")
    result = Decimal(0)
    total = included = 0
    with localcontext() as context:
        context.prec = 230
        for row_id, values in records:
            total += 1
            matches = all(predicate(values[index]) for index, predicate in predicates)
            amount = numeric_input(values[0] or "")[0] if matches and not count_only else None
            applied = matches and (count_only or amount is not None)
            if applied:
                included += 1
                if count_only:
                    result += 1
                elif operation == "MAXIFS":
                    result = amount if included == 1 else max(result, amount)
                elif operation == "MINIFS":
                    result = amount if included == 1 else min(result, amount)
                else:
                    result += amount
            if evidence is not None:
                evidence({"kind": "source", "row": int(row_id), "values": values,
                          "status": "Included" if applied else "Unusable value" if matches else "Criteria not met"})
        if operation.startswith("AVERAGE"):
            if not included:
                raise ValueError("No eligible numeric records satisfy the criteria.")
            result /= included
        return CustomResult(("Result",), ((format(result, "f"),),), total, 1, included)
