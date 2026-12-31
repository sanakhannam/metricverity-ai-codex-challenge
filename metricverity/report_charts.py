"""Portable graphics for supported captured charts, using their exact results."""

from dataclasses import asdict, dataclass
from decimal import Decimal, localcontext
from io import BytesIO
import json

from PIL import Image, ImageDraw
from reportlab.graphics import renderSVG
from reportlab.graphics.shapes import Drawing, Line, Rect, String
from reportlab.lib import colors

TEAL = "#21858A"
NAVY = "#182733"


@dataclass(frozen=True)
class ChartAsset:
    title: str
    png: bytes
    svg: bytes
    width: int
    height: int



def capture_chart(kind, result, style, figure):
    """Capture the displayed figure alongside exact analytical points."""
    return {"name": result.recipe.name, "chart_type": kind, "recipe": asdict(result.recipe),
            "style": asdict(style), "observations": result.points,
            **({"chart_spec": json.loads(figure.to_json())} if figure is not None else {})}


def chart_asset(title, pairs, *, line=False, colour=TEAL):
    """Draw a bounded horizontal comparison or chronological series."""
    points = [(str(label), Decimal(str(value))) for label, value in pairs if value is not None]
    if not 1 <= len(points) <= 24 or any(not value.is_finite() for _, value in points):
        return None
    width, height = 620, 250 if line else 38 + len(points) * 25
    drawing = Drawing(width, height)
    image = Image.new("RGB", (width, height), "white")
    raster = ImageDraw.Draw(image)

    def text(x, y, value, size=12, anchor="start"):
        drawing.add(String(x, height - y, value, fontSize=size, fillColor=colors.HexColor(NAVY),
                           textAnchor=anchor))
        raster.text((x, y), value, fill=NAVY, anchor={"start": "ls", "middle": "ms", "end": "rs"}[anchor],
                    font_size=size)

    def segment(x, y, ex, ey, ink, weight=1):
        drawing.add(Line(x, height - y, ex, height - ey, strokeColor=colors.HexColor(ink), strokeWidth=weight))
        raster.line((x, y, ex, ey), fill=ink, width=weight)

    def rectangle(x, y, w, h):
        drawing.add(Rect(x, height - y - h, w, h, fillColor=colors.HexColor(colour), strokeColor=None))
        raster.rectangle((x, y, x + w, y + h), fill=colour)

    values = [value for _, value in points]
    with localcontext() as context:
        context.prec = 220
        low, high = min(0, *values), max(0, *values)
        scale = lambda value: float((value - low) / (high - low)) if high != low else 0
        if line:
            baseline = 205 - scale(0) * 155
            segment(55, baseline, 567, baseline, NAVY)
            positions = [(55 + index * 512 / max(len(points) - 1, 1), 205 - scale(value) * 155)
                         for index, value in enumerate(values)]
            for current, following in zip(positions, positions[1:]):
                segment(*current, *following, colour, 2)
            for index, ((x, y), (label, _)) in enumerate(zip(positions, points, strict=True)):
                rectangle(x - 3, y - 3, 6, 6)
                if index in (0, len(points) - 1) or len(points) <= 6:
                    text(x, 226, label[:12], 10, "middle")
            text(47, 54, f"{high:.4g}", 10, "end")
            text(47, 208, f"{low:.4g}", 10, "end")
        else:
            zero = 184 + scale(0) * 342
            segment(zero, 26, zero, height - 8, NAVY)
            for index, (label, value) in enumerate(points):
                y = 30 + index * 25
                target = 184 + scale(value) * 342
                text(12, y + 11, label if len(label) <= 23 else label[:20] + "…")
                text(606, y + 11, f"{value:.5g}", 11, "end")
                if target != zero:
                    rectangle(min(zero, target), y, abs(target - zero), 13)
    text(12, 18, title[:76], 13)
    output = BytesIO()
    image.save(output, format="PNG")
    svg = renderSVG.drawToString(drawing)
    return ChartAsset(title, output.getvalue(), svg.encode() if isinstance(svg, str) else svg, width, height)



def histogram_asset(data, colour):
    """Render the captured categorical histogram as vertical frequency bars."""
    spec = data.get("chart_spec", {})
    layout = spec.get("layout", {})
    traces = spec.get("data", [])
    if traces:
        pairs = list(zip(traces[0]["x"], traces[0]["y"], strict=True))
    elif pairs := data.get("histogram"):
        pass
    elif observations := data.get("observations"):
        from metricverity.analytics_charts import histogram
        labels, counts = histogram([Decimal(str(point[1])) for point in observations],
                                   data.get("style", {}).get("bins", 10))
        pairs = list(zip(labels, counts, strict=True))
    else:
        return None
    if not pairs or len(pairs) > 32:
        return None
    style = data.get("style", {})
    title = layout.get("title", {}).get("text") or style.get("title") or data["name"]
    x_title = layout.get("xaxis", {}).get("title", {}).get("text") or data.get("recipe", {}).get("measure", "")
    y_title = layout.get("yaxis", {}).get("title", {}).get("text") or "Records"
    from html import unescape
    title, x_title, y_title = map(unescape, (title, x_title, y_title))
    width, height = max(620, 110 * len(pairs)), 340
    image = Image.new("RGB", (width, height), "white")
    raster = ImageDraw.Draw(image)
    graphic = Drawing(width, height)
    def text(x, y, value, size=13, centre=False):
        graphic.add(String(x, height-y, value, fontSize=size, fillColor=colors.HexColor(NAVY),
                           textAnchor="middle" if centre else "start"))
        raster.text((x,y), value, fill=NAVY, font_size=size, anchor="ms" if centre else "ls")

    def line(x, y, end, bottom):
        graphic.add(Line(x, height-y, end, height-bottom, strokeColor=colors.HexColor(NAVY)))
        raster.line((x, y, end, bottom), fill=NAVY)

    left, bottom = 55, 245
    step = (width-left-25) / len(pairs)
    peak = max(int(value) for _, value in pairs) or 1
    text(16, 26, title, 17)
    text(16, 54, y_title)
    text(width/2, 324, x_title, centre=True)
    line(left, 66, left, bottom)
    line(left, bottom, width-25, bottom)
    text(16, bottom, "0")
    text(16, 80, str(peak))
    for index, (label, value) in enumerate(pairs):
        value = int(value)
        centre = left+(index+.5)*step
        bar = value*(bottom-80)/peak
        x = centre-step*.39
        if bar:
            graphic.add(Rect(x, height-bottom, step*.78, bar, fillColor=colors.HexColor(colour), strokeColor=None))
            raster.rectangle((x, bottom-bar, x+step*.78, bottom), fill=colour)
        text(centre, bottom-bar-5, str(value), 11, True)
        low, separator, high = str(label).partition(" to ")
        text(centre, 267, low+separator.rstrip(), 11, True)
        if high:
            text(centre, 284, high, 11, True)
    output = BytesIO()
    image.save(output, format="PNG")
    svg = renderSVG.drawToString(graphic)
    return ChartAsset(title, output.getvalue(), svg.encode() if isinstance(svg,str) else svg, width, height)


def component_chart(data):
    kind = data.get("chart_type")
    if kind == "Histogram":
        colour = data.get("style", {}).get("colour") or TEAL
        return histogram_asset(data, colour)
    if kind in {"Horizontal Bar", "Vertical Bar", "Bar", "Column", "Line", "Time Series", "Area"}:
        points = data["observations"]
        if any(group for _, _, group, _ in points):
            return None
        pairs = [(x, y) for x, y, _, _ in points]
    else:
        return None
    colour = data.get("style", {}).get("colour", TEAL)
    if not isinstance(colour, str) or len(colour) != 7 or not colour.startswith("#"):
        colour = TEAL
    try:
        return chart_asset(data["name"], pairs, line=kind in {"Line", "Time Series", "Area"}, colour=colour)
    except (ValueError, ArithmeticError, TypeError):
        return None


def dashboard_image(dashboard, charts):
    """Compose portable chart, KPI and table cards in the captured dashboard layout."""
    assets = iter(charts)
    cards = []
    for item in dashboard["components"]:
        kind = item["chart_type"]
        if kind not in {"KPI", "Data Table"}:
            with Image.open(BytesIO(next(assets).png)) as graphic:
                cards.append(graphic.copy())
            continue
        if kind == "KPI":
            values = [str(item["exact_result"]) + item["result_unit"],
                      f"{item['contributors']:,} included source records"]
        else:
            values = [f"{x}  |  {y}" for x, y, _, _ in item["observations"][:6]]
            if len(item["observations"]) > 6:
                values.append(f"Showing 6 of {len(item['observations'])} rows")
        card = Image.new("RGB", (620, 45 + len(values) * 24), "white")
        draw = ImageDraw.Draw(card)
        draw.text((12, 12), item["name"][:74], fill=NAVY, font_size=17)
        for index, value in enumerate(values):
            draw.text((12, 39 + index * 24), value[:85], fill=TEAL, font_size=15)
        cards.append(card)
    columns = 2 if dashboard.get("layout") == "Two Columns" and len(cards) > 1 else 1
    rows = [cards[index:index + columns] for index in range(0, len(cards), columns)]
    image = Image.new("RGB", (columns * 640 + 20, 62 + sum(max(card.height for card in row) + 14 for row in rows)),
                      "#F4F7FA")
    draw = ImageDraw.Draw(image)
    draw.text((20, 16), dashboard["name"][:100], fill=NAVY, font_size=22)
    if filters := dashboard.get("filters"):
        draw.text((20, 42), " · ".join(f"{column} = {value}" for column, value in filters)[:100],
                  fill=NAVY, font_size=14)
    top = 62
    for row in rows:
        for index, card in enumerate(row):
            image.paste(card, (20 + index * 640, top))
        top += max(card.height for card in row) + 14
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
