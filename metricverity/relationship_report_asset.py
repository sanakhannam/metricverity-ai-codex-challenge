"""Static relationship diagram drawn from captured model data, without rendering HTML."""

from io import BytesIO
from xml.etree.ElementTree import Element, SubElement, tostring

from PIL import Image, ImageDraw

from metricverity.report_charts import ChartAsset


def diagram_asset(context):
    tables = context["connected_tables"]
    if not tables:
        return None
    width, row_height = 760, 82
    height = 48 + row_height * len(tables)
    diagram = Element("svg", xmlns="http://www.w3.org/2000/svg", width=str(width), height=str(height))
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)

    def label(x, y, text, size):
        text = str(text)
        SubElement(diagram, "text", x=str(x), y=str(y + size), fill="#102c43",
                   attrib={"font-size": str(size)}).text = text
        draw.text((x, y), text, fill="#102c43", font_size=size)

    def box(x, y, w, h, fill):
        SubElement(diagram, "rect", x=str(x), y=str(y), width=str(w), height=str(h), rx="8", fill=fill)
        draw.rounded_rectangle((x, y, x + w, y + h), radius=8, fill=fill)

    label(16, 8, "Source and connected tables", 20)
    box(12, 40, 237, 62, "#d9ebe9")
    label(24, 45, str(context["dataset"])[:26], 16)
    if context.get("source_records") is not None:
        label(24, 69, f"{context['source_records']:,} source records", 13)
    for index, reference in enumerate(tables):
        y = 40 + index * row_height
        middle = y + 24
        links = reference["relationships"]
        if links:
            coordinates = [(249, 66), (275, 66), (275, middle), (303, middle)]
            ink = "#21858a" if any(link["status"] == "Confirmed" for link in links) else "#657888"
            SubElement(diagram, "polyline", points=" ".join(f"{x},{y}" for x, y in coordinates),
                       fill="none", stroke=ink, attrib={"stroke-width": "2"})
            draw.line(coordinates, fill=ink, width=2)
        box(303, y, 445, 72, "#edf5f6")
        title = str(reference["name"])
        if reference.get("records") is not None:
            title = f"{title[:29]} · {reference['records']:,} rows"
        label(317, y + 4, title[:50], 16)
        for line, link in enumerate(links[:2]):
            detail = f"{link['source_column']} → {link['reference_column']} · {link['cardinality']} · {link['status']}"
            label(317, y + 25 + line * 18, detail if len(detail) <= 58 else detail[:57] + "…", 13)
    output = BytesIO()
    image.save(output, format="PNG")
    return ChartAsset("Captured relationship diagram (full link details in the table)", output.getvalue(),
                      tostring(diagram, encoding="utf-8"), width, height)
