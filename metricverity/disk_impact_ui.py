"""Business Insights reconciliation for disk-backed Original and Working Copy."""

from dataclasses import dataclass
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import streamlit as st

from metricverity.dataset_viewer import viewer_open
from metricverity.disk_impact import reconcile
from metricverity.disk_workspace_ui import download_lease
from metricverity.formatting import percentage
from metricverity.impact_ui import revenue_chart
from metricverity.schema import header_type, label_key
from metricverity.workspace_download import issue


@dataclass(frozen=True)
class Selection:
    identity: tuple
    revisions: tuple
    measures: tuple
    identifiers: tuple

    @property
    def label(self):
        return (f"{self.measures[0]} → {self.measures[1]} · "
                f"Original revision {self.revisions[0]} · Working Copy revision {self.revisions[1]}")


def _open(source, selection, *, output=None):
    with (source.owner.reader("Original", revision=selection.revisions[0], include_profile=False) as original,
          source.owner.reader("Cleaned", revision=selection.revisions[1], include_profile=False) as working):
        return reconcile(original, working, selection.measures, selection.identifiers, output=output)


def disk_insights_workspace(source, versions):
    if not viewer_open("disk-verified-reconciliation", "Verified Metric Reconciliation",
                       close_label="Hide Metric Reconciliation"):
        return
    with st.container(border=True, key="workspace-card-reconciliation"):
        st.subheader("Metric reconciliation")
        if not versions.working:
            st.info("Create a Working Copy to compare it with the Original Dataset.")
            return
        st.caption("Compare sums of eligible decimal values in the same unit. The selected revisions determine the complete scope.")
        state = st.session_state
        selected_revisions, measures, identifiers = [], [], []
        for slot, (role, label) in zip(st.columns(2), (("Original", "Original"), ("Cleaned", "Working Copy")), strict=True):
            with slot:
                mode = st.radio(f"{label} revision scope", ("Current revision", "Specific revision"), horizontal=True)
                revision = st.number_input(f"{label} revision number", min_value=0, step=1) if mode == "Specific revision" else None
                try:
                    with source.owner.reader(role, revision=revision, include_profile=False) as reader:
                        columns = reader.info.columns
                        selected_revisions.append(int(reader.info.revision))
                except (ValueError, sqlite3.Error) as error:
                    st.warning(str(error) if isinstance(error, ValueError) else "The selected revision could not be opened.")
                    return
                mapped = state.get("version-mappings", {}).get(role, {})
                if state.get("mapping_version") == role:
                    mapped = {**mapped, **state.get("confirmed_mapping", {})}
                suggestions = tuple(column for name, column in mapped.items() if column in columns
                                    and header_type(label_key(name)) != "Identifier")
                default = next(iter(suggestions), None)
                measures.append(st.selectbox(f"{label} metric column", columns,
                                             index=columns.index(default) if default else None))
                candidate = next((column for name, column in mapped.items() if column in columns
                                  and header_type(label_key(name)) == "Identifier"), None)
                candidate = candidate or next((column for column in columns
                                               if header_type(label_key(column)) == "Identifier"), None)
                identifiers.append(st.selectbox(f"{label} business identifier", columns,
                                                index=columns.index(candidate) if candidate else None))
        selection = Selection(source.identity, tuple(selected_revisions), tuple(measures), tuple(identifiers))
        if st.button("Calculate reconciliation", disabled=not all(measures), type="primary"):
            state.pop("disk-reconciliation-result", None)
            try:
                with st.spinner("Reconciling the complete selected revisions…"):
                    result = _open(source, selection)
                state["disk-reconciliation-result"] = selection, result
            except (ValueError, OSError, sqlite3.Error) as error:
                st.error(str(error) if isinstance(error, ValueError) else "The reconciliation could not be completed.")
        saved = state.get("disk-reconciliation-result")
        if not saved or saved[0] != selection:
            return
        _, result = saved
        _present(selection, result)
        if st.button("Add reconciliation to Report"):
            try:
                with st.spinner("Saving complete reconciliation evidence on disk…"):
                    source.owner.evidence.save_stream(
                        lambda output: _open(source, selection, output=output),
                        title=selection.label, section="Business Insights & Root Cause",
                        role="Original", revision=selection.revisions[0], version_id=versions.original.version_id,
                        calculation={"measures": selection.measures, "identifiers": selection.identifiers},
                        scope={"working_version_id": versions.working.version_id,
                               "working_revision": selection.revisions[1]},
                    )
                st.success("Added to Reports & Export.")
            except (ValueError, OSError, sqlite3.Error) as error:
                st.error(str(error) if isinstance(error, ValueError) else "The report evidence could not be saved.")
        _download(source, selection, "insights-reconciliation")


def _present(selection, result, *, chart=True):
    st.text(selection.label)
    exact = lambda amount: format(amount, "f") if amount is not None else "Unavailable"
    absolute = result.difference.copy_abs() if result.difference is not None else None
    for slot, (label, value) in zip(st.columns(5), (
        ("Original total", exact(result.original)), ("Working Copy total", exact(result.cleaned)),
        ("Net change", exact(result.difference)), ("Absolute difference", exact(absolute)),
        ("Percentage change", percentage(result.percent_change)),
    ), strict=True):
        slot.metric(label, value, border=True)
    first, second = result.records
    before, after = result.contributors
    st.caption(f"Original Dataset · {first:,} records · {before:,} contributors. "
               f"Working Copy · {second:,} records · {after:,} contributors.")
    st.caption(" · ".join(f"{label}: {result.changes.get(label, 0):,}" for label in
                          ("Added contributor", "Removed contributor", "Modified contributor")))
    if result.original == 0:
        st.caption("The Original subtotal is zero. Percentage change is undefined.")
    if chart:
        revenue_chart(result.original, result.cleaned, axis_title="Metric in source units",
                      labels=("Original", "Working Copy"))
    st.subheader("Source-row evidence")
    if result.preview:
        st.caption("Showing up to 25 changed contributors. The download includes all source rows in the selected revisions.")
        st.dataframe([{"Source Row ID": row["source_row_id"], "Original ID": row["original_identifier"],
                       "Working Copy ID": row["working_identifier"], "Original value": row["original_value"],
                       "Working Copy value": row["working_value"], "Change": row["contribution_change"],
                       "Contributor status": row["change"], "Review revisions": ", ".join(map(str, row["review_revisions"])),
                       "Transformation revisions": ", ".join(map(str, row["transformation_revisions"]))}
                      for row in result.preview], hide_index=True)
    else:
        st.caption("No contributor changes in the selected revisions.")
    with st.expander("Calculation and verification"):
        st.code("Net change = Working Copy total − Original total\n"
                "Absolute difference = |net change|\n"
                "Percentage change = 100 × net change / Original total", language=None)
        st.caption("Missing and invalid decimals are excluded. Stable source row IDs link the exact contributions, "
                   "applicable transformation definitions and reviewed events. Review references are relevant recorded "
                   "changes. External business causes require separate evidence.")


def _download(source, selection, scope):
    link_key = f"{scope}:evidence"
    if st.button("Prepare complete reconciliation evidence", key=f"{scope}:prepare"):
        st.session_state.pop(link_key, None)
        try:
            lease = download_lease("reconciliation")
            lease.close()
            with TemporaryDirectory(prefix="metricverity-reconciliation-") as temporary:
                path = Path(temporary) / "evidence.jsonl"
                with path.open("x", encoding="utf-8") as output:
                    _open(source, selection, output=output)
                link, revoke = issue(path, f"reconciliation-{selection.revisions[0]}-{selection.revisions[1]}.jsonl")
                if link:
                    lease.callback(revoke)
                st.session_state[link_key] = selection, link
        except (OSError, ValueError, sqlite3.Error):
            st.error("The complete reconciliation evidence could not be prepared.")
    prepared = st.session_state.get(link_key)
    if prepared and prepared[0] == selection:
        if prepared[1]:
            st.markdown(f"[Download complete reconciliation evidence]({prepared[1]})")


def saved_reconciliations(source):
    reports = st.session_state.get("disk-reconciliation-reports", {}).get(source.identity, {})
    if reports:
        with st.container(border=True):
            st.subheader("Saved Reconciliations")
            selection = st.selectbox("Reconciliation report", tuple(reports), format_func=lambda item: item.label)
            _present(selection, reports[selection], chart=False)
            _download(source, selection, "report-reconciliation")
