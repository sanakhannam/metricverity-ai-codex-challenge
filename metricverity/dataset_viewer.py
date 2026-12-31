"""Read-only dataset inspection with whole-dataset queries and bounded tables."""

from itertools import islice
from math import ceil
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd
import streamlit as st


from metricverity.preferences import DISPLAY, ROWS
from metricverity.ingestion import source_row_label
from metricverity.staged_workspace import STAGED_LABEL, STALE_READ, can_publish, experimental_reader

PAGE_SIZES = ROWS
COMPONENTS = Path(__file__).resolve().parents[1] / "assets/components"
PROFILE_FILTER_CLOSE = COMPONENTS / "profile-filter-close.html"
DISTINCT_PAGE_SIZE = 100

value_dropdown = st.components.v2.component(
    "metricverity.profile_filter_values",
    html="""<label></label><div class="wrapper">
        <div class="field">
            <input role="combobox" aria-autocomplete="list" aria-expanded="false" autocomplete="off"
                   maxlength="32767" placeholder="Choose a filter value">
            <button class="clear" type="button" hidden>×</button>
            <button class="toggle" type="button" aria-label="Open or close filter values">
                <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
                    <path d="m4 6 4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.5"/>
                </svg>
            </button>
        </div>
        <div class="popup" hidden><div role="listbox"></div><div role="status"></div></div>
    </div>""",
    css=(COMPONENTS / "profile-filter-values.css").read_text(),
    js=(COMPONENTS / "profile-filter-values.js").read_text(),
)


def matching_rows(frame, search="", filters=None, sort_column=None, ascending=True, *, exact=False):
    """Return source positions in display order without copying the dataset."""
    positions = np.arange(len(frame))
    if search:
        matches = np.zeros(len(frame), dtype=bool)
        for _, values in frame.items():
            matches |= values.str.contains(search, case=False, regex=False, na=False).to_numpy(dtype=bool)
            if matches.all():
                break
        positions = positions[matches]
    for column, query in (filters or {}).items():
        if exact or query:
            values = frame[column].iloc[positions]
            matches = values.eq(query) if exact else values.str.contains(query, case=False, regex=False, na=False)
            positions = positions[matches.to_numpy(dtype=bool)]
    if sort_column is not None:
        values = frame[sort_column].iloc[positions].reset_index(drop=True)
        order = values.sort_values(ascending=ascending, kind="stable").index.to_numpy()
        positions = positions[order]
    return positions


def viewer_open(scope, label="View Full Dataset", *, close_label="Hide Dataset"):
    key = f"dataset-view:{scope}"
    views = st.session_state.setdefault("open-dataset-views", {})
    opened = views.get(scope, False)
    st.button(close_label if opened else label, key=f"{key}:toggle",
              icon=":material/visibility_off:" if opened else ":material/table_view:",
              on_click=views.__setitem__, args=(scope, not opened))
    return opened


def page_controls(key, page, last, *, compact=False):
    page_key = f"{key}:page"

    def set_page(number):
        st.session_state[page_key] = number

    if compact:
        first, previous, position, following, final = st.columns(5, vertical_alignment="center")
        for slot, label, suffix, disabled, target in (
            (first, "First", "first", page == 1, 1),
            (previous, "Previous", "prev", page == 1, page - 1),
            (following, "Next", "next", page == last, page + 1),
            (final, "Last", "last", page == last, last),
        ):
            slot.button(label, key=f"{key}:{suffix}", width="stretch", disabled=disabled,
                        on_click=set_page, args=(target,))
        position.markdown(f"<div style='text-align:center'>Page {page:,} of {last:,}</div>", unsafe_allow_html=True)
        return page
    if last == 1:
        return page
    if st.session_state.get(page_key) != page:
        set_page(page)
    with st.container(key=f"dataset-page-controls_{key.replace(':', '_')}"):
        st.html("""
            <style>
            [class*="st-key-dataset-page-controls_"] [data-testid="stNumberInput"] [data-testid="stNumberInputContainer"]::before {
                content: "Page";
                align-self: center;
                padding-inline-start: 0.65rem;
                flex-shrink: 0;
            }
            [class*="st-key-dataset-page-controls_"] [data-testid="stNumberInput"] input {
                padding-inline-start: 0.35rem;
            }
            </style>
        """)
        first, previous, direct, following, final = st.columns([1, 1, 1.8, 1, 1], vertical_alignment="center")
        first.button("First", key=f"{key}:first", width="stretch", disabled=page == 1, on_click=set_page, args=(1,))
        previous.button("Previous", key=f"{key}:prev", width="stretch", disabled=page == 1,
                        on_click=set_page, args=(page - 1,))
        page = direct.number_input("Page", min_value=1, max_value=last, step=1, key=page_key, label_visibility="collapsed")
        following.button("Next", key=f"{key}:next", width="stretch", disabled=page == last,
                         on_click=set_page, args=(page + 1,))
        final.button("Last", key=f"{key}:last", width="stretch", disabled=page == last, on_click=set_page, args=(last,))
    return page


def _staged_controls(reader, key, reset_page):
    columns = st.multiselect("Visible columns", reader.info.columns, key=f"{key}:columns", on_change=reset_page,
                             help="Leave empty to show all source columns.")
    mode = st.selectbox("Exact lookup", ("Browse", "Source Row ID", "Business identifier"),
                        key=f"{key}:lookup", on_change=reset_page)
    value, identifier = "", None
    if mode == "Source Row ID":
        value = st.text_input("Source Row ID", key=f"{key}:row-id", max_chars=10, on_change=reset_page)
    elif mode == "Business identifier":
        identifiers = tuple(dict.fromkeys((*reader.info.primary_key, *(column for column, field in
                            reader.profile()["schema"].items() if field.expected == "Identifier"))))
        if identifiers:
            identifier = st.selectbox("Identifier column", identifiers, key=f"{key}:identifier", on_change=reset_page)
            value = st.text_input("Exact identifier value", key=f"{key}:identifier-value", max_chars=32767,
                                  on_change=reset_page)
        else:
            st.caption("No source column is inferred as an identifier.")
    if mode != "Browse":
        st.caption("Exact lookup uses the selected identifier only. Browse search, filters and sort are paused.")
    st.caption("Staged text search uses Unicode case folding. Sort uses source text, with ties in Source Row ID order. "
               "Typed comparisons and regular expressions are unavailable.")
    return tuple(columns) or None, mode, value, identifier


def _staged_page(reader, key, size, controls, search, filters, column, ascending, *, exact=False):
    from metricverity.staged_dataset import DatasetQueryError, Page, TextFilter

    columns, mode, value, identifier = controls
    page = st.session_state.get(f"{key}:page", 1)
    names = columns or reader.info.columns
    if mode == "Source Row ID":
        if value and (not value.isascii() or not value.isdecimal()):
            raise DatasetQueryError("Enter a whole-number Source Row ID.")
        record = reader.record(int(value), columns=columns) if value else None
        return Page(names, (record,) if record else (), 1, size, 1, int(record is not None))
    if mode == "Business identifier":
        if identifier is None or not value:
            return Page(names, (), 1, size, 1, 0)
        return reader.find_identifier(identifier, value, page=page, page_size=size, columns=columns)
    criteria = tuple(TextFilter(name, query, "exact" if exact else "contains")
                     for name, query in filters.items() if exact or query)
    return reader.page(page, size, columns=columns, search=search, filters=criteria, sort=column, ascending=ascending)


def _show_page(rows, page, size, total, last, highlight, *, compact=False):
    start = (page - 1) * size
    stop = min(start + size, total)
    position = "" if compact else f" · Page {page:,} of {last:,}"
    st.caption(f"Showing records {start + 1:,}–{stop:,} of {total:,}{position}")
    st.dataframe(highlight(rows) if highlight else rows, hide_index=False, width="stretch",
                 column_config={0: st.column_config.NumberColumn(rows.index.name, pinned=True, format="%d")},
                 alt="Read-only records with stable source row IDs. Scroll to see more columns.")


@st.fragment
def dataset_viewer(frame, scope, *, highlight=None, read=None, compact=False):
    """Send a bounded row slice from the selected version."""
    if read is None:
        _render_viewer(frame, scope, highlight, None, None, compact=compact)
        return
    if not can_publish(read):
        st.info(STALE_READ)
        return
    with experimental_reader(read) as (reader, notice):
        if not can_publish(read, reader.info.stage_id if reader else None):
            st.info(STALE_READ)
            return
        _render_viewer(read.dataset.frame, scope, highlight, reader, notice, read=read)


def disk_dataset_viewer(reader, *, scope=None, compact=False):
    """Render a session-owned staged dataset without a canonical DataFrame."""
    _render_viewer(None, scope or f"chunked:{reader.info.stage_id}", None, reader, None, compact=compact)


@st.fragment
def active_disk_viewer(source, role):
    """Open a fresh read lease for each interaction with the active Original."""
    from metricverity.staged_dataset import DatasetQueryError

    loaded = st.session_state.get("loaded-dataset")
    if not loaded or loaded[0] is not source or st.session_state.get("active-version", "Original") != role:
        return
    try:
        with source.owner.reader(role) as reader:
            _render_viewer(None, f"disk:{reader.info.stage_id}:{role}:{reader.info.revision}", None, reader, None)
    except (DatasetQueryError, sqlite3.Error):
        st.error("The disk-backed records could not be read. Reopen View Full Dataset.")


def _distinct_page(unique, search="", offset=0):
    folded = search.casefold()
    matches = (value for value in unique if not folded or folded in value.casefold())
    page = tuple(islice(matches, offset, offset + DISTINCT_PAGE_SIZE + 1))
    return page[:DISTINCT_PAGE_SIZE], len(page) > DISTINCT_PAGE_SIZE


def _exact_filter_value(frame, reader, column, key, reset_page):
    if reader:
        def fetch(search="", offset=0):
            return reader.distinct_values(column, search=search, offset=offset, limit=DISTINCT_PAGE_SIZE)
    else:
        unique = frame[column].dropna().unique()

        def fetch(search="", offset=0):
            return _distinct_page(unique, search, offset)

    choices, more = fetch()
    label = f"Filter {column}"
    if not more:
        return st.selectbox(label, choices, index=None, key=key, on_change=reset_page,
                            placeholder="Choose a filter value", format_func=lambda value: value if value else "(Blank)")

    widget_key = f"{key}:dropdown"
    state = st.session_state.get(widget_key, {})
    request = state.get("request")
    response = None
    if isinstance(request, dict):
        search, offset, token = request.get("search"), request.get("offset"), request.get("id")
        count = reader.info.records if reader else len(unique)
        if (isinstance(search, str) and len(search) <= 32767 and "\x00" not in search
                and type(offset) is int and 0 <= offset <= count and isinstance(token, str)):
            values, remaining = fetch(search, offset)
            response = {"id": token, "values": values, "more": remaining}
    current = state.get("value")
    value_dropdown(key=widget_key, data={"label": label, "initial": choices, "initialMore": more,
                                        "response": response, "value": current},
                   on_request_change=lambda: None, on_value_change=reset_page)
    return current


def _render_viewer(frame, scope, highlight, reader, notice, *, read=None, compact=False):
    key = f"dataset-view:{scope}"
    if reader:
        key += f":staged:{reader.info.identity[2][:16]}"
    state = st.session_state
    fields = reader.info.columns if reader else frame.columns
    exact = scope.startswith(("profile-", "disk:"))

    def reset_page():
        state[f"{key}:page"] = 1

    with st.container(border=True, key=key.replace(":", "_")):
        search, filters, column, order = "", {}, None, "Ascending"
        controls = (None, "Browse", "", None)
        if not compact:
            st.subheader("Dataset records")
            record_count = reader.info.records if reader else len(frame)
            st.caption(f"{record_count:,} total records · {len(fields):,} columns · Read-only")
            if reader and read is not None:
                st.caption(STAGED_LABEL)
            elif notice:
                st.caption(notice)
            search = st.text_input("Search all records", key=f"{key}:search", on_change=reset_page,
                                   placeholder="Search across all columns", max_chars=32767, type="search" if exact else "default")
            if exact:
                st.html(PROFILE_FILTER_CLOSE, unsafe_allow_javascript=True)
            with st.expander("Filter and sort", icon=":material/filter_list:"):
                filter_key = f"{key}:filter"
                columns = st.multiselect("Filter columns", fields,
                                         key=f"profile-filter-columns:{filter_key}" if exact else filter_key,
                                         on_change=reset_page)
                filters = {}
                for field in columns:
                    filter_key = f"{key}:filter:{field}"
                    value = (_exact_filter_value(frame, reader, field, filter_key, reset_page) if exact else
                             st.text_input(f"Filter {field}", key=filter_key, on_change=reset_page,
                                           placeholder="Contains text", max_chars=32767))
                    if value is not None:
                        filters[field] = value
                sort, direction = st.columns(2)
                column = sort.selectbox("Sort column", fields, index=None, key=f"{key}:sort",
                                        on_change=reset_page, placeholder="Source order")
                order = direction.selectbox("Sort order", ("Ascending", "Descending"), key=f"{key}:order",
                                            on_change=reset_page, disabled=column is None)
                if not exact:
                    st.caption("Search and filters match literal text without regard to case. "
                               "Sort column orders matching records across all pages using source text.")
                if reader:
                    controls = (None, "Browse", "", None) if exact else _staged_controls(reader, key, reset_page)

        size_key = f"{key}:size"
        overrides = state.setdefault("dataset-page-size-overrides", {})

        def update_size():
            overrides[key] = state[size_key]
            reset_page()

        default_size = overrides.get(key, DISPLAY.get()["rows"])
        size = st.selectbox("Rows per page", PAGE_SIZES, index=PAGE_SIZES.index(default_size),
                            key=size_key, on_change=update_size)
        if reader:
            from metricverity.staged_dataset import DatasetQueryError

            try:
                result = _staged_page(reader, key, size, controls, search, filters, column, column is None or order == "Ascending", exact=exact)
            except DatasetQueryError as error:
                st.warning(str(error) if read is None or can_publish(read, reader.info.stage_id) else STALE_READ)
                return
            except sqlite3.Error:
                st.warning("The staged query could not complete. Retry the query.")
                return
            if read is not None and not can_publish(read, reader.info.stage_id):
                st.info(STALE_READ)
                return
            if not result.records:
                st.info("No records match the current search and filters.")
                return
            page_controls(key, result.page, result.last_page, compact=compact)
            rows = pd.DataFrame([record.values for record in result.records], columns=result.columns, dtype="str",
                                index=pd.Index([record.source_id for record in result.records],
                                               name=frame.index.name if frame is not None else source_row_label(fields)))
            if reader.source_page_column:
                rows[reader.source_page_column] = [record.source_page for record in result.records]
            _show_page(rows, result.page, size, result.matching_records, result.last_page, highlight, compact=compact)
        else:
            positions = None if compact else matching_rows(frame, search, filters, column, order == "Ascending", exact=exact)
            count = len(frame) if compact else len(positions)
            if read is not None and not can_publish(read):
                st.info(STALE_READ)
                return
            if not count:
                st.info("No records match the current search and filters." if not frame.empty else
                        "This dataset version has no records.")
                return
            last = ceil(count / size)
            page = page_controls(key, min(state.get(f"{key}:page", 1), last), last, compact=compact)
            start = (page - 1) * size
            selection = slice(start, start + size) if compact else positions[start:start + size]
            _show_page(frame.iloc[selection], page, size, count, last, highlight, compact=compact)
