"""Saved-workspace catalog and explicit library actions."""

from contextlib import contextmanager
from collections import Counter
from html import escape

import streamlit as st

from metricverity.report_exports import safe_filename
from metricverity.workspace import EXTENSION, WorkspaceError
from metricverity.workspace_changes import BASELINE, has_unsaved_changes, mark_saved
from metricverity.workspace_library import DISABLED, library_available, library_operation
from metricverity.workspace_store import WorkspaceConflict, WorkspaceStorageError

LINK = "saved-workspace-link"
PENDING_LINK = "pending-saved-workspace-link"
ACTION = "saved-workspace-action"
SELECTION = "library:selected"
ACTION_CHOICE = "library:action-choice"
SAVE_NAME = "library:save-name"
FEEDBACK = "saved-workspace-feedback"
ACTIONS = ("Resume", "Download", "Rename", "Delete")


def clear_library_action(state):
    state.pop(ACTION, None)
    state.pop(f"{ACTION_CHOICE}:{state.get(SELECTION)}", None)


def _select_action(entry, key):
    state = st.session_state
    if not entry or entry.workspace_id != state.get(SELECTION):
        return
    action = state.get(key)
    if action in ACTIONS:
        state[ACTION] = (action, entry)
    else:
        state.pop(ACTION, None)


def _success(message):
    state = st.session_state
    clear_library_action(state)
    state[FEEDBACK] = ("success", message)
    st.rerun()


@contextmanager
def _feedback():
    try:
        yield
    except WorkspaceConflict:
        clear_library_action(st.session_state)
        st.session_state[FEEDBACK] = (
            "warning", "This saved workspace changed in another session. Your active work is intact. "
            "Save with a different name to keep a separate copy, or resume the latest saved revision.",
        )
        st.rerun()
    except WorkspaceStorageError as error:
        st.error(str(error))
    except (WorkspaceError, ValueError, TypeError, ArithmeticError):
        st.error("The workspace could not be validated. Check the name or choose a valid portable workspace file.")


def _option_labels(entries):
    counts = Counter(entry.name for entry in entries)
    used = set(counts)
    labels = {}
    for entry in sorted(entries, key=lambda item: item.workspace_id):
        name = entry.name
        if counts[name] == 1:
            labels[entry.workspace_id] = name
            continue
        number = 2
        label = f"{name} ({number})"
        while label in used:
            number += 1
            label = f"{name} ({number})"
        labels[entry.workspace_id] = label
        used.add(label)
    return labels


def _copy_button(entry):
    name = escape(entry.name, quote=True) if entry else ""
    disabled = "" if entry else " disabled"
    st.html(f"""
        <button id="mv-copy-workspace-name" type="button" title="Copy workspace name"
            aria-label="Copy workspace name" data-name="{name}"{disabled}>⧉</button>
        <span id="mv-copy-workspace-status" role="status" aria-live="polite"></span>
        <script>(() => {{
        const copyButton = document.getElementById("mv-copy-workspace-name");
        copyButton.onclick = async () => {{
            const status = document.getElementById("mv-copy-workspace-status");
            try {{
                await navigator.clipboard.writeText(copyButton.dataset.name);
                status.textContent = "Copied";
            }} catch {{
                status.textContent = "Clipboard unavailable";
            }}
        }};
        }})();</script>
        """, width=54, unsafe_allow_javascript=True)


def _entry_action(action, entry, has_active, linked, dirty):
    state = st.session_state
    if action == "Download":
        with _feedback():
            data = library_operation("download", entry.workspace_id, expected_revision=entry.revision)
            st.download_button("Download", data, safe_filename(entry.name.lower(), EXTENSION),
                               "application/octet-stream", key="library:download-file", on_click="ignore")
        return

    suffix = f"{entry.workspace_id}:{entry.revision}"
    with st.container(key="library-action"):
        confirmed = True
        if action == "Resume" and has_active:
            if dirty:
                st.warning("Resuming replaces your active workspace and its unsaved changes.")
            confirmed = st.checkbox("Replace the active workspace", key=f"library:replace:{suffix}")
        elif action == "Delete":
            st.text(f"Delete saved workspace “{entry.name}”? The active workspace will stay open.")
        elif action == "Rename":
            name = st.text_input("New display name", value=entry.name, max_chars=120, key=f"library:name:{suffix}")

        with st.container(horizontal=True, wrap=True):
            submit = st.button("Resume Workspace" if action == "Resume" else action,
                               type="primary", key=f"library:submit:{action}", disabled=not confirmed)
            st.button("Cancel", key="library:cancel", on_click=clear_library_action, args=(state,))
        if not submit:
            return

        with _feedback():
            if action == "Resume":
                workspace = library_operation("resume", entry.workspace_id, expected_revision=entry.revision)
                state[PENDING_LINK] = entry
                state.pending_workspace = workspace
                st.rerun()
            if action == "Delete":
                library_operation("delete", entry.workspace_id, entry.revision)
                state.pop(SELECTION, None)
                if linked and linked.workspace_id == entry.workspace_id:
                    state.pop(LINK, None)
                    state.pop(BASELINE, None)
                    _success("Saved entry deleted. The active workspace remains open and is no longer linked.")
                _success("Workspace deleted.")
            if action == "Rename":
                renamed = library_operation("rename", entry.workspace_id, entry.revision, name)
                if linked and linked.workspace_id == entry.workspace_id:
                    state.pop(SAVE_NAME, None)
                    # Renaming a newer snapshot must not advance the older active draft.
                    if linked.revision == entry.revision:
                        state[LINK] = renamed
                _success("Workspace renamed.")


def save_active(name, capture, entries):
    state = st.session_state
    linked = state.get(LINK)
    latest = next((entry for entry in entries if linked and entry.workspace_id == linked.workspace_id), None)
    workspace = capture(name)
    if latest and name in (linked.name, latest.name):
        saved = library_operation("update", linked.workspace_id, linked.revision, workspace)
    else:
        saved = library_operation("save_new", workspace, name)
    state[LINK] = saved
    mark_saved(state, workspace)
    return saved


def saved_workspaces(source, current):
    state = st.session_state
    if not library_available():
        clear_library_action(state)
        return None
    with st.container(key="saved-workspaces"):
        st.html("""<style>
        .st-key-saved-workspaces [data-testid="stText"] {white-space: pre-wrap; overflow-wrap: anywhere;}
        #mv-copy-workspace-name {
            width: 2.5rem; height: 2.5rem; padding: 0; border: 1px solid currentColor;
            border-radius: .5rem; background: transparent; color: inherit; font-size: 1.2rem;
        }
        #mv-copy-workspace-name:disabled { opacity: .5; }
        #mv-copy-workspace-status { display: block; font-size: .75rem; overflow-wrap: anywhere; }
        </style>""")
        if feedback := state.pop(FEEDBACK, None):
            severity, message = feedback
            (st.success if severity == "success" else st.warning)(message)
        try:
            entries, _ = library_operation("list")
        except WorkspaceStorageError as error:
            clear_library_action(state)
            st.error(str(error))
            return

        catalog = {entry.workspace_id: entry for entry in entries}
        linked = state.get(LINK)
        latest = catalog.get(linked.workspace_id) if linked else None
        if linked and latest is None:
            state.pop(LINK, None)
            state.pop(BASELINE, None)
            linked = None
            st.warning("The linked saved entry was removed. The active workspace remains open and can be saved again.")

        st.subheader("Save Workspace", anchor=False)
        if current is not None:
            st.caption("Unsaved changes" if has_unsaved_changes(state, current, catalog=entries)
                       else "All changes saved")
        default = latest.name if latest else ""
        st.text_input("Workspace Name", value=default, placeholder="Enter workspace name", max_chars=120,
                             key=SAVE_NAME, disabled=source is None)
        # Streamlit commits text on blur. Validate the live field for immediate button feedback.
        st.html(r"""<script>(() => {
            const root = document.querySelector(".st-key-saved-workspaces");
            if (!root) return;
            function sync() {
                const field = root.querySelector('input[placeholder="Enter workspace name"]');
                const button = document.querySelector('[class~="st-key-library-save"] button');
                if (!field || !button) return;
                const raw = field.value;
                const name = raw.trim();
                button.disabled = field.disabled || !name || name === "." || name === ".." ||
                    [...raw].length > 120 || /[\/\\\p{C}]/u.test(raw);
            }
            root.addEventListener("input", sync);
            const observer = new MutationObserver(sync);
            observer.observe(document.body, {childList: true, subtree: true});
            if (root._mvNameCleanup) root._mvNameCleanup();
            root._mvNameCleanup = () => { observer.disconnect(); root.removeEventListener("input", sync); };
            sync();
        })();</script>""", unsafe_allow_javascript=True)
        st.subheader("Saved Workspaces", anchor=False)
        if state.get(SELECTION) not in catalog:
            state.pop(SELECTION, None)
            clear_library_action(state)
        labels = _option_labels(entries)
        with st.container(horizontal=True, wrap=False, vertical_alignment="top"):
            selected = st.selectbox("Select saved workspace", tuple(catalog), index=None,
                                    label_visibility="collapsed", placeholder="Select saved workspace",
                                    format_func=labels.get, key=SELECTION, disabled=not entries,
                                    on_change=clear_library_action, args=(state,))
            entry = catalog.get(selected)
            _copy_button(entry)
        action_key = f"{ACTION_CHOICE}:{selected}"
        st.selectbox("Action (optional)", ACTIONS, index=None, placeholder="Select action",
                     key=action_key, disabled=entry is None, on_change=_select_action, args=(entry, action_key))
        if entry is not None and (pending := state.get(ACTION)) and pending[0] is not None and (
            pending[1] is not None and pending[1].workspace_id == selected
        ):
            has_active = source is not None or any(state.get("report_collections", {}).values())
            _entry_action(*pending, has_active, linked, has_unsaved_changes(state, current, catalog=entries))
        st.caption(f"{len(entries)} saved workspaces · Stored locally and unencrypted. Not cloud backups.")
        return entries


def workspace_action_slots(persistent):
    if persistent:
        return tuple(st.columns(3))
    st.caption("Download your workspace and restore it later through Upload & Connect Data.")
    st.caption("Workspace files are unencrypted. Store and share securely.")
    download, new = st.columns(2)
    return None, download, new


def save_workspace_action(slot, capture, entries):
    if slot.button("Save Workspace", type="primary", key="library:save", width="stretch",
                   disabled=capture is None or entries is None, help=DISABLED if entries is None else None):
        with _feedback():
            save_active(st.session_state.get(SAVE_NAME, "").strip(), capture, entries)
            _success("Workspace saved locally.")
