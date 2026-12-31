"""Confirm unresolved Business Insights references for the active dataset version."""

import streamlit as st

from metricverity.objectives import reference_key


def bindings_for(state, scope, pin, question):
    remembered = state.get("business-field-alternates", {}).get(scope, {})
    approved = state.get("business-field-request")
    temporary = approved[2] if approved and approved[:2] == (pin, question) else {}
    return remembered, temporary


def confirm_binding(state, scope, pin, question, term, column, remember):
    remembered, current = bindings_for(state, scope, pin, question)
    key = reference_key(term)
    if remember:
        choices = remembered.get(key, ())
        state.setdefault("business-field-alternates", {}).setdefault(scope, {})[key] = tuple(
            sorted({*choices, column})
        )
    state["business-field-request"] = (pin, question, {**current, key: column})
    state["business-field-resume"] = pin, question


def field_clarification(plan, scope, pin, question):
    for item in plan.objectives:
        field = item.clarification
        if not field or not field.choices:
            continue
        key = f"business-field:{item.identifier}:{scope!r}:{pin!r}:{field.term}"
        st.text(f"Unresolved field: {field.term}")
        selected = st.selectbox("Compatible field", field.choices, index=None,
                                placeholder="Search available fields", key=f"{key}:field")
        remember = st.checkbox("Remember this alternate name for this dataset version", key=f"{key}:remember")
        if st.button("Confirm field and run", key=f"{key}:confirm", disabled=selected is None):
            confirm_binding(st.session_state, scope, pin, question, field.term, selected, remember)
            st.rerun()
        break
