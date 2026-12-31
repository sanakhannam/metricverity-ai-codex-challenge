"""Write an editable Office Open XML document using the shared report model."""

from io import BytesIO
import re
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
CONTROL = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def element(parent, namespace, tag, **attrs):
    return ET.SubElement(parent, f"{{{namespace}}}{tag}", attrs)


def w(parent, tag, **attrs):
    return element(parent, W, tag, **{f"{{{W}}}{key}": str(value) for key, value in attrs.items()})


def paragraph(parent, value, style=None, *, colour=None):
    node = w(parent, "p")
    if style:
        w(w(node, "pPr"), "pStyle", val=style)
    run = w(node, "r")
    if colour:
        properties = w(run, "rPr")
        w(properties, "color", val=colour)
        w(properties, "b")
    for index, line in enumerate(CONTROL.sub("", str(value)).split("\n")):
        if index:
            w(run, "br")
        text = w(run, "t")
        text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        text.text = line
    return node


def document_table(parent, item):
    if not item.rows:
        return
    if item.title:
        paragraph(parent, item.title, "Heading3")
    sheet = w(parent, "tbl")
    properties = w(sheet, "tblPr")
    w(properties, "tblW", w=9360, type="dxa")
    borders = w(properties, "tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        w(borders, edge, val="single", sz=4, color="D5E2E3")
    grid = w(sheet, "tblGrid")
    width = 9360 // len(item.headers)
    for _ in item.headers:
        w(grid, "gridCol", w=width)
    for index, values in enumerate((item.headers, *item.rows)):
        row = w(sheet, "tr")
        if index == 0:
            w(w(row, "trPr"), "tblHeader")
        for value in values:
            cell = w(row, "tc")
            properties = w(cell, "tcPr")
            w(properties, "tcW", w=width, type="dxa")
            if index == 0:
                w(properties, "shd", fill="286A65")
            paragraph(cell, value, colour="FFFFFF" if index == 0 else None)
    if item.note:
        paragraph(parent, item.note)


def draw_image(parent, asset, index):
    width = min(5_700_000, 5_800_000 * asset.width // asset.height)
    height = width * asset.height // asset.width
    size = {"cx": str(width), "cy": str(height)}
    drawing = w(w(w(parent, "p"), "r"), "drawing")
    inline = element(drawing, WP, "inline")
    element(inline, WP, "extent", **size)
    element(inline, WP, "docPr", id=str(index), name=f"Chart {index}", descr=CONTROL.sub("", asset.title))
    graphic = element(inline, A, "graphic")
    picture = element(element(graphic, A, "graphicData", uri=PIC), PIC, "pic")
    nv = element(picture, PIC, "nvPicPr")
    element(nv, PIC, "cNvPr", id=str(index), name=f"chart-{index}.png")
    element(nv, PIC, "cNvPicPr")
    fill = element(picture, PIC, "blipFill")
    element(fill, A, "blip", **{f"{{{R}}}embed": f"chart{index}"})
    element(element(fill, A, "stretch"), A, "fillRect")
    shape = element(picture, PIC, "spPr")
    transform = element(shape, A, "xfrm")
    element(transform, A, "off", x="0", y="0")
    element(transform, A, "ext", **size)
    element(element(shape, A, "prstGeom", prst="rect"), A, "avLst")


def word_report(report):
    from metricverity.executive_report import Table

    doc = ET.Element(f"{{{W}}}document")
    body = w(doc, "body")
    paragraph(body, "MetricVerity AI · Every Metric. Verified.", colour="286A65")
    paragraph(body, report.title, "Title")
    document_table(body, Table("", ("Report detail", "Value"), report.metadata))
    document_table(body, report.summary)
    charts = []
    for section in report.sections:
        paragraph(body, section.title, "Heading2" if section.subsection else "Heading1")
        for line in (*section.context, *section.notes):
            paragraph(body, line)
        for asset in section.charts:
            charts.append(asset)
            draw_image(body, asset, len(charts))
        for item in section.tables:
            document_table(body, item)
    paragraph(body, "Designed & Developed by Sana Khannam", colour="286A65")
    margins = w(body, "sectPr")
    w(margins, "pgSz", w=12240, h=15840)
    w(margins, "pgMar", top=1440, right=1440, bottom=1440, left=1440, header=720, footer=720, gutter=0)

    styles = ET.Element(f"{{{W}}}styles")
    for name, label, size in (("Title", "Title", 48), ("Heading1", "heading 1", 32),
                              ("Heading2", "heading 2", 26), ("Heading3", "heading 3", 22)):
        style = w(styles, "style", type="paragraph", styleId=name)
        w(style, "name", val=label)
        w(w(style, "pPr"), "keepNext")
        run = w(style, "rPr")
        w(run, "b")
        w(run, "color", val="286A65")
        w(run, "sz", val=size)

    types = ET.Element(f"{{{CT}}}Types")
    element(types, CT, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    element(types, CT, "Default", Extension="png", ContentType="image/png")
    for name, role in (("document", "document.main"), ("styles", "styles")):
        element(types, CT, "Override", PartName=f"/word/{name}.xml",
                ContentType=f"application/vnd.openxmlformats-officedocument.wordprocessingml.{role}+xml")
    root = ET.Element(f"{{{REL}}}Relationships")
    element(root, REL, "Relationship", Id="document", Type=f"{R}/officeDocument", Target="word/document.xml")
    resources = ET.Element(f"{{{REL}}}Relationships")
    element(resources, REL, "Relationship", Id="styles", Type=f"{R}/styles", Target="styles.xml")
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for index, asset in enumerate(charts, 1):
            target = f"media/chart-{index}.png"
            element(resources, REL, "Relationship", Id=f"chart{index}", Type=f"{R}/image", Target=target)
            archive.writestr(f"word/{target}", asset.png)
        for path, value in (("[Content_Types].xml", types), ("_rels/.rels", root), ("word/document.xml", doc),
                            ("word/styles.xml", styles), ("word/_rels/document.xml.rels", resources)):
            archive.writestr(path, ET.tostring(value, encoding="utf-8", xml_declaration=True))
    return output.getvalue()
