"""Present revenue coverage, review effects and the source-row reconciliation."""

from math import isfinite

import plotly.graph_objects as go
import streamlit as st

from metricverity.workspace_download import download_button
from metricverity.dataset_state import clear_mapping_confirmation
from metricverity.formatting import money, percentage
from metricverity.exports import cleaned_csv
from metricverity.impact import revenue_impact
from metricverity.profiling import BUSINESS_COLUMNS, suggest_mappings
from metricverity.schema import EXPECTED_BY_ROLE, Role, label_key, schema_roles, valid_role_name


def revenue_chart(original, cleaned, *, axis_title="Revenue in source units", labels=("Original", "Cleaned")):
    if original is None or cleaned is None:
        return
    values = [float(original), float(cleaned)]
    if (not all(map(isfinite, values)) or (original != cleaned and values[0] == values[1])
            or any(val == 0 and exact != 0 for val, exact in zip(values, [original, cleaned]))):
        st.caption("These amounts are outside the chart's display precision. Inspect the source-row evidence for the exact amounts.")
        return
    chart = go.Figure(go.Bar(
        x=values, y=labels, orientation="h",
        marker_color=["#8BAEC5", "#21858A"], customdata=[money(original), money(cleaned)],
        hovertemplate="%{y}: %{customdata}<extra></extra>",
    ))
    chart.update_layout(height=175, margin=dict(l=5, r=20, t=4, b=0), showlegend=False,
                        xaxis=dict(rangemode="tozero", title=axis_title),
                        yaxis=dict(autorange="reversed"), bargap=0.44)
    st.plotly_chart(chart, width="stretch", config={"displayModeBar": False})


def revenue_metrics(impact, *, show_absolute=False):
    rate = percentage(impact.percent_change)
    values = {
        "Original revenue": money(impact.original),
        "Cleaned revenue": money(impact.cleaned),
        "Net change": money(impact.difference),
    }
    if show_absolute:
        difference = impact.difference.copy_abs() if impact.difference is not None else None
        values["Absolute difference"] = money(difference)
    values["Percentage change"] = rate
    for column, (label, value) in zip(st.columns(len(values)), values.items()):
        column.metric(label, value, border=True)


def revenue_verification():
    st.write("Sum the valid decimal amounts in the confirmed column separately for each version. "
             "Each retained row contributes once. Amounts must share one unit or currency.")
    st.code("Net change = cleaned revenue − original revenue\n"
            "Absolute difference = |net change|\n"
            "Percentage change = 100 × net change / original revenue", language=None)
    st.write("To verify the totals, filter the evidence by Original status = Included and sum Original value. "
             "Repeat with Cleaned status and Cleaned value. Sum Contribution change to reconcile the net change "
             "when both totals are available. Decision numbers refer to the cleaning audit.")
    st.caption("An excluded amount has no contribution to its subtotal. A removed row keeps its original source ID.")


def reset_mapping(suggestions, widget_keys):
    state = st.session_state
    clear_mapping_confirmation(state)
    state.pop("custom_mapping_roles", None)
    state.mapping_draft = {role: column for role, column in suggestions.items() if column}
    for role, key in widget_keys.items():
        state[key] = suggestions[role] or ""


def clear_custom_role():
    st.session_state["new-mapping-role"] = ""
    st.session_state.pop("mapping-role-error", None)


def add_role(existing):
    state = st.session_state
    role = state["new-mapping-role"].strip()
    if not valid_role_name(role):
        state["mapping-role-error"] = "Enter a role name containing letters or numbers, up to 120 characters."
    elif label_key(role) in {label_key(name) for name in (*existing, *BUSINESS_COLUMNS)}:
        state["mapping-role-error"] = "That role already exists. Change its column in the mapping list."
    else:
        state.setdefault("custom_mapping_roles", []).append(role)
        clear_mapping_confirmation(state)
        state["new-mapping-role"] = ""


def mapping_status(role, selected, confirmed, evidence):
    if role in confirmed and confirmed[role] == selected:
        return "Confirmed"
    if selected and selected != evidence.suggestion:
        return "Manually selected"
    if selected:
        return "Suggested"
    if evidence.candidates and not evidence.suggestion:
        return "Ambiguous · review " + ", ".join(evidence.candidates)
    return "Not mapped"


def mapping_panel(headers, identity, confirmed, *, show_heading=True, version=None, fields=None):
    state = st.session_state
    profile = fields is not None
    if show_heading:
        st.subheader("Semantic Mapping" if profile else "Business column mapping")
    st.caption("Mapping is optional. Choose the source column for each role you use.")
    roles = schema_roles(fields) if profile else None
    if profile:
        custom = state.get("custom_mapping_roles", [])
        known = {**confirmed, **state.get("mapping_draft", {})}
        for role in (*known, *custom):
            roles.setdefault(role, Role(EXPECTED_BY_ROLE.get(role, "Not confirmed"), (), None))
        suggestions = {role: evidence.suggestion for role, evidence in roles.items()}
    else:
        suggestions = suggest_mappings(headers)
    defaults = confirmed if "confirmed_mapping" in state else suggestions
    draft = state.get("mapping_draft", defaults)
    widget_keys = {role: f"mapping:{identity!r}:{version}:{role}" for role in suggestions}
    proposed, statuses = {}, {}
    query = ""
    if profile and custom:
        query = st.text_input("Search available columns", type="search", max_chars=200,
                              key=f"semantic-column-search:{identity!r}:{version}").strip().casefold()
    with st.container(key="profile-mapping-fields" if profile else None):
        cells = st.columns(2)
        for position, role in enumerate(suggestions):
            column = draft.get(role)
            cell = cells[position % 2]
            choices = [name for name in headers
                       if not query or role not in custom or query in name.casefold() or name == column]
            selected = cell.selectbox(
                role, ["", *choices], index=choices.index(column) + 1 if column in choices else 0,
                format_func=lambda value: "Not Mapped" if value == "" else f"Column · {value}",
                key=widget_keys[role],
            )
            if selected:
                proposed[role] = selected
            if profile:
                statuses[role] = cell.empty()

    prior = {role: column for role, column in draft.items() if role in suggestions and column in headers}
    scoped_version = state.get("mapping_version")
    if proposed != prior and profile:
        clear_mapping_confirmation(state)
        confirmed = {}
    hidden = {role: column for role, column in draft.items() if role not in suggestions and column in headers}
    state.mapping_draft = {**hidden, **proposed}
    if not profile:
        hidden = {role: column for role, column in confirmed.items() if role not in suggestions}
    proposed = {**hidden, **proposed}
    repeated = len(set(proposed.values())) != len(proposed)
    if repeated:
        duplicates = [column for column in headers if list(proposed.values()).count(column) > 1]
        st.warning("Choose a different source column for each role before confirming. "
                   "Used more than once: " + ", ".join(duplicates) + ".")
    incompatible = False
    if profile:
        for role, status in statuses.items():
            status.caption(mapping_status(role, proposed.get(role), confirmed, roles[role]))
        for role, column in proposed.items():
            expected = roles[role].expected
            field = fields[column]
            if expected == "Not confirmed" or not field.formats:
                continue
            usable = field.matching(expected)
            if role in {"Revenue", "Cost"} and any(
                field.formats.get(kind) for kind in ("Currency", "Grouped number", "Scientific notation")
            ):
                st.caption(f"{role} can be mapped to {column}. Existing financial calculations only use plain decimal values.")
            if not usable:
                st.error(f"{role} expects {expected}. {column} has no compatible values.")
                incompatible = True
            elif usable < sum(field.formats.values()):
                st.warning(f"{role} uses {column}, which contains values incompatible with {expected}.")
        with st.container(key="custom-semantic-role-input"):
            st.text_input("Custom semantic role", key="new-mapping-role", max_chars=120)
            st.button("", icon=":material/close:", help="Clear custom semantic role",
                      key="clear-custom-semantic-role", on_click=clear_custom_role, type="tertiary")
            st.html("""
                <style>
                .st-key-custom-semantic-role-input { position: relative; }
                .st-key-custom-semantic-role-input input { padding-right: 3rem; }
                .st-key-custom-semantic-role-input .st-key-clear-custom-semantic-role {
                    position: absolute; right: .25rem; bottom: 0; width: auto;
                }
                </style>
            """)
        st.button("Add Role", icon=":material/add:", on_click=add_role, args=(tuple(roles),),
                  disabled=len(custom) >= 100)
        if notice := state.pop("mapping-role-error", None):
            st.error(notice)
        with st.container(key="profile-mapping-actions"):
            confirm_action, reset_action = st.columns(2)
            confirm = confirm_action.button("Confirm Mapping", icon=":material/check:", type="primary",
                                            disabled=repeated or incompatible, width="stretch")
            reset_action.button("Reset Mapping", icon=":material/restart_alt:", on_click=reset_mapping,
                                args=(suggestions, widget_keys), width="stretch")
    else:
        confirm = st.button("Confirm mapping", disabled=repeated)
    if confirm:
        state.confirmed_mapping = proposed
        if profile:
            state.mapping_version = version
        else:
            state.pop("mapping_version", None)
        confirmed = proposed
        if profile:
            st.rerun()

    if "confirmed_mapping" in state:
        if proposed != confirmed:
            st.info("Unconfirmed edits. Calculations use the last confirmed mapping.")
        elif confirmed:
            count = len(confirmed)
            noun = "mapping" if count == 1 else "mappings"
            st.success(f"Confirmed {count} business column {noun} for this dataset.")
        else:
            st.caption("Confirmed with all roles unmapped.")
    elif profile:
        suggested = {role: column for role, column in suggestions.items() if column}
        status = "Suggested mappings" if proposed == suggested else "Modified mappings"
        st.caption(f"{status} · Awaiting confirmation.")
    return confirmed


def impact_workspace(raw, mapping, review):
    column = mapping.get("Revenue")
    if column not in raw and column not in review.calculated_columns():
        st.info("For revenue reconciliation, select a Revenue column above and choose Confirm mapping.")
        return
    impact = revenue_impact(raw, mapping, review)
    evidence = impact.evidence
    st.subheader("Revenue reconciliation")
    st.caption("The comparison measures the effect of reviewed changes on the reported subtotal. "
               "Business root causes require additional evidence.")
    st.text(f"Confirmed revenue column · {column}")
    if column not in raw:
        st.info("This calculated column exists only in Cleaned. Its Original subtotal and change are unavailable.")
    revenue_metrics(impact)
    revenue_chart(impact.original, impact.cleaned)

    original_included = int(evidence["Original status"].eq("Included").sum())
    cleaned_included = int(evidence["Cleaned status"].eq("Included").sum())
    retained = int(evidence["Cleaned status"].ne("Removed by review").sum())
    st.write(f"Valid amounts contribute on {original_included:,} of {len(raw):,} original rows "
             f"and {cleaned_included:,} of {retained:,} retained rows.")
    if impact.difference is None:
        st.info("At least one version has no valid revenue amounts. Its total and the comparison are unavailable.")
    elif impact.original == 0:
        st.caption("The original subtotal is zero, so percentage change is undefined.")
    if original_included < len(raw) or cleaned_included < retained:
        st.caption("These subtotals cover available amounts. Missing and invalid amounts are excluded.")

    st.subheader("Source-row evidence")
    affected = evidence[evidence["Review decision"].ne("")]
    if len(affected) == 1:
        row = affected.iloc[0]
        if row["Cleaned status"] == "Removed by review" and row["Original status"] == "Included":
            st.text(f"Source row {affected.index[0]} contributed {row['Original value'].strip()} "
                    "to the original subtotal and was excluded by review.")
    groups = {
        "Reviewed revenue rows": affected,
        "Excluded in either version": evidence[
            evidence["Original status"].ne("Included") | evidence["Cleaned status"].ne("Included")
        ],
        "All source rows": evidence,
    }
    view = st.radio("Evidence view", list(groups), index=2 if affected.empty else 0,
                    horizontal=True, label_visibility="collapsed")
    selected = groups[view]
    if selected.empty:
        st.caption("No rows match this view.")
    else:
        st.dataframe(selected, hide_index=False, width="stretch", alt="Revenue reconciliation by source row")
    download_button("Download full evidence CSV", lambda: cleaned_csv(evidence),
                       "revenue-evidence.csv", "text/csv", on_click="ignore", frame=evidence)

    with st.expander("Calculation and verification"):
        revenue_verification()
        if impact.difference is not None:
            st.write(f"Absolute difference: {money(impact.difference.copy_abs())}")
