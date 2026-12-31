"""Connection forms for providers awaiting live acceptance."""

import os

import streamlit as st

from metricverity.bigquery_provider import BigQuery, BigQuerySettings
from metricverity.database_ingestion import ConnectionSettings
from metricverity.ingestion import FileInputError
from metricverity.oracle_provider import Oracle
from metricverity.snowflake_provider import Snowflake, SnowflakeSettings
from metricverity.sqlserver_provider import SQLServer


ADAPTERS = {
    "Microsoft SQL Server": (SQLServer, 1433),
    "Oracle Database": (Oracle, 2484),
    "Snowflake": (Snowflake, None),
    "Google BigQuery": (BigQuery, None),
}
SETUP = {
    "Microsoft SQL Server": "Install pyodbc and Microsoft ODBC Driver 18. Use an authorized SQL Server fixture, a trusted certificate and a SELECT-only login.",
    "Oracle Database": "Install python-oracledb in Thin mode. Configure METRICVERITY_ORACLE_SERVER_CERT_DN and the trusted CA. Use a SELECT-only account and a TCPS service.",
    "Snowflake": "Install the official Snowflake connector and configure METRICVERITY_SNOWFLAKE_ACCOUNTS. Use an authorized account, an OAuth token and a read-only role.",
    "Google BigQuery": "Install google-cloud-bigquery and configure METRICVERITY_BIGQUERY_PROJECTS and operator-managed Application Default Credentials with read-only access.",
}


def bigquery_credentials(project):
    allowed = {name.strip() for name in os.environ.get("METRICVERITY_BIGQUERY_PROJECTS", "").split(",") if name.strip()}
    if project not in allowed:
        raise FileInputError("Configure the authorized BigQuery project on the application host.")
    try:
        import google.auth
        from google.auth.exceptions import GoogleAuthError
    except ImportError:
        raise FileInputError("Install the official Google Cloud BigQuery client.") from None
    try:
        credentials, _ = google.auth.default(scopes=("https://www.googleapis.com/auth/bigquery.readonly",))
        return credentials
    except GoogleAuthError:
        raise FileInputError("Configure authorized read-only Application Default Credentials on the application host.") from None


def provider_fields(kind):
    adapter, default_port = ADAPTERS[kind]
    st.caption(SETUP[kind])
    with st.form(f"db-extra-form:{kind}"):
        if kind == "Google BigQuery":
            project = st.text_input("Project", key="db-extra-project")
            dataset = st.text_input("Dataset (optional)", key="db-extra-dataset")
            approved = st.checkbox("I explicitly approve table-data reads that may incur charges.",
                                   key="db-extra-bq-approval")
        elif kind == "Snowflake":
            account = st.text_input("Account identifier", key="db-extra-account")
            warehouse = st.text_input("Warehouse", key="db-extra-warehouse")
            database = st.text_input("Database", key="db-extra-snow-database")
            schema = st.text_input("Schema (optional)", key="db-extra-snow-schema")
            role = st.text_input("Read-only role", key="db-extra-role")
            username = st.text_input("Username", key="db-extra-snow-user")
            token = st.text_input("OAuth access token", type="password", key="db-extra-token")
            settings = SnowflakeSettings(account, warehouse, database, schema, role, username, token)
        else:
            host, port = st.columns([3, 1])
            hostname = host.text_input("Host", max_chars=253, key=f"db-extra-host:{kind}")
            number = port.number_input("Port", 1, 65535, default_port, step=1, key=f"db-extra-port:{kind}")
            database = st.text_input("Service name" if kind == "Oracle Database" else "Database name",
                                     max_chars=255, key=f"db-extra-database:{kind}")
            username = st.text_input("Username", max_chars=255, key=f"db-extra-user:{kind}")
            password = st.text_input("Password", type="password", max_chars=1024, key=f"db-extra-password:{kind}")
            st.caption("Verified TLS required.")
            settings = ConnectionSettings(hostname, int(number), database, username, password)
        test, connect = st.columns(2)
        tested = test.form_submit_button("Test Connection")
        connected = connect.form_submit_button("Connect", type="primary")
    if kind == "Google BigQuery":
        cache = st.session_state.get("db-extra-credentials")
        if tested or connected:
            st.session_state.pop("db-extra-credentials", None)
            cache = project, bigquery_credentials(project)
            st.session_state["db-extra-credentials"] = cache
        if not cache or cache[0] != project:
            return adapter(), None, tested, connected
        settings = BigQuerySettings(project, dataset, cache[1], approved)
    return adapter(), settings, tested, connected
