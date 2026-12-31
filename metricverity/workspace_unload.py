"""Keep one native unload listener in sync with the committed workspace state."""

import streamlit as st


def render_workspace_unload(dirty):
    status = "true" if dirty else "false"
    st.html(
        """
        <script>
        (() => {
            const dirty = DIRTY_STATUS;
            const key = Symbol.for("metricverity.workspaceBeforeUnload");
            if (dirty && !window[key]) {
                window[key] = event => {
                    event.preventDefault();
                    event.returnValue = true;
                };
                window.addEventListener("beforeunload", window[key]);
            } else if (!dirty && window[key]) {
                window.removeEventListener("beforeunload", window[key]);
                delete window[key];
            }
        })();
        </script>
        """.replace("DIRTY_STATUS", status),
        unsafe_allow_javascript=True,
    )
