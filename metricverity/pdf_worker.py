"""Isolated, page-at-a-time extraction of selectable-text ruled PDF tables."""

import json
import os
import re
import resource
import signal
import sys
from threading import Event, Thread
from collections import Counter


class PDFInputError(ValueError):
    """An actionable PDF validation error."""


def emit(**payload):
    print(json.dumps(payload, ensure_ascii=True, separators=(",", ":")), flush=True)


def setting(name, default):
    text = os.environ.get(f"METRICVERITY_PDF_{name}", str(default))
    if not text.isascii() or not text.isdecimal() or len(text) > 9 or int(text) <= 0:
        raise PDFInputError(f"METRICVERITY_PDF_{name} must be a positive integer.")
    return int(text)


def peak_rss():
    multiplier = 1 if sys.platform == "darwin" else 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * multiplier


def configure():
    capacity = setting("MEMORY_MIB", 768) * 1024**2
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        requested = min(capacity, soft) if soft != resource.RLIM_INFINITY else capacity
        resource.setrlimit(resource.RLIMIT_AS, (requested, requested))
    except (ValueError, OSError):
        # Some hosts do not allow address-space limits. Monitor the isolated worker.
        def monitor():
            wait = Event()
            while not wait.wait(0.1):
                if peak_rss() > capacity:
                    os._exit(75)

        Thread(target=monitor, daemon=True).start()
    signal.alarm(setting("TIMEOUT_SECONDS", 180))


def pages(source):
    from types import SimpleNamespace

    from pdfminer import settings
    from pdfminer.pdfdocument import PDFDocument, PDFPasswordIncorrect
    from pdfminer.pdfinterp import PDFResourceManager
    from pdfminer.pdfpage import PDFPage
    from pdfminer.pdfparser import PDFParser
    from pdfminer.pdftypes import resolve1
    from pdfplumber.page import Page

    settings.STRICT = True
    if not source.read(8).startswith(b"%PDF-"):
        raise PDFInputError("Choose a valid PDF file with a PDF header.")
    source.seek(0, os.SEEK_END)
    source.seek(max(0, source.tell() - 4096))
    if not source.read(4096).rstrip().endswith(b"%%EOF"):
        raise PDFInputError("The PDF is incomplete or missing its end marker. Download or export it again.")
    source.seek(0)
    try:
        doc = PDFDocument(PDFParser(source), caching=False, fallback=False)
    except PDFPasswordIncorrect as error:
        raise PDFInputError("Encrypted PDFs are unsupported. Provide an unencrypted copy.") from error
    if doc.encryption:
        raise PDFInputError("Encrypted PDFs are unsupported. Provide an unencrypted copy.")
    catalog = resolve1(doc.catalog.get("Pages"))
    declared = resolve1(catalog.get("Count")) if isinstance(catalog, dict) else None
    if type(declared) is not int or declared < 1:
        raise PDFInputError("The PDF has no valid page count. Export a fresh copy.")
    page_budget = setting("MAX_PAGES", 10_000)
    if declared > page_budget:
        raise PDFInputError("The PDF exceeds METRICVERITY_PDF_MAX_PAGES. Split it or raise the page budget.")
    # Page only requires these fields. Avoid PDF.pages, which retains a list of wrappers.
    context = SimpleNamespace(rsrcmgr=PDFResourceManager(caching=False), laparams=None,
                              unicode_norm=None, raise_unicode_errors=True)
    total = 0
    for total, raw in enumerate(PDFPage.create_pages(doc), 1):
        if total > declared:
            raise PDFInputError("The PDF page tree does not match its declared page count.")
        page = Page(context, raw, page_number=total)
        try:
            yield page
        finally:
            page.close()
    if total != declared:
        raise PDFInputError("The PDF page tree does not match its declared page count.")


def table_rows(page):
    if len(page.edges) > setting("MAX_EDGES_PER_PAGE", 2200):
        raise PDFInputError(f"PDF page {page.page_number} exceeds the table complexity budget. Split or simplify the page.")
    tables = sorted(page.find_tables({"vertical_strategy": "lines", "horizontal_strategy": "lines"}),
                    key=lambda table: (table.bbox[1], table.bbox[0]))
    supported, skipped = [], 0
    for i, table in enumerate(tables, 1):
        grid = [row.cells for row in table.rows]
        if len(grid) < 2 or len(grid[0]) < 2:
            skipped += 1
            continue
        widths = tuple((round(cell[0], 1), round(cell[2], 1)) for cell in grid[0] if cell is not None)
        if len(widths) != len(grid[0]) or any(
            any(cell is None for cell in row) or
            tuple((round(cell[0], 1), round(cell[2], 1)) for cell in row) != widths or
            len({(round(cell[1], 1), round(cell[3], 1)) for cell in row}) != 1
            for row in grid
        ):
            skipped += 1
            continue
        # A cell containing an image cannot be interpreted as a genuine blank.
        if any(page_image["x0"] < table.bbox[2] and page_image["x1"] > table.bbox[0]
               and page_image["top"] < table.bbox[3] and page_image["bottom"] > table.bbox[1]
               for page_image in page.images):
            skipped += 1
            continue
        header, *data = table.extract()
        headers = tuple(value.strip() for value in header)
        if (any(not value or "\x00" in value or "\ufffd" in value or "\n" in value or len(value) > 255
                for value in headers) or len({name.casefold() for name in headers}) != len(headers)
                or not any(any(value.strip() for value in row) for row in data)
                or any("\x00" in value or "\ufffd" in value or len(value) > 32767
                       for row in data for value in row)):
            skipped += 1
            continue
        rows = [tuple(value.strip() for value in row) for row in data if any(value.strip() for value in row)]
        supported.append((i, (headers, widths), rows))
    return supported, skipped


def extract(source, selection):
    if selection:
        match = re.fullmatch(r"(\d+:\d+)@(\d+)-(\d+)", selection)
        if not match:
            raise PDFInputError("Select a PDF table and a valid page range.")
        selected, first, last = match.groups()
        first, last = int(first), int(last)
        if not 1 <= first <= last:
            raise PDFInputError("Select a valid PDF table page range.")
    else:
        selected, first, last = None, None, None
    catalog, previous = {}, {}
    skipped = page_count = selected_records = selected_pages = 0
    for page in pages(source):
        page_count = page.page_number
        tables, unsupported = table_rows(page)
        skipped += unsupported
        counts = Counter(signature for _, signature, _ in tables)
        current = {}
        for position, signature, rows in tables:
            key = previous.get(signature) if counts[signature] == 1 else None
            if key is None:
                key = f"{page_count}:{position}"
                catalog[key] = {"key": key, "first": page_count, "last": page_count,
                                "headers": signature[0], "records": 0}
                if len(catalog) > 2000:
                    raise PDFInputError("The PDF contains more than 2,000 independent table candidates. Split the document before importing.")
            if counts[signature] == 1:
                current[signature] = key
            table = catalog[key]
            table["last"] = page_count
            table["records"] += len(rows)
            if key == selected and first <= page_count <= last:
                for offset in range(0, len(rows), 100):
                    emit(kind="rows", page=page_count, headers=signature[0], rows=rows[offset:offset + 100])
                selected_records += len(rows)
                selected_pages += 1
        previous = current
    if selected is None:
        if not catalog:
            raise PDFInputError("No supported selectable-text ruled tables were found. Scanned pages, borderless tables and merged cells require a different source.")
        emit(kind="catalog", pages=page_count, tables=list(catalog.values()), skipped=skipped, peak_bytes=peak_rss())
    elif selected_records and selected_pages == last - first + 1:
        emit(kind="complete", records=selected_records, pages=page_count, peak_bytes=peak_rss())
    else:
        raise PDFInputError("The chosen PDF table does not have a supported segment on every selected page. Choose a valid page range.")


if __name__ == "__main__":
    try:
        configure()
        extract(sys.stdin.buffer, sys.argv[1] if len(sys.argv) > 1 else None)
    except PDFInputError as error:
        emit(kind="error", message=str(error))
        sys.exit(1)
    except MemoryError:
        emit(kind="error", message="PDF extraction exceeded its memory budget. Split the document or raise METRICVERITY_PDF_MEMORY_MIB.")
        sys.exit(1)
    except Exception:
        emit(kind="error", message="The PDF could not be read as a supported tabular document. Export a fresh, unencrypted PDF with simple ruled tables.")
        sys.exit(1)
