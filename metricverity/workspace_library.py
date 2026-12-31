"""Application boundary for the trusted local workspace library."""

import os

import streamlit as st

from metricverity.workspace_store import ENABLE_ENV, WorkspaceStorageError, WorkspaceStore

DISABLED = "Saved Workspaces requires the opt-in trusted local launcher. Portable workspace files remain available."
_OPERATIONS = frozenset({"list", "save_new", "update", "save_as", "resume", "download", "rename", "delete",
                         "import_workspace"})


def library_available():
    """Require an operator-authorized loopback process and a same-origin browser connection."""
    if (os.environ.get(ENABLE_ENV) != "1" or os.environ.get("METRICVERITY_TRUSTED_LOCAL_LAUNCH") != "1"
            or st.get_option("server.address") != "127.0.0.1"
            or not st.get_option("server.enableXsrfProtection") or not st.get_option("server.enableCORS")):
        return False
    headers = st.context.headers
    authority = f"127.0.0.1:{st.get_option('server.port')}"
    return (headers.get_all("Host") == [authority]
            and headers.get_all("Origin") == [f"http://{authority}"]
            and st.context.ip_address in (None, "127.0.0.1", "::1")
            and not any(name.lower() in {"forwarded", "via", "x-real-ip"} or name.lower().startswith("x-forwarded-")
                        for name in headers))


def library_operation(operation, *args, **kwargs):
    """Check access on every operation before resolving any storage path."""
    if not library_available():
        raise WorkspaceStorageError(DISABLED)
    if operation not in _OPERATIONS:
        raise WorkspaceStorageError("This saved-workspace action is unavailable.")
    store = WorkspaceStore.from_environment(local_single_user=True)
    if operation == "list":
        return store.list(), store.limits
    return getattr(store, operation)(*args, **kwargs)
