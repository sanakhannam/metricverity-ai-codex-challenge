"""Technology-specific, revision-bound Custom Analytics contracts."""

from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal, localcontext
import json
from math import isfinite
from pathlib import Path
import re
from shutil import disk_usage
import sqlite3
from functools import partial
from tempfile import TemporaryDirectory
from time import monotonic

from metricverity.sql_lineage import lineage_projection
from metricverity.formulas import numeric_input, reduce_scalar


@dataclass(frozen=True)
class Syntax:
    template: str
    pattern: str
    operations: dict


STANDARD = {"SUM": "sum", "AVERAGE": "mean", "MIN": "min", "MAX": "max"}
PYTHON = {"sum": "sum", "mean": "mean", "min": "min", "max": "max"}
EXCEL = {**STANDARD, "COUNT": "count", "STDEV.S": "stdev_sample", "STDEV.P": "stdev_population",
         "VAR.S": "variance_sample", "VAR.P": "variance_population"}
M_FUNCTIONS = {"Sum": "sum", "Average": "mean", "Min": "min", "Max": "max",
               "StandardDeviation": "stdev_sample"}
TABLEAU = {"SUM": "sum", "AVG": "mean", "MIN": "min", "MAX": "max",
           "STDEV": "stdev_sample", "STDEVP": "stdev_population",
           "VAR": "variance_sample", "VARP": "variance_population"}
SPARK = {"sum": "sum", "avg": "mean", "min": "min", "max": "max", "stddev_samp": "stdev_sample",
         "stddev_pop": "stdev_population", "var_samp": "variance_sample", "var_pop": "variance_population"}
STATISTICS = {**PYTHON, "range": "range", "stdev": "stdev_sample", "pstdev": "stdev_population",
              "variance": "variance_sample", "pvariance": "variance_population"}
JSON_FIELD = r'"(?:[^"\\]|\\.)+"'
BRACKET_FIELD = r"(?P<field>[^\[\]]+)"
FUNCTION = r"(?P<fn>[A-Za-z][A-Za-z0-9_.]*)"
M = Syntax('List.{function}(Dataset[#{field}])',
           rf'List\.{FUNCTION}\(Dataset\[#(?P<field>"(?:[^"]|"")*")\]\)', M_FUNCTIONS)
SYNTAX = {
    "Excel": Syntax('={function}(Dataset[{field}])',
                    rf'={FUNCTION}\(Dataset\[{BRACKET_FIELD}\]\)', EXCEL),
    "Power BI / DAX": Syntax('{function}(Dataset[{field}])',
                             rf'{FUNCTION}\(Dataset\[{BRACKET_FIELD}\]\)',
                             {**STANDARD, "STDEV.S": "stdev_sample", "STDEV.P": "stdev_population"}),
    "Tableau": Syntax('{function}([{field}])', rf'{FUNCTION}\(\[{BRACKET_FIELD}\]\)', TABLEAU),
    "Power Query": M,
    "Power BI / Power Query": M,
    "Python": Syntax('df[{field}].{function}()', rf'df\[(?P<field>{JSON_FIELD})\]\.{FUNCTION}\(\)',
                     {**PYTHON, "std": "stdev_sample", "var": "variance_sample"}),
    "Statistics": Syntax('{function}({field})', rf'{FUNCTION}\((?P<field>{JSON_FIELD})\)', STATISTICS),
    "PySpark": Syntax('F.{function}(F.col({field}))',
                      rf'F\.{FUNCTION}\(F\.col\((?P<field>{JSON_FIELD})\)\)', SPARK),
}
NUMPY = Syntax('np.{function}(df[{field}])',
               rf'np\.{FUNCTION}\(df\[(?P<field>{JSON_FIELD})\]\)',
               {**PYTHON, "std": "stdev_population", "var": "variance_population"})


@dataclass(frozen=True)
class CustomResult:
    columns: tuple
    rows: tuple
    source_records: int
    result_records: int
    included: int | None = None
    reference_records: int | None = None
    lineage_tables: tuple = ()


def quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def format_aggregate(technology, function, field, *, dialect=None):
    syntax = dialect or SYNTAX[technology]
    if technology in {"Python", "Statistics", "PySpark"}:
        field = json.dumps(field, ensure_ascii=False)
    elif syntax is M:
        field = quote_identifier(field)
    return syntax.template.format(function=function, field=field)


def examples(technology, field):
    if technology == "SQL":
        return ('SELECT COUNT(*) AS records FROM dataset',
                f'SELECT {quote_identifier(field)} FROM dataset LIMIT 10')
    syntax = SYNTAX[technology]
    dialects = (syntax, NUMPY) if technology == "Python" else (syntax,)
    return tuple(format_aggregate(technology, function, field, dialect=dialect)
                 for dialect in dialects for function in dialect.operations)


def compile_aggregate(technology, expression, columns):
    syntax = SYNTAX[technology]
    match = re.fullmatch(syntax.pattern, expression.strip())
    if match is None and technology == "Python":
        syntax = NUMPY
        match = re.fullmatch(syntax.pattern, expression.strip())
    if match is None or match["fn"] not in syntax.operations:
        raise ValueError("Use one of the supported function signatures shown below the expression.")
    field = match["field"]
    if technology in {"Python", "Statistics", "PySpark"}:
        try:
            field = json.loads(field)
        except ValueError:
            raise ValueError("The field name must be a double-quoted string.") from None
    elif syntax is M:
        field = field[1:-1].replace('""', '"')
    if field not in columns:
        raise ValueError("The requested field does not exist in the selected revision.")
    return syntax.operations[match["fn"]], field


def reduce_dispersion(key, values):
    """Compute range or stable sample/population dispersion with constant memory."""
    count = 0
    origin = low = high = None
    total = squares = Decimal(0)
    with localcontext() as context:
        context.prec = 220
        for value in values:
            if origin is None:
                origin = low = high = value
            count += 1
            if key == "range":
                low, high = min(low, value), max(high, value)
            else:
                delta = value - origin
                total += delta
                squares += delta * delta
        if not count:
            return None
        if key == "range":
            return high - low
        divisor = count - int(key.endswith("_sample"))
        if not divisor:
            return None
        variance = max(Decimal(0), (squares - total * total / count) / divisor)
        return variance.sqrt() if key.startswith("stdev") else variance


def execute_aggregate(technology, expression, columns, records, record_count):
    key, field = compile_aggregate(technology, expression, columns)
    position = columns.index(field)
    included = 0

    def values():
        nonlocal included
        for _, row in records:
            value, _ = numeric_input(row[position])
            if value is not None:
                included += 1
                yield value

    if key.startswith(("stdev", "variance")) or key == "range":
        result = reduce_dispersion(key, values())
    else:
        result = reduce_scalar(key, values(), row_count=record_count)
    if key == "count" and result is None:
        result = Decimal(0)
    if result is None:
        raise ValueError(f"{field} has insufficient usable numeric records in this revision." if included else
                         f"{field} has no usable numeric records in this revision.")
    return CustomResult((field,), ((format(result, "f"),),), record_count, 1, included)


BOUNDED_SEQUENCE_SQL = (
    "WITH RECURSIVE sequence(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM sequence WHERE n < ?) "
    "SELECT n FROM sequence ORDER BY n"
)


SQL_FUNCTIONS = frozenset("""
    abs avg ceil ceiling coalesce concat count cume_dist current_timestamp date datetime dense_rank first_value floor
    glob group_concat ifnull iif instr julianday lag last_value lead length like lower ltrim
    max min mod ntile nullif percent_rank power rank replace round row_number rtrim sqrt
    strftime substr substring sum total trim typeof upper
""".split())


def _sql_authorizer(action, name, argument, database, trigger, *, tables, recursive):
    if action == sqlite3.SQLITE_SELECT or (recursive and action == sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    # The scratch database contains only the staged tables. SQLite also passes CTE names as the source.
    if action == sqlite3.SQLITE_READ and name in tables and database in {None, "main"}:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and argument and argument.lower() in SQL_FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _preview_value(value):
    if isinstance(value, str):
        return value[:2000]
    if isinstance(value, bytes):
        return "0x" + value[:1000].hex()
    if isinstance(value, float) and not isfinite(value):
        return str(value)
    return value


def _stage_query_table(db, table, columns, records, *, check_budget, lineage_column=None):
    if lineage_column:
        columns = (*columns, lineage_column)
    db.execute(f'CREATE TABLE {table} ({", ".join(map(quote_identifier, columns))})')
    count = 0

    def values():
        nonlocal count
        for source_id, row in records:
            if count % 1024 == 0:
                check_budget()
            count += 1
            cooked = tuple(None if value == "" else value for value in row)
            yield (*cooked, int(source_id)) if lineage_column else cooked

    db.executemany(f'INSERT INTO {table} VALUES ({", ".join("?" for _ in columns)})', values())
    return count


def execute_sql(expression, columns, records, *, reference=None, extra_references=(), parameters=(), on_row=None, cancelled=None, on_lineage=None):
    """Execute one bounded SQLite SELECT over a transient, data-only revision."""
    query = expression.strip()
    def check_cancelled():
        if cancelled is not None and cancelled():
            raise ValueError("The SQL query was cancelled.")

    check_cancelled()
    recursive = (query == BOUNDED_SEQUENCE_SQL and len(parameters) == 1
                 and type(parameters[0]) is int and 1 <= parameters[0] <= 10_000)
    if len(query) > 4000 or len(extra_references) > 7:
        raise ValueError("Use up to 4,000 query characters and eight connected references.")
    if not re.match(r"^(SELECT|WITH)\b", query, re.IGNORECASE):
        raise ValueError("Enter one read-only SQLite SELECT or non-recursive WITH query.")
    schemas = {"dataset": columns}
    if reference is not None:
        schemas["reference"] = reference[0]
    schemas.update({f"reference_{index}": item[0] for index, item in enumerate(extra_references, 2)})
    analyzed, lineage_columns, lineage_tables = (
        lineage_projection(query, schemas) if on_lineage is not None else (query, {}, ())
    )
    if len(analyzed) > 4000 or any(len(schemas[name]) >= 200 for name in lineage_columns):
        analyzed, lineage_columns, lineage_tables = query, {}, ()
    with TemporaryDirectory(prefix="metricverity-custom-query-") as directory:
        with closing(sqlite3.connect(Path(directory) / "query.sqlite3")) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
            page_size, = db.execute("PRAGMA page_size").fetchone()
            db.execute(f"PRAGMA max_page_count={max(1, disk_usage(directory).free // (3 * page_size))}")
            db.execute("PRAGMA temp_store=FILE")
            db.execute("PRAGMA cache_size=-4096")
            count = _stage_query_table(db, "dataset", columns, records, check_budget=check_cancelled,
                                       lineage_column=lineage_columns.get("dataset"))
            reference_count = _stage_query_table(db, "reference", *reference, check_budget=check_cancelled,
                                                 lineage_column=lineage_columns.get("reference")) if reference else None
            tables = {"dataset"}
            if reference is not None:
                tables.add("reference")
            for index, other in enumerate(extra_references, 2):
                name = f"reference_{index}"
                reference_count = (reference_count or 0) + _stage_query_table(db, name, *other, check_budget=check_cancelled,
                                                                                 lineage_column=lineage_columns.get(name))
                tables.add(name)
            check_cancelled()
            db.commit()
            db.execute("PRAGMA query_only=ON")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2 * 1024**2)
            db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 4000)
            db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 200)
            db.set_authorizer(partial(_sql_authorizer, tables=tables, recursive=recursive))
            deadline = monotonic() + 8
            db.set_progress_handler(lambda: int(monotonic() >= deadline or (cancelled is not None and cancelled())), 1000)
            try:
                cursor = db.execute(analyzed, parameters)
                headers = tuple(item[0] for item in cursor.description)
                lineage_count = len(lineage_tables)
                if lineage_count:
                    headers = headers[:-lineage_count]
                rows, output_count = [], 0
                for row in cursor:
                    if output_count % 1024 == 0:
                        check_cancelled()
                    output_count += 1
                    if lineage_count:
                        parents = dict(zip(lineage_tables, row[-lineage_count:], strict=True))
                        row = row[:-lineage_count]
                        on_lineage(output_count, row, parents)
                    elif on_row is not None:
                        on_row(output_count, row)
                    if len(rows) < 25:
                        rows.append(tuple(_preview_value(value) for value in row))
                check_cancelled()
                return CustomResult(headers, tuple(rows), count, output_count, reference_records=reference_count,
                                    lineage_tables=lineage_tables)
            except sqlite3.Error as error:
                if "interrupt" in str(error).lower():
                    if cancelled is not None and cancelled():
                        raise ValueError("The SQL query was cancelled.") from None
                    raise ValueError("The query exceeded its execution time limit.") from None
                raise ValueError(f"SQLite query rejected: {error}") from None


def execute(technology, expression, columns, records, record_count, *, reference=None):
    if not expression.strip() or len(expression) > 4000:
        raise ValueError("Enter an expression of up to 4,000 characters.")
    if technology == "SQL":
        return execute_sql(expression, columns, records, reference=reference)
    return execute_aggregate(technology, expression, columns, records, record_count)
