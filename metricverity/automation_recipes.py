"""Portable recipes that replay through the existing analytical engines."""

from dataclasses import asdict, dataclass
from decimal import Decimal
from math import isfinite
from uuid import uuid4

from metricverity.analytics import AGGREGATIONS, KPI_OPERATIONS, SUPPORTED, Recipe, compatible, evaluate
from metricverity.analytics_charts import Style, build_chart, histogram
from metricverity.calculated_columns import Calculation
from metricverity.formula_library import ENGINE_TEMPLATES, GROUP_KEYS
from metricverity.formulas import calculate
from metricverity.ingestion import MAX_RECORDS

MAX_COMPONENTS = 12


@dataclass(frozen=True, eq=False)
class Component:
    uid: str
    result: object
    context: tuple
    kind: str = "KPI"
    style: Style = Style()


@dataclass(frozen=True)
class Dashboard:
    name: str = "Dashboard"
    layout: str = "Two Columns"
    filters: tuple = ()
    components: tuple = ()


def result_payload(component, result):
    payload = {
        "name": component.style.title or result.recipe.name,
        "operation": AGGREGATIONS.get(result.recipe.operation, result.recipe.operation),
        "exact_result": result.value, "result_unit": " " + result.unit,
        "chart_type": component.kind, "has_visualization": component.kind not in {"KPI", "Data Table"},
        "recipe": asdict(result.recipe), "style": asdict(component.style),
        "observations": result.points, "contributors": result.contributors,
        "exclusions": result.exclusions.to_dict(), "method": result.method,
    }
    if component.kind == "Histogram":
        labels, counts = histogram([point[1] for point in result.points], component.style.bins)
        payload["histogram"] = list(zip(labels, counts))
    return payload


def check_filters(value, columns):
    if (not isinstance(value, (list, tuple)) or len(value) > 1 or
            any(not isinstance(pair, (list, tuple)) or len(pair) != 2 or
                not isinstance(pair[0], str) or pair[0] not in columns or
                not isinstance(pair[1], str) for pair in value)):
        raise ValueError("A saved filter refers to an unavailable field.")
    return tuple(map(tuple, value))


def component_spec(component):
    return {"recipe": asdict(component.result.recipe), "kind": component.kind, "style": asdict(component.style)}


def check_component(saved, columns):
    if not isinstance(saved, dict) or saved.keys() != {"recipe", "kind", "style"}:
        raise ValueError("Invalid saved analytical component.")
    candidate = saved["recipe"]
    if not isinstance(candidate, dict) or candidate.keys() != Recipe.__dataclass_fields__.keys():
        raise ValueError("Invalid saved analytical recipe.")
    recipe = Recipe(**{**candidate, "filters": check_filters(candidate["filters"], columns)})
    kind = saved["kind"]
    allowed = KPI_OPERATIONS if kind == "KPI" else (*AGGREGATIONS, "observations", "paired")
    if (kind not in (*SUPPORTED, "KPI") or recipe.operation not in allowed or
            not isinstance(recipe.name, str) or not 1 <= len(recipe.name) <= 120 or
            any(not isinstance(candidate[key], str) or (candidate[key] and candidate[key] not in columns)
                for key in ("measure", "dimension", "group", "size")) or not recipe.measure or
            type(recipe.temporal) is not bool or type(recipe.geographical) is not bool or
            type(recipe.percentile) is not int or not 0 <= recipe.percentile <= 100):
        raise ValueError("The saved recipe is incompatible with the selected version.")
    style = Style.from_saved(kind, saved["style"])
    defaults = Style()
    if any(type(getattr(style, key)) is not type(value) for key, value in asdict(defaults).items()
           if value is not None) or (style.reference is not None and
           (type(style.reference) not in (int, float) or not isfinite(style.reference))):
        raise ValueError("Invalid saved chart presentation.")
    if (not 1 <= style.bins <= 100 or not 0 <= style.precision <= 12 or not 200 <= style.height <= 1000
            or any(len(value) > 500 for value in asdict(style).values() if isinstance(value, str))):
        raise ValueError("Saved chart presentation exceeds its limits.")
    return recipe, kind, style


def replay_component(saved, inputs, context, filters=()):
    recipe, kind, style = check_component(saved, inputs.frame.columns)
    result = evaluate(inputs, recipe)
    filtered = evaluate(inputs, recipe, filters) if filters else result
    if kind == "KPI":
        if not isinstance(filtered.value, Decimal):
            raise ValueError("The saved KPI has no usable scalar result.")
    else:
        if not filtered.points or not compatible(kind, filtered, inputs):
            raise ValueError("The saved chart has no compatible observations for its fields and filters.")
        build_chart(kind, filtered, style)
    return Component(uuid4().hex, result, context, kind, style), filtered


def dashboard_spec(dashboard):
    return {"name": dashboard.name, "layout": dashboard.layout, "filters": dashboard.filters,
            "components": [component_spec(item) for item in dashboard.components]}


def check_dashboard(data, columns, *, empty=True):
    if (not isinstance(data, dict) or data.keys() != {"layout", "name", "components", "filters"}
            or data["layout"] not in ("Two Columns", "Single Column")
            or not isinstance(data["name"], str) or not 1 <= len(data["name"]) <= 120
            or not isinstance(data["components"], list) or not (0 if empty else 1) <= len(data["components"]) <= MAX_COMPONENTS):
        raise ValueError("Invalid saved dashboard layout or component count.")
    filters = check_filters(data["filters"], columns)
    for saved in data["components"]:
        check_component(saved, columns)
    return filters


def replay_dashboard(data, inputs, context, *, empty=True, check_filtered=False):
    filters = check_dashboard(data, inputs.frame.columns, empty=empty)
    components = tuple(replay_component(saved, inputs, context, filters if check_filtered else ())[0] for saved in data["components"])
    return Dashboard(data["name"], data["layout"], filters, components)


def check_analytics(data, columns):
    if (not isinstance(data, dict) or data.keys() != {"slots", "dashboard"}
            or not isinstance(data["slots"], dict) or not data["slots"].keys() <= {"kpi", "visualization"}):
        raise ValueError("Invalid saved analytics configuration.")
    for slot, saved in data["slots"].items():
        _, kind, _ = check_component(saved, columns)
        if (slot == "kpi") != (kind == "KPI"):
            raise ValueError("Saved analytical result has an incompatible type.")
    if data["dashboard"] is not None:
        check_dashboard(data["dashboard"], columns)


def analytics_spec(state, version, *, current=None):
    def eligible(component):
        return (component.context[1] == version and
                (current is None or component.context == current))

    slots = {slot: component_spec(item) for slot, item in state.get("analytics-results", {}).items() if eligible(item)}
    dashboard = state.get("analytics-dashboard")
    return {"slots": slots, "dashboard": dashboard_spec(dashboard)
            if dashboard and all(map(eligible, dashboard.components)) else None}


def calculation_spec(key, version, columns, group, grain, settings, expression):
    return {"key": key, "version": version, "columns": list(columns), "group": group, "grain": grain,
            "window": settings.get("window", 3), "percentile": settings.get("percentile", 50),
            "expression": expression if key == "custom" else ""}


def check_calculation(data, columns):
    if not isinstance(data, dict) or data.keys() != {
            "key", "version", "columns", "group", "grain", "window", "percentile", "expression",
    }:
        raise ValueError("Invalid saved calculation configuration.")
    key, fields, group = data["key"], data["columns"], data["group"]
    if (not isinstance(key, str) or key not in (*ENGINE_TEMPLATES, "custom")
            or not isinstance(fields, (list, tuple)) or not 1 <= len(fields) <= 12
            or any(not isinstance(col, str) or col not in columns for col in fields)
            or (group is not None and (not isinstance(group, str) or group not in columns or key not in GROUP_KEYS))
            or data["version"] not in ("Original", "Cleaned") or data["grain"] not in ("month", "year")
            or type(data["window"]) is not int or not 2 <= data["window"] <= MAX_RECORDS
            or type(data["percentile"]) is not int or not 0 <= data["percentile"] <= 100
            or not isinstance(data["expression"], str) or len(data["expression"]) > 4096
            or (key != "custom" and (data["expression"] or len(fields) != len(ENGINE_TEMPLATES[key].roles)))):
        raise ValueError("The saved calculation has incompatible fields or settings.")
    if key == "custom":
        Calculation(key, tuple(fields), data["expression"]).bindings


def replay_calculation(data, inputs):
    check_calculation(data, inputs.frame.columns)
    key, columns = data["key"], tuple(data["columns"])
    if key == "custom":
        return Calculation(key, columns, data["expression"]).evaluate(inputs.frame)
    return calculate(key, inputs, columns, group=data["group"], grain=data["grain"],
                     window=data["window"], percentile=data["percentile"])
