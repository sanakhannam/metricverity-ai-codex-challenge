"""Plot verified analytical results with presentation-only customization."""

from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from html import escape

import re

import pandas as pd
import plotly.graph_objects as go

from metricverity.analytics import AGGREGATIONS, DISTRIBUTION, SHARE, TEMPORAL, chart_numbers
from metricverity.preferences import DISPLAY
from metricverity.formatting import number


BAR_ANCHORS = {"Center": "middle", "Inside End": "end", "Inside Base": "start"}
POINT_POSITIONS = {"Above": "top center", "Below": "bottom center", "Left": "middle left",
                   "Right": "middle right", "Center": "middle center"}
PIE_POSITIONS = {"Center": "inside", "Outside End": "outside", "Best Fit": "auto"}


PALETTE = ("#21858A", "#C2513C", "#7762A3", "#B47A18", "#176B87", "#50843B", "#8E4669", "#516981")


def appearance_colour(style, scope, name, index):
    override = style.colours.get(scope, {}).get(name)
    if override:
        return override
    if scope == "category":
        return style.colours.get("measure", {}).get(style.measure_name, "") or (
            style.colour if index == 0 else PALETTE[index % len(PALETTE)])
    return style.colour if index == 0 else PALETTE[index % len(PALETTE)]


def validated_colours(colours):
    if (not isinstance(colours, dict) or colours.keys() - {"category", "series", "measure"}
            or any(not isinstance(group, dict) or len(group) > 10000 or any(
                not isinstance(name, str) or len(name) > 32767 or not isinstance(colour, str)
                or not re.fullmatch(r"#[0-9a-fA-F]{6}", colour) for name, colour in group.items()
            ) for group in colours.values())):
        raise ValueError("Invalid chart colour overrides.")
    return colours


def label_positions(kind):
    if kind in SHARE:
        return ("None", *PIE_POSITIONS)
    if kind in TEMPORAL or kind in {"Scatter Plot", "Bubble Chart", "Point Map"}:
        return ("None", *POINT_POSITIONS)
    if kind == "Histogram" or kind.endswith(("Bar", "Column")):
        outside = () if kind.startswith("Stacked") else ("Outside End",)
        return ("None", *BAR_ANCHORS, *outside)
    return ("None",)


def label_position(kind, selected):
    options = label_positions(kind)
    if selected in options:
        return selected
    if selected == "Outside End" and "Above" in options:
        return "Above"
    if selected == "Above" and "Outside End" in options:
        return "Outside End"
    return "Center" if "Center" in options else "None"


@dataclass(frozen=True)
class Style:
    colour: str = "#21858A"
    label_position: str = "None"
    legend: bool = True
    x_title: str = ""
    y_title: str = ""
    sort: bool = False
    precision: int = 2
    height: int = 340
    grid: bool = True
    reference: float | None = None
    bins: int = 10
    title: str = ""
    show_distribution_points: bool = False
    colours: dict = field(default_factory=dict)
    measure_name: str = ""

    @classmethod
    def from_saved(cls, kind, data):
        fields = dict(data)
        legacy_labels = fields.pop("labels", False)
        if "label_position" not in fields and legacy_labels:
            if kind in {"Box Plot", "Violin Plot"}:
                fields["show_distribution_points"] = True
            elif kind in SHARE:
                fields["label_position"] = "Best Fit"
            elif kind in TEMPORAL or kind in {"Scatter Plot", "Bubble Chart", "Point Map"}:
                fields["label_position"] = "Above"
            else:
                fields["label_position"] = "Inside End"
        fields["label_position"] = label_position(kind, fields.get("label_position", "None"))
        validated_colours(fields.get("colours", {}))
        return cls(**fields)


def bar_labels(position, text):
    if position == "None":
        return {"textposition": "none"}
    if position == "Outside End":
        return {"text": text, "textposition": "outside", "cliponaxis": False}
    return {"text": text, "textposition": "inside", "insidetextanchor": BAR_ANCHORS[position],
            "constraintext": "inside"}


def data_table(result):
    first = "Source row" if result.recipe.operation == "observations" else f"X · {result.recipe.dimension}"
    return pd.DataFrame([{"Source or group": x, "Value": str(y),
                          **({"Group": group} if result.recipe.group else {}),
                          **({"Size": str(size)} if result.recipe.size else {})}
                         for x, y, group, size in result.points]).rename(columns={"Source or group": first})


def histogram(values, bins):
    low, high = min(values), max(values)
    if low == high:
        return [number(low)], [len(values)]
    with localcontext() as ctx:
        ctx.prec = 220
        width = (high - low) / bins
        counts = [0] * bins
        for value in values:
            counts[min(int((value - low) * bins // (high - low)), bins - 1)] += 1
        labels = [f"{number(low + width * i)} to {number(low + width * (i + 1))} [{i + 1}]"
                  for i in range(bins)]
    return labels, counts


def build_chart(kind, result, style):
    precision = DISPLAY.get()["precision"] if style.precision == 2 else style.precision
    recipe = result.recipe
    style = Style(**{**style.__dict__, "measure_name": recipe.measure})
    if kind == "Data Table":
        return None
    chart = go.Figure()
    position = label_position(kind, style.label_position)
    show_labels = position != "None"
    all_x, all_y, _, _ = zip(*result.points)
    y_numbers = dict(zip(all_y, chart_numbers(all_y)))
    if kind in DISTRIBUTION:
        if kind == "Histogram":
            labels, counts = histogram(all_y, style.bins)
            chart.add_bar(x=labels, y=counts, marker_color=style.colour,
                          **bar_labels(position, counts))
            chart.update_xaxes(type="category")
        else:
            distribution = go.Box if kind == "Box Plot" else go.Violin
            chart.add_trace(distribution(y=[y_numbers[y] for y in all_y], name=escape(recipe.measure),
                                         marker_color=style.colour,
                                         points="all" if style.show_distribution_points else "outliers"))
    elif kind in SHARE:
        chart.add_pie(labels=[escape(x) for x in all_x], values=[y_numbers[y] for y in all_y],
                      customdata=[number(y, precision) for y in all_y],
                      hovertemplate="%{label}<br>%{customdata}<br>%{percent:.2%} of full result<extra></extra>",
                      marker=dict(colors=[appearance_colour(style, "category", name, index)
                                          for index, name in enumerate(all_x)]),
                      textinfo="label+percent" if show_labels else "none",
                      textposition=PIE_POSITIONS.get(position), automargin=True,
                      hole=0.48 if kind == "Donut" else 0, sort=style.sort)
    elif recipe.operation == "paired":
        x = chart_numbers(all_x)
        y = [y_numbers[value] for value in all_y]
        labels = [f"{number(left, precision)}, {number(right, precision)}"
                  for left, right in zip(all_x, all_y)]
        if kind == "Point Map":
            chart.add_scattergeo(lon=x, lat=y, text=labels, mode="markers+text" if show_labels else "markers",
                                 marker_color=style.colour, textposition=POINT_POSITIONS.get(position))
            chart.update_geos(fitbounds="locations", showland=True)
        else:
            marker = {"color": style.colour}
            if kind == "Bubble Chart":
                sizes = [point[3] for point in result.points]
                relative = chart_numbers(sizes)
                marker.update(size=relative, sizemode="area", sizeref=max(relative) / 400,
                              sizemin=0)
                labels = [f"{label} · Size {number(size, precision)}" for label, size in zip(labels, sizes)]
            chart.add_scatter(x=x, y=y, text=labels, mode="markers+text" if show_labels else "markers",
                              marker=marker, textposition=POINT_POSITIONS.get(position), cliponaxis=not show_labels,
                              hovertemplate="%{text}<extra></extra>")
    else:
        groups = sorted({point[2] for point in result.points})
        for index, group in enumerate(groups):
            points = [point for point in result.points if point[2] == group]
            if style.sort and kind not in TEMPORAL and len(groups) == 1:
                points.sort(key=lambda point: point[1], reverse=True)
            x = [escape(repr(point[0]) if point[0] != point[0].strip() else point[0]) for point in points]
            y = [y_numbers[point[1]] for point in points]
            labels = [number(point[1], precision) for point in points]
            colour = appearance_colour(style, "series" if group else "measure", group or recipe.measure, index)
            trace = dict(name=escape(group or recipe.measure), customdata=labels,
                         hovertemplate="%{customdata}<extra>%{fullData.name}</extra>")
            if kind in TEMPORAL:
                chart.add_scatter(x=x, y=y, mode="lines+markers+text" if show_labels else "lines+markers",
                                  text=labels if show_labels else None, textposition=POINT_POSITIONS.get(position),
                                  cliponaxis=not show_labels,
                                  line_color=colour, fill="tozeroy" if kind == "Area" else None,
                                  stackgroup="total" if kind == "Stacked Area" else None, **trace)
            else:
                horizontal = kind.endswith("Bar")
                category_axis = "y" if horizontal else "x"
                trace["hovertemplate"] = (f"{escape(recipe.dimension)}: %{{{category_axis}}}<br>"
                                          f"{escape(AGGREGATIONS[recipe.operation])} · {escape(recipe.measure)}: "
                                          "%{customdata}<extra>%{fullData.name}</extra>")
                marker = colour
                if not group:
                    marker = [appearance_colour(style, "category", point[0], position)
                              for position, point in enumerate(points)]
                chart.add_bar(x=y if horizontal else x, y=x if horizontal else y,
                              orientation="h" if horizontal else "v", marker_color=marker,
                              **bar_labels(position, labels), **trace)
        if kind in TEMPORAL:
            chart.update_xaxes(type="date")
        elif kind.endswith("Bar"):
            chart.update_yaxes(type="category", autorange="reversed")
        else:
            chart.update_xaxes(type="category")
        chart.update_layout(barmode="relative" if kind.startswith("Stacked") else "group")
    x_title, y_title = recipe.dimension, recipe.measure
    if kind in {"Histogram", "Box Plot", "Violin Plot"}:
        x_title, y_title = ((recipe.measure, "Records") if kind == "Histogram" else ("", recipe.measure))
    elif recipe.operation not in {"paired", "observations"}:
        y_title = f"{AGGREGATIONS[recipe.operation]} · {recipe.measure}"
        if kind.endswith("Bar"):
            x_title, y_title = y_title, x_title
    margin = dict(l=15, r=15, b=15, t=50)
    if position == "Outside End" and kind not in SHARE:
        # Allow space on both sides of zero for signed bar values.
        margin.update(l=48, r=48) if kind.endswith("Bar") else margin.update(t=64, b=32)
    chart.update_layout(title_text=escape(style.title or recipe.name), height=style.height,
                        margin=margin, showlegend=style.legend)
    if position == "Outside End" and kind not in SHARE:
        chart.update_xaxes(layer="below traces")
        chart.update_yaxes(layer="below traces")
    if kind in SHARE:
        chart.update_layout(legend={"itemclick": False, "itemdoubleclick": False})
    chart.update_xaxes(title_text=escape(style.x_title or x_title), showgrid=style.grid)
    chart.update_yaxes(title_text=escape(style.y_title or y_title), showgrid=style.grid)
    if style.reference is not None and kind not in (*SHARE, "Point Map"):
        if kind.endswith("Bar"):
            chart.add_vline(x=style.reference)
        else:
            chart.add_hline(y=style.reference)
    return chart
