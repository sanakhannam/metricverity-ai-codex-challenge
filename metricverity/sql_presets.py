"""Bound SQL builders shared by both storage routes."""

from metricverity.custom_analytics import BOUNDED_SEQUENCE_SQL, quote_identifier


SQL_PRESETS = {
    "Query Fundamentals": ("SELECT", "DISTINCT", "WHERE", "ORDER BY", "LIMIT", "TOP", "OFFSET"),
    "Aggregation": ("GROUP BY", "HAVING"),
    "Filtering": ("IN", "NOT IN", "BETWEEN", "LIKE", "EXISTS", "IS NULL", "IS NOT NULL", "AND", "OR", "NOT"),
    "Conditional Expressions": ("CASE WHEN", "COALESCE", "NULLIF"),
    "Text Functions": ("CONCAT", "SUBSTRING", "REPLACE"),
    "Mathematical Functions": ("ABS", "ROUND", "CEILING", "FLOOR", "MOD", "POWER", "SQRT"),
    "Date and Time": (
        "Date extraction", "date difference", "date addition", "date truncation and current date/time",
    ),
    "Window Functions": (
        "ROW_NUMBER", "RANK", "DENSE_RANK", "NTILE", "LAG", "LEAD", "FIRST_VALUE", "LAST_VALUE",
        "running totals and moving averages",
    ),
    "Subqueries": ("Scalar", "correlated", "nested and EXISTS subqueries"),
    "Common Table Expressions": ("Standard and recursive CTEs",),
    "Data Transformation": ("CAST", "CONVERT", "PIVOT", "UNPIVOT"),
    "Advanced Analytics": (
        "Cohort analysis", "retention", "period growth", "contribution analysis and cumulative distributions",
    ),
}
WINDOWS = frozenset(SQL_PRESETS["Window Functions"])
TYPES = ("TEXT", "INTEGER", "REAL")
COMPARISONS = ("=", "<>", "<", "<=", ">", ">=")
DIRECTIONS = ("ASC", "DESC")
MONTH = "%Y-%m"
DISPLAY_FIELDS = frozenset({"SELECT", "DISTINCT", "UNPIVOT"})


def build_query(operation, schema, config):
    """Build a template with quoted schema fields and bound literal parameters."""
    def field(name):
        selected = config.get(name)
        if selected not in schema:
            raise ValueError("Select the required dataset fields.")
        return quote_identifier(selected)

    def option(name, choices, default):
        supplied = config.get(name, default)
        if supplied not in choices:
            raise ValueError("Select a supported SQL option.")
        return supplied

    value, other = config.get("value", ""), config.get("other", "")
    number = config.get("number", 10)
    minimum = 0 if operation in {"ROUND", "OFFSET"} else 1
    if type(number) is not int or not minimum <= number <= 1_000_000:
        raise ValueError(f"Enter a whole number from {minimum:,} to 1,000,000.")
    if operation == "Standard and recursive CTEs" and config.get("recursive"):
        if number > 10_000:
            raise ValueError("The bounded recursive builder supports at most 10,000 rows.")
        return BOUNDED_SEQUENCE_SQL, (number,)
    compare = option("comparison", COMPARISONS, "=")
    direction = option("direction", DIRECTIONS, "ASC")
    if operation in DISPLAY_FIELDS:
        names = tuple(config.get("fields", ()))
        if not names or len(names) > 32 or any(name not in schema for name in names):
            raise ValueError("Select between 1 and 32 fields.")
        if operation == "UNPIVOT":
            return " UNION ALL ".join(
                f"SELECT ? AS field, {quote_identifier(name)} AS value FROM dataset" for name in names
            ), names
        select = "SELECT DISTINCT" if operation == "DISTINCT" else "SELECT"
        return f"{select} {', '.join(map(quote_identifier, names))} FROM dataset", ()

    x = field("field")
    if operation in ("LIMIT", "TOP", "OFFSET", "ORDER BY"):
        if operation == "ORDER BY":
            return f"SELECT * FROM dataset ORDER BY {x} {direction}", ()
        if operation == "OFFSET":
            return f"SELECT * FROM dataset ORDER BY {x} {direction} LIMIT -1 OFFSET ?", (number,)
        return f"SELECT * FROM dataset ORDER BY {x} {direction} LIMIT ?", (number,)

    if operation in {"SUM", "AVG", "MIN", "MAX", "COUNT", "COUNT DISTINCT", "TRIM", "LTRIM", "RTRIM", "UPPER", "LOWER", "LENGTH"}:
        if operation == "COUNT DISTINCT":
            operand = f"COUNT(DISTINCT {x})"
        elif operation in {"SUM", "AVG", "MIN", "MAX"}:
            operand = f"{operation}(CAST({x} AS REAL))"
        else:
            operand = f"{operation}({x})"
        return f"SELECT {operand} AS result FROM dataset", ()

    condition = f"{x} {compare} ?"
    if operation in ("WHERE", "NOT", "AND", "OR"):
        if operation == "NOT":
            condition = f"NOT ({condition})"
        if operation in ("AND", "OR"):
            return f"SELECT * FROM dataset WHERE ({condition}) {operation} ({field('second')} = ?)", (value, other)
        return f"SELECT * FROM dataset WHERE {condition}", (value,)
    if operation in ("IN", "NOT IN"):
        return f"SELECT * FROM dataset WHERE {x} {operation} (?, ?)", (value, other)
    if operation == "BETWEEN":
        return f"SELECT * FROM dataset WHERE {x} BETWEEN ? AND ?", (value, other)
    if operation in ("IS NULL", "IS NOT NULL", "LIKE"):
        return (f"SELECT * FROM dataset WHERE {x} LIKE ?", (value,)) if operation == "LIKE" else (
            f"SELECT * FROM dataset WHERE {x} {operation}", ()
        )

    if operation in ("GROUP BY", "HAVING"):
        suffix = " HAVING COUNT(*) >= ?" if operation == "HAVING" else ""
        return f"SELECT {x}, COUNT(*) AS records FROM dataset GROUP BY {x}{suffix}", (number,) if suffix else ()
    if operation in ("COALESCE", "NULLIF"):
        return f"SELECT {operation}({x}, ?) AS result FROM dataset", (value,)
    if operation == "CASE WHEN":
        return f"SELECT CASE WHEN {condition} THEN ? ELSE ? END AS result FROM dataset", (value, other, config.get("otherwise", ""))
    if operation == "CONCAT":
        return f"SELECT CONCAT({x}, {field('second')}) AS result FROM dataset", ()
    if operation == "SUBSTRING":
        length = config.get("length", 1)
        if type(length) is not int or not 0 <= length <= 32767:
            raise ValueError("Enter a substring length from 0 to 32,767.")
        return f"SELECT SUBSTRING({x}, ?, ?) AS result FROM dataset", (number, length)
    if operation == "REPLACE":
        return f"SELECT REPLACE({x}, ?, ?) AS result FROM dataset", (value, other)
    if operation in SQL_PRESETS["Mathematical Functions"]:
        number_arg = (number,) if operation in ("MOD", "POWER", "ROUND") else ()
        argument = ", ?" if number_arg else ""
        return f"SELECT {operation}(CAST({x} AS REAL){argument}) AS result FROM dataset", number_arg
    if operation in ("CAST", "CONVERT"):
        target = option("type", TYPES, "TEXT")
        return f"SELECT CAST({x} AS {target}) AS result FROM dataset", ()
    if operation == "PIVOT":
        key = field("second")
        return (
            f"SELECT {x}, SUM(CASE WHEN {key} = ? THEN 1 ELSE 0 END) AS first_count, "
            f"SUM(CASE WHEN {key} = ? THEN 1 ELSE 0 END) AS second_count FROM dataset GROUP BY {x}",
            (value, other),
        )
    if operation in SQL_PRESETS["Date and Time"]:
        if operation == "Date extraction":
            spec = option("date_part", ("%Y", "%m", "%d"), "%Y")
            return f"SELECT strftime(?, {x}) AS result FROM dataset", (spec,)
        if operation == "date difference":
            return f"SELECT julianday({field('second')}) - julianday({x}) AS elapsed_days FROM dataset", ()
        if operation == "date addition":
            return f"SELECT date({x}, ?) AS result FROM dataset", (f"+{number} days",)
        return f"SELECT date({x}, 'start of month') AS month_start, CURRENT_TIMESTAMP AS evaluated_utc FROM dataset", ()

    if operation in WINDOWS:
        partition = f"PARTITION BY {field('second')} " if config.get("second") is not None else ""
        order = f"{partition}ORDER BY {x} {direction}"
        if operation == "running totals and moving averages":
            measure = f"CAST({field('measure')} AS REAL)"
            return (
                f"SELECT *, SUM({measure}) OVER ({order} ROWS UNBOUNDED PRECEDING) AS running_total, "
                f"AVG({measure}) OVER ({order} ROWS BETWEEN ? PRECEDING AND CURRENT ROW) AS moving_average FROM dataset",
                (number - 1,),
            )
        if operation in ("LAG", "LEAD", "FIRST_VALUE", "LAST_VALUE"):
            argument = field("measure")
        else:
            argument = "?" if operation == "NTILE" else ""
        frame = " ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING" if operation == "LAST_VALUE" else ""
        return f"SELECT *, {operation}({argument}) OVER ({order}{frame}) AS window_result FROM dataset", (
            (number,) if operation == "NTILE" else ()
        )
    if operation == "Scalar":
        return f"SELECT (SELECT COUNT({x}) FROM dataset) AS populated_records", ()
    if operation == "correlated":
        return f"SELECT d.*, (SELECT COUNT(*) FROM dataset s WHERE s.{x} IS d.{x}) AS matching_rows FROM dataset d", ()
    if operation in ("EXISTS", "nested and EXISTS subqueries"):
        return f"SELECT * FROM dataset d WHERE EXISTS (SELECT 1 FROM dataset s WHERE s.{x} IS d.{x} AND s.{x} = ?)", (value,)
    if operation == "Standard and recursive CTEs":
        return f"WITH tally AS (SELECT {x}, COUNT(*) AS records FROM dataset GROUP BY {x}) SELECT * FROM tally", ()
    if operation in ("Cohort analysis", "retention"):
        date_field = field("second")
        base = (
            f"WITH activity AS (SELECT DISTINCT {x} AS entity, strftime('%Y-%m', {date_field}) AS month "
            f"FROM dataset WHERE {x} IS NOT NULL AND strftime('%Y-%m', {date_field}) IS NOT NULL), "
            "cohorts AS (SELECT entity, MIN(month) AS cohort FROM activity GROUP BY entity) "
        )
        if operation == "Cohort analysis":
            return base + "SELECT cohort, COUNT(*) AS entities FROM cohorts GROUP BY cohort ORDER BY cohort", ()
        return base + (
            "SELECT c.cohort, a.month, COUNT(*) AS active_entities, "
            "1.0 * COUNT(*) / (SELECT COUNT(*) FROM cohorts s WHERE s.cohort = c.cohort) AS retention_fraction "
            "FROM activity a JOIN cohorts c USING(entity) GROUP BY c.cohort, a.month ORDER BY c.cohort, a.month"
        ), ()
    if operation == "period growth":
        amount = field("measure")
        return (
            f"WITH monthly AS (SELECT strftime('%Y-%m', {x}) AS period, SUM(CAST({amount} AS REAL)) AS total "
            f"FROM dataset WHERE strftime('%Y-%m', {x}) IS NOT NULL GROUP BY period), "
            "changes AS (SELECT *, LAG(total) OVER (ORDER BY period) AS prior FROM monthly) "
            "SELECT *, (total - prior)/NULLIF(prior,0) AS growth FROM changes ORDER BY period",
            (),
        )
    if operation == "contribution analysis and cumulative distributions":
        amount = f"CAST({x} AS REAL)"
        return (
            f"SELECT {x}, {amount}/NULLIF(SUM({amount}) OVER (),0) AS contribution, "
            f"CUME_DIST() OVER (ORDER BY {amount}) AS distribution FROM dataset WHERE {x} IS NOT NULL",
            (),
        )
    raise ValueError("Choose an implemented SQL template.")
