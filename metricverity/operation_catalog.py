"""Technology catalogue over the shared formula registry.

Category labels describe the selected tool's workflow. Template keys dispatch to
MetricVerity's constrained engine, independently of the selected reference syntax.
"""

from metricverity.excel_text import PARAMETERS as EXCEL_TEXT_PARAMETERS
from metricverity.formula_library import LIBRARY, TEMPLATES
from metricverity.excel_analytics import EXCEL_OPERATIONS
from metricverity.excel_calendar import PARAMETERS as EXCEL_CALENDAR_PARAMETERS, TEXT_FORMAT
from metricverity.excel_logic import OPERATIONS as EXCEL_LOGIC_OPERATIONS
from metricverity.excel_math import ARGUMENTS as EXCEL_MATH_ARGUMENTS
from metricverity.requested_operation_inventory import INVENTORY
from metricverity.sql_presets import SQL_PRESETS


BUSINESS_RECIPES = "Business Calculation Recipes"
CATALOG = {
    technology: {
        "Custom Analytics": ("custom",),
        **dict.fromkeys(categories, ()),
        BUSINESS_RECIPES: tuple(key for recipes in LIBRARY.values() for key in recipes),
    }
    for technology, categories in INVENTORY.items()
}


# UI signatures over the shared integration execution modes.
SQL_JOINS = {
    label: mode for label, mode in zip(
        ("INNER JOIN", "LEFT JOIN", "RIGHT JOIN", "FULL OUTER JOIN", "CROSS JOIN", "SELF JOIN"),
        ("Inner join", "Left join", "Right join", "Full outer join", "Cross join", "Self join"),
        strict=True,
    )
}
CROSS_TABLE = {
    ("Excel", "Lookup and Reference"): {"XLOOKUP (exact, unique key)": "Lookup"},
    ("Excel", "Dynamic Arrays"): {"VSTACK (matching schemas)": "Append"},
    ("SQL", "Joins"): SQL_JOINS,
    ("SQL", "Set Operations"): {"UNION": "Union", "UNION ALL": "Append", "INTERSECT": "Intersect", "EXCEPT": "Except"},
    ("Python", "Integration"): {"merge(how='inner')": "Inner join", "merge(how='left')": "Left join",
                                "merge(how='right')": "Right join", "merge(how='outer')": "Full outer join",
                                "merge(how='cross')": "Cross join", "concat(axis=0)": "Append"},
    ("Power Query", "Integration"): {"Table.Join (Inner)": "Inner join", "Table.Join (LeftOuter)": "Left join",
                                    "Table.Join (RightOuter)": "Right join", "Table.Join (FullOuter)": "Full outer join",
                                    "Table.Combine (matching schemas)": "Append"},
    ("Power BI / DAX", "Relationship Functions"): {"LOOKUPVALUE (exact, unique key)": "Lookup"},
    ("Tableau", "Data Integration"): {"Inner Join": "Inner join", "Left Join": "Left join",
                                     "Right Join": "Right join", "Full Outer Join": "Full outer join", "Union": "Append"},
    ("PySpark", "Integration"): {"join(how='inner')": "Inner join", "join(how='left')": "Left join",
                                 "join(how='right')": "Right join", "join(how='full')": "Full outer join",
                                 "unionByName (matching schemas)": "Append"},
}


for (technology, category), operations in tuple(CROSS_TABLE.items()):
    if technology == "Power Query":
        CROSS_TABLE["Power BI / Power Query", category] = operations
# Native names for the shared revision-scoped aggregate and query controls.
NAMED_OPERATIONS = {
    ("Excel", "Text Functions"): (*EXCEL_TEXT_PARAMETERS, TEXT_FORMAT),
    ("Excel", "Date and Time"): tuple(EXCEL_CALENDAR_PARAMETERS),
    ("Excel", "Logical Functions"): EXCEL_LOGIC_OPERATIONS,
    ("Excel", "Mathematical Functions"): ("SUM", *EXCEL_MATH_ARGUMENTS),
    ("Excel", "Counting Functions"): ("COUNT",),
    ("Excel", "Statistical Functions"): ("AVERAGE", "MIN", "MAX", "STDEV.S", "STDEV.P", "VAR.S", "VAR.P"),
    ("SQL", "Aggregation"): ("SUM", "AVG", "MIN", "MAX", "COUNT", "COUNT DISTINCT"),
    ("SQL", "Text Functions"): ("TRIM", "LTRIM", "RTRIM", "UPPER", "LOWER", "LENGTH"),
    ("Python", "Mathematical Operations"): ("sum",),
    ("Python", "Statistical Operations"): ("mean", "min", "max", "std", "var"),
    ("Power Query", "List Aggregation"): ("List.Sum", "List.Average", "List.Min", "List.Max", "List.StandardDeviation"),
    ("Power BI / DAX", "DAX Mathematical Functions"): ("SUM",),
    ("Power BI / DAX", "Statistical Functions"): ("AVERAGE", "MIN", "MAX", "STDEV.S", "STDEV.P"),
    ("Tableau", "Mathematical Functions"): ("SUM",),
    ("Tableau", "Statistical Functions"): ("AVG", "MIN", "MAX", "STDEV", "STDEVP", "VAR", "VARP"),
    ("Statistics", "Dispersion"): ("variance", "pvariance", "stdev", "pstdev"),
    ("Statistics", "Descriptive Statistics"): ("mean", "range", "min", "max", "sum"),
    ("PySpark", "Aggregation"): ("sum", "avg", "min", "max", "stddev_samp", "stddev_pop", "var_samp", "var_pop"),
}
for category, operations in SQL_PRESETS.items():
    key = "SQL", category
    NAMED_OPERATIONS[key] = (*NAMED_OPERATIONS.get(key, ()), *operations)
for category, operations in EXCEL_OPERATIONS.items():
    key = "Excel", category
    NAMED_OPERATIONS[key] = (*NAMED_OPERATIONS.get(key, ()), *operations)
NAMED_OPERATIONS["Power BI / Power Query", "List Aggregation"] = NAMED_OPERATIONS["Power Query", "List Aggregation"]


def sql_selector_options(category):
    """Return canonical SQL operations plus separately labelled MetricVerity recipes."""
    if category == BUSINESS_RECIPES:
        return {key: f"{TEMPLATES[key].name} · recipe" for key in CATALOG["SQL"][category]}
    return {label: label for label in INVENTORY["SQL"].get(category, ())}
