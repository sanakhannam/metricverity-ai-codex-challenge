"""Revision-bound analysis recipes and evidence for Workspace 6."""

from collections import defaultdict
from dataclasses import dataclass

import pandas as pd

from metricverity.formulas import FormulaInputs, calculate
from metricverity.formula_library import SCALAR_KEYS, TEMPLATES
from metricverity.objectives import normalized
from metricverity.overview import plot_values

AGGREGATIONS = {
    "sum": "SUM", "mean": "AVERAGE", "count": "COUNT", "distinct": "DISTINCT COUNT",
    "median": "MEDIAN", "min": "MIN", "max": "MAX",
}
KPI_OPERATIONS = tuple(key for key in TEMPLATES if key in SCALAR_KEYS)
CATALOGUE = {
    "Comparison": ("Bar", "Column", "Grouped Bar", "Grouped Column", "Stacked Bar", "Stacked Column",
                   "100% Stacked", "Lollipop"),
    "Trend": ("Line", "Multi-line", "Area", "Stacked Area", "Time Series", "Moving Average", "Forecast"),
    "Distribution": ("Histogram", "Box Plot", "Violin Plot", "Density Plot", "Frequency Distribution"),
    "Relationship": ("Scatter Plot", "Bubble Chart", "Correlation Heatmap", "Regression"),
    "Composition": ("Pie", "Donut", "Treemap", "Sunburst"),
    "Performance": ("KPI Card", "Gauge", "Bullet Chart", "Target vs Actual"),
    "Geographical": ("Point Map", "Choropleth", "Bubble Map", "Geographical Heat Map", "Dot-density Map",
                     "Flow Map", "Cluster Map", "Hexbin Map", "3D Map", "Cartogram",
                     "Custom Boundary Map", "Multilayer Map", "Animated Map"),
    "Advanced": ("Waterfall", "Funnel", "Pareto", "Sankey", "Radar", "Gantt"),
    "Tabular": ("Data Table", "Pivot Table", "Matrix", "Conditional-formatting Table"),
}
GROUPED = ("Grouped Bar", "Grouped Column", "Stacked Bar", "Stacked Column", "Multi-line", "Stacked Area")
TEMPORAL = ("Line", "Area", "Time Series", "Multi-line", "Stacked Area")
DISTRIBUTION = ("Histogram", "Box Plot", "Violin Plot")
SHARE = ("Pie", "Donut")
SUPPORTED = ("Bar", "Column", *GROUPED, "Line", "Area", "Time Series", *DISTRIBUTION,
             "Scatter Plot", "Bubble Chart", *SHARE, "Point Map", "Data Table")


def coordinates(inputs, axis):
    aliases = {"latitude": {"latitude", "lat"}, "longitude": {"longitude", "lon", "lng"}}[axis]
    return [column for column in inputs.numeric_columns()
            if normalized(column) in aliases or inputs.mapping.get(axis.title()) == column]


@dataclass(frozen=True)
class Recipe:
    name: str
    operation: str
    measure: str
    dimension: str = ""
    group: str = ""
    size: str = ""
    filters: tuple = ()
    percentile: int = 50
    temporal: bool = False
    geographical: bool = False

    @property
    def columns(self):
        return tuple(column for column in (self.measure, self.dimension, self.group, self.size) if column)


@dataclass(frozen=True)
class Result:
    recipe: Recipe
    evidence: pd.DataFrame
    points: tuple = ()
    value: object = None

    @property
    def contributors(self):
        return int(self.evidence["Analysis status"].eq("Included").sum())

    @property
    def exclusions(self):
        return self.evidence.loc[self.evidence["Analysis status"].ne("Included"), "Analysis status"].value_counts()

    @property
    def method(self):
        if self.recipe.operation == "paired":
            return "Paired numerical observations on the same source row"
        if self.recipe.operation == "observations":
            return "Eligible numerical observations in source row order"
        return TEMPLATES[self.recipe.operation].expression

    @property
    def unit(self):
        key = self.recipe.operation
        if key in {"count", "distinct"}:
            return "records" if key == "count" else "distinct values"
        if key == "aov":
            return "source units per order"
        if key == "variance":
            return "squared source units"
        if key == "correlation":
            return "unitless"
        if key == "slope":
            return "Y units per X unit"
        return "source units"


def revision_scan(reader, recipe, conditions=()):
    """Use the same analytical recipe on a revision-backed input cursor."""
    from metricverity.disk_analysis import AnalysisScan

    return AnalysisScan(reader, recipe, tuple(conditions))


def evaluate(inputs, recipe, dashboard_filter=()):
    """Preserve source rows through selection, profiling and shared calculations."""
    frame = inputs.frame
    filters = (*recipe.filters, *dashboard_filter)
    selected = pd.Series(True, index=frame.index)
    for column, value in filters:
        if column not in frame:
            raise ValueError("The filter field is unavailable for this component.")
        selected &= frame[column].eq(value)
    columns = tuple(dict.fromkeys(recipe.columns + tuple(column for column, _ in filters)))
    if not all(column in frame for column in columns):
        raise ValueError("A required field is unavailable in the active dataset.")
    evidence = frame.loc[:, columns].copy()
    evidence.columns = [f"Input · {column}" for column in columns]
    status = pd.Series("Filtered out", index=frame.index, dtype="str")
    detail = pd.Series("", index=frame.index, dtype="str")
    view = FormulaInputs(frame.loc[selected], inputs.mapping)
    operation = recipe.operation
    if operation in KPI_OPERATIONS and (not recipe.dimension or operation not in AGGREGATIONS):
        result = calculate(operation, view, recipe.columns, percentile=recipe.percentile)
        if result.summary is None:
            raise ValueError(result.issue or "There is no usable scalar result.")
        status.loc[selected] = result.statuses
        evidence["Analysis status"] = status
        return Result(recipe, evidence, value=result.summary)

    if operation in {"observations", "paired"}:
        role_columns = [(recipe.measure, "Numeric value")]
        if operation == "paired":
            role_columns.append((recipe.dimension, "Numeric X"))
        if recipe.size:
            role_columns.append((recipe.size, "Numeric value"))
    else:
        role = TEMPLATES[operation].roles[0]
        role_columns = [(recipe.measure, role), (recipe.dimension, "Transaction date" if recipe.temporal else "Category")]
        if recipe.group:
            role_columns.append((recipe.group, "Category"))
    parsed = [view.parsed(column, role) for column, role in role_columns]
    points = []
    buckets = defaultdict(list)
    for row in view.frame.index:
        values = [column[row][0] for column in parsed]
        reasons = [f"{name}: {column[row][1]}" for (name, _), column in zip(role_columns, parsed)
                   if column[row][0] is None]
        if recipe.size and values[-1] is not None and values[-1] < 0:
            reasons.append("Size must be nonnegative")
        if recipe.geographical and not reasons and not (-90 <= values[0] <= 90 and -180 <= values[1] <= 180):
            reasons.append("Coordinates out of range")
        if reasons:
            status.at[row] = "; ".join(reasons)
            continue
        status.at[row] = "Included"
        if operation == "observations":
            points.append((row, values[0], "", None))
        elif operation == "paired":
            points.append((values[1], values[0], "", values[2] if recipe.size else None))
        else:
            key = (values[1], values[2] if recipe.group else "")
            buckets[key].append(row)
            detail.at[row] = " / ".join(value for value in key if value)
    for (dimension, group), rows in sorted(buckets.items()):
        group_inputs = FormulaInputs(view.frame.loc[rows, [recipe.measure]], inputs.mapping)
        value = calculate(operation, group_inputs, (recipe.measure,)).summary
        points.append((dimension, value, group, None))
    if not points:
        raise ValueError("No source records have usable inputs within the selected filters.")
    evidence["Analysis status"] = status
    if buckets:
        evidence["Group key"] = detail
    return Result(recipe, evidence, tuple(points))


def compatible(kind, result, inputs):
    recipe = result.recipe
    if kind == "Data Table":
        return True
    if kind in DISTRIBUTION:
        return recipe.operation == "observations"
    if kind in {"Scatter Plot", "Bubble Chart", "Point Map"}:
        if recipe.operation != "paired":
            return False
        if kind == "Bubble Chart":
            return bool(recipe.size) and any(size > 0 for _, _, _, size in result.points)
        if kind == "Point Map":
            return (recipe.dimension in coordinates(inputs, "longitude")
                    and recipe.measure in coordinates(inputs, "latitude")
                    and all(-180 <= x <= 180 and -90 <= y <= 90 for x, y, _, _ in result.points))
        return True
    if recipe.operation not in AGGREGATIONS or not recipe.dimension:
        return False
    if kind in TEMPORAL and not recipe.temporal:
        dates = inputs.parsed(recipe.dimension, "Transaction date")
        if any(dates[row][0] != inputs.frame.at[row, recipe.dimension]
               for row in result.evidence.index[result.evidence["Analysis status"].eq("Included")]):
            return False
    if kind in SHARE:
        return (not recipe.group and recipe.operation in {"sum", "count"}
                and all(y >= 0 for _, y, _, _ in result.points) and any(y > 0 for _, y, _, _ in result.points))
    if kind in GROUPED:
        return bool(recipe.group) and (not kind.startswith("Stacked") or recipe.operation in {"sum", "count"})
    return kind in {"Bar", "Column", *TEMPORAL} and not recipe.group


def chart_numbers(values):
    rendered = plot_values(dict(enumerate(values)))
    if rendered is None:
        raise ValueError("The chart cannot preserve these values at plotting precision. Use Data Table for exact values.")
    return rendered
