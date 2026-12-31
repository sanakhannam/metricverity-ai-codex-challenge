"""Database Connection controls in the existing Upload & Connect dialog."""

from resource import RUSAGE_SELF, getrusage
import sys

import streamlit as st

from metricverity.database_provider_ui import provider_fields
from metricverity.database_ingestion import ConnectionSettings, DatabaseImport, PROVIDERS
from metricverity.dataset_viewer import disk_dataset_viewer
from metricverity.ingestion import FileInputError
from metricverity.postgres_provider import PostgreSQL
from metricverity.mysql_provider import MySQL
from metricverity.sqlite_provider import SQLite, SQLiteSettings
from metricverity.browser_upload import BrowserUpload
from metricverity.browser_upload_ui import JS, UPLOAD_CSS, upload_markup


ADAPTERS = {"PostgreSQL": (PostgreSQL, 5432), "MySQL": (MySQL, 3306)}


sqlite_component = st.components.v2.component(
    "metricverity.sqlite_database_upload",
    html=upload_markup("Choose a SQLite database file", ".db,.sqlite,.sqlite3", "DB, SQLITE, SQLITE3"),
    css=UPLOAD_CSS,
    js=JS,
)


@st.cache_resource(scope="session", on_release=BrowserUpload.close, show_spinner=False)
def sqlite_upload():
    return BrowserUpload(database=True)


def sqlite_fields():
    upload = sqlite_upload()
    key = "sqlite-database-transfer"
    upload.accept(st.session_state.get(key, {}).get("packet"))
    if upload.source_path is None:
        sqlite_component(key=key, data=upload.snapshot(), on_packet_change=lambda: None)
        return None, False, False
    st.caption(f"{upload.name} · {upload.size:,} bytes received")
    test, connect = st.columns(2)
    return (SQLiteSettings(upload.source_path), test.button("Test Connection"),
            connect.button("Connect", type="primary"))


@st.cache_resource(scope="session", on_release=DatabaseImport.cancel, show_spinner=False)
def database_import():
    return DatabaseImport()


def close_database_dialog():
    database_import().cancel()
    state = st.session_state
    if state.pop("sqlite-dialog-active", False):
        sqlite_upload().reset()
    for key in tuple(state):
        if key.startswith("db-extra-"):
            state.pop(key, None)
    for key in ("db-connection-settings", "db-schemas", "db-password", "db-test-note", "db-schema", "db-table"):
        state.pop(key, None)


def render_database_connection(confirm, activate):
    state = st.session_state
    job = database_import()
    state["db-dialog-active"] = True
    if job.running():
        database_progress()
        return
    if job.candidate is not None:
        database_preview(confirm, activate)
        return
    if job.error:
        st.error(job.error)

    kind = st.selectbox("Database Type", PROVIDERS, key="db-provider")
    if kind == "SQLite":
        state["sqlite-dialog-active"] = True
        provider = SQLite()
        settings, tested, connected = sqlite_fields()
        if settings is None:
            return
    elif kind not in ADAPTERS:
        try:
            provider, settings, tested, connected = provider_fields(kind)
        except FileInputError as error:
            state.pop("db-connection-settings", None)
            state.pop("db-schemas", None)
            st.error(str(error))
            return
        if settings is None:
            return
    else:
        adapter, default_port = ADAPTERS[kind]
        provider = adapter()
        with st.form("database-connection"):
            host, port = st.columns([3, 1])
            hostname = host.text_input("Host", placeholder="localhost", max_chars=253, key="db-host")
            number = port.number_input("Port", 1, 65535, default_port, step=1, key=f"db-port:{kind}")
            database = st.text_input("Database name", max_chars=255, key="db-name")
            username = st.text_input("Username", max_chars=255, key="db-username")
            password = st.text_input("Password", type="password", max_chars=1024, key="db-password")
            tls = st.selectbox("TLS mode", ("verify-full", "disable"),
                               format_func={"verify-full": "Verify certificate and hostname", "disable": "Local loopback without TLS"}.get,
                               key="db-tls")
            test, connect = st.columns(2)
            tested = test.form_submit_button("Test Connection")
            connected = connect.form_submit_button("Connect", type="primary")
        settings = ConnectionSettings(hostname, int(number), database, username, password, tls)
    if tested or connected:
        state.pop("db-test-note", None)
        state.pop("db-connection-settings", None)
        state.pop("db-schemas", None)
        try:
            if connected:
                schemas = provider.schemas(settings)
                state["db-connection-settings"] = (kind, settings)
                state["db-schemas"] = schemas
            else:
                provider.test(settings)
                state["db-test-note"] = (f"{kind} connection verified in a read-only transaction."
                                         if kind in ADAPTERS or kind == "SQLite" else
                                         f"{kind} passed the connection check. Live ingestion acceptance remains pending.")
        except FileInputError as error:
            st.error(str(error))
            return
    if note := state.get("db-test-note"):
        st.success(note)
    if state.get("db-connection-settings") != (kind, settings):
        return
    st.success(f"Connected to {kind} for read-only access.")
    schemas = state["db-schemas"]
    if not schemas:
        st.info(f"This account has no readable {kind} tables.")
        return
    schema = st.selectbox("Schema", schemas, index=None, key="db-schema")
    if schema is None:
        return
    try:
        tables = provider.tables(settings, schema)
        if not tables:
            st.info("This schema currently has no readable tables.")
            return
        table = st.selectbox("Table", tables, index=None, format_func=lambda item: item.name, key=f"db-table:{kind}:{schema}")
        if table is None:
            return
        columns = provider.describe(settings, table)
    except FileInputError as error:
        st.error(str(error))
        return
    st.dataframe([{"Column": item.name, f"{kind} type": item.data_type, "Primary key": item.primary}
                  for item in columns], hide_index=True)
    st.caption("Preview the complete staged table before replacing the active dataset. Source IDs follow primary-key "
               "order when available and remain stable within the imported snapshot.")
    if kind == "Google BigQuery" and not settings.approve_data_reads:
        st.info("Approve possible table-data charges in the connection form, then Connect before staging.")
        return
    if st.button("Stage table for preview", type="primary"):
        job.start(provider, settings, table)
        st.rerun(scope="app")


@st.fragment(run_every=0.5)
def database_progress():
    job = database_import()
    if job.running():
        st.caption(job.status or "Finishing database staging…")
    else:
        st.rerun(scope="app")


def database_preview(confirm, activate):
    job = database_import()
    source = job.candidate
    st.success(f"The complete {source.owner.database_provider} table is staged. Review it before activation.")
    with source.owner.reader() as reader:
        quality = reader.profile()["quality"]
        for card, label, value in zip(st.columns(4), ("Records", "Columns", "Missing cells", "Duplicates"),
                                      (reader.info.records, reader.info.column_count, quality["missing"],
                                       quality["duplicates"]), strict=True):
            card.metric(label, f"{value:,}")
        divisor = 1024**2 if sys.platform == "darwin" else 1024
        st.caption(f"Snapshot and staging {job.elapsed:.2f} s · {source.size_bytes:,} snapshot bytes · "
                   f"Server process peak RSS {getrusage(RUSAGE_SELF).ru_maxrss / divisor:.1f} MiB")
        disk_dataset_viewer(reader)
    if st.button("Choose another table"):
        job.cancel()
        st.rerun(scope="app")
    if confirm(source.identity):
        from metricverity.browser_upload_ui import browser_upload

        job.publish(browser_upload().adopt, lambda: activate(source))
        st.rerun(scope="app")
