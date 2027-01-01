"""Shared controls for independent analytics drafts."""

import streamlit as st


def analysis_table(filename, role, references=None):
    labels = {None: f"{filename} · {'Working Copy' if role == 'Cleaned' else 'Original Dataset'}"}
    if references:
        labels.update(references)
    return st.selectbox("Analysis Table", tuple(labels), format_func=labels.__getitem__, key=f"analysis-table:{role}")


def compact_action_row(key):
    return st.container(key=f"analytics-heading-{key}", horizontal=True, wrap=False,
                        horizontal_alignment="distribute", vertical_alignment="center")



def compact_action_styles():
    st.html("""
        <style>
        [class*="st-key-analytics-heading-"] button {
            gap: .3rem;
            min-height: 1.75rem;
            padding: .2rem .5rem;
            font-size: .75rem;
            line-height: 1.25;
            border: 1px solid var(--mv-border, #94a3b8);
            border-radius: .375rem;
            background: transparent;
        }
        [class*="st-key-analytics-heading-"] button p { font-size: inherit; line-height: inherit; }
        [class*="st-key-analytics-heading-"] button::before {
            content: "";
            width: .875rem;
            height: .875rem;
            flex: none;
            background: currentColor;
            mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M18 6 6 18M6 6l12 12'/%3E%3C/svg%3E") center / contain no-repeat;
        }
        </style>
    """)


def builder_heading(title, key, clear, *, disabled=False):
    compact_action_styles()
    with compact_action_row(key):
        st.subheader(title, width="content")
        st.button("Clear", key=f"{key}:clear", on_click=clear, width="content", disabled=disabled)


def builder_actions_row(slot):
    with st.container(key=f"analytics-{slot}-actions"):
        return st.columns(3, gap="small")


def clear_draft(state, prefixes, keys=()):
    """Discard visible draft state, leaving saved components and evidence alone."""
    for key in tuple(state):
        if key in keys or key.startswith(prefixes):
            state.pop(key, None)
