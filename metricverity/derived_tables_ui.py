"""Shared derived-table history controls for the Connected Tables area."""

import streamlit as st

from metricverity.derived_tables import DERIVED_TABLES, change, name_at


def reference_name(reference, fallback):
    entry = st.session_state.get(DERIVED_TABLES, {}).get(reference.identity[2])
    return name_at(entry) if entry else fallback


def derived_table_history():
    history = st.session_state.get(DERIVED_TABLES, {})
    if not history:
        return
    with st.expander("Derived table history", key="derived-history-expander", on_change="rerun"):
        for digest, entry in history.items():
            revisions, cursor = entry["revisions"], entry["cursor"]
            current = name_at(entry)
            st.markdown(f"**{current or revisions[0]}**")
            st.caption(f"Revision {cursor + 1} of {len(revisions)} · {'Connected' if current else 'Removed'}")
            for index, name in enumerate(revisions, 1):
                st.text(f"Revision {index} · {name if name is not None else 'Removed'}")
            with st.form(f"rename-derived:{digest}"):
                label = st.text_input("Derived table name", value=current or revisions[0], max_chars=100)
                rename = st.form_submit_button("Rename derived table", disabled=current is None)
            back, forward, remove = st.columns(3)
            undo = back.button("Undo derived change", key=f"derived-undo:{digest}", disabled=cursor == 0)
            redo = forward.button("Redo derived change", key=f"derived-redo:{digest}", disabled=cursor + 1 == len(revisions))
            removed = remove.button("Remove derived table", key=f"derived-remove:{digest}", disabled=current is None)
            if rename or undo or redo or removed:
                try:
                    operation = "rename" if rename else "undo" if undo else "redo" if redo else "remove"
                    history[digest] = change(entry, operation, label.strip() if rename else None)
                except ValueError as error:
                    st.error(str(error))
                else:
                    st.rerun()
