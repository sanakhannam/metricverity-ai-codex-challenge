"""Formula definitions and user-facing calculation conventions."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Template:
    name: str
    roles: tuple[str, ...]
    expression: str
    explanation: str
    business: bool = False
    denominator: int | None = None
    percent: bool = False


NUMERIC = ("Numeric value",)
TEXT = ("Source column",)
DATED = ("Numeric value", "Transaction date")
PAIRED = ("Revenue", "Cost")

LIBRARY = {
    "Basic analysis": {
        "sum": Template("Sum", NUMERIC, "Σ eligible values", "Measure the total for a numeric column."),
        "count": Template("Count", TEXT, "Count of nonblank values", "Count populated records in a selected column."),
        "distinct": Template("Distinct count", TEXT, "Count of distinct nonblank values",
                             "Measure how many different values appear. Case, spelling and spacing are significant."),
        "mean": Template("Arithmetic mean", NUMERIC, "Σ eligible values ÷ Count",
                         "Compare typical amounts. Each usable record has equal weight."),
        "min": Template("Minimum", NUMERIC, "Smallest eligible value", "Find the lowest observed amount."),
        "max": Template("Maximum", NUMERIC, "Largest eligible value", "Find the highest observed amount."),
    },
    "Statistics": {
        "median": Template("Median", NUMERIC, "Middle sorted value, or mean of the two middle values",
                           "Find the center of the observed distribution."),
        "mode": Template("Mode", NUMERIC, "Values with the highest observed frequency",
                         "Identify repeated numeric values. All ties are returned. A column without repeats has no mode."),
        "std": Template("Standard deviation", NUMERIC, "√(Σ(x − μ)² ÷ N)",
                        "Measure spread in source units using the population convention (N)."),
        "variance": Template("Variance", NUMERIC, "Σ(x − μ)² ÷ N",
                             "Measure population spread in squared source units. A single value has zero variance."),
        "percentile": Template("Percentile", NUMERIC, "Linear interpolation at (N − 1) × percentile ÷ 100",
                               "Find a threshold in the distribution. 0 and 100 return the minimum and maximum."),
        "correlation": Template("Pearson correlation", ("Numeric X", "Numeric Y"),
                                "Σ((x − x̄)(y − ȳ)) ÷ √(Σ(x − x̄)² × Σ(y − ȳ)²)",
                                "Measure linear association across paired records. Correlation does not establish causation."),
        "slope": Template("Linear regression slope", ("Numeric X", "Numeric Y"),
                          "Σ((x − x̄)(y − ȳ)) ÷ Σ(x − x̄)²",
                          "Fit an ordinary least squares line with an intercept. The slope measures change in Y per unit of X."),
        "range": Template("Range", NUMERIC, "Maximum − Minimum", "Measure the distance between the observed extremes."),
    },
    "Finance and business": {
        "profit": Template("Profit", PAIRED, "Revenue − Cost",
                           "Find signed profit for each paired row. Amounts must share a currency or unit.", True),
        "margin": Template("Profit margin", PAIRED, "100 × (Revenue − Cost) ÷ Revenue",
                           "Measure profit per unit of revenue. For a category, divide its total paired profit "
                           "by its total paired revenue.", True, 0, True),
        "roi": Template("ROI (return on cost)", PAIRED, "100 × (Revenue − Cost) ÷ Cost",
                        "Measure the return when cost is the full investment and revenue is the gross return.",
                        True, 1, True),
        "loss": Template("Loss", PAIRED, "Maximum(Cost − Revenue, 0)",
                         "Measure the positive magnitude of a loss for each paired row. Break-even and profitable rows "
                         "contribute zero to loss.", True),
        "change": Template("Percentage change", ("Current value", "Prior value"),
                           "100 × (Current value − Prior value) ÷ Prior value",
                           "Compare like-for-like values on the same row. The prior value is a signed baseline.",
                           denominator=1, percent=True),
        "contribution": Template("Percentage contribution", NUMERIC, "100 × Category total ÷ Total",
                                 "Measure each category’s share of the signed total across eligible categories. "
                                 "A zero total makes the percentages undefined.", percent=True),
        "inventory_value": Template("Inventory value", ("Quantity", "Unit cost"), "Σ(Quantity × Unit cost)",
                                     "Value the inventory using stock quantities and per-unit cost on the same row. "
                                     "Use consistent quantity units and a single currency."),
        "aov": Template("Average order value", ("Revenue", "Transaction ID"),
                        "Σ eligible revenue ÷ Count of distinct eligible order IDs",
                        "Measure revenue per order, including its line items. IDs match as exact text.", True),
    },
    "Advanced analysis": {
        "rank": Template("Ranking", NUMERIC, "1 + Count of eligible values strictly greater than the current value",
                         "Rank descending. Ties share a competition rank and the next rank skips their places."),
        "running": Template("Running total", NUMERIC, "Σ eligible values through the current source row",
                            "Track accumulation in original source order. Skip missing or invalid values."),
        "moving": Template("Moving average", NUMERIC, "Σ values in the trailing full window ÷ Window size",
                           "Smooth fluctuations in source order. The window spans eligible observations and requires "
                           "the selected number of observations before producing a value."),
        "weighted": Template("Weighted average", ("Numeric value", "Weight"), "Σ(Value × Weight) ÷ Σ Weight",
                             "Assign more influence to larger weights. Weights must be positive and usable on the "
                             "same row. Zero, negative and invalid weights are excluded."),
        "cumulative": Template("Cumulative percentage", NUMERIC, "100 × Running total ÷ Total",
                               "Track the share accumulated in source order. Values must be nonnegative "
                               "and their total must be positive.", percent=True),
    },
    "Date and Time Analysis": {
        "growth_rate": Template("Growth rate", DATED, "100 × (Daily total − Prior observed daily total) ÷ Prior total",
                                "Compare a selected measure on consecutive observed dates.", percent=True),
        "growth": Template("Daily revenue growth", ("Revenue", "Transaction date"),
                           "100 × (Daily revenue − Prior observed daily revenue) ÷ Prior observed daily revenue",
                           "Compare revenue totals for consecutive observed dates with usable paired inputs.",
                           True, percent=True),
        "monthly": Template("Monthly growth", DATED, "100 × (Monthly total − Prior observed monthly total) ÷ Prior total",
                            "Compare observed monthly totals. Gaps can span multiple calendar months.", percent=True),
        "mom": Template("Month-over-month growth", DATED, "100 × (Monthly total − Previous calendar month total) ÷ Prior total",
                        "Compare against the immediately preceding calendar month. Missing months leave a gap.", percent=True),
        "yoy": Template("Year-over-year growth", DATED, "100 × (Monthly total − Same month last year total) ÷ Prior total",
                        "Compare the same calendar month in the previous year. Missing matches leave a gap.", percent=True),
        "period": Template("Period-over-period comparison", DATED, "Period total − Previous calendar period total",
                           "Compare consecutive calendar months or years using absolute change in source units."),
    },
}

TEMPLATES = {key: template for category in LIBRARY.values() for key, template in category.items()}
INVENTORY_ITEM = Template("Inventory value per item", ("Quantity", "Unit cost"), "Quantity × Unit cost",
                          "Multiply stock on hand by its per-unit cost on the same source row.")
ENGINE_TEMPLATES = {**TEMPLATES, "inventory_item": INVENTORY_ITEM}
PERIOD_KEYS = frozenset(LIBRARY["Date and Time Analysis"])
GROUP_KEYS = {"sum", "mean", "profit", "loss", "margin", "contribution"}
SCALAR_KEYS = {"count", "distinct", "sum", "mean", "min", "max", "median", "aov", "std", "variance",
               "percentile", "range", "weighted", "inventory_value", "correlation", "slope"}
DISTRIBUTIONS = {"median", "mode", "std", "variance", "percentile", "range"}
