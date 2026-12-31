"""Render shared Previous and Next controls in workflow order."""

import streamlit as st

from metricverity.navigation import NAVIGATION


WORKSPACES = tuple((route, label) for route, label, _ in NAVIGATION if route != "settings")
POSITIONS = {route: index for index, (route, _) in enumerate(WORKSPACES)}


def workspace_position(page):
    st.caption(f"Workspace {POSITIONS[page] + 1} of {len(WORKSPACES)}")


def workspace_navigation(page, navigate, *, upload_ready=False, make_copy=None, continue_upload=None, has_copy=False,
                         copy_available=True, show_position=True):
    position = POSITIONS.get(page)
    if position is None:
        return
    with st.container(key="workspace-sequence"):
        if show_position:
            workspace_position(page)
        previous, following = st.columns(2)
        if page == "upload":
            previous.button("Make Working Copy", key="make-working-copy", icon=":material/content_copy:",
                            on_click=make_copy, kwargs={"select": True}, disabled=not upload_ready or has_copy or not copy_available,
                            help=None if copy_available else "Disk-backed Working Copy creation is pending.")
            following.button("Continue", key="workspace-next", type="primary", icon=":material/arrow_forward:",
                             on_click=continue_upload, disabled=not upload_ready)
            return
        if position > 0:
            route, _ = WORKSPACES[position - 1]
            with previous:
                st.button("← Previous Workspace", key="workspace-previous", on_click=navigate, args=(route,))
        if position < len(WORKSPACES) - 1:
            route, _ = WORKSPACES[position + 1]
            with following:
                st.button("Next Workspace →", key="workspace-next", type="primary", on_click=navigate, args=(route,))
