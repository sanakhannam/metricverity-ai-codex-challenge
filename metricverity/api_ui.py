"""Upload & Connect controls for API ingestion."""

import json

import streamlit as st

from metricverity.api_ingestion import APIImport, APISettings, inspect_response
from metricverity.api_transport import request_headers
from metricverity.browser_upload_ui import browser_upload
from metricverity.dataset_viewer import disk_dataset_viewer
from metricverity.ingestion import FileInputError


@st.cache_resource(scope="session", on_release=APIImport.cancel, show_spinner=False)
def api_import():
    return APIImport()


def close_api_dialog():
    api_import().cancel()
    for key in tuple(st.session_state):
        if key.startswith("api-dialog-"):
            st.session_state.pop(key, None)


@st.fragment(run_every=0.5)
def api_progress():
    job = api_import()
    if job.running():
        st.caption(job.status or "Finishing API staging…")
    else:
        st.rerun(scope="app")


def pairs(text):
    def unique(items):
        if len(dict(items)) != len(items):
            raise ValueError
        return dict(items)

    try:
        options = json.loads(text or "{}", object_pairs_hook=unique)
        if not isinstance(options, dict) or any(not isinstance(value, str) for value in options.values()):
            raise ValueError
        return options
    except ValueError:
        raise FileInputError("Enter a JSON object with unique names and text values.") from None


def render_api_connection(confirm, activate):
    state = st.session_state
    job = api_import()
    if job.running():
        api_progress()
        return
    if job.error:
        st.error(job.error)
    if job.candidate:
        source = job.candidate
        with source.owner.reader() as reader:
            st.success(f"Staged {reader.info.records:,} records in {reader.info.column_count:,} columns.")
            disk_dataset_viewer(reader)
        if confirm(source.identity):
            job.publish(browser_upload().adopt, lambda: activate(source))
            st.rerun(scope="app")
        return

    auth = st.selectbox("Authentication", ("None", "API Key", "Bearer Token", "Basic Auth", "OAuth access token"),
                        key="api-dialog-auth")
    mode = st.selectbox("Pagination", ("None", "Page", "Offset", "Cursor", "Next URL"), key="api-dialog-mode")
    method = st.selectbox("Request method", ("GET", "POST (read-only)"), key="api-dialog-method")
    with st.form("api-endpoint"):
        url = st.text_input("HTTPS endpoint", type="password", max_chars=4096, key="api-dialog-url")
        content_type, body = "application/json", None
        if method != "GET":
            st.caption("POST is allowed only for operator-approved read-only routes. PUT, PATCH and DELETE are unavailable.")
            content_type = st.selectbox("Request content type", ("application/json",
                                        "application/x-www-form-urlencoded"), key="api-dialog-content-type")
            body = st.text_input("Request body", type="password", key="api-dialog-body").encode()
        header_input = st.text_input("Request headers (JSON object)", type="password", key="api-dialog-headers")
        query_input = st.text_input("Query parameters (JSON object)", type="password", key="api-dialog-query")
        username = st.text_input("Username", key="api-dialog-user") if auth == "Basic Auth" else ""
        token = st.text_input("Password or access token", type="password",
                              key="api-dialog-token") if auth not in {"None", "API Key"} else ""
        parameter = st.text_input("Pagination parameter", value={"Page": "page", "Offset": "offset",
                                  "Cursor": "cursor"}.get(mode, ""), key=f"api-dialog-parameter-{mode}"
                                  ) if mode in {"Page", "Offset", "Cursor"} else ""
        first = st.number_input("First page or offset", min_value=0, value=int(mode != "Offset"),
                                key=f"api-dialog-first-{mode}") if mode in {"Page", "Offset"} else 0
        limit = st.text_input("Limit parameter", value="limit", key="api-dialog-limit") if mode == "Offset" else ""
        size = st.number_input("Page size", min_value=1, value=1000,
                               key="api-dialog-size") if mode == "Offset" else 1000
        continuation = st.text_input("Continuation JSON path (optional)", placeholder="/next",
                                     key="api-dialog-continuation") if mode in {"Cursor", "Next URL"} else ""
        test = st.form_submit_button("Test Connection")
    if test:
        state.pop("api-dialog-tested", None)
        if not url.strip():
            raise FileInputError("Enter an HTTPS API endpoint.")
        from metricverity.api_ingestion import replace_query
        headers = request_headers(pairs(header_input).items(), auth=auth, token=token, username=username)
        settings = APISettings(replace_query(url.strip(), pairs(query_input)), headers, mode, parameter, first, size, limit, continuation.strip(), method.split()[0], body, content_type)
        with st.spinner("Checking the API response…"):
            media, length, collections, preview = inspect_response(settings)
        state["api-dialog-tested"] = settings, media, length, collections, preview
        job.cancel()

    if "api-dialog-tested" in state:
        settings, media, length, collections, preview = state["api-dialog-tested"]
        st.success(f"Connection verified. First response returned {length:,} bytes ({media}).")
        st.caption(f"First response preview · {collections[0]}")
        st.code("\n".join(preview), language="json")
        collection = st.selectbox("Record collection", collections, key="api-dialog-collection")
        if st.button("Stage API dataset for preview", type="primary"):
            job.start(settings, collection, None)
            st.rerun(scope="app")
