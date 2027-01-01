"""Review full-data cross-table relationship suggestions before saving bindings."""

from dataclasses import asdict
from hashlib import sha256
from html import escape
from math import atan2, degrees, hypot
from pathlib import Path

import pandas as pd
import streamlit as st

from metricverity.custom_analytics import CustomResult
from metricverity.model_receipts_ui import collect_model_result
from metricverity.relationship_layout import MAX_COORDINATE, RELATIONSHIP_LAYOUT, validate_layout
from metricverity.relationship_analysis import CARDINALITY_LABELS, cardinality_label, high_confidence_relationship, key_named, relationship_links, suggest_columns, validate_relationship



_diagram_component = st.components.v2.component(
    "metricverity.relationship_layout", html='<div class="mv-layout-root"></div>',
    js=(Path(__file__).resolve().parents[1] / "assets/components/relationship-layout.js").read_text(),
    css=".mv-model-canvas { overflow: auto; max-height: max(420px, 72dvh); padding: 1px; }"
        ".mv-model-canvas::-webkit-scrollbar { width: 12px; height: 12px; }"
        ".mv-model-canvas::-webkit-scrollbar-track { background: var(--mv-card); }"
        ".mv-model-canvas::-webkit-scrollbar-thumb { background: var(--mv-dark-border, #7892a6);"
        " border: 2px solid var(--mv-card); border-radius: 8px; }"
        ".mv-model-canvas::-webkit-scrollbar-corner { background: var(--mv-card); }"
        ".mv-layout-root .mv-model-card header { cursor: grab; touch-action: none; user-select: none; }"
        ".mv-layout-root .mv-model-card header:active { cursor: grabbing; }",
    isolate_styles=False,
)

def frame_values(frame, column):
    return iter(frame[column])


def relationship_diagrams(source_name, source_columns, references, revision, label, *,
                          primary=(), foreign=(), local_links=()):
    """Render one scrollable model with schema-positioned field ports."""
    saved = st.session_state.get("integration-relationships", {})
    source_columns = tuple(source_columns)
    state = st.session_state
    source = state["loaded-dataset"][0]
    token = sha256(repr(source.identity).encode()).hexdigest()
    widget = f"relationship-layout:{token}"
    defaults = {"primary": [80, 60]}
    layout = state.get(RELATIONSHIP_LAYOUT, {})
    if st.button("Reset layout", key=f"{widget}:reset", disabled=not layout):
        state[RELATIONSHIP_LAYOUT] = layout = {}
    source_left, source_top = layout.get("primary", defaults["primary"])
    cards = [model_card(source_name, source_columns, source_left, source_top, primary, foreign, key="primary")]
    bounds = [(source_left + 249, source_top + 34 + 26 * len(source_columns))]

    paths = []
    proposals = st.session_state.get("integration-visible-suggestions", {})
    for left, right, first, second in local_links:
        start = 47 + 26 * source_columns.index(left)
        end = 47 + 26 * source_columns.index(right)
        title = escape(f"{left} ({first}) to {right} ({second})")
        paths.append(
            f'<div role="img" aria-label="{title}" class="mv-model-self-link" '
            f'data-top-offset="{min(start, end)}" style="position:absolute;left:{source_left + 249}px;'
            f'top:{source_top + min(start, end)}px;width:25px;'
            f'height:{abs(start - end)}px;border:1px solid currentColor;border-left:0;'
            'color:var(--mv-model-connector,#0f766e)">'
            f'{cardinality_marker(first, 251, start, offset_left=249, offset_top=min(start, end))}'
            f'{cardinality_marker(second, 251, end, offset_left=249, offset_top=min(start, end))}</div>'
        )
    top = 60
    row_height = 26
    for identity, (reference, frame) in references.items():
        columns = tuple(frame.columns)
        key = reference.identity[2]
        defaults[key] = [510, top]
        left_pos, top_pos = layout.get(key, defaults[key])
        cards.append(model_card(label(reference), columns, left_pos, top_pos, key=key))
        bounds.append((left_pos + 249, top_pos + 34 + row_height * len(columns)))

        active = relationship_links(saved.get(identity))
        for left, right, cardinality, pin, suggested in (
            *((*link, False) for link in active),
            *((*link, True) for link in proposals.get(identity, ())),
        ):
            if (pin != revision or left not in source_columns or right not in columns
                    or cardinality not in CARDINALITY_LABELS):
                continue
            source_offset = 47 + row_height * source_columns.index(left)
            reference_offset = 47 + row_height * columns.index(right)
            start = source_top + source_offset
            end = top_pos + reference_offset
            start_x = source_left + 249
            run = left_pos - start_x
            first, second = cardinality.split(":")
            title = escape(f"{left} → {right} · {cardinality_label(cardinality)}" + (" · Suggested" if suggested else ""))
            stroke = "repeating-linear-gradient(90deg,currentColor 0 5px,transparent 5px 9px)" if suggested else "currentColor"
            rise = end - start
            distance = hypot(run, rise)
            angle = degrees(atan2(rise, run))
            paths.append(
                f'<div role="img" aria-label="{title}" title="{title}" class="mv-model-connection" '
                f'data-reference-table="{key}" data-source-offset="{source_offset}" data-reference-offset="{reference_offset}" '
                f'data-source-y="{start}" data-reference-y="{end}" '
                'style="position:absolute;inset:0;pointer-events:none;color:var(--mv-model-connector,#0f766e)">'
                f'<span style="position:absolute;left:{start_x}px;top:{start}px;width:{distance:.4f}px;'
                f'height:1.5px;background:{stroke};transform-origin:left center;transform:rotate({angle:.5f}deg)"></span>'
                f'{cardinality_marker(first, start_x + 6, start)}{cardinality_marker(second, left_pos - 13, end)}</div>'
            )
        top += 34 + row_height * len(columns) + 20
    height = max(bottom for _, bottom in bounds) + 16
    width = max(1200, max(right for right, _ in bounds) + 110)
    diagram = (
        '<div class="mv-model-canvas" role="region" aria-label="Relationship diagram" tabindex="0">'
        f'<div style="position:relative;width:{width}px;height:{height}px">'
        f'{"".join(cards)}{"".join(paths)}</div></div>'
    )

    def move():
        event = state.get(widget, {}).get("move")
        if not isinstance(event, dict) or event.get("token") != token:
            return
        key = event.get("table")
        if not isinstance(key, str) or key not in defaults:
            return
        point = event.get("point")
        try:
            validate_layout({key: point}, defaults)
        except ValueError:
            return
        updated = dict(state.get(RELATIONSHIP_LAYOUT, {}))
        if point == defaults[key]:
            updated.pop(key, None)
        else:
            updated[key] = point
        state[RELATIONSHIP_LAYOUT] = updated

    _diagram_component(key=widget, data={"diagram": diagram, "limit": MAX_COORDINATE, "token": token},
                       on_move_change=move)
    return diagram


def relationship_report(requested, source, source_name, references, pin, role, revision, label, diagram, *,
                        values=frame_values):
    if not requested:
        return
    state = st.session_state
    confirmed = state.get("integration-relationships", {})
    suggestions = state.get("integration-visible-suggestions", {})
    scans = state.get("integration-relationship-scans", {})
    def records(table):
        if isinstance(table, pd.DataFrame):
            return len(table)
        with table.source.owner.reader(table.role, revision=table.revision, include_profile=False) as reader:
            return reader.info.records

    tables = []
    for identity, (reference, frame) in references.items():
        candidate_evidence = {(left, right): evidence for left, right, _, evidence in
                              scans.get(identity, (None, None, ()))[2]}
        links = []
        for status, bindings in (("Confirmed", relationship_links(confirmed.get(identity))),
                                 ("Suggested", suggestions.get(identity, ()))):
            for left, right, cardinality, link_pin in bindings:
                validation = None
                current = link_pin == pin
                if current:
                    evidence = candidate_evidence.get((left, right))
                    if evidence is None:
                        evidence = validate_relationship(values(source, left), values(frame, right))
                    validation = asdict(evidence)
                    for profile in (validation["source"], validation["reference"]):
                        profile["families"] = sorted(profile["families"])
                links.append({"source_column": left, "reference_column": right, "cardinality": cardinality,
                              "status": status, "current_revision": current, "pin": link_pin,
                              "validation": validation})
        tables.append({"identity": reference.identity, "name": label(reference), "columns": tuple(frame.columns),
                       "relationships": links, "records": records(frame)})
    context = {"dataset": source_name, "source_records": records(source), "revision": pin,
               "connected_tables": tables, "diagram_html": diagram}
    count = sum(len(table["relationships"]) for table in tables)
    collect_model_result("Relationship Database", role, revision, "Revision-pinned relationship model",
                         tuple(source.columns), CustomResult((), (), len(tables), count), context,
                         key="relationship-database", requested=True,
                         limitations=["Suggested relationships await confirmation. Earlier pins require revalidation."])


def cardinality_marker(symbol, x, y, *, offset_left=0, offset_top=0):
    return (f'<span style="position:absolute;left:{x - offset_left}px;top:{y - offset_top - 15}px;'
            f'font:600 12px system-ui;background:var(--mv-model-surface,#fff)">{symbol}</span>')


def model_card(name, columns, left, top, primary=(), foreign=(), *, key):
    title = escape(str(name))
    fields = []
    for field in columns:
        name = escape(str(field))
        markers = "".join(
            f'<strong title="{title}" style="color:var(--mv-model-connector,#0f766e);margin-right:5px">{abbreviation}</strong>'
            for keys, title, abbreviation in ((primary, "Primary key", "PK"), (foreign, "Foreign key", "FK"))
            if field in keys
        )
        fields.append(
            f'<div title="{name}" style="height:26px;line-height:26px;padding:0 9px;'
            'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;'
            f'box-shadow:inset 0 -1px var(--mv-model-separator,#e2e8f0)">{markers}{name}</div>'
        )
    return (
        f'<article class="mv-model-card" data-table="{key}" aria-label="{title} schema" style="position:absolute;left:{left}px;top:{top}px;'
        'width:249px;outline:1px solid #94a3b8;background:var(--mv-model-surface,#fff);color:var(--mv-model-text,#18283b);font:13px system-ui">'
        f'<header title="{title}" style="height:34px;line-height:34px;padding:0 9px;background:#164e82;'
        f'color:white;font-weight:650;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{title}</header>'
        f'{"".join(fields)}</article>'
    )


def store_relationship(saved, identity, links, edit, selection, revision, evidence):
    if any(index != edit and link[:2] == selection and link[3] == revision for index, link in enumerate(links)):
        st.error("This relationship is already confirmed for the selected revision.")
        return False
    updated = list(links)
    confirmed = (*selection, evidence.cardinality, revision)
    if edit is None:
        updated.append(confirmed)
    else:
        updated[edit] = confirmed
    saved[identity] = tuple(updated)
    return True


def sync_relationship_model(revision, source, references, *, values=frame_values, retained=()):
    state = st.session_state
    saved = state.setdefault("integration-relationships", {})
    scans = state.setdefault("integration-relationship-scans", {})
    dismissed = state.setdefault("integration-dismissed-suggestions", {})
    pending = state.pop("integration-new-references", set())
    visible = {}
    for identity in tuple(saved):
        if identity not in references and identity not in retained:
            saved.pop(identity)
    for identity in tuple(scans):
        if identity not in references:
            scans.pop(identity)
    for identity, (_, frame) in references.items():
        if identity not in scans or scans[identity][:2] != (revision, "key-suitability-v2"):
            scans[identity] = revision, "key-suitability-v2", tuple(
                (left, right, reason, validate_relationship(values(source, left), values(frame, right)))
                for left, right, reason in suggest_columns(source.columns, frame.columns)
            )
        _, _, candidates = scans[identity]
        hidden = dismissed.get(identity, set())
        if identity in pending and not saved.get(identity):
            automatic = high_confidence_relationship(candidates)
            if automatic and automatic[:2] not in hidden:
                saved[identity] = ((*automatic, revision),)
        bindings = {link[:2] for link in relationship_links(saved.get(identity))}
        visible[identity] = tuple(
            (left, right, evidence.cardinality, revision)
            for left, right, _, evidence in candidates
            if evidence.cardinality != "No Relationship" and (left, right) not in bindings | hidden
            and (key_named(left) or key_named(right))
        )
    state["integration-visible-suggestions"] = visible


def relationship_controls(source_identity, revision, source, references, label, *, values=frame_values, source_name):
    state = st.session_state
    saved = state["integration-relationships"]
    dismissed = state.setdefault("integration-dismissed-suggestions", {})
    st.selectbox("Source table", (source_name,), key="relationship-source-table",
                 help="The active dataset revision is the source of the model.")
    target = st.selectbox("Reference table", tuple(references),
                          format_func=lambda identity: label(references[identity][0]),
                          key=f"relationship-reference-table:{bool(references)}", disabled=not references)
    if target is None:
        st.caption("Use Connect Another Table to create a relationship.")
        return
    for identity, (reference, frame) in references.items():
        if identity != target:
            continue
        key = sha256(repr((source_identity, identity)).encode()).hexdigest()
        with st.expander(f"Relationship with {label(reference)}"):
            links = relationship_links(saved.get(identity))
            suggestions = state["integration-visible-suggestions"].get(identity, ())
            entries = (*links, *suggestions)
            table = pd.DataFrame(
                [(left, right, cardinality_label(cardinality)) for left, right, cardinality, _ in entries],
                columns=("Source column", "Reference column", "Cardinality"),
            )
            if len(table) > 1:
                with st.popover("Sort relationships"):
                    sort_column = st.selectbox("Sort by", (None, *table.columns),
                                               format_func=lambda name: name or "Model order", key=f"{key}:sort")
                    descending = st.checkbox("Descending", disabled=sort_column is None, key=f"{key}:descending")
                if sort_column is not None:
                    table = table.sort_values(sort_column, ascending=not descending, kind="stable")
            st.table(table, hide_index=True)
            if any(pin != revision for _, _, _, pin in links):
                st.caption("Revalidate saved relationships from an earlier revision before using them.")
            if suggestions:
                st.caption("Dashed lines represent validated suggestions awaiting confirmation.")
            edit = st.selectbox(
                "Relationship to edit", (None, *range(len(entries))),
                format_func=lambda index: "New relationship" if index is None else
                f"{entries[index][0]} → {entries[index][1]} · {cardinality_label(entries[index][2])}"
                + (" · Suggested" if index >= len(links) else ""),
                key=f"{key}:binding:{sha256(repr(entries).encode()).hexdigest()[:16]}",
            )
            binding = entries[edit] if edit is not None else None
            saved_edit = edit if edit is not None and edit < len(links) else None
            if binding and st.button("Remove relationship", key=f"{key}:remove"):
                remaining = tuple(link for index, link in enumerate(links) if index != saved_edit)
                if remaining:
                    saved[identity] = remaining
                else:
                    saved.pop(identity, None)
                dismissed.setdefault(identity, set()).add(binding[:2])
                state.pop(f"{key}:review", None)
                st.rerun()
            fields = binding[:2] if binding else (None, None)
            control = f"{key}:{sha256(repr(binding).encode()).hexdigest()[:16]}"
            left_fields, right_fields = list(source.columns), list(frame.columns)
            left = st.selectbox("Source matching column", left_fields,
                                index=left_fields.index(fields[0]) if fields[0] in left_fields else None,
                                key=f"{control}:left")
            right = st.selectbox("Reference matching column", right_fields,
                                 index=right_fields.index(fields[1]) if fields[1] in right_fields else None,
                                 key=f"{control}:right")
            selection = (left, right)
            if st.button("Validate relationship", disabled=not all(selection), key=f"{key}:validate"):
                state[f"{key}:review"] = (selection, revision, edit,
                                          validate_relationship(values(source, left), values(frame, right)))
            review = state.get(f"{key}:review")
            if review is None or review[:3] != (selection, revision, edit):
                continue
            evidence = review[3]
            st.text(f"{cardinality_label(evidence.cardinality)} · {evidence.matching_keys:,} matched distinct keys")
            st.caption(f"Blank keys: {evidence.source.blanks:,} on source and {evidence.reference.blanks:,} on reference. "
                       f"Distinct keys: {evidence.source.distinct:,} and {evidence.reference.distinct:,}.")
            if not evidence.compatible:
                st.warning("The selected keys have incompatible or empty data types.")
            st.caption(f"Matched rows {evidence.source.matched_rows:,} of {evidence.source.rows:,} on source and "
                       f"{evidence.reference.matched_rows:,} of {evidence.reference.rows:,} on reference.")
            st.caption(f"Unmatched nonblank rows: {evidence.source.rows - evidence.source.blanks - evidence.source.matched_rows:,} on source and "
                       f"{evidence.reference.rows - evidence.reference.blanks - evidence.reference.matched_rows:,} on reference. "
                       f"Repeated key rows: {evidence.source.rows - evidence.source.blanks - evidence.source.distinct:,} on source and "
                       f"{evidence.reference.rows - evidence.reference.blanks - evidence.reference.distinct:,} on reference.")
            if evidence.cardinality == "No Relationship":
                continue
            if not evidence.preserves_source_grain:
                st.warning("A join could multiply source rows. Saving this relationship only records the model link.")
            st.caption("Confirmed links describe the model. No join runs automatically.")
            action = "Save relationship" if binding else "Confirm relationship"
            if st.button(action, key=f"{key}:confirm"):
                observed = validate_relationship(values(source, left), values(frame, right))
                if observed == evidence:
                    if store_relationship(saved, identity, links, saved_edit, selection, revision, evidence):
                        if binding and binding[:2] != selection:
                            dismissed.setdefault(identity, set()).add(binding[:2])
                        dismissed.get(identity, set()).discard(selection)
                        state.pop(f"{key}:review", None)
                        st.rerun()
                else:
                    st.error("The source changed. Revalidate before confirming.")
