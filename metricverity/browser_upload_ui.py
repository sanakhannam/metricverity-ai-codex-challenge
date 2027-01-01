"""Chunk transfer and read-only inspection inside the existing Upload File dialog."""

from pathlib import Path
from resource import RUSAGE_SELF, getrusage
import sys

import streamlit as st

from metricverity.browser_upload import BrowserUpload
from metricverity.dataset_viewer import disk_dataset_viewer


KEY = "chunked-file-transfer"
JS = (Path(__file__).resolve().parents[1] / "assets/components/chunked-upload.js").read_text()
component = st.components.v2.component(
    "metricverity.chunked_upload",
    html='<label>Choose a large CSV or TSV <input type="file" accept=".csv,.tsv"></label>'
         '<p role="status" aria-live="polite"></p>',
    css="label { display: grid; gap: .5rem; font: inherit; color: var(--mv-component-text, var(--st-text-color)); }"
        "p { margin: .5rem 0 0; font-size: .875rem; }",
    js=JS,
)

UPLOAD_CSS = """
.upload-label { display: block; margin-bottom: .5rem; }
.upload-control {
    display: flex; flex-wrap: wrap; align-items: center; gap: .75rem;
    border: 1px solid var(--mv-component-border, var(--st-border-color, #ccd0d6)); border-radius: .5rem;
    background: var(--mv-component-surface, var(--st-secondary-background-color)); padding: .75rem;
    color: var(--mv-component-text, var(--st-text-color));
}
.upload-control button {
    display: inline-flex; align-items: center; gap: .4rem; font: inherit;
    color: inherit; background: var(--mv-component-background, var(--st-background-color)); padding: .35rem .65rem;
    border: 1px solid var(--mv-component-border, var(--st-border-color, #ccd0d6)); border-radius: .5rem; cursor: pointer;
}
.upload-control button:focus-visible { outline: 2px solid var(--mv-component-focus, var(--st-primary-color)); }
.upload-control button:disabled { opacity: .55; cursor: default; }
.upload-control small, [role=status] { font-size: .875rem; }
[role=status]:empty { display: none; }
"""


def upload_markup(label, extensions, description):
    return (
        f'<label class="upload-label" for="chunked-source-file">{label}</label>'
        '<div class="upload-control">'
        f'<input type="file" id="chunked-source-file" accept="{extensions}" hidden>'
        '<button type="button" data-upload-trigger>'
        '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="2"><path d="M12 16V4m-5 5 5-5 5 5M4 16v4h16v-4"/></svg>'
        f'Upload</button><small>{description}</small></div><p role="status" aria-live="polite"></p>'
    )


universal_component = st.components.v2.component(
    "metricverity.universal_upload",
    html=upload_markup("Choose a file", ".csv,.tsv,.xlsx,.json,.jsonl,.ndjson,.pdf", "CSV, XLSX, JSON, TSV, PDF"),
    css=UPLOAD_CSS,
    js=JS,
)
reference_component = st.components.v2.component(
    "metricverity.reference_upload",
    html='<label>Choose a reference file <input type="file" accept=".csv,.tsv,.xlsx,.json,.jsonl,.ndjson"></label>'
         '<p role="status" aria-live="polite"></p>',
    css="label { display: grid; gap: .5rem; font: inherit; color: var(--mv-component-text, var(--st-text-color)); }",
    js=JS,
)

excel_component = st.components.v2.component(
    "metricverity.chunked_xlsx",
    html='<label>Choose a large XLSX workbook <input type="file" accept=".xlsx"></label>'
         '<p role="status" aria-live="polite"></p>',
    css="label { display: grid; gap: .5rem; font: inherit; color: var(--mv-component-text, var(--st-text-color)); }"
        "p { margin: .5rem 0 0; font-size: .875rem; }",
    js=JS,
)

json_component = st.components.v2.component(
    "metricverity.chunked_json",
    html='<label>Choose a large JSON file <input type="file" accept=".json,.jsonl,.ndjson"></label>'
         '<p role="status" aria-live="polite"></p>',
    css="label { display: grid; gap: .5rem; font: inherit; color: var(--mv-component-text, var(--st-text-color)); }"
        "p { margin: .5rem 0 0; font-size: .875rem; }",
    js=JS,
)

pdf_component = st.components.v2.component(
    "metricverity.chunked_pdf",
    html='<label>Choose a large PDF file <input type="file" accept=".pdf"></label>'
         '<p role="status" aria-live="polite"></p>',
    css="label { display: grid; gap: .5rem; font: inherit; color: var(--mv-component-text, var(--st-text-color)); }"
        "p { margin: .5rem 0 0; font-size: .875rem; }",
    js=JS,
)


def pdf_selection(upload):
    catalog = upload.pdf_catalog
    st.caption(f"{upload.name} · {upload.size:,} bytes received · {catalog['pages']:,} PDF pages · "
               f"{len(catalog['tables']):,} table candidates")
    if catalog["skipped"]:
        st.caption(f"{catalog['skipped']:,} detected grids could not be read as supported tables.")
    st.caption("Choose a ruled, selectable-text table. Matching layouts on consecutive pages are offered as a range. "
               "Narrow the range if those pages contain independent tables.")
    tables = {item["key"]: item for item in catalog["tables"]}

    def label(key):
        item = tables[key]
        pages = (f"Page {item['first']}" if item["first"] == item["last"] else
                 f"Pages {item['first']}–{item['last']}")
        return f"{pages} · table {key.split(':')[1]} · {' / '.join(item['headers'])} · {item['records']:,} records"

    selected = st.selectbox("PDF table", tuple(tables), index=None, format_func=label,
                            key=f"pdf-table:{upload.token}")
    if selected:
        table = tables[selected]
        first, last = table["first"], table["last"]
        if first != last:
            first, last = st.slider("Include PDF pages", min_value=first, max_value=last,
                                    value=(first, last), key=f"pdf-pages:{upload.token}:{selected}")
        if st.button("Preview PDF table"):
            with st.spinner("Extracting and staging the selected table…"):
                upload.select_pdf_table(selected, first, last)
    if upload.error:
        st.error(upload.error)


@st.cache_resource(scope="session", on_release=BrowserUpload.close, show_spinner=False)
def browser_upload():
    return BrowserUpload()


def render_browser_upload(*, excel=False, json_source=False, pdf=False, reference_upload=None, universal=False, reference_scope="main"):
    upload = reference_upload if reference_upload is not None else browser_upload()
    component_key = f"{KEY}-xlsx" if excel else f"{KEY}-json" if json_source else f"{KEY}-pdf" if pdf else KEY
    if universal:
        component_key = f"{KEY}-universal"
    if reference_upload is not None:
        component_key = f"{KEY}-reference:{reference_scope}"
    packet = st.session_state.get(component_key, {}).get("packet")
    if isinstance(packet, dict) and packet:
        status = st.empty()
        if packet.get("action") == "finish":
            status.caption("Validating the completed transfer and staging records…")

        def progress(count):
            if count % 5000 == 0:
                status.caption(f"Staged {count:,} source records…")

        upload.accept(packet, progress)
        status.empty()
    if upload.worksheets and upload.owner is None:
        st.caption(f"{upload.name} · {upload.size:,} bytes received · {len(upload.worksheets):,} worksheets")
        worksheet = st.selectbox("Worksheet", upload.worksheets, index=None, key=f"workbook-sheet:{upload.token}")
        if st.button("Preview worksheet", disabled=worksheet is None):
            with st.spinner("Staging the selected worksheet…"):
                upload.select_worksheet(worksheet)
        if upload.error:
            st.error(upload.error)
    if upload.json_paths and upload.owner is None:
        st.caption(f"{upload.name} · {upload.size:,} bytes received · {len(upload.json_paths):,} record collections")
        path = st.selectbox("Record path", upload.json_paths, index=None, key=f"json-path:{upload.token}")
        st.caption("Choose an array of records. Nested objects become path columns and arrays stay in their original record.")
        if st.button("Preview records", disabled=path is None):
            with st.spinner("Staging the selected records…"):
                upload.select_json_path(path)
        if upload.error:
            st.error(upload.error)
    if upload.pdf_catalog and upload.owner is None:
        pdf_selection(upload)
    if upload.owner is None:
        if not upload.worksheets and not upload.json_paths and not upload.pdf_catalog:
            widget = excel_component if excel else json_component if json_source else pdf_component if pdf else component
            if universal:
                widget = universal_component
            if reference_upload is not None:
                widget = reference_component
            widget(key=component_key, data=upload.snapshot(), on_packet_change=lambda: None)
        return
    st.success(f"{upload.name} · {upload.size:,} bytes transferred and validated")
    if universal:
        with upload.owner.reader(include_profile=False) as reader:
            st.caption(f"{reader.info.records:,} records · {reader.info.column_count:,} columns")
            if selection := reader.info.identity[3]:
                label = "Worksheet" if upload.worksheets else "Record path" if upload.json_paths else "PDF table"
                st.text(f"{label}: {selection}")
        return
    st.caption("Inspect the staged reference before connecting it." if reference_upload is not None else
               "Inspect the staged dataset before activating it as the workspace Original Dataset.")
    with upload.owner.reader() as reader:
        profile = reader.profile()
        if upload.pdf_catalog:
            st.caption(f"PDF table · {reader.info.identity[3]} · {upload.pdf_catalog['pages']:,} document pages")
        if upload.json_paths:
            st.caption(f"Record path · {reader.info.identity[3]}")
        if upload.worksheets:
            st.caption(f"Worksheet · {reader.info.identity[3]}")
            notes = upload.owner.xlsx_formula_counts
            st.caption(f"Formula cells · {notes['cached']:,} cached values imported · "
                       f"{notes['uncached']:,} missing cached values kept blank. Formulas are not recalculated.")
        st.caption(f"Source SHA-256 {reader.info.identity[2]}")
        for column, label, value in zip(st.columns(4), ["Records", "Columns", "Missing cells", "Duplicates"],
                                       [reader.info.records, reader.info.column_count, profile["quality"]["missing"],
                                        profile["quality"]["duplicates"]], strict=True):
            column.metric(label, f"{value:,}")
        columns = [{**row, "Expected type": profile["schema"][row["Column"]].expected}
                   for row in profile["columns"]]
        st.dataframe(columns, hide_index=True)
        if st.toggle("View Full Dataset", key=f"chunked-records:{reader.info.stage_id}"):
            disk_dataset_viewer(reader)
    units_per_mib = 1024**2 if sys.platform == "darwin" else 1024
    st.caption(f"Transfer {upload.transfer_seconds:.2f} s · Staging {upload.stage_seconds:.2f} s · "
               f"Server process peak RSS {getrusage(RUSAGE_SELF).ru_maxrss / units_per_mib:.1f} MiB")
    if upload.pdf_catalog:
        peak = max(upload.pdf_catalog["peak_bytes"], upload.owner.pdf_notes["peak_bytes"]) / 1024**2
        st.caption(f"PDF discovery {upload.pdf_catalog_seconds:.2f} s · PDF worker peak RSS {peak:.1f} MiB")
