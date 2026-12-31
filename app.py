"""Streamlit entry point for the MetricVerity AI workspace."""

from hashlib import sha256
from pathlib import Path
import sqlite3

import streamlit as st

from metricverity.api_ui import close_api_dialog, render_api_connection
from metricverity.preferences import DISPLAY
from metricverity.preference_state import active_preferences
from metricverity.settings_ui import settings_workspace
from metricverity.automation import models, source_event
from metricverity.automation_config import CONNECTION, SCHEMA
from metricverity.automation_ui import management_workspace
from metricverity.branding_ui import application_footer, application_header
from metricverity.browser_upload_ui import browser_upload, render_browser_upload
from metricverity.dataset_state import (
    DiskSource, activate_disk_source, bind_dataset_versions, confirmed_business_roles, confirmed_columns, resolve_dataset, set_active_version,
)
from metricverity.disk_cleaning_ui import disk_cleaning_workspace
from metricverity.disk_formula_ui import disk_formula_workspace
from metricverity.database_ui import close_database_dialog, render_database_connection
from metricverity.disk_analytics_ui import disk_analytics_workspace
from metricverity.disk_report_ui import disk_report_workspace
from metricverity.disk_workspace_ui import disk_restore_controls, restore_upload
from metricverity.formatting import count
from metricverity.ingestion import (
    FILE_FORMATS, MAX_BYTES, FileInputError, file_extension, open_excel, read_csv, read_upload,
)
from metricverity.schema import header_type, label_key
from metricverity.cleaning_ui import cleaning_workspace
from metricverity.modelling_ui import modelling_workspace
from metricverity.navigation import ALIASES, LABELS, NAVIGATION, saved_route
from metricverity.navigation_ui import workspace_navigation, workspace_position
from metricverity.insights_ui import insights_workspace
from metricverity.disk_insights_ui import INPUT as DISK_INSIGHTS_INPUT, disk_insights_workspace
from metricverity.analytics_ui import analytics_workspace
from metricverity.profile_ui import disk_profile_workspace, profile_workspace
from metricverity.profiling import BUSINESS_COLUMNS
from metricverity.remote_csv import import_public_csv
from metricverity.review import Review
from metricverity.report_workspace_ui import reports_workspace
from metricverity.report_source_capture import collect_source_report
from metricverity.staged_csv import read_staged_upload, upload_memory_budget
from metricverity.staged_dataset import DatasetQueryError
from metricverity.staged_workspace import sync_stage
from metricverity.working_copy_ui import make_working_copy
from metricverity.workspace import WorkspaceSource
from metricverity.workspace_library import library_available
from metricverity.workspace_library_ui import clear_library_action
from metricverity.workspace_ui import CONTENTS, active_work_is_dirty, apply_pending_workspace, capture_workspace
from metricverity.workspace_changes import mark_saved
from metricverity.workspace_unload import render_workspace_unload


SAMPLE_DIRECTORY = Path(__file__).parent / "data"
SAMPLES = {
    "Synthetic Sales": "synthetic_sales.csv",
    "HR Employees": "synthetic_hr_employees.csv",
    "Inventory": "synthetic_inventory.csv",
    "Monthly Expenses": "synthetic_monthly_expenses.csv",
}

SOURCE_CARDS = (
    ("Upload File", "Upload a CSV, XLSX, JSON, TSV or PDF file.", "upload_file"),
    ("Sample Dataset", "Explore a built-in synthetic dataset.", "science"),
    ("Import from URL", "Load a direct public HTTPS CSV.", "link"),
    ("Database Connection", "Import a PostgreSQL, MySQL or SQLite table with read-only access.", "database"),
    ("API Connection", "Import records from an HTTPS API.", "api"),
    ("Restore Workspace", "Resume a saved MetricVerity workspace.", "restore"),
)


def navigate(page):
    views = st.session_state.get("open-dataset-views", {})
    views.clear()
    st.session_state.pop("portable-download", None)
    st.session_state.pop("disk-export-prepared", None)
    for key in ("confirm_workspace_reset", "reset-download-entry", "reset-download-clicked"):
        st.session_state.pop(key, None)
    clear_library_action(st.session_state)
    close_source_dialog()
    st.session_state["workspace-page"] = page



def continue_from_upload():
    state = st.session_state
    if state.get("loaded-dataset") is None:
        return
    if bind_dataset_versions(state).working is None:
        set_active_version(state, "Original")
    navigate("Dataset profile")


def close_source_dialog():
    if st.session_state.get("source-dialog") == "API Connection":
        close_api_dialog()
    if st.session_state.pop("db-dialog-active", False):
        close_database_dialog()
    if st.session_state.pop("disk-restore-open", False):
        restore_upload().reset()
    if st.session_state.pop("chunked-upload-open", False):
        browser_upload().reset()
    st.session_state.pop("source-dialog", None)
    st.session_state.pop("replacement-candidate", None)


def select_import(source):
    st.session_state["import-mode"] = source
    st.session_state["source-dialog"] = source


def import_workspace():
    state = st.session_state
    mode = state.get("import-mode", "Sample Dataset")
    with st.container(key="source-options"):
        for start in range(0, len(SOURCE_CARDS), 2):
            for column, (label, description, icon) in zip(st.columns(2), SOURCE_CARDS[start:start + 2]):
                with column, st.container(key=f"source-option-{icon}"):
                    st.button(label, icon=f":material/{icon}:", width="stretch", key=f"source-card:{label}",
                              type="primary" if mode == label else "secondary",
                              help=description, on_click=select_import, args=(label,))
                    st.caption(description)
    if dialog := state.get("source-dialog"):
        st.dialog(dialog, on_dismiss=close_source_dialog)(source_controls)(dialog)


def source_controls(mode):
    if st.button("Cancel", key="cancel-source-dialog"):
        close_source_dialog()
        st.rerun()
    try:
        if mode in {"Database Connection", "API Connection"}:
            def activate(source):
                activate_disk_source(st.session_state, source)
                close_source_dialog()

            render = render_database_connection if mode == "Database Connection" else render_api_connection
            render(confirm_dataset_replacement, activate)
            return
        if mode == "Restore Workspace":
            st.session_state["disk-restore-open"] = True
            disk_restore_controls()
            return
        candidate = st.session_state.get("replacement-candidate")
        if candidate is not None:
            loaded = candidate
        elif mode == "Sample Dataset":
            st.caption("These synthetic datasets include intentional data quality issues.")
            sample = st.selectbox("Sample dataset", list(SAMPLES), index=None, key="sample-input")
            if sample is None:
                return
            loaded = load_sample(sample)
        elif mode == "Upload File":
            st.session_state["chunked-upload-open"] = True
            render_browser_upload(universal=True)
            upload = browser_upload()
            if upload.owner is None:
                return
            with upload.owner.reader() as reader:
                identity = reader.info.identity
                records = reader.info.records
            if not confirm_dataset_replacement(identity):
                return
            legacy = small_workspace_upload(upload, identity, records)
            if legacy is None:
                upload.promote(lambda source: activate_disk_source(st.session_state, source))
                close_source_dialog()
                st.rerun()
            source, raw = legacy
            st.session_state["loaded-dataset"] = (source, raw)
            close_source_dialog()
            st.rerun()
        elif mode == "Import from URL":
            with st.form("url_import"):
                remote_url = st.text_input("Public HTTPS CSV URL", max_chars=4096,
                                           value=st.session_state.get("submitted-url", ""))
                load_url = st.form_submit_button("Load Dataset", type="primary")
            if not load_url:
                return
            progress = st.empty()
            progress.caption("Connecting to the dataset URL…")
            try:
                filename, content, raw = import_public_csv(
                    remote_url,
                    download_progress=lambda received, total: progress.caption(
                        f"Downloaded {received:,}" + (f" of {total:,} bytes…" if total is not None else " bytes…")
                    ),
                    parse_progress=lambda rows: progress.caption(f"Validated {rows:,} source records…"),
                )
            finally:
                progress.empty()
            loaded = source_dataset(("Import from URL", sha256(remote_url.strip().encode()).hexdigest()),
                                    filename, content, raw)
            st.session_state["submitted-url"] = remote_url
        else:
            st.info(f"{mode} is planned.")
            return
    except FileInputError as error:
        if mode == "Import from URL":
            source_event(st.session_state, CONNECTION, "Public HTTPS data source",
                         "A validated public CSV import did not complete.",
                         "Check the public CSV address, availability and supported file limits.")
        st.error(str(error))
        return
    except (DatasetQueryError, sqlite3.Error, OSError):
        if mode != "Upload File" or not st.session_state.get("chunked-upload-open"):
            raise
        st.error("The verified stage could not be opened. Close the dialog and upload the file again.")
        return

    previous = st.session_state.get("loaded-dataset")
    if previous:
        old_source, old_raw = previous
        new_source, new_raw = loaded
        if old_source.identity != new_source.identity:
            st.session_state["replacement-candidate"] = loaded
            if not confirm_dataset_replacement(new_source.identity):
                return
        old_kind, old_name, _, old_sheet = old_source.identity
        new_kind, new_name, _, new_sheet = new_source.identity
        same_upload = isinstance(old_kind, tuple) and isinstance(new_kind, tuple) and (
            old_kind[0] == new_kind[0] == "Upload File" and old_name == new_name)
        same_remote = isinstance(old_kind, tuple) and old_kind == new_kind and old_kind[0] == "Import from URL"
        old_columns = [column for column, _, _ in old_source.schema] if isinstance(old_source, DiskSource) else old_raw
        if (same_upload or same_remote) and old_sheet == new_sheet and list(old_columns) != list(new_raw):
            prior = st.session_state.get("automation-workspaces", {}).get(old_source.identity)
            if prior is not None:
                models(st.session_state, new_source.identity)["preferences"] = list(prior["preferences"])
            added = [column for column in new_raw if column not in old_columns]
            removed = [column for column in old_columns if column not in new_raw]
            issue = (f"Added fields: {', '.join(added) or 'none'}. Removed fields: {', '.join(removed) or 'none'}."
                     if added or removed else "The imported column order has changed.")
            source_event(st.session_state, SCHEMA, new_name, issue, "Confirm the mappings for the imported version.",
                         identity=new_source.identity)
    st.session_state["loaded-dataset"] = loaded
    close_source_dialog()
    st.rerun()


def confirm_dataset_replacement(identity):
    current = st.session_state.get("loaded-dataset")
    if current is None:
        return st.button("Activate Original Dataset", key="confirm-source-replacement", type="primary")
    st.text(f"Replace {current[0].identity[1]} with {identity[1]}?")
    if active_work_is_dirty(st.session_state):
        st.warning("Replacing the active dataset discards its unsaved changes.")
    return st.button("Replace active dataset", key="confirm-source-replacement")


def source_dataset(locator, filename, content, raw, worksheet=None):
    identity = (locator, filename, sha256(content).hexdigest(), worksheet)
    return WorkspaceSource(identity, content), raw


def load_sample(sample):
    filename = SAMPLES[sample]
    content = (SAMPLE_DIRECTORY / filename).read_bytes()
    return source_dataset("Sample datasets", filename, content, read_csv(filename, content))


def small_workspace_upload(upload, identity, records):
    """Keep established DataFrame workflows for compatible small sources."""
    from metricverity.ingestion import MAX_RECORDS

    if upload.size > MAX_BYTES or records > MAX_RECORDS:
        return None
    name = identity[1]
    extension = name.rsplit(".", 1)[-1].casefold()
    if extension not in {"csv", "tsv", "xlsx", "json"}:
        return None
    content = upload.source_path.read_bytes()
    try:
        if extension == "xlsx":
            if identity[3] is None or upload.owner.xlsx_formula_counts["uncached"]:
                return None
            with open_excel(content) as workbook:
                raw = workbook.read(identity[3])
        elif extension == "json" and identity[3] != "$":
            return None
        else:
            raw = read_upload(name, content)
        with upload.owner.reader() as reader:
            if len(raw) != records or tuple(raw.columns) != reader.info.columns:
                return None
    except FileInputError:
        return None
    legacy_identity = (*identity[:3], None if extension == "json" else identity[3])
    return WorkspaceSource(legacy_identity, content), raw


def upload_dataset(*, key="source-file", reuse_active=True, staged_delimited=True):
    max_upload_size = None if staged_delimited else MAX_BYTES // (1024 * 1024)
    upload = st.file_uploader("Choose a file", type=list(FILE_FORMATS), max_upload_size=max_upload_size, key=key)
    if staged_delimited:
        st.caption("CSV or TSV · subject to server capacity. Excel (.xlsx) and JSON · up to 2 MiB.")
    else:
        st.caption("CSV, Excel (.xlsx), JSON or TSV · up to 2 MiB")
    if upload is not None:
        filename = upload.name
        locator = ("Upload File", upload.file_id)
        extension = file_extension(filename)
        if staged_delimited and extension in {"csv", "tsv"}:
            progress = st.empty()
            progress.caption("Preparing dataset upload…")
            try:
                raw = read_staged_upload(
                    upload, extension, memory_budget=upload_memory_budget(),
                    progress=lambda rows: progress.caption(f"Validated {rows:,} source records…"),
                )
                return source_dataset(locator, filename, upload.getvalue(), raw)
            finally:
                progress.empty()
        content = upload.getvalue()
        if extension != "xlsx":
            return source_dataset(locator, filename, content, read_upload(filename, content))
        return load_worksheet(locator, filename, content, key=key)

    active = st.session_state.get("loaded-dataset") if reuse_active else None
    if active and active[0].identity[3] is not None:
        source, _ = active
        locator, filename, _, worksheet = source.identity
        return load_worksheet(locator, filename, source.content, current=worksheet)
    return None


def load_worksheet(locator, filename, content, *, current=None, key="source-file"):
    with open_excel(content) as excel:
        if len(excel.worksheets) == 1:
            if current is not None:
                return None
            worksheet = excel.worksheets[0]
        else:
            if current is not None:
                st.caption(f"Or choose another worksheet in {filename}. Current worksheet · {current}")
            worksheet = st.selectbox("Worksheet", excel.worksheets, index=None,
                                     key=f"{key}:worksheet:{locator!r}", placeholder="Select a worksheet to load")
            if worksheet is None:
                return None
        return source_dataset(locator, filename, content, excel.read(worksheet), worksheet)


def dataset_name(source):
    kind, filename, _, _ = source.identity
    if isinstance(kind, tuple) and kind[0] == "Database Connection":
        return filename.removesuffix(".mvdb")
    if kind == "Sample datasets":
        return next((label for label, sample in SAMPLES.items() if sample == filename), filename)
    return filename


def selected_dataset(source, raw):
    kind, filename, _, worksheet = source.identity
    origin = kind[0] if isinstance(kind, tuple) else kind
    state = st.session_state
    if isinstance(source, DiskSource):
        with source.owner.reader() as reader:
            quality = reader.profile()["quality"]
            records, columns = reader.info.records, reader.info.column_count
            missing, duplicates = quality["missing"], quality["duplicates"]
    else:
        revision = state["dataset_versions"].effective_revision(state["dataset_versions"].original_review)
        if state.get("summary-revision") != revision or "dataset-summary" not in state:
            state["summary-revision"] = revision
            missing = sum(values.str.strip().eq("").sum() for _, values in raw.items())
            state["dataset-summary"] = int(missing), int(raw.duplicated().sum())
        missing, duplicates = state["dataset-summary"]
        records, columns = len(raw), len(raw.columns)

    with st.container(border=True, key="selected-dataset"):
        st.subheader("Selected Dataset", anchor=False)
        st.text(dataset_name(source))
        disk_json = isinstance(source, DiskSource) and filename.lower().endswith((".json", ".jsonl", ".ndjson"))
        disk_pdf = isinstance(source, DiskSource) and filename.lower().endswith(".pdf")
        details = ([dataset_name(source), source.owner.database_provider, origin] if origin == "Database Connection" else
                   [filename, "PDF" if disk_pdf else "JSON" if disk_json else FILE_FORMATS[file_extension(filename)], origin])
        if worksheet is not None:
            details.append(f"{'PDF table' if disk_pdf else 'Record path' if disk_json else 'Worksheet'}: {worksheet}")
        st.caption(" · ".join(details))
        if state.get("active-version") == "Cleaned":
            st.caption("Working Copy is active. This source preview shows the Original Dataset.")
        with st.container(key="dataset-metrics"):
            for card, (label, value) in zip(st.columns(4), (
                ("Records", records), ("Columns", columns),
                ("Missing cells", missing), ("Duplicate records", duplicates),
            )):
                card.metric(label, count(value), border=True)


def main() -> None:
    st.set_page_config(page_title="MetricVerity AI", layout="wide")
    state = st.session_state
    apply_pending_workspace()
    DISPLAY.set(active_preferences())
    initial = st.query_params.get("workspace", "upload")
    route = state.get("workspace-page", initial)
    page = state["workspace-page"] = ALIASES.get(route, route)
    if page not in LABELS:
        page = "upload"
        navigate(page)
    with st.sidebar:
        st.html('<p class="workspace-nav-label">Workspaces</p>')
        for route, label, icon in NAVIGATION:
            st.button(label, icon=f":material/{icon}:" if route != "settings" else None,
                      key=f"nav:{route}", width="stretch", type="primary" if route == page else "secondary",
                      on_click=navigate, args=(route,))

    application_header()
    if page in {"Dataset profile", "Business impact"}:
        workspace_position(page)
    st.title(LABELS[page], anchor=False)
    if page == "Dataset profile":
        st.caption("Inspect the active dataset, review its quality, and map columns for supported analyses.")
    if notice := state.pop("workspace_notice", None):
        st.success(notice)
    if error := state.pop("working-copy-error", None):
        st.error(error)
    if state.pop("working-copy-created", False):
        st.success("Working Copy created. The Original Dataset is unchanged.")
    if "loaded-dataset" not in state and page not in {"management", "settings"}:
        state["loaded-dataset"] = None if library_available() else load_sample(next(iter(SAMPLES)))
        if state["loaded-dataset"] is not None:
            state["initial-sample-baseline"] = state["loaded-dataset"][0].identity
    if page == "upload":
        st.caption("Choose your data source to begin your analysis.")
        import_workspace()
    versions = bind_dataset_versions(state)
    source = versions.raw.source if versions else None
    disk = isinstance(source, DiskSource)
    question_key = "navigation-disk-question"
    saved_question = state.get(question_key)
    if not disk or saved_question and source.identity != saved_question[0]:
        state.pop(question_key, None)
    elif page == "Business impact" and saved_question:
        state[DISK_INSIGHTS_INPUT] = state.pop(question_key)[1]
    elif page != "Business impact" and DISK_INSIGHTS_INPUT in state:
        # Hidden Streamlit widgets are cleared after the run.
        state[question_key] = (source.identity, state[DISK_INSIGHTS_INPUT])
    browser_upload().retire_inactive(source)
    if "legacy-reference-owner" in state:
        from metricverity.disk_relationship_ui import legacy_references
        legacy_references().retire(source.identity if source is not None else None)
    raw = resolve_dataset(state, "Original").frame if source is not None and not disk else None
    if source is None or page != "Dataset profile":
        state.pop("profile-read", None)
        sync_stage()
    if page == "upload":
        if source:
            selected_dataset(source, raw)
    elif page == "settings":
        review = state.get("cleaning_review") if source and not disk else None
        settings_workspace(source, review, disk=disk)
    elif disk:
        if page == "Dataset profile":
            state["last-data-page"] = page
            disk_profile_workspace(source, dataset_name(source))
            collect_source_report(source, page)
        elif page == "Cleaning and audit":
            state["last-data-page"] = page
            disk_cleaning_workspace(source)
            collect_source_report(source, page)
        elif page == "management":
            management_workspace(source, None, None, {}, "Dataset profile")
        elif page == "Export & Reports":
            disk_report_workspace(source, versions)
        elif page == "Overview":
            disk_analytics_workspace(source, versions)
        elif page == "modelling":
            disk_formula_workspace(source, versions)
        elif page == "Business impact":
            disk_insights_workspace(source, versions, dataset_name(source))
        else:
            st.info("The active disk-backed dataset supports Profile & Validate Data and Clean & Transform Data. "
                    "This workspace requires the next disk-backed migration.")
    elif page == "management":
        review = state.get("cleaning_review", Review(dataset=repr(source.identity))) if source else None
        confirmed = confirmed_columns(state, resolve_dataset(state).frame.columns) if source else {}
        management_workspace(source, raw, review, confirmed, saved_route(
            state.get("last-data-page", "Dataset profile")))
    elif source is None:
        st.info("Choose a data source in Upload & Connect Data to begin.")
    else:
        state["last-data-page"] = page
        render_workspace(source, raw, page)
    workspace_navigation(
        page, navigate, upload_ready=source is not None,
        make_copy=make_working_copy, continue_upload=continue_from_upload,
        has_copy=versions is not None and versions.working is not None,
        show_position=page not in {"Dataset profile", "Business impact"},
    )
    from metricverity.hosted_download import render as render_download
    from metricverity.workspace_download import local_streaming

    if not local_streaming():
        render_download()
    application_footer()
    initial_sample = state.pop("initial-sample-baseline", None)
    if source is not None and source.identity == initial_sample:
        mark_saved(state, capture_workspace(state, source, raw, page, "Active workspace", CONTENTS))
    render_workspace_unload(active_work_is_dirty(state))


def render_workspace(source, raw, workspace):
    identity = source.identity
    source_kind, filename, dataset_key, worksheet = identity
    if st.session_state.get("restored_workspace", (None,))[0] is source:
        st.caption("Restored workspace · Original source: " +
                   (source_kind[0] if isinstance(source_kind, tuple) else source_kind))
    if workspace not in {"modelling", "Business impact", "Dataset profile", "Cleaning and audit", "Overview"}:
        extension = file_extension(filename)
        dimensions = f" · {count(len(raw))} records · {count(len(raw.columns))} columns"
        sheet_label = f" · Worksheet: {worksheet}" if worksheet is not None else ""
        st.text(f"{filename} · {FILE_FORMATS[extension]}{sheet_label}{dimensions}")
    review = st.session_state.get("cleaning_review", Review(dataset=repr(identity)))
    if workspace == "Business impact":
        role = st.session_state.get("active-version", "Original")
        insights_workspace(dataset_name(source), raw, confirmed_business_roles(st.session_state, role), review)
        return
    headers = list(resolve_dataset(st.session_state).frame.columns)
    confirmed = confirmed_columns(st.session_state, headers)
    mapping = analytical_mapping(confirmed)
    if workspace == "Cleaning and audit":
        identifiers = {column for role, column in confirmed.items()
                       if header_type(label_key(role)) == "Identifier"}
        cleaning_workspace(raw, mapping, identifiers)
        collect_source_report(source, workspace)
        return
    if workspace == "modelling":
        modelling_workspace(
            source, raw, mapping, review, dataset_name=dataset_name, samples=SAMPLES,
            load_sample=load_sample,
        )
        return
    if workspace == "Overview":
        analytics_workspace(dataset_name(source), mapping, review)
        return
    if workspace == "Export & Reports":
        reports_workspace(raw, mapping, review, confirmed=confirmed)
        return
    profile_workspace(source, dataset_name(source))
    collect_source_report(source, workspace)


def analytical_mapping(mapping):
    return {role: column for role, column in mapping.items() if role in BUSINESS_COLUMNS}


if __name__ == "__main__":
    main()
