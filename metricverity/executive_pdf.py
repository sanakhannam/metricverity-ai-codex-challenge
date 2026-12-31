"""Render the executive report as a paginated, text-searchable PDF."""

from decimal import Decimal
from io import BytesIO
from pathlib import Path
import unicodedata
from xml.etree import ElementTree
from xml.sax.saxutils import escape

import reportlab
from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import Drawing, Group, Line, Rect, String
from reportlab.graphics.svgpath import SvgPath
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, KeepTogether, LongTable, Paragraph, SimpleDocTemplate, TableStyle

from metricverity.executive_report import Table

TEAL = colors.HexColor("#286A65")
INK = colors.HexColor("#182733")
MUTED = colors.HexColor("#435961")
BORDER = colors.HexColor("#D5E2E3")
PALE = colors.HexColor("#EAF4F2")
PAPER = colors.HexColor("#F6F8F9")
FONT = "ExecutiveVera"
BOLD = "ExecutiveVeraBold"
LOGO_PATH = Path(__file__).resolve().parents[1] / "assets" / "metricverity-logo.svg"
MARGIN = 46
CHART_FALLBACK = "The comparison cannot be drawn reliably at this scale. See the verified result table."
CHARACTER_NOTE = "Some characters outside the PDF font are shown as Unicode code points. See the original exports for the source text."


def comparison_chart(values, font_name="Helvetica"):
    amounts = tuple(Decimal(value) for value in values)
    low, high = min(0, *amounts), max(0, *amounts)
    span = high - low
    width = 304
    zero, *positions = [float((value - low) / span) * width if span else 0 for value in (0, *amounts)]
    if any(amount and abs(position - zero) < 1 for amount, position in zip(amounts, positions, strict=True)):
        return None
    chart = Drawing(400, 84)
    start = 78
    chart.add(Rect(0, 0, chart.width, chart.height, fillColor=PAPER, strokeColor=BORDER))
    chart.add(Line(start + zero, 13, start + zero, 72, strokeColor=MUTED, strokeWidth=0.6))
    for y, label, position in zip((52, 25), ("Original", "Cleaned"), positions, strict=True):
        chart.add(String(12, y - 1, label, fontName=font_name, fontSize=9, fillColor=INK))
        if position != zero:
            chart.add(Rect(start + min(zero, position), y - 4, abs(zero - position), 12,
                           fillColor=TEAL, strokeColor=None))
    chart.add(String(start + zero, 5, "0", textAnchor="middle", fontName=font_name, fontSize=7, fillColor=MUTED))
    return chart


def logo():
    """Draw the existing square SVG asset in PDF coordinates."""
    source = ElementTree.parse(LOGO_PATH).getroot()
    drawing = Drawing(32, 32)
    group = Group()
    group.translate(0, 32)
    group.scale(32 / 48, -32 / 48)
    for shape in source:
        tag = shape.tag.rsplit("}", 1)[-1]
        if tag == "rect":
            group.add(Rect(0, 0, float(shape.get("width")), float(shape.get("height")),
                           rx=float(shape.get("rx")), ry=float(shape.get("rx")),
                           fillColor=colors.HexColor(shape.get("fill")), strokeColor=None))
        elif tag == "path":
            fill, stroke = shape.get("fill"), shape.get("stroke")
            group.add(SvgPath(shape.get("d"), fillColor=None if fill in (None, "none") else colors.HexColor(fill),
                              strokeColor=colors.white if stroke == "#FFF" else None,
                              strokeWidth=float(shape.get("stroke-width", 0)), strokeLineCap=1, strokeLineJoin=1))
    drawing.add(group)
    return drawing


def executive_pdf(report):
    fonts = Path(reportlab.__file__).parent / "fonts"
    pdfmetrics.registerFont(TTFont(FONT, str(fonts / "Vera.ttf")))
    pdfmetrics.registerFont(TTFont(BOLD, str(fonts / "VeraBd.ttf")))
    glyphs = pdfmetrics.getFont(FONT).face.charWidths.keys() & pdfmetrics.getFont(BOLD).face.charWidths.keys()
    substitutions = str.maketrans({"−": "-", "–": "-", "—": "-", "÷": "/", "×": "*", "Σ": "sum "})
    replaced = False

    def safe(text):
        nonlocal replaced
        text = unicodedata.normalize("NFC", str(text)).translate(substitutions)
        if all(ord(c) in glyphs or c in "\n\t" for c in text):
            return text
        replaced = True
        return "".join(c if ord(c) in glyphs or c in "\n\t" else f"[U+{ord(c):04X}]" for c in text)

    def style(name, size, color=INK, *, bold=False, before=0, after=0, keep=False):
        return ParagraphStyle(name, fontName=BOLD if bold else FONT, fontSize=size, leading=size * 1.36,
                              textColor=color, spaceBefore=before, spaceAfter=after, keepWithNext=keep,
                              alignment=TA_LEFT, allowWidows=0, allowOrphans=0, splitLongWords=True)

    title = style("Title", 24, after=13, bold=True, keep=True)
    heading = style("Heading", 16, TEAL, bold=True, before=16, after=5, keep=True)
    subhead = style("Subheading", 10, INK, bold=True, before=11, after=4, keep=True)
    body = style("Body", 9.5, after=5)
    caption = style("Caption", 8, MUTED, after=4)
    cell = style("Cell", 8.5)
    header = style("Column", 8.5, colors.white, bold=True)

    def paragraph(text, text_style):
        return Paragraph(escape(safe(text)).replace("\n", "<br/>"), text_style)

    output = BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
                                 topMargin=96, bottomMargin=58, title=report.title, author="MetricVerity AI")
    width = document.width - 12  # Account for the frame's default inner padding.

    def render_table(item, widths=None):
        if not item.rows:
            return []
        first_data_row = 2 if item.title else 1
        data = [[paragraph(value, header) for value in item.headers]]
        data.extend([paragraph(value, cell) for value in row] for row in item.rows)
        formatting = [
            ("BACKGROUND", (0, first_data_row - 1), (-1, first_data_row - 1), TEAL),
            ("ROWBACKGROUNDS", (0, first_data_row), (-1, -1), [colors.white, PAPER]),
            ("LINEBELOW", (0, first_data_row), (-1, -1), 0.25, BORDER),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]
        if item.title:
            data.insert(0, [paragraph(item.title, subhead), *[""] * (len(item.headers) - 1)])
            formatting.extend([("SPAN", (0, 0), (-1, 0)), ("TOPPADDING", (0, 0), (-1, 0), 10)])
        result = LongTable(data, colWidths=widths or [width / len(item.headers)] * len(item.headers),
                           repeatRows=first_data_row, splitInRow=1, hAlign="LEFT")
        result.setStyle(TableStyle(formatting))
        blocks = [KeepTogether([result]) if len(item.rows) <= 5 else result]
        if item.note:
            blocks.append(paragraph(item.note, caption))
        return blocks

    story = [paragraph(report.title, title)]
    story.extend(render_table(Table("", ("Report detail", "Value"), report.metadata), [width * .26, width * .74]))
    story.append(paragraph(report.summary.title, heading))
    story.extend(render_table(Table("", report.summary.headers, report.summary.rows, report.summary.note),
                              [width * .31, width * .22, width * .47]))
    for section in report.sections:
        introduction = [paragraph(section.title, subhead if section.subsection else heading), *(paragraph(line, caption) for line in section.context)]
        if section.notes:
            introduction.append(paragraph(section.notes[0], body))
        story.append(KeepTogether(introduction))
        story.extend(paragraph(note, body) for note in section.notes[1:])
        for asset in section.charts:
            image_width = min(width, asset.width, 510 * asset.width / asset.height)
            story.append(Image(BytesIO(asset.png), width=image_width, height=image_width * asset.height / asset.width))
        tables = section.tables
        if section.chart_values:
            if chart := comparison_chart(section.chart_values, FONT):
                story.append(KeepTogether([
                    paragraph("Revenue comparison | Source units", subhead), chart, *render_table(tables[0]),
                ]))
                tables = tables[1:]
            else:
                story.append(paragraph(CHART_FALLBACK, body))
        for item in tables:
            widths = [width * .27, width * .73] if item.title == "Calculation methodology and scope" else None
            story.extend(render_table(item, widths))
    if replaced:
        story.append(paragraph(CHARACTER_NOTE, caption))

    brand = logo()

    def page(canvas, doc):
        _, height = A4
        canvas.saveState()
        renderPDF.draw(brand, canvas, MARGIN + 6, height - 73)
        canvas.setFillColor(INK)
        canvas.setFont(BOLD, 11)
        canvas.drawString(MARGIN + 49, height - 54, "MetricVerity AI")
        canvas.setFillColor(MUTED)
        canvas.setFont(FONT, 8)
        canvas.drawString(MARGIN + 49, height - 67, "Every Metric. Verified.")
        canvas.setStrokeColor(BORDER)
        canvas.line(MARGIN + 6, height - 82, A4[0] - MARGIN - 6, height - 82)
        canvas.line(MARGIN + 6, 47, A4[0] - MARGIN - 6, 47)
        canvas.drawString(MARGIN + 6, 32, "Designed & Developed by Sana Khannam")
        canvas.drawRightString(A4[0] - MARGIN - 6, 32, f"Page {doc.page}")
        canvas.restoreState()

    document.build(story, onFirstPage=page, onLaterPages=page)
    return output.getvalue()
