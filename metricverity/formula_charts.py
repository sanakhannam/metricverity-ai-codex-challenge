"""Build compatible figures from the same results and eligible values shown in calculation views."""

from dataclasses import dataclass
import plotly.graph_objects as go

from metricverity.formula_library import DISTRIBUTIONS, GROUP_KEYS, PERIOD_KEYS
from metricverity.overview import plot_values


@dataclass(frozen=True)
class ChartOptions:
    labels: tuple
    values: tuple
    types: tuple[str, ...]
    axis: str
    unit: str
    note: str = ""
    paired_axis: str = ""
    source_ids: tuple = ()


def chart_options(key, result, inputs, columns, *, percent=False, grouped=False):
    unit = "%" if percent else "source units"
    if key == "rank":
        unit = "rank"
    if grouped:
        pairs = [(label, value) for label, value in result.groups if value is not None]
        labels, values = zip(*pairs) if pairs else ((), ())
        kinds = ("Bar chart",) if len(values) >= 2 else ()
        if kinds and key == "contribution" and result.share_of_nonnegative_total:
            kinds += ("Donut chart",)
        return ChartOptions(labels, values, kinds, columns[-1], unit,
                            "Select a category with at least two defined results to compare groups.")
    if key in PERIOD_KEYS:
        values = tuple(row[-1] for row in result.periods)
        kinds = ("Time-series line", "Bar chart") if sum(value is not None for value in values) >= 2 else ()
        return ChartOptions(tuple(row[0] for row in result.periods), values, kinds, "Calendar period", unit,
                            "A time-series chart needs at least two periods with defined comparisons.")
    if key in {"correlation", "slope"}:
        x, y = (inputs.parsed(column, "Decimal") for column in columns)
        rows = tuple(result.statuses.index[result.statuses.eq("Included")])
        return ChartOptions(tuple(x[row][0] for row in rows), tuple(y[row][0] for row in rows),
                            ("Scatter plot",) if result.summary is not None else (),
                            columns[0], "", "A scatter plot needs a defined paired result.", columns[1], rows)
    if key in DISTRIBUTIONS:
        amounts = inputs.parsed(columns[0], "Decimal")
        pairs = [(row, amounts[row][0]) for row in result.statuses.index[result.statuses.eq("Included")]]
        labels, values = zip(*pairs) if pairs else ((), ())
        kinds = ("Histogram", "Box plot") if len(set(values)) >= 2 else ()
        if kinds and key in {"median", "percentile"}:
            kinds = kinds[::-1]
        return ChartOptions(labels, values, kinds, columns[0], unit,
                            "A distribution chart needs at least two distinct usable values.")
    pairs = [(row, value) for row, value in result.values.items() if value is not None]
    if key == "rank":
        pairs.sort(key=lambda item: (item[1], item[0]))
    labels, values = zip(*pairs) if pairs else ((), ())
    kinds = ()
    if len(values) >= 2:
        if key in {"running", "moving", "cumulative"}:
            kinds = ("Line chart",)
        elif key == "rank" and len(values) <= 40:
            kinds = ("Ranking bar chart",)
        elif key in {"profit", "loss", "margin", "roi", "change"} and len(values) <= 40:
            kinds = ("Bar chart",)
            if len(set(values)) >= 2:
                kinds += ("Histogram",)
        elif len(set(values)) >= 2:
            kinds = ("Histogram",)
    note = ("Select a category with eligible records to compare grouped results." if key in GROUP_KEYS
            else "A chart needs multiple defined results. Review the input coverage and calculation settings.")
    return ChartOptions(labels, values, kinds, "Source row ID", unit, note)


def build_chart(options, kind, title, formatter):
    if kind not in options.types:
        raise ValueError("Choose a compatible chart type.")
    labels, values = options.labels, options.values
    exact = {index: value for index, value in enumerate(values) if value is not None}
    numbers = plot_values(exact)
    if numbers is None:
        return None
    plotted = dict(zip(exact, numbers, strict=True))
    numeric = [plotted.get(index) for index in range(len(values))]
    tooltips = [formatter(value) if value is not None else "" for value in values]
    axis = options.axis
    measure = f"{title} ({options.unit})"
    if kind == "Scatter plot":
        horizontal = plot_values(dict(enumerate(labels)))
        if horizontal is None:
            return None
        figure = go.Figure(go.Scatter(x=horizontal, y=numeric, mode="markers", customdata=options.source_ids,
                                     hovertemplate="Source row %{customdata}<br>X %{x}<br>Y %{y}<extra></extra>",
                                     marker_color="#21858A"))
        figure.update_layout(xaxis_title=axis, yaxis_title=options.paired_axis)
    elif kind in {"Histogram", "Box plot"}:
        source_measure = f"{axis if axis != 'Source row ID' else title} ({options.unit})"
        if kind == "Histogram":
            figure = go.Figure(go.Histogram(x=numeric, marker_color="#21858A",
                                            hovertemplate="Bin %{x}<br>Records %{y}<extra></extra>"))
            figure.update_layout(xaxis_title=source_measure, yaxis_title="Records")
        else:
            figure = go.Figure(go.Box(y=numeric, customdata=list(zip(labels, tooltips, strict=True)),
                                      boxpoints="all" if len(values) <= 100 else "outliers",
                                      quartilemethod="linear", marker_color="#21858A",
                                      hovertemplate="%{y}<extra></extra>"))
            figure.update_layout(yaxis_title=source_measure, xaxis_showticklabels=False)
    elif kind == "Donut chart":
        figure = go.Figure(go.Pie(labels=labels, values=numeric, hole=0.55, sort=False,
                                  customdata=tooltips, texttemplate="%{customdata}",
                                  hovertemplate="%{label}<br>%{customdata}<extra></extra>"))
        figure.update_layout(showlegend=True, legend_title_text=axis)
    elif kind == "Ranked values":
        figure = go.Figure(go.Bar(x=numeric, y=[str(label) for label in labels],
                                  orientation="h", marker_color="#21858A", customdata=tooltips,
                                  hovertemplate="%{y}<br>%{customdata}<extra></extra>"))
        figure.update_layout(xaxis_title=measure, yaxis_title=axis,
                             yaxis=dict(type="category", autorange="reversed"))
    elif kind == "Ranking bar chart":
        row_labels = [str(row) for row in labels]
        figure = go.Figure(go.Bar(x=numeric, y=row_labels, orientation="h", marker_color="#21858A",
                                  customdata=tooltips,
                                  hovertemplate="Source row %{y}<br>Rank %{customdata}<extra></extra>"))
        figure.update_layout(xaxis_title="Rank (1 is highest)", yaxis_title=axis,
                             yaxis=dict(type="category", autorange="reversed"))
    else:
        # Group labels and source IDs are explicit categories. Calendar labels remain dates.
        dates = axis == "Calendar period"
        x = [f"{label}-01-01" if len(label) == 4 else f"{label}-01" if len(label) == 7 else label
             for label in labels] if dates else [str(label) for label in labels]
        details = list(zip(labels, tooltips, strict=True))
        hover = "%{customdata[0]}<br>%{customdata[1]}<extra></extra>"
        if kind in {"Line chart", "Time-series line"}:
            trace = go.Scatter(x=x, y=numeric, mode="lines+markers", connectgaps=False,
                               customdata=details, hovertemplate=hover, line=dict(color="#21858A"))
        else:
            trace = go.Bar(x=x, y=numeric, customdata=details, hovertemplate=hover,
                           marker_color=["#C16C36" if value is not None and value < 0 else "#21858A"
                                         for value in values])
        figure = go.Figure(trace)
        figure.update_layout(xaxis=dict(title=axis, type="date" if dates else "category"), yaxis_title=measure)
    figure.update_layout(title=title, height=max(330, 20 * len(values)) if kind in {"Ranking bar chart", "Ranked values"} else 330,
                         margin=dict(l=12, r=12, t=55, b=12))
    return figure
