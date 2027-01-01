"""Find, review and compare cleaning decisions and inspect the working dataset."""

from collections import Counter
from copy import deepcopy
from hashlib import sha256
from html import escape
import json
import sqlite3
from math import ceil

import streamlit as st

from metricverity.workspace_download import download_button
from metricverity.preferences import DISPLAY
from metricverity.cleaning import DUPLICATE, MISSING, SPACE, row_text
from metricverity.cleaning_rules import CATEGORY, COLUMN_TYPES, FORMAT, KEY, OUTLIER, POTENTIAL, RuleBook, normal, validate_policy
from metricverity.exports import audit_json, cleaned_csv
from metricverity.dataset_state import bind_dataset_versions, resolve_dataset, set_active_version
from metricverity.working_copy_ui import make_working_copy
from metricverity.review import Review, approve, correction_method, manual, reject, remove_repeat
from metricverity.schema import header_type, label_key


CLEANING_LABEL = "Clean & Transform Data"
FINDING_COLUMNS = ("Select", "Source Row ID", "Column / Original Value", "Finding",
                   "Custom Value", "AI Suggestion", "Action")
FINDING_WIDTHS = (1, 1, 2.4, 1.7, 1.5, 1.7, 1.5)
BULK_TRIM = "Trim verified category whitespace"
BULK_EXACT = "Approve and remove exact duplicates"
BULK_SUGGESTED = "Apply suggested corrections"
BULK_CUSTOM = "Apply verified replacement"
BULK_CATEGORY = "Standardize category"
BULK_FORMAT = "Apply formatting corrections"
BULK_REJECT = "Reject selected findings"
DUPLICATE_KINDS = {DUPLICATE, POTENTIAL, KEY}


def finding_header():
    with st.container(key="findings-table-header"):
        for column, label in zip(st.columns(FINDING_WIDTHS), FINDING_COLUMNS, strict=True):
            column.markdown(f"**{label}**")


def category_cards(categories):
    for start in range(0, len(categories), 4):
        for card, (label, total) in zip(st.columns(4), list(categories.items())[start:start + 4]):
            card.metric(label, f"{total:,}", border=True)


def reviewed_card(finding):
    fields = ("Column", "Original value", "Current cleaned value", "Decision status", "Correction method", "Reason")
    entries = "".join(
        f'<dt style="font-weight:600">{label}</dt>'
        f'<dd style="margin:0;white-space:pre-wrap">{escape(value or "")}</dd>'
        for label, value in zip(fields, finding, strict=True)
    )
    st.markdown(
        '<dl style="display:grid;grid-template-columns:minmax(0,2fr) minmax(0,3fr);'
        'gap:.35rem .75rem;margin:0;overflow-wrap:anywhere">' + entries + '</dl>',
        unsafe_allow_html=True,
    )


def validation_rule_controls(columns, policy, key, *, allow_advanced=False):
    """Return a validated draft when the user saves schema-bound rules."""
    with st.expander("Validation rules", key=f"{key}:panel", on_change="rerun") as panel:
        if not panel.open:
            return None
        column = st.selectbox("Rule column", columns, key=f"{key}:column")
        if column is None:
            return None
        current = policy.get("columns", {}).get(column, {})
        with st.form(f"{key}:rule:{column}"):
            types = ("Use inferred type", *sorted(COLUMN_TYPES))
            expected = st.selectbox("Expected type", types, index=types.index(current.get("type", types[0])))
            requirements = ("Default", "Required", "Optional")
            required = st.selectbox("Presence", requirements,
                                    index={True: 1, False: 2, None: 0}[current.get("required")])
            minimum, maximum = st.columns(2)
            low = minimum.text_input("Minimum", current.get("min", ""), max_chars=1000)
            high = maximum.text_input("Maximum", current.get("max", ""), max_chars=1000)
            limit = st.number_input("Maximum length", min_value=0, max_value=32767,
                                    value=current.get("max_length", 0), help="Use 0 to leave the length unrestricted.")
            labels = st.text_area("Allowed values, one per line", "\n".join(current.get("categories", ())),
                                  max_chars=24000)
            key_columns = st.multiselect("Unique key columns", columns, default=policy.get("key", []))
            apply = st.form_submit_button("Apply validation rules")
        if apply:
            rule = {}
            if expected != types[0]:
                rule["type"] = expected
            if required != "Default":
                rule["required"] = required == "Required"
            if low.strip():
                rule["min"] = low.strip()
            if high.strip():
                rule["max"] = high.strip()
            if limit:
                rule["max_length"] = limit
            if labels.strip():
                rule["categories"] = [label for label in labels.splitlines() if label.strip()]
            by_column = dict(policy.get("columns", {}))
            if rule:
                by_column[column] = rule
            else:
                by_column.pop(column, None)
            try:
                return validate_policy(dict(policy, columns=by_column, key=key_columns), columns)
            except ValueError as error:
                st.error(str(error))
        if allow_advanced:
            with st.expander("Relationship and comparison rules"):
                related = {name: policy.get(name, []) for name in ("relationships", "comparisons")}
                with st.form(f"{key}:advanced"):
                    edited = st.text_area("Advanced rules (JSON)", json.dumps(related, indent=2), max_chars=24000)
                    if st.form_submit_button("Apply advanced rules"):
                        try:
                            changes = json.loads(edited)
                            if not isinstance(changes, dict) or changes.keys() - related.keys():
                                raise ValueError("Use relationships and comparisons in the advanced rule editor.")
                            return validate_policy(dict(policy, **changes), columns)
                        except (ValueError, RecursionError) as error:
                            st.error(str(error))
    return None


def evaluation_scope(evaluation):
    with st.expander("Check coverage", key="cleaning-check-coverage", on_change="rerun") as panel:
        if panel.open:
            counts = Counter(issue.kind for issue in evaluation.findings)
            for kind, evaluated in evaluation.scope.items():
                status = f"Evaluated · {counts[kind]:,} findings" if evaluated else "Unevaluated"
                st.text(f"{kind} · {status}")
            st.caption("Key, range, relationship and business checks use configured rules. Outliers require at least eight compatible numbers and a nonzero interquartile range. Upload validation handles malformed source tables.")


def replacement_value(rules, column, prefix, *, category=False):
    labels = rules.fields.get(column, {}).get("categories", [])
    if category and labels:
        return st.selectbox("Verified replacement", labels, key=prefix)
    return st.text_input("Verified replacement", max_chars=32767, key=prefix)


BULK_ACTIONS = (BULK_TRIM, BULK_EXACT, BULK_SUGGESTED, BULK_CUSTOM, BULK_CATEGORY, BULK_FORMAT, BULK_REJECT)


def eligible_bulk_actions(kind, column, proposed, safe):
    if kind == DUPLICATE:
        return (BULK_EXACT, BULK_REJECT)
    if kind in {MISSING, OUTLIER}:
        return (BULK_CUSTOM, BULK_REJECT)
    actions = [BULK_REJECT]
    if column:
        actions.append(BULK_CUSTOM)
    if kind == CATEGORY:
        actions.append(BULK_CATEGORY)
    if proposed:
        if kind in {SPACE, FORMAT}:
            actions.append(BULK_TRIM if safe else BULK_FORMAT)
        else:
            actions.append(BULK_SUGGESTED)
    return actions


def bulk_action_dropdown(actions):
    return st.selectbox("Bulk action", (None, *(action for action in BULK_ACTIONS if action in actions)),
                        format_func=lambda value: value or "Choose an action")


def duplicate_bulk_caption(count):
    noun = "finding is" if count == 1 else "findings are"
    st.caption(f"{count:,} selected exact duplicate {noun} eligible for removal.")


def bulk_controls(source, issues, rejected, review, rules, context, filter_scope):
    selected = context["selected"]
    category, _ = filter_scope
    eligible_by_action = {}
    for issue in issues:
        if issue in selected and issue not in rejected and (category is None or issue.kind == category):
            for action in eligible_bulk_actions(issue.kind, issue.column, issue.proposed is not None, issue.safe):
                eligible_by_action.setdefault(action, []).append(issue)
    if not eligible_by_action:
        context["preview"] = None
        return
    action = bulk_action_dropdown(eligible_by_action)
    if not action:
        context["preview"] = None
        return
    eligible = eligible_by_action[action]
    if action == BULK_EXACT:
        duplicate_bulk_caption(len(eligible))
    value = note = ""
    if action in {BULK_CUSTOM, BULK_CATEGORY}:
        choices = tuple(dict.fromkeys((issue.kind, issue.column) for issue in eligible))
        kind, column = st.selectbox("Bulk finding and column", choices, format_func=lambda item: " · ".join(item))
        eligible = [issue for issue in eligible if (issue.kind, issue.column) == (kind, column)]
        value = replacement_value(rules, column, f"bulk-replacement:{review.dataset}:{action}:{kind}:{column}",
                                  category=action == BULK_CATEGORY)
        note = st.text_input("Bulk verification note", max_chars=1000)
    signature = (review.dataset, st.session_state.get("active-version"), len(review.history),
                 frozenset(selected), filter_scope, action,
                 tuple(eligible), value, note, json.dumps(rules.policy, sort_keys=True), tuple(rules.mapping.items()))
    if context["preview"] and context["preview"][0] != signature:
        context["preview"] = None
    if st.button("Preview Bulk Action"):
        try:
            if action == BULK_REJECT:
                decisions = tuple(reject(issue) for issue in eligible)
            elif action in {BULK_CUSTOM, BULK_CATEGORY}:
                decisions = tuple(manual(issue, source, rules.legacy, issue.column, value, note) for issue in eligible)
            else:
                decisions = tuple(approve(issue) for issue in eligible)
                cells = [(d.finding.row, d.column) for d in decisions]
                if len(set(cells)) != len(cells):
                    raise ValueError("Multiple selected findings target the same field. Select one finding per field.")
            rules.validate_changes(source, decisions)
        except ValueError as error:
            context["preview"] = None
            st.error(str(error))
        else:
            context["preview"] = (signature, decisions)
    if context["preview"]:
        _, decisions = context["preview"]
        selected_affected = {decision.finding for decision in decisions}
        if skipped := len(selected - selected_affected):
            st.caption(f"{len(decisions):,} affected findings · {skipped:,} selected findings skipped")
        else:
            st.caption(f"{len(decisions):,} affected findings")
        for decision in page_slice(decisions, 10, "bulk-preview-page", label="Preview page"):
            issue = decision.finding
            if decision.action == "Reject":
                change = f"Keep {decision.before!r} · reject finding"
            elif decision.column is None:
                change = f"Remove record {decision.before} · keep source row {issue.peer}"
            else:
                change = f"{decision.before!r} → {decision.after!r}"
            st.text(f"Source row {issue.row} · {decision.column or 'Whole record'} · {issue.kind}: {change}")
        if st.button("Approve Bulk Action", type="primary", key=f"bulk-approve:{sha256(repr(signature).encode()).hexdigest()}"):
            try:
                record_frame_correction(decisions, rules, bulk=True)
            except ValueError as error:
                st.error(str(error))


def page_slice(items, size, key, *, label="Page"):
    pages = max(1, ceil(len(items) / size))
    page = 1
    if pages > 1:
        page = st.number_input(label, min_value=1, max_value=pages, step=1, key=key)
    return items[(page - 1) * size:page * size]


def finding_matches(issue, raw, source, field, query):
    kind, column = field
    if kind == "row":
        return query == str(issue.row)
    if kind == "column":
        values = (raw.at[issue.row, column], source.at[issue.row, column])
    else:
        original = raw.at[issue.row, issue.column] if issue.column else row_text(raw, issue.row)
        values = (original, issue.value)
    return any(query in value.casefold() for value in values)


def finding_search(columns, counts, identifiers, context, dataset_key, clear_selection):
    state = st.session_state
    category_key = f"findings-category:{dataset_key}"

    def clear_category():
        if state[category_key] is None:
            context.update(query=None, preview=None, search_generation=context.get("search_generation", 0) + 1)
            clear_selection()

    categories = tuple(counts)
    category = st.selectbox("Finding Category", ("All Findings", *categories), index=None, placeholder="All Findings",
                            key=category_key, on_change=clear_category)
    if category == "All Findings":
        category = None
    fields = [("value", None), ("row", None), *(("column", name) for name in columns)]

    def field_label(field):
        kind, column = field
        if kind == "column":
            if column in identifiers or header_type(label_key(column)) == "Identifier":
                return f"{column} (business identifier)"
            return f"{column} (dataset column)" if column in {"Entire Value", "Source Row ID"} else column
        return "Entire Value" if kind == "value" else "Source Row ID"

    _, saved_value = context["query"] or (fields[0], "")
    field_key = f"findings-field:{dataset_key}"
    value_key = f"findings-value:{dataset_key}"

    def clear_field():
        if state[field_key] is None and context["query"]:
            context["query"] = (fields[0], context["query"][1])
            context["preview"] = None

    def clear_value():
        if not state[value_key] and context["query"]:
            context["query"] = (context["query"][0], "")
            context["preview"] = None

    search_by, search_value = st.columns(2)
    field = search_by.selectbox("Search By", fields, index=None, placeholder="Entire Value",
                                format_func=field_label, key=field_key, on_change=clear_field)
    value = search_value.text_input("Search value", saved_value, max_chars=32767, type="search",
                                    key=value_key, on_change=clear_value)
    if st.button("Search Findings"):
        context["query"] = (field or fields[0], value)
        context["preview"] = None

    return category


def finding_toolbar(matches, selected, can_undo, can_redo):
    select, clear, undo, redo = st.columns(4)
    if select.button("Select All Matching", disabled=not matches):
        return "Select"
    if clear.button("Clear Selection", disabled=not selected):
        return "Clear"
    if undo.button("Undo last decision", disabled=not can_undo):
        return "Undo"
    if redo.button("Redo last decision", disabled=not can_redo):
        return "Redo"
    return None


def finding_controls(raw, source, issues, rejected, review, rules, identifiers, *, editable):
    state = st.session_state
    context = state.get("cleaning-findings")
    if context is None or context["review"] is not review:
        context = {"dataset": review.dataset, "review": review, "selected": set(), "query": None, "preview": None}
        state["cleaning-findings"] = context

    selected = context["selected"]
    selected.intersection_update(issues)
    dataset_key = sha256(repr((review.dataset, state.get("active-version"))).encode()).hexdigest()
    category = finding_search(tuple(raw.columns), Counter(issue.kind for issue in issues),
                              identifiers, context, dataset_key, selected.clear)
    matches = [issue for issue in issues if category is None or issue.kind == category]
    if context["query"]:
        field, query = context["query"]
        query = query.strip().casefold()
        if query:
            matches = [issue for issue in matches if finding_matches(issue, raw, source, field, query)]
    outside = len(selected.difference(matches))
    selection_scope = f" ({outside:,} outside current results)" if outside else ""
    st.caption(f"{len(matches):,} matching findings · {len(selected):,} selected{selection_scope}")
    if action := finding_toolbar(bool(matches), bool(selected), editable and bool(review.active()), editable and review.redo_target() is not None):
        if action == "Select":
            selected.update(matches)
        elif action == "Clear":
            selected.clear()
        elif action == "Undo":
            review.undo()
        else:
            review.redo()
        context["preview"] = None
        st.rerun()

    if editable and context["query"] is not None:
        bulk_controls(source, issues, rejected, review, rules, context, (category, context["query"]))

    if context["query"] is None:
        return
    st.subheader("Review Findings")
    if not matches:
        st.info("No findings match the current search and category." if issues else
                "No unresolved findings under the current rules.")
        return

    page_scope = sha256(repr((review.dataset, category, context["query"], context.get("search_generation", 0))).encode()).hexdigest()
    page_key = f"findings-page:{page_scope}"
    page_size = DISPLAY.get()["rows"]
    visible = page_slice(matches, page_size, f"{page_key}:{page_size}")
    if off_page := len(selected.intersection(matches).difference(visible)):
        st.caption(f"{off_page:,} selected on other results pages")
    if st.button("Select Visible Page", disabled=all(issue in selected for issue in visible)):
        selected.update(visible)
        context["preview"] = None
        st.rerun()
    with st.container(key="findings-table"):
        finding_header()
        for issue in visible:
            key = sha256(repr((dataset_key, issue)).encode()).hexdigest()
            with st.container(key=f"finding-row-{key}"):
                frame_finding_row(raw, source, issue, rejected, review, rules, identifiers, context, key, editable)


def frame_finding_row(raw, source, issue, rejected, review, rules, identifiers, context, key, editable):
    def submit(action, column=None, value=None, note=""):
        if action == "Remove":
            decision = remove_repeat(issue, note)
        elif action in {"Edit", "Clear"}:
            decision = manual(issue, source, rules.legacy, column, value, note, clear=action == "Clear")
        else:
            decision = approve(issue) if action == "Approve" else reject(issue)
        record_frame_correction((decision,), rules)

    def labels():
        return rules.fields.get(issue.column, {}).get("categories") or tuple(
            label for label in source[issue.column].unique() if normal(label) == normal(issue.value)
        )

    def toggle(selected):
        if selected:
            context["selected"].add(issue)
        else:
            context["selected"].discard(issue)
        context["preview"] = None

    original = repr(raw.at[issue.row, issue.column]) if issue.column else row_text(raw, issue.row)
    business_ids = [(column, source.at[issue.row, column]) for column in raw
                    if column in identifiers or header_type(label_key(column)) == "Identifier"]
    finding_row(issue, key, tuple(source.columns), original, business_ids, issue in rejected,
                issue in context["selected"], toggle, labels, lambda row: row_text(source, row), submit if editable else None)


def finding_row(issue, key, columns, original_value, identifiers, rejected, selected, toggle,
                category_values, peer_record, submit):
    selection, row, original, finding, custom, suggestion, actions = st.columns(FINDING_WIDTHS)
    select_key = f"finding-selected:{key}"
    st.session_state[select_key] = selected

    def select():
        toggle(st.session_state[select_key])

    def apply(action, *args):
        try:
            submit(action, *args)
        except ValueError as error:
            st.error(str(error))

    label = f"Select source row {issue.row}, {issue.column or 'whole record'}, {issue.kind}"
    selection.checkbox(label, key=select_key, on_change=select, label_visibility="collapsed")
    row.write(str(issue.row))
    for name, value in identifiers:
        row.caption(f"{name} · {value}")
    original.caption(issue.column or "Whole record")
    original.text(original_value)
    current = repr(issue.value) if issue.column else issue.value
    if current != original_value:
        original.caption("Current value")
        original.text(current)
    finding.write(issue.kind)
    if rejected:
        finding.caption("Rejected")

    replacement = f"finding-value:{key}"
    with custom.popover("Edit value", width="stretch"):
        with st.form(f"finding-manual:{key}", border=False):
            column = issue.column or st.selectbox("Column to edit", columns, key=f"column:{key}")
            category_choice = None
            if issue.kind == CATEGORY:
                category_choice = st.selectbox("Choose a category", (None, *category_values()),
                                               format_func=lambda option: option if option is not None else "Custom value",
                                               key=f"pick-category:{key}")
            value = st.text_input("Verified replacement", max_chars=32767, key=replacement)
            note = st.text_input("How did you verify this value?", max_chars=1000)
            apply_value = st.form_submit_button("Apply manual correction", disabled=submit is None)
            clear = st.form_submit_button("Set value to missing", disabled=submit is None or issue.kind == MISSING)
            remove = issue.kind in {POTENTIAL, KEY} and st.form_submit_button("Remove verified duplicate", disabled=submit is None)
            if apply_value or clear or remove:
                apply("Remove" if remove else "Clear" if clear else "Edit", column,
                      "" if clear else category_choice or value, note)
    with suggestion.popover("Suggestion", width="stretch"):
        st.write(issue.reason)
        st.write(issue.explanation)
        if issue.proposed is not None:
            st.text(repr(issue.proposed))
            st.button("Use", key=f"finding-use:{key}", help="Copy the suggestion into the custom value field.",
                      on_click=st.session_state.update, args=({replacement: issue.proposed},))
        elif issue.kind in DUPLICATE_KINDS:
            for row_id in (issue.peer, issue.row):
                st.caption(f"Source row {row_id}")
                st.text(peer_record(row_id))
    with actions:
        if st.button("✓ Approve", key=f"approve:{key}", help="Approve correction",
                     disabled=submit is None or (issue.proposed is None and issue.kind != DUPLICATE)):
            apply("Approve")
        if st.button("✕ Reject", key=f"reject:{key}", help="Reject recommendation", disabled=submit is None or rejected):
            apply("Reject")



def edit_decision(raw, review, rules, location, decision):
    event, index = location
    with st.expander(f"Edit decision {event} · Finding {index + 1}", key=f"edit-decision:{event}:{index}",
                     on_change="rerun") as panel:
        if not panel.open:
            return
        try:
            _, source = review.edit_context(raw, location)
        except ValueError as error:
            st.info(str(error))
            return
        issue = decision.finding
        options = ["Keep current source value", "Enter verified replacement"]
        if issue.kind == DUPLICATE and issue.peer in source.index and source.loc[issue.row].equals(source.loc[issue.peer]):
            options.append("Remove exact duplicate")
        elif issue.kind in {KEY, POTENTIAL} and issue.peer in source.index:
            options.append("Remove verified duplicate")
        elif issue.proposed is not None:
            options.append("Apply recorded suggestion")
        with st.form(f"amend:{review.dataset}:{event}:{index}"):
            action = st.selectbox("Revised decision", options)
            column = issue.column or st.selectbox("Column to edit", list(raw))
            value = replacement_value(rules, column, f"amend-value:{event}:{index}", category=issue.kind == CATEGORY)
            note = st.text_input("Verification note", max_chars=1000)
            save = st.form_submit_button("Save revised decision")
            clear = st.form_submit_button("Set value to missing", disabled=issue.kind == MISSING)
            if save or clear:
                try:
                    if clear or action == options[1]:
                        updated = manual(issue, source, rules.legacy, column, "" if clear else value, note, clear=clear)
                    elif action == options[0]:
                        updated = reject(issue)
                    elif action == "Remove verified duplicate":
                        updated = remove_repeat(issue, note)
                    else:
                        updated = approve(issue)
                    if updated == decision:
                        raise ValueError("Choose a different decision or replacement.")
                    record_frame_correction((updated,), rules, location=location)
                except ValueError as error:
                    st.error(str(error))


REVIEW_FILTERS = ("All reviewed", "Approved", "Rejected", "Manually corrected")


def reviewed_filter(key):
    return st.radio("Decision type", REVIEW_FILTERS, horizontal=True, key=key)


def reviewed_selector(options, label, key):
    return st.selectbox("Source Row ID", options, format_func=label, key=key)


def reviewed_records(raw, clean, review, rules, *, editable=True):
    labels = {"Approve": "Approved", "Remove repeat": "Approved", "Reject": "Rejected", "Manual edit": "Manually corrected",
              "Set missing": "Manually corrected"}
    effective = {}
    for location, decision in review.decision_entries():
        issue = decision.finding
        effective[issue.row, issue.column, issue.kind] = (location, decision)

    reviewed_count = len({row for row, _, _ in effective})
    counts = Counter(decision.action for _, decision in effective.values())

    st.caption(f"{reviewed_count:,} unique reviewed records · {len(effective):,} current findings "
               f"({counts['Approve'] + counts['Remove repeat']:,} approved, {counts['Reject']:,} rejected, "
               f"{counts['Manual edit'] + counts['Set missing']:,} manually corrected)")
    if not effective:
        st.info("No reviewed records yet.")
        return

    filters = ("All reviewed", *dict.fromkeys(labels.values()))
    filter_key = "reviewed-decision-type"
    if st.session_state.get(filter_key, filters[0]) not in filters:
        st.session_state[filter_key] = filters[0]
    action = reviewed_filter(filter_key)
    by_row = {}
    for location, decision in effective.values():
        row = decision.finding.row
        if action == "All reviewed" or labels[decision.action] == action:
            by_row.setdefault(row, []).append((location, decision))
    options = list(by_row)
    if not options:
        st.info("No reviewed records match this decision type.")
        return

    def row_label(row):
        statuses = dict.fromkeys(labels[d.action] for _, d in by_row[row])
        if row not in clean.index:
            statuses["Removed"] = None
        return f"{row} · {', '.join(statuses)}"

    key = f"reviewed_row:{review.dataset}"
    if st.session_state.get(key) not in options:
        st.session_state[key] = options[0]
    row = reviewed_selector(options, row_label, key)
    removed = row not in clean.index
    findings = []
    for location, decision in by_row[row]:
        column = decision.column
        original = repr(raw.at[row, column]) if column is not None else row_text(raw, row)
        current = None
        if not removed:
            current = repr(clean.at[row, column]) if column is not None else row_text(clean, row)
        status = labels[decision.action]
        reason = decision.note
        if decision.action == "Reject":
            before = repr(decision.before) if column is not None else decision.before
            retained = "Original value retained at review." if original == before else "Value at review retained."
            reason = f"No correction applied by this decision. {retained} {reason}"
        if removed and column is None and labels[decision.action] == "Approved":
            status = "Approved (removed)"
        findings.append((location, decision, (column or "Whole record", original, current,
                         f"{status} · Decision {location[0]}", correction_method(decision), reason)))

    if removed:
        st.caption("Record status: Removed")
    for location, decision, finding in page_slice(findings, 25, f"reviewed_findings:{key}:{row}:{action}"):
        with st.container(border=True):
            reviewed_card(finding)
            if editable:
                edit_decision(raw, review, rules, location, decision)


def explanation(raw, review, filename, digest, worksheet):
    if not review.history:
        st.info("Approve, reject or edit a recommendation to start the decision history.")
    for batch in page_slice(review.history[::-1], 10, "audit_page"):
        decisions = review.entries(batch)
        with st.container(border=True):
            if batch.undo_of:
                st.write(f"Decision {batch.number} reversed decision {batch.undo_of}.")
            elif batch.redo_of:
                st.write(f"Decision {batch.number} reinstated decision {batch.redo_of}.")
            elif batch.calculated:
                column = batch.calculated
                st.text(f"Decision {batch.number} · Approved calculated column · {column.name}")
                st.code(column.formula.expression, language=None)
                st.text("Inputs · " + " · ".join(column.formula.columns))
                st.caption(f"Cleaned revision {column.revision} · {len(column.values):,} results · "
                           f"{len(column.exclusions):,} excluded source rows")
            elif batch.bulk:
                st.write(f"Decision {batch.number} reviewed {len(decisions)} findings in bulk.")
                first = decisions[0]
                st.text(f"Source row {first.finding.row} · {first.column}: {first.before!r} → {first.after!r}")
                if len(decisions) > 1:
                    st.caption("The row-level audit lists every affected field in this batch.")
            else:
                change = decisions[0]
                issue = change.finding
                if change.action == "Reject":
                    message = "The reviewer kept the value and rejected the recommendation."
                elif change.column is None:
                    message = f"The reviewer excluded this record after comparing it with source row {issue.peer}."
                else:
                    message = f"The reviewer changed {change.column} from {change.before!r} to {change.after!r}."
                st.text(f"Decision {batch.number} · Source row {issue.row}\n{message}")
                if batch.replaces:
                    st.caption(f"Revises decision {batch.replaces[0]}, finding {batch.replaces[1] + 1}.")
                st.text(change.note)
            st.caption(f"{batch.timestamp} · {len(decisions)} row-level decision(s)" if decisions else batch.timestamp)
    snapshot = Review(review.history.copy())
    download_button("Download row-level audit (JSON)", lambda: audit_json(snapshot, raw, filename, digest, worksheet),
                       "cleaning-audit.json", "application/json", on_click="ignore")
    st.caption("The log includes original values, before and after values, source row IDs, decisions, UTC timestamps and undo references. Download it before replacing the file or closing the session.")


def _cleaning_stamp():
    dataset = resolve_dataset(st.session_state, "Original")
    return dataset.version.version_id, dataset.data_revision, dataset.audit_sequence, dataset.mapping_revision


@st.dialog("Confirm correction", width="small", on_dismiss="rerun")
def _confirm_original(execute, stamp, *, require_active=True, cancel=None):
    st.write("Choose which dataset revision to update. The imported raw source is preserved.")
    create = st.button("Create Working Copy", width="stretch")
    original = st.button("Continue with Original Dataset", width="stretch")
    if st.button("Cancel", width="stretch"):
        if cancel is not None:
            cancel()
        st.rerun()
    if create or original:
        try:
            if ((require_active and st.session_state.get("active-version", "Original") != "Original")
                    or _cleaning_stamp() != stamp):
                raise ValueError("The original revision changed. Review the findings and try again.")
            role = "Cleaned" if create else "Original"
            if create and bind_dataset_versions(st.session_state).working is None:
                make_working_copy()
                if bind_dataset_versions(st.session_state).working is None:
                    raise ValueError("The Working Copy could not be created.")
            execute(role)
            if create:
                state = st.session_state
                context = state.get("cleaning-findings")
                set_active_version(state, "Cleaned")
                state.pop("profile-version", None)
                if context and "cleaning_review" in state:
                    state["cleaning-findings"] = dict(context, review=state["cleaning_review"], preview=None)
        except (ValueError, sqlite3.Error, OSError) as error:
            st.error(str(error))
        else:
            st.rerun()


def confirm_original_edit(execute, *, cancel=None):
    """Reuse the destination confirmation for edits pinned to Original."""
    _confirm_original(execute, _cleaning_stamp(), require_active=False, cancel=cancel)


def confirm_cleaning(execute):
    if st.session_state.get("active-version", "Original") == "Original":
        _confirm_original(execute, _cleaning_stamp())
    else:
        execute("Cleaned")
        st.rerun()


def record_frame_correction(decisions, rules, *, bulk=False, location=None):
    def execute(role):
        state = st.session_state
        versions = bind_dataset_versions(state)
        working = role == "Cleaned"
        review = state["cleaning_review"] if working else versions.original_review
        raw = versions.raw.frame()
        baseline = review.baseline()[0] if working else raw
        mapping = state.get("version-mappings", {}).get(role, rules.mapping)
        if role == state.get("active-version", "Original"):
            mapping = rules.mapping
        book = RuleBook(baseline, mapping, review.policy)
        source, rejected = review.source_view(raw)
        if location is not None:
            review.amend(raw, location, decisions[0], book)
            return
        available = set(book.inspect(source).findings)
        for decision in decisions:
            if decision.finding not in available or (decision.finding in rejected and bulk):
                raise ValueError("A confirmed finding changed in this version. Review the current findings and try again.")
        review.record_checked(decisions, source, book, bulk=bulk)
        if context := state.get("cleaning-findings"):
            context["preview"] = None

    confirm_cleaning(execute)


def cleaning_sections(editable, findings, comparison):
    with st.container(border=True, key="workspace-card-cleaning-findings"):
        st.subheader("Search & Review Findings")
        if editable:
            st.caption("Approved changes apply to the Working Copy.")
        else:
            st.caption("Original Dataset is active. Confirm where to apply each correction.")
        findings()
    with st.container(border=True, key="workspace-card-cleaning-comparison"):
        st.subheader("Compare Reviewed Records")
        comparison()


def cleaning_workspace(raw, mapping, identifiers):
    state = st.session_state
    versions = bind_dataset_versions(state)
    working = state.get("active-version", "Original") == "Cleaned"
    review = state["cleaning_review"] if working else versions.original_review
    raw = versions.fork_review().source_view(versions.raw.frame())[0] if working and versions.fork_sequence else versions.raw.frame()
    bindings = {role: column for role, column in mapping.items() if column in raw}
    key = (versions.raw.snapshot_id, working, versions.fork_sequence if working else None,
           tuple(review.history), dict(bindings), deepcopy(review.policy))
    cached = state.get("frame-cleaning-findings")
    if cached is None or cached[0] != key:
        source, rejected = review.source_view(raw) if review.history else (raw, set())
        rules = RuleBook(raw, bindings, review.policy)
        cached = key, source, rejected, rules, rules.inspect(source).findings
        state["frame-cleaning-findings"] = cached
    _, source, rejected, rules, findings = cached
    cleaning_sections(
        working,
        lambda: finding_controls(raw, source, findings, rejected, review, rules, identifiers, editable=True),
        lambda: reviewed_records(raw, source, review, rules),
    )
    if working:
        def cleaned_frame():
            return review.materialize(raw)[0]

        download_button("Download cleaned CSV", lambda: cleaned_csv(cleaned_frame()),
                        "cleaned.csv", "text/csv", frame=cleaned_frame)
