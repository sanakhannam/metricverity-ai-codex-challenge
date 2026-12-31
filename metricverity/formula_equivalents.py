"""Portable examples over prepared inputs, separate from the calculation engine."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Equivalent:
    setup: str
    excel: str
    sql: str
    python: str
    dax: str


PAIR = (
    "For row formulas, A2 and B2, SQL columns a and b, Python variables a and b, "
    "and DAX columns [a] and [b] are the two mapped inputs in the order shown. "
    "Prepare valid numeric cells and use blank, NULL or None for unusable inputs. "
    "Format the Excel and DAX ratio results as percentages."
)
SINGLE = (
    "Create an Eligible table from the included rows. Its decimal numeric column is value. "
    "In Python, values is the nonempty list of included Decimal amounts."
)


EQUIVALENTS = {
    "correlation": Equivalent(
        "Prepare paired numeric columns x and y. At least two pairs with variation in both columns are required.",
        "=CORREL(Eligible[x],Eligible[y])", "SELECT CORR(x, y) FROM Eligible;",
        "statistics.correlation(list(map(float, x)), list(map(float, y)))", ""),
    "slope": Equivalent(
        "Prepare paired numeric columns x and y. At least two paired rows with variation in x are required.",
        "=SLOPE(Eligible[y],Eligible[x])", "SELECT REGR_SLOPE(y, x) FROM Eligible;",
        "statistics.linear_regression(list(map(float, x)), list(map(float, y))).slope", ""),
    "profit": Equivalent(PAIR, '=IF(COUNT(A2:B2)=2,A2-B2,"")',
                         "a - b", "a - b if a is not None and b is not None else None",
                         "IF(NOT ISBLANK([a]) && NOT ISBLANK([b]), [a] - [b])"),
    "margin": Equivalent(PAIR, '=IF(AND(COUNT(A2:B2)=2,A2<>0),(A2-B2)/A2,"")',
                          "100.0 * (a - b) / NULLIF(a, 0)",
                          "100 * (a - b) / a if a not in (None, 0) and b is not None else None",
                          "IF(NOT ISBLANK([b]), DIVIDE([a] - [b], [a]))"),
    "roi": Equivalent(PAIR, '=IF(AND(COUNT(A2:B2)=2,B2<>0),(A2-B2)/B2,"")',
                       "100.0 * (a - b) / NULLIF(b, 0)",
                       "100 * (a - b) / b if a is not None and b not in (None, 0) else None",
                       "IF(NOT ISBLANK([a]), DIVIDE([a] - [b], [b]))"),
    "change": Equivalent(PAIR, '=IF(AND(COUNT(A2:B2)=2,B2<>0),(A2-B2)/B2,"")',
                          "100.0 * (a - b) / NULLIF(b, 0)",
                          "100 * (a - b) / b if a is not None and b not in (None, 0) else None",
                          "IF(NOT ISBLANK([a]), DIVIDE([a] - [b], [b]))"),
    "growth": Equivalent(
        "Aggregate included revenue into a Daily table with one row per observed date. "
        "Use columns day and total, sorted by day for Excel and Python. Start the Excel formula on "
        "the second observed date (totals in B2 and B3) and format the Excel and DAX ratios as percentages.",
        '=IF(B2=0,"",(B3-B2)/B2)',
        """WITH baselines AS (
    SELECT day, total, LAG(total) OVER (ORDER BY day) AS prior
    FROM Daily
)
SELECT day, 100.0 * (total - prior) / NULLIF(prior, 0) AS growth_pct
FROM baselines ORDER BY day;""",
        """growth = [None] if totals else []
growth.extend(100 * (current - prior) / prior if prior else None
              for prior, current in zip(totals, totals[1:]))""",
        """Daily Growth =
VAR CurrentDay = Daily[day]
VAR PriorDay =
    MAXX(FILTER(ALL(Daily), Daily[day] < CurrentDay), Daily[day])
VAR PriorTotal =
    LOOKUPVALUE(Daily[total], Daily[day], PriorDay)
RETURN DIVIDE(Daily[total] - PriorTotal, PriorTotal)""",
    ),
    "aov": Equivalent(
        "Create an Eligible table with revenue and an integer order_key. Assign the same key only "
        "to exactly matching order ID strings so tool collation and leading zeros do not affect the count. "
        "In Python, rows contains (Decimal revenue, order_key) pairs.",
        "=SUM(Eligible[revenue])/ROWS(UNIQUE(Eligible[order_key]))",
        "SELECT 1.0 * SUM(revenue) / NULLIF(COUNT(DISTINCT order_key), 0) FROM Eligible;",
        "sum(revenue for revenue, _ in rows) / len({key for _, key in rows})",
        "DIVIDE(SUM(Eligible[revenue]), DISTINCTCOUNT(Eligible[order_key]))",
    ),
    "rank": Equivalent(SINGLE + " In Python, current is the value at the current row.",
                       "=RANK.EQ([@value],Eligible[value],0)",
                       "RANK() OVER (ORDER BY value DESC)",
                       "1 + sum(value > current for value in values)",
                       "RANKX(ALL(Eligible), Eligible[value], Eligible[value], DESC, SKIP)"),
    "sum": Equivalent(SINGLE, "=SUM(Eligible[value])", "SELECT SUM(value) FROM Eligible;",
                      "sum(values)", "SUM(Eligible[value])"),
    "mean": Equivalent(SINGLE, "=AVERAGE(Eligible[value])", "SELECT AVG(value) FROM Eligible;",
                       "sum(values) / len(values)", "AVERAGE(Eligible[value])"),
    "median": Equivalent(SINGLE, "=MEDIAN(Eligible[value])",
                         "SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY value) FROM Eligible;",
                         "statistics.median(values)  # import statistics first", "MEDIAN(Eligible[value])"),
}

# Count distinct uses prepared integer keys for exact text matching across collations.
TEXT_KEYS = ("Use eligible nonblank source rows. For distinct count, assign the same integer value_key only to "
             "identical source text, preserving case, spaces and leading zeros.")
ORDERED = (SINGLE + " Sort by original source row ID, using row_id in SQL. Excel uses value in column B "
           "starting at B2. The order contains eligible observations only.")
GROUPED = ("Use a prepared Eligible table with the displayed category and inputs. Assign an identical category_key "
           "only to exactly matching category labels. Use value for the numeric measure or revenue and cost "
           "for paired financial inputs. In Python, groups maps keys to lists of eligible values or pairs. "
           "SQL percentage outputs use percentage points. Format Excel or DAX ratios as percentages where supplied.")

EQUIVALENTS.update({
    "count": Equivalent(TEXT_KEYS, "=ROWS(Eligible[value_key])", "SELECT COUNT(*) FROM Eligible;",
                        "len(values)", "COUNTROWS(Eligible)"),
    "distinct": Equivalent(TEXT_KEYS, "=ROWS(UNIQUE(Eligible[value_key]))",
                           "SELECT COUNT(DISTINCT value_key) FROM Eligible;",
                           "len(set(values))", "DISTINCTCOUNT(Eligible[value_key])"),
    "min": Equivalent(SINGLE, "=MIN(Eligible[value])", "SELECT MIN(value) FROM Eligible;",
                      "min(values)", "MIN(Eligible[value])"),
    "max": Equivalent(SINGLE, "=MAX(Eligible[value])", "SELECT MAX(value) FROM Eligible;",
                      "max(values)", "MAX(Eligible[value])"),
    "mode": Equivalent(SINGLE + " Return no result when every frequency is 1. Excel requires dynamic arrays.",
                       "=IFERROR(SORT(MODE.MULT(Eligible[value])),\"\")",
                       """WITH frequencies AS (
    SELECT value, COUNT(*) AS frequency FROM Eligible GROUP BY value
)
SELECT value, frequency FROM frequencies
WHERE frequency > 1 AND frequency = (SELECT MAX(frequency) FROM frequencies)
ORDER BY value;""",
                       """from collections import Counter
frequencies = Counter(values)
peak = max(frequencies.values())
modes = sorted(value for value, count in frequencies.items() if count == peak and peak > 1)""",
                       ""),
    "std": Equivalent(SINGLE, "=STDEV.P(Eligible[value])", "SELECT STDDEV_POP(value) FROM Eligible;",
                      "statistics.pstdev(values)  # import statistics first", "STDEV.P(Eligible[value])"),
    "variance": Equivalent(SINGLE, "=VAR.P(Eligible[value])", "SELECT VAR_POP(value) FROM Eligible;",
                           "statistics.pvariance(values)  # import statistics first", "VAR.P(Eligible[value])"),
    "range": Equivalent(SINGLE, "=MAX(Eligible[value])-MIN(Eligible[value])",
                        "SELECT MAX(value) - MIN(value) FROM Eligible;",
                        "max(values) - min(values)", "MAX(Eligible[value]) - MIN(Eligible[value])"),
    "loss": Equivalent(PAIR, '=IF(COUNT(A2:B2)=2,MAX(B2-A2,0),"")',
                       "CASE WHEN a IS NOT NULL AND b IS NOT NULL THEN GREATEST(b - a, 0) END",
                       "max(b - a, 0) if a is not None and b is not None else None",
                       "IF(NOT ISBLANK([a]) && NOT ISBLANK([b]), MAX([b] - [a], 0))"),
    "inventory_value": Equivalent(
        "Use the eligible same-row quantity and per-unit cost pairs. Python rows contains Decimal pairs.",
        "=SUMPRODUCT(Eligible[quantity],Eligible[unit_cost])",
        "SELECT SUM(quantity * unit_cost) FROM Eligible;",
        "sum(quantity * unit_cost for quantity, unit_cost in rows)",
        "SUMX(Eligible, Eligible[quantity] * Eligible[unit_cost])",
    ),
    "weighted": Equivalent(
        "Use the eligible same-row value and positive weight pairs. Python rows contains Decimal pairs.",
        "=SUMPRODUCT(Eligible[value],Eligible[weight])/SUM(Eligible[weight])",
        "SELECT SUM(value * weight) / NULLIF(SUM(weight), 0) FROM Eligible;",
        "sum(x * w for x, w in rows) / sum(w for _, w in rows)",
        "DIVIDE(SUMX(Eligible, Eligible[value] * Eligible[weight]), SUM(Eligible[weight]))",
    ),
    "running": Equivalent(ORDERED, "=SUM(B$2:B2)",
                          "SELECT row_id, SUM(value) OVER (ORDER BY row_id ROWS UNBOUNDED PRECEDING) FROM Eligible;",
                          "from itertools import accumulate\nlist(accumulate(values))",
                          "SUMX(FILTER(ALL(Eligible), Eligible[row_id] <= EARLIER(Eligible[row_id])), Eligible[value])"),
    "cumulative": Equivalent(
        ORDERED + " Use only a nonnegative series with a positive total. Format Excel and DAX ratios as percentages.",
        "=SUM(B$2:B2)/SUM(Eligible[value])",
        """SELECT row_id, 100 * SUM(value) OVER (ORDER BY row_id ROWS UNBOUNDED PRECEDING)
       / NULLIF(SUM(value) OVER (), 0) AS cumulative_pct FROM Eligible;""",
        "from itertools import accumulate\ntotal = sum(values)\n[100 * amount / total for amount in accumulate(values)]",
        """DIVIDE(
    SUMX(FILTER(ALL(Eligible), Eligible[row_id] <= EARLIER(Eligible[row_id])), Eligible[value]),
    SUMX(ALL(Eligible), Eligible[value])
)""",
    ),
})


GROUP_EQUIVALENTS = {
    "sum": ("SUM(value)", "sum(values)", "SUM(Eligible[value])"),
    "mean": ("AVG(value)", "sum(values) / len(values)", "AVERAGE(Eligible[value])"),
    "profit": ("SUM(revenue - cost)", "sum(a - b for a, b in values)",
               "SUMX(Eligible, Eligible[revenue] - Eligible[cost])"),
    "loss": ("SUM(GREATEST(cost - revenue, 0))", "sum(max(b - a, 0) for a, b in values)",
             "SUMX(Eligible, MAX(Eligible[cost] - Eligible[revenue], 0))"),
    "margin": ("100 * SUM(revenue - cost) / NULLIF(SUM(revenue), 0)",
               "100 * sum(a - b for a, b in values) / revenue if (revenue := sum(a for a, _ in values)) else None",
               "DIVIDE(SUMX(Eligible, Eligible[revenue] - Eligible[cost]), SUM(Eligible[revenue]))"),
}


def equivalent_for(key, *, group=None, grain="month", percentile=50, window=3):
    if group is not None:
        if key == "contribution":
            return Equivalent(GROUPED, "",
                              """WITH groups AS (
    SELECT category_key, SUM(value) AS total FROM Eligible GROUP BY category_key
)
SELECT category_key, 100 * total / NULLIF(SUM(total) OVER (), 0) AS contribution_pct
FROM groups;""",
                              """totals = {key: sum(values) for key, values in groups.items()}
total = sum(totals.values())
shares = {key: 100 * value / total for key, value in totals.items()} if total else {}""",
                              "DIVIDE(SUM(Eligible[value]), CALCULATE(SUM(Eligible[value]), ALL(Eligible[category_key])))")
        sql, python, dax = GROUP_EQUIVALENTS[key]
        return Equivalent(GROUPED, "", f"SELECT category_key, {sql} FROM Eligible GROUP BY category_key;",
                          f"{{key: {python} for key, values in groups.items()}}", dax)
    if key == "percentile":
        p = f"{percentile / 100:.2f}"
        return Equivalent(
            SINGLE + " Excel, PostgreSQL and DAX can use floating-point arithmetic.",
            f"=PERCENTILE.INC(Eligible[value],{p})",
            f"SELECT PERCENTILE_CONT({p}) WITHIN GROUP (ORDER BY value) FROM Eligible;",
            f"""ordered = sorted(values)
lower, remainder = divmod((len(ordered) - 1) * {percentile}, 100)
upper = min(lower + 1, len(ordered) - 1)
ordered[lower] + (ordered[upper] - ordered[lower]) * remainder / 100""",
            f"PERCENTILE.INC(Eligible[value], {p})")
    if key == "moving":
        return Equivalent(
            ORDERED + " Copy the Excel formula down. SQL checks that the trailing frame contains a full window.",
            f'=IF(ROW()-ROW(B$2)+1<{window},"",AVERAGE(INDEX(B:B,ROW()-{window - 1}):B2))',
            f"""SELECT row_id, CASE WHEN COUNT(*) OVER w = {window} THEN AVG(value) OVER w END AS moving_average
FROM Eligible WINDOW w AS (ORDER BY row_id ROWS BETWEEN {window - 1} PRECEDING AND CURRENT ROW);""",
            f"""window = {window}
[sum(values[i + 1 - window:i + 1]) / window if i + 1 >= window else None
 for i in range(len(values))]""", "")
    if key in {"growth_rate", "monthly", "mom", "yoy", "period"}:
        return calendar_equivalent(key, grain)
    return EQUIVALENTS[key]


def calendar_equivalent(key, grain):
    interval = "1 year" if key == "yoy" or (key == "period" and grain == "year") else "1 month"
    absolute = key == "period"
    setup = ("Build a Periods table with one row per observed period and the sum of eligible values. Use period "
             "as an actual date at the start of the period and total as the summed value. For Python, totals maps "
             "observed periods to Decimal totals. Use baseline_by_period from the baseline-period rule in the "
             "formula description. Missing periods have no stored total.")
    python_result = ("total - prior if prior is not None else None" if absolute else
                     "100 * (total - prior) / prior if prior else None")
    python = (f"results = {{period: {python_result}\n"
              "           for period, total in sorted(totals.items())\n"
              "           for prior in [totals.get(baseline_by_period[period])]}")
    if key in {"growth_rate", "monthly"}:
        setup += (" Sort by period and place totals in column B for Excel. Start the calculation on the second "
                  "observed period in row 3. Format Excel ratios as percentages.")
        base = EQUIVALENTS["growth"]
        query = base.sql.replace("Daily", "Periods").replace("day", "period")
        return Equivalent(setup, base.excel, query, python, "")
    sql_result = ("cur.total - prev.total" if absolute else
                  "100 * (cur.total - prev.total) / NULLIF(prev.total, 0)")
    query = f"""SELECT cur.period, {sql_result} AS comparison
FROM Periods cur LEFT JOIN Periods prev
    ON prev.period = cur.period - INTERVAL '{interval}'
ORDER BY cur.period;"""
    return Equivalent(setup, "", query, python, "")


def mapped_aggregate(key, technology, column):
    """Render simple aggregate references over an eligible table with its original header."""
    operations = {
        "sum": ("SUM", "SUM", "sum", "SUM", "Sum", "SUM"),
        "mean": ("AVERAGE", "AVG", "mean", "AVERAGE", "Average", "AVG"),
        "min": ("MIN", "MIN", "min", "MIN", "Min", "MIN"),
        "max": ("MAX", "MAX", "max", "MAX", "Max", "MAX"),
        "median": ("MEDIAN", None, "median", "MEDIAN", "Median", "MEDIAN"),
        "std": ("STDEV.P", "STDDEV_POP", "pstdev", "STDEV.P", None, "STDEVP"),
        "variance": ("VAR.P", "VAR_POP", "pvariance", "VAR.P", None, "VARP"),
    }.get(key)
    technologies = ("Excel", "SQL", "Python", "Power BI / DAX", "Power Query", "Tableau")
    if not operations or technology not in technologies:
        return None
    operation = operations[technologies.index(technology)]
    if not operation or any(ord(char) < 32 for char in column):
        return None
    if technology == "SQL":
        field = column.replace('"', '""')
        return "sql", f'SELECT {operation}("{field}") FROM "Eligible";'
    if technology == "Python":
        values = f"eligible[{column!r}]"
        if operation in {"sum", "min", "max"}:
            return "python", f"{operation}({values})"
        return "python", f"import statistics\nstatistics.{operation}({values})"
    if technology == "Power Query":
        field = column.replace("#", "#(#)").replace('"', '""')
        return None, f'List.{operation}(Table.Column(Eligible, "{field}"))'
    if technology == "Excel":
        field = "".join("'" + char if char in "[]#'@" else char for char in column)
        return None, f"={operation}(Eligible[{field}])"
    if "]" in column:
        return None
    field = f"Eligible[{column}]" if technology == "Power BI / DAX" else f"[{column}]"
    return None, f"{operation}({field})"


def downloadable_references(key, columns, roles, group, grain, settings):
    """Package only the existing reviewed syntax, preserving its prepared-input contract."""
    import ast

    if key == "custom" or not columns or None in columns:
        return {}
    equivalent = equivalent_for(key, group=group, grain=grain, **settings)
    bindings = ", ".join(f"{role} = {column!r}" for role, column in zip(roles, columns, strict=True))
    references = {}
    for technology, marker, snippet in (("SQL", "--", equivalent.sql), ("Python", "#", equivalent.python)):
        mapped = mapped_aggregate(key, technology, columns[0]) if not group and len(columns) == 1 else None
        if mapped:
            snippet = mapped[1]
            setup = ("Prepare eligible numeric rows in the quoted PostgreSQL table Eligible using the mapped header."
                     if technology == "SQL" else
                     "Provide eligible as a mapping from exact column headers to eligible Decimal sequences.")
        else:
            setup = equivalent.setup
        if not snippet:
            continue
        if technology == "SQL" and not snippet.lstrip().upper().startswith(("SELECT ", "WITH ")):
            snippet = f"SELECT {snippet} AS result FROM Eligible;"
        if technology == "Python" and "statistics." in snippet and not snippet.startswith("import statistics"):
            snippet = "import statistics\n\n" + snippet
        if technology == "Python":
            try:
                ast.parse(snippet)
            except SyntaxError:
                continue
        notes = ("MetricVerity AI prepared-input reference", bindings, setup,
                 "Supply the captured eligible inputs. MetricVerity uses its shared analytical engine.")
        header = "\n".join(f"{marker} {line}" for note in notes for line in note.splitlines())
        references[technology] = f"{header}\n\n{snippet.rstrip()}\n"
    return references
