"""Workspace-wise report selection and export for both dataset engines."""

from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import streamlit as st
from reportlab.platypus import LayoutError

from metricverity.analytics_builder_ui import compact_action_styles
from metricverity.executive_ui import render_preview
from metricverity.preferences import DISPLAY
from metricverity.report_collection import composition, grouped_reports, selection_draft
from metricverity.report_configuration import REPORT_TYPES, SECTIONS, configuration_from
from metricverity.report_document import build_document
from metricverity.report_exports import safe_filename
from metricverity.reports import DatasetRevision
from metricverity.selected_report_exports import FORMATS, write_selected
from metricverity.workspace_download import issue, prepared_link_available


def membership_controls(options, key, *, default=(), columns=1, labels=None, locked=False):
    if not locked:
        select, clear = st.columns(2)
        for target, name, checked in ((select, "Select All", True), (clear, "Clear Selection", False)):
            target.button(name, key=f"{key}:{checked}", on_click=st.session_state.update,
                          args=({f"{key}:{option}": checked for option in options},))
    selected = []
    for index, option in enumerate(options):
        if index % columns == 0:
            targets = st.columns(columns)
        widget_key = f"{key}:{option}"
        if widget_key not in st.session_state:
            st.session_state[widget_key] = option in default
        checked = targets[index % columns].checkbox(
            labels.get(option, option) if labels else option, key=widget_key, disabled=locked)
        if checked:
            selected.append(option)
    return tuple(selected)



def toggle_collection(draft, keys, checked):
    excluded = set(draft["unchecked_components"])
    draft["unchecked_components"] = sorted(excluded.difference(keys) if checked else excluded.union(keys))
    st.session_state.pop("report-selection-preview", None)


def remove_from_collection(draft, key):
    if key not in draft["removed_components"]:
        draft["removed_components"].append(key)
    st.session_state.pop("report-selection-preview", None)


def report_collection(source, dataset, reports):
    state = st.session_state
    identity = source.identity
    context = sha256(repr(identity).encode()).hexdigest()[:24]
    libraries = state.setdefault("saved-report-configurations", {})
    library = libraries.get(identity, ())
    drafts = state.setdefault("report-drafts", {})
    saved = library[-1] if library else None
    draft = drafts.setdefault(identity, {
        "title": saved.title if saved else "", "author": saved.author if saved else "",
        "kind": REPORT_TYPES[0], "selection": [], "order": list(SECTIONS),
        "removed_components": [],
    })
    selection_draft(draft, reports, saved)
    draft.setdefault("removed_components", [])
    visible = {key: report for key, report in reports.items() if key not in draft["removed_components"]}
    entries = tuple(key for key in visible if key not in draft["unchecked_components"])

    st.caption(f"{len(visible)} collected items · {len(entries)} selected for report")
    st.subheader("Report Collection")
    st.checkbox("Select All", value=bool(visible) and len(entries) == len(visible),
                key=f"report-all:{context}:{sha256(repr(tuple(visible)).encode()).hexdigest()}:{len(entries)}",
                disabled=not visible, on_change=_select_all, args=(draft, tuple(visible)))
    if not visible:
        st.info("Use Add to Report in a workspace to collect a captured result.")
    compact_action_styles()
    st.html("""<style>
      [class*="st-key-report-selection-row-"] {
          display:grid !important; grid-template-columns:minmax(0,1fr) auto; align-items:center;
      }
      [class*="st-key-report-selection-row-"] label p {
          white-space: normal; overflow-wrap: anywhere;
      }
      [class*="st-key-report-selection-row-"] > * { min-width:0; }
      [class*="st-key-analytics-heading-report-remove-"] button {
          width: 2.25rem; height: 2.25rem; padding: 0; gap: 0;
          display: flex; justify-content: center; align-items: center;
      }
      [class*="st-key-analytics-heading-report-remove-"] button p {
          position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%);
      }
    </style>""")
    for title, icon, keys in grouped_reports(visible):
        with st.container(border=True):
            st.subheader(title, anchor=False)
            st.caption(f":material/{icon}: {len(keys)} {'item' if len(keys) == 1 else 'items'}")
            for key in keys:
                report = visible[key]
                checked = key in entries
                with st.container(horizontal=True, wrap=False, vertical_alignment="center",
                                  key=f"report-selection-row-{key}"):
                    st.checkbox(
                        report.name, value=checked, key=f"report-item:{context}:{key}:{checked}",
                        on_change=toggle_collection, args=(draft, (key,), not checked),
                    )
                    with st.container(width="content", key=f"analytics-heading-report-remove-{key}"):
                        st.button(f"Remove {report.name} from the current collection",
                                  width="content", key=f"report-remove:{key}",
                                  on_click=remove_from_collection, args=(draft, key))

    st.subheader("Export Options")
    chosen = None
    if library:
        index = st.selectbox("Saved report", range(len(library)), index=None,
                             format_func=lambda i: f"{library[i].title} · {i + 1}",
                             placeholder="Use current selection", key=f"report-library:{context}:{len(library)}")
        if index is not None:
            chosen = library[index]
            st.caption(f"Saved report selected · {len(chosen.entries)} captured items. Clear the saved report choice to use the current collection.")
    title = st.text_input("Report Title", value=draft["title"] or f"{dataset.filename} report",
                          max_chars=160, key=f"report-title:{context}")
    author = st.text_input("Prepared By", value=draft["author"], max_chars=120, key=f"report-author:{context}")
    draft.update(title=title, author=author)
    complete = st.checkbox("Include executive summary (complete report)", disabled=chosen is not None,
                           key=f"report-complete:{context}")
    config = chosen or composition(title, author, reports, entries, complete=complete)
    missing = any(key not in reports for key in config.entries)
    historical = not missing and any(not reports[key].is_current(dataset) for key in config.entries)
    if historical:
        st.info("This selection includes historical evidence. Each item retains its captured version and revision.")
    blocked = not config.entries or missing or not config.title.strip()
    if missing:
        st.warning("This saved report references unavailable evidence.")
    preferred = {"CSV": "CSV tables (ZIP)"}.get(DISPLAY.get()["export"], DISPLAY.get()["export"])
    format_name = st.selectbox("Export Format", tuple(FORMATS), index=tuple(FORMATS).index(preferred),
                               key=f"report-format:{context}")
    if format_name == "CSV tables (ZIP)":
        st.caption("Each selected table is exported separately. Revision metadata is included in the ZIP.")
    preview_key = (identity, config, historical)
    preview, save, prepare = st.columns(3)
    if preview.button("Preview Report", disabled=blocked):
        state["report-selection-preview"] = preview_key
    if save.button("Save Report", disabled=blocked or chosen is not None):
        checked = configuration_from(asdict(config), reports)
        if checked in library:
            st.info("This report is already saved.")
        else:
            libraries[identity] = (*library, checked)
            st.success("Report saved. Save the workspace to carry it to a new session.")
    if state.get("report-selection-preview") == preview_key and not blocked:
        with st.container(border=True, key="workspace-card-document-preview"):
            try:
                render_preview(build_document(config, reports, dataset, historical=historical))
            except (ValueError, KeyError, ArithmeticError, TypeError) as error:
                st.error(f"Could not preview the selected evidence: {error}")
    if prepare.button("Prepare Download", disabled=blocked):
        _prepare_export(format_name, config, reports, dataset, historical)
    prepared = state.get("selected-report-downloads", {})
    for name, (label, href, revoke) in tuple(prepared.items()):
        if not prepared_link_available(href):
            del prepared[name]
            continue
        link, cancel = st.columns([3, 1])
        link.markdown(f"[Download selected {label}]({href})")
        if cancel.button("Cancel", key=f"cancel-selected-report:{href}"):
            revoke()
            del prepared[name]
            st.rerun()


def _select_all(draft, keys):
    checked = not all(key not in draft["unchecked_components"] for key in keys)
    toggle_collection(draft, keys, checked)


def _prepare_export(format_name, config, reports, dataset, historical):
    from metricverity.disk_workspace_ui import download_lease

    extension, _ = FORMATS[format_name]
    name = safe_filename(config.title, extension)
    if extension == "zip":
        suffix = "evidence-pack" if format_name == "Evidence Pack" else "csv-tables"
        name = f"{Path(name).stem[:89 - len(suffix)]}-{suffix}.zip"
    try:
        with st.spinner("Preparing the selected report…"), TemporaryDirectory(prefix="metricverity-report-") as directory:
            path = Path(directory) / name
            write_selected(path, format_name, config, reports, dataset, historical)
            href, revoke = issue(path, name)
            if href:
                lease = download_lease("selected-report")
                prepared = st.session_state.setdefault("selected-report-downloads", {})
                if name in prepared:
                    prepared[name][2]()
                prepared[name] = (format_name, href, revoke)
                lease.callback(revoke)
    except (OSError, ValueError, LayoutError, ArithmeticError, KeyError, TypeError) as error:
        st.error(f"Could not prepare this export: {error}")


def reports_workspace(raw, mapping, review, *, confirmed=None):
    state = st.session_state
    source = state["loaded-dataset"][0]
    dataset = DatasetRevision.from_state(state, review, mapping if confirmed is None else confirmed)
    reports = state.setdefault("report_collections", {}).get(source.identity, {})
    report_collection(source, dataset, reports)
