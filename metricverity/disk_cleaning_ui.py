"""Disk-backed cleaning and audit controls for the selected dataset version."""

from dataclasses import replace
import json
from hashlib import sha256
from math import ceil
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

import streamlit as st

from metricverity.cleaning import DUPLICATE, Finding, MISSING
from metricverity.cleaning_ui import (
    BULK_CATEGORY, BULK_CUSTOM, BULK_EXACT, BULK_FORMAT, BULK_REJECT, BULK_SUGGESTED, BULK_TRIM,
    DUPLICATE_KINDS, bulk_action_dropdown, cleaning_sections, confirm_cleaning, duplicate_bulk_caption,
    eligible_bulk_actions, finding_header, finding_row, finding_search, finding_toolbar, reviewed_card,
    reviewed_filter, reviewed_selector, validation_rule_controls,
)
from metricverity.cleaning_rules import CATEGORY
from metricverity.dataset_state import confirmed_columns
from metricverity.preferences import DISPLAY
from metricverity.disk_workspace_ui import download_lease
from metricverity.workspace_download import issue
from metricverity.schema import header_type, label_key


def disk_cleaning_workspace(source):
    state = st.session_state
    working = state.get("active-version", "Original") == "Cleaned"
    role = "Cleaned" if working else "Original"
    store = source.owner.versions
    with source.owner.reader(role, include_profile=False) as reader:
        revision = int(reader.info.revision)
        columns = store.headers
    instance = f"{source.identity[0]}:{role}:{revision}:{store.navigation_generation(role)}"
    mapping = {role: column for role, column in confirmed_columns(state, columns).items() if column in columns}
    try:
        policy_key = f"disk-policy:{source.identity[0]}:{role}"
        policy = state.get(policy_key, {})
        cleaning_sections(
            working,
            lambda: _findings(source, role, revision, instance, mapping, policy),
            lambda: _reviewed(source, role, revision, instance, mapping, policy),
        )
        if working:
            _cleaned_csv(source, role, revision, instance)
    except (ValueError, sqlite3.Error, OSError) as error:
        st.error(str(error) if isinstance(error, ValueError) else "The operation could not be committed. Retry the review.")


def _rule_settings(columns, key):
    policy = st.session_state.get(key, {})
    updated = validation_rule_controls(columns, policy, key, allow_advanced=True)
    if updated is not None:
        st.session_state[key] = updated
        st.rerun()
    return policy


def _findings(source, role, revision, instance, mapping, policy):
    store = source.owner.versions
    columns = store.headers
    identifiers = {column for semantic, column in mapping.items() if header_type(label_key(semantic)) == "Identifier"}
    identifiers.update(name for name in columns if store.baseline[1][name].expected == "Identifier")
    dataset_key = sha256(repr((source.identity, role)).encode()).hexdigest()
    search = st.session_state.setdefault(f"disk-search:{dataset_key}", {"query": None, "preview": None})
    categories, _ = store.finding_summary(role, revision, mapping, policy, open_findings=True)
    policy_hash = sha256(repr((policy, mapping)).encode()).hexdigest()[:16]
    selection_key = f"disk-selection:{dataset_key}"
    context = st.session_state.get(selection_key)
    if context is None or context["revision"] != (instance, policy_hash):
        context = {"revision": (instance, policy_hash), "scopes": set(), "included": set(),
                   "excluded": set(), "preview": None}
        st.session_state[selection_key] = context
    def clear_selection():
        for name in ("scopes", "included", "excluded"):
            context[name].clear()
        context["preview"] = None

    category = finding_search(columns, categories, identifiers, search, dataset_key, clear_selection)
    field, query = search["query"] or (("value", None), "")
    scope = (category or "", query.strip().casefold(), field)
    selection = tuple(tuple(sorted(context[name])) for name in ("scopes", "included", "excluded"))
    scope_args = dict(zip(("kind", "query", "search_by"), scope))
    size = DISPLAY.get()["rows"]
    page_key = f"disk-result:{sha256(repr((dataset_key, scope, size, search.get("search_generation", 0))).encode()).hexdigest()}"
    page = st.session_state.get(f"{page_key}:page", 1)
    submitted = search["query"] is not None
    if submitted:
        total, rows, records, _ = store.findings(role, revision, mapping, policy, status="Open",
                                                 limit=size, offset=(page - 1) * size, **scope_args)
    else:
        total = categories.get(category, 0) if category else sum(categories.values())
        rows, records = (), {}
    last = max(1, ceil(total / size))
    if submitted and page > last:
        st.session_state[f"{page_key}:page"] = last
        st.rerun()
    visible = [item[:4] for item in rows]
    selected, inside, visible_selected, groups = store.review_selection(role, revision, mapping, policy,
                                                                        selection, scope, visible)
    outside = f" ({selected - inside:,} outside current results)" if selected > inside else ""
    st.caption(f"{total:,} matching findings · {selected:,} selected{outside}")
    _, _, redo = store.history(role, limit=1)
    if action := finding_toolbar(bool(total), bool(selected), revision != 0, redo):
        if action == "Select":
            context["scopes"].add(scope)
            # A fresh Select All includes any rows previously unchecked in this scope.
            context["excluded"].difference_update(store.selected_exclusions(
                role, revision, mapping, policy, scope, context["excluded"]))
        elif action == "Clear":
            clear_selection()
        else:
            store.move(role, revision, action)
        context["preview"] = None
        st.rerun()
    if submitted:
        _bulk_findings(store, role, revision, dataset_key, mapping, policy, selection, selected, groups, scope, context)
    if not submitted:
        return
    st.subheader("Review Findings")
    if not total:
        st.info("No findings match the current search and category." if categories else
                "No unresolved findings under the current rules.")
        return
    if last > 1:
        st.number_input("Page", min_value=1, max_value=last, step=1, key=f"{page_key}:page")
    if off_page := inside - len(visible_selected):
        st.caption(f"{off_page:,} selected on other results pages")
    if st.button("Select Visible Page", disabled=len(visible_selected) == len(visible)):
        context["included"].update(visible)
        context["excluded"].difference_update(visible)
        context["preview"] = None
        st.rerun()
    with st.container(key="findings-table"):
        finding_header()
        for item in rows:
            target = item[:4]
            row, column, _, payload, decision, *_ = item
            finding = Finding(**json.loads(payload))
            key = sha256(repr((dataset_key, target)).encode()).hexdigest()
            original, current = records[row]
            business_ids = [(name, original[index]) for index, name in enumerate(columns) if name in identifiers]

            def toggle(selected, target=target):
                if selected:
                    context["excluded"].discard(target)
                    context["included"].add(target)
                else:
                    context["included"].discard(target)
                    context["excluded"].add(target)
                context["preview"] = None

            def category_values(finding=finding, column=column):
                configured = policy.get("columns", {}).get(column, {}).get("categories")
                if configured:
                    return configured
                return store.category_values(role, revision, column, finding.value)

            def peer_record(source_row):
                with source.owner.reader(role, revision=revision, include_profile=False) as reader:
                    record = reader.record(source_row, columns=columns)
                return _show_value(columns, record.values if record else None, "")

            def submit(action, field=None, value=None, note="", target=target, finding=finding):
                def write(destination, expected, selected_mapping, selected_policy):
                    if action in {"Edit", "Clear"} and not finding.column:
                        store.edit(destination, expected, finding.row, field, value, note, clear=action == "Clear",
                                   mapping=selected_mapping, policy=selected_policy,
                                   expected_value=current[columns.index(field)])
                    else:
                        command = {"Edit": "Manually Corrected", "Clear": "Manually Corrected",
                                   "Remove": "Approve"}.get(action, action)
                        reason = {"Approve": "Confirmed the suggested correction.",
                                  "Reject": "Rejected the suggested correction."}.get(action, note)
                        store.decide(destination, expected, selected_mapping, selected_policy, command, reason,
                                     target=target, value=value, clear=action == "Clear")

                _confirm_disk(store, role, revision, mapping, policy, write)

            with st.container(key=f"finding-row-{key}"):
                display = finding if column else replace(finding, value=_show_value(columns, current, ""))
                finding_row(display, key, columns, _show_value(columns, original, column), business_ids,
                            decision == "Rejected", target in visible_selected, toggle,
                            category_values, peer_record, submit)


def _confirm_disk(store, role, revision, mapping, policy, write):
    generation = store.navigation_generation(role)

    def execute(destination):
        if store.navigation_generation(role) != generation:
            raise ValueError("The dataset revision changed. Review the findings and try again.")
        if destination == role:
            write(role, revision, mapping, policy)
            return
        state = st.session_state
        source = state["loaded-dataset"][0]
        with source.owner.reader(destination, include_profile=False) as reader:
            expected = int(reader.info.revision)
        selected_mapping = state.get("version-mappings", {}).get(destination, {})
        selected_policy = state.get(f"disk-policy:{source.identity[0]}:{destination}", {})
        write(destination, expected, selected_mapping, selected_policy)

    confirm_cleaning(execute)


def _show_value(columns, values, column):
    if values is None:
        return None
    return repr(values[columns.index(column)]) if column else json.dumps(dict(zip(columns, values, strict=True)), ensure_ascii=False)


def _bulk_findings(store, role, revision, key, mapping, policy, selection, selected, groups, scope, context):
    if not groups:
        return
    contracts = {
        BULK_TRIM: ("Approve", "safe"),
        BULK_EXACT: ("Approve", "duplicates"),
        BULK_SUGGESTED: ("Approve", "suggested"),
        BULK_CUSTOM: ("Manually Corrected", "custom"),
        BULK_CATEGORY: ("Manually Corrected", "custom"),
        BULK_FORMAT: ("Approve", "format"),
        BULK_REJECT: ("Reject", None),
    }
    eligible = {}
    for kind, column, count, proposed, safe in groups:
        for action in eligible_bulk_actions(kind, column, proposed, safe):
            eligible.setdefault(action, []).append((kind, column, count))
        if safe and proposed > safe:
            for action in eligible_bulk_actions(kind, column, True, False):
                if action not in eligible_bulk_actions(kind, column, proposed, safe):
                    eligible.setdefault(action, []).append((kind, column, count))
    operation = bulk_action_dropdown(eligible)
    if not operation:
        context["preview"] = None
        return
    action, eligibility = contracts[operation]
    if operation == BULK_EXACT:
        duplicate_bulk_caption(sum(count for _, _, count in eligible[operation]))
    note = f"Reviewed selected findings. {operation}."
    value = field = None
    if operation in {BULK_CUSTOM, BULK_CATEGORY}:
        options = [(kind, column) for kind, column, _ in eligible[operation]]
        field = st.selectbox("Bulk finding and column", options, format_func=lambda entry: " · ".join(entry))
        categories = policy.get("columns", {}).get(field[1], {}).get("categories") if operation == BULK_CATEGORY else None
        value = (st.selectbox("Verified replacement", categories, key=f"{key}:bulk:{field}") if categories else
                 st.text_input("Verified replacement", max_chars=32767, key=f"{key}:bulk:{field}"))
        note = st.text_input("Bulk verification note", max_chars=1000)
    args = (role, revision, mapping, policy, action, note)
    kwargs = dict(selection=selection, value=value, eligibility=eligibility, bulk_field=field, kind=scope[0])
    signature = (selection, selected, scope, operation, field, value, note)
    if context["preview"] and context["preview"][0] != signature:
        context["preview"] = None
    if st.button("Preview Bulk Action"):
        context["preview"] = (signature, store.decide(*args, **kwargs, preview_page=1, include_targets=True))
    if not context["preview"]:
        return
    _, (count, rows, targets) = context["preview"]
    skipped = f" · {selected - count:,} selected findings skipped" if selected > count else ""
    st.caption(f"{count:,} affected findings{skipped}")
    if count > 10:
        page = st.number_input("Preview page", min_value=1, max_value=ceil(count / 10), step=1,
                               key=f"{key}:bulk-preview:{sha256(repr(signature).encode()).hexdigest()}")
        if page > 1:
            _, rows = store.decide(*args, **kwargs, preview_page=page)
    for payload, status, result in rows:
        finding = Finding(**json.loads(payload))
        if status == "Rejected":
            change = f"Keep {finding.value!r} · reject finding"
        elif not finding.column:
            change = f"Remove record {finding.value} · keep source row {finding.peer}"
        else:
            change = f"{finding.value!r} → {result!r}"
        st.text(f"Source row {finding.row} · {finding.column or 'Whole record'} · {finding.kind}: {change}")
    if st.button("Approve Bulk Action", type="primary", key=f"{key}:confirm-bulk"):
        def write(destination, expected, selected_mapping, selected_policy):
            store.decide(destination, expected, selected_mapping, selected_policy, action, note,
                         **kwargs, expected_targets=targets)
        _confirm_disk(store, role, revision, mapping, policy, write)


def _reviewed(source, role, revision, instance, mapping, policy):
    store = source.owner.versions
    columns = store.headers
    key = f"disk-reviewed:{instance}"
    state = st.session_state
    status = state.get(f"{key}:status", "All reviewed")
    status = {"All reviewed": "Reviewed", "Manually corrected": "Manually Corrected"}.get(status, status)
    page_key = f"{key}:records:{status}"
    page = state.get(page_key, 1)
    unique, counts, total, options = store.reviewed_rows(role, revision, mapping, policy, status, offset=(page - 1) * 100)
    st.caption(f"{unique:,} unique reviewed records · {sum(counts.values()):,} current findings "
               f"({counts.get('Approved', 0):,} approved, {counts.get('Rejected', 0):,} rejected, "
               f"{counts.get('Manually Corrected', 0):,} manually corrected)")
    if not unique:
        st.info("No reviewed records yet.")
        return
    reviewed_filter(f"{key}:status")
    if not total:
        st.info("No reviewed records match this decision type.")
        return
    if total > 100:
        st.number_input("Reviewed records page", min_value=1, max_value=ceil(total / 100), step=1, key=page_key)
    labels = {row: f"{row} · {statuses.replace(',', ', ').replace('Manually Corrected', 'Manually corrected')}"
              + (" · Removed" if removed else "") for row, statuses, removed in options}
    row = reviewed_selector(tuple(labels), labels.get, f"{page_key}:{page}:row")
    finding_page = state.get(f"{key}:{status}:{row}:page", 1)
    count, findings, values, _ = store.findings(role, revision, mapping, policy, status=status, query=str(row),
                                               search_by=("row", None), offset=(finding_page - 1) * 25)
    if count > 25:
        st.number_input("Page", min_value=1, max_value=ceil(count / 25), step=1, key=f"{key}:{status}:{row}:page")
    original, current = values[row]
    if current is None:
        st.caption("Record status: Removed")
    for index, item in enumerate(findings, (finding_page - 1) * 25):
        _, column, _, payload, decision, _, note = item
        finding = Finding(**json.loads(payload))
        displayed = "Approved (removed)" if current is None and decision == "Approved" and not column else decision
        method = ("No correction" if decision == "Rejected" else "Duplicate exclusion" if not column else
                  "Manual correction" if decision == "Manually Corrected" else "Suggested correction")
        with st.container(border=True):
            reviewed_card((column or "Whole record", _show_value(columns, original, column),
                           _show_value(columns, current, column), displayed.replace("Manually Corrected", "Manually corrected"),
                           method, note))
            edit_key = f"{key}:{row}:{status}:{index}"
            with st.expander(f"Edit decision · Finding {index + 1}", key=edit_key, on_change="rerun") as panel:
                if panel.open:
                    _amend(store, role, revision, mapping, policy, item, finding, current, edit_key)


def _amend(store, role, revision, mapping, policy, item, finding, current, key):
    options = ["Keep current source value", "Enter verified replacement"]
    if finding.kind in DUPLICATE_KINDS and current is not None:
        options.append("Remove exact duplicate" if finding.kind == DUPLICATE else "Remove verified duplicate")
    elif finding.proposed is not None:
        options.append("Apply recorded suggestion")
    with st.form(f"{key}:amend"):
        action = st.selectbox("Revised decision", options)
        column = finding.column or st.selectbox("Column to edit", store.headers)
        value = st.text_input("Verified replacement", max_chars=32767)
        note = st.text_input("Verification note", max_chars=1000)
        apply = st.form_submit_button("Save revised decision")
        clear = st.form_submit_button("Set value to missing", disabled=finding.kind == MISSING)
        if apply or clear:
            def write(destination, expected, selected_mapping, selected_policy):
                if (clear or action == options[1]) and not finding.column:
                    if current is None:
                        raise ValueError("Restore the excluded record before editing a field.")
                    store.edit(destination, expected, finding.row, column, "" if clear else value, note,
                               clear=clear, mapping=selected_mapping, policy=selected_policy,
                               expected_value=current[store.headers.index(column)])
                else:
                    command = ("Manually Corrected" if clear or action == options[1] else
                               "Reject" if action == options[0] else "Approve")
                    store.decide(destination, expected, selected_mapping, selected_policy, command, note,
                                 target=item[:4], value="" if clear else value, clear=clear)
            _confirm_disk(store, role, revision, mapping, policy, write)


def _cleaned_csv(source, role, revision, instance):
    if st.button("Prepare cleaned CSV", key=f"{instance}:export"):
        with TemporaryDirectory(prefix="metricverity-cleaned-") as directory:
            path = Path(directory) / "cleaned.csv"
            with source.owner.reader(role, revision=revision, include_profile=False) as reader:
                with path.open("x", encoding="utf-8-sig", newline="") as output:
                    reader.write_csv(output)
            link, revoke = issue(path, "cleaned.csv")
            lease = download_lease("cleaning")
            lease.close()
            if link:
                lease.callback(revoke)
            st.session_state["disk-cleaned-export"] = (instance, link)
    prepared = st.session_state.get("disk-cleaned-export")
    if prepared and prepared[0] == instance:
        if prepared[1]:
            st.markdown(f"[Download cleaned CSV]({prepared[1]})")


def _history(store, role, revision, instance, versions):
    st.markdown("**Version history and audit**")
    st.caption(f"Current revision {revision}")
    if role == "Cleaned":
        st.caption(f"Forked from Original revision {versions.working.parent_revision}.")
    page = st.number_input("History page", min_value=1, step=1, key=f"disk-history:{instance}")
    revisions, total, _ = store.history(role, offset=(page - 1) * 25)
    navigation = store.navigation(role, offset=(page - 1) * 25)
    if navigation:
        st.dataframe([dict(zip(("From revision", "To revision", "History action", "UTC"), row, strict=True))
                      for row in navigation], hide_index=True)
    if not total:
        return
    headers = ("Revision", "Parent", "Action", "Verification note", "UTC")
    st.dataframe([dict(zip(headers, row, strict=True)) for row in revisions], hide_index=True)
    target = st.selectbox("Review revision", [0, *(row[0] for row in revisions)], key=f"disk-revision:{instance}")
    if st.button("Restore revision", disabled=target == revision):
        store.move(role, revision, "Restore revision", target)
        st.rerun()
    if target:
        if definition := store.transformation(target):
            st.json(definition, expanded=False)
        audit_page = st.number_input("Audit page", min_value=1, step=1, key=f"disk-audit:{instance}:{target}")
        events = store.audit(role, target, offset=(audit_page - 1) * 25)
        st.dataframe([{"Source Row ID": row, "Before": json.dumps(json.loads(before), ensure_ascii=False),
                       "After": "Excluded" if excluded else json.dumps(json.loads(after), ensure_ascii=False)}
                      for row, before, after, excluded in events], hide_index=True)
        evidence = store.review_audit(role, target, offset=(audit_page - 1) * 25)
        if evidence:
            st.dataframe([{"Source Row ID": row, "Column": col or "Record", "Finding": kind, "Decision": status,
                           "Value at review": json.loads(issue)["value"], "Decision value": result, "Verification note": note}
                          for row, col, kind, status, issue, result, note in evidence], hide_index=True)
