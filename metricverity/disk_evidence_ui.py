"""Save and export version-pinned analytical evidence from disk-backed workspaces."""

from pathlib import Path
from tempfile import TemporaryDirectory
from dataclasses import asdict

import streamlit as st

from metricverity.reports_ui import save_with_feedback
from metricverity.report_exports import safe_filename
from metricverity.workspace_download import issue


def add_report(source, *, title, section, role, revision, recipe, conditions, kind=None, presentation=None,
               primary=None, anchor=None):
    versions = st.session_state["dataset_versions"]
    version = versions.original if role == "Original" else versions.working
    store = (source if primary is None else primary).owner.evidence
    def save():
        before = len(store.receipts)
        if primary is None or primary is source:
            store.save(source, title=title, section=section, role=role, revision=revision,
                       version_id=version.version_id, recipe=recipe, conditions=conditions, kind=kind,
                       presentation=presentation)
        else:
            from metricverity.analytics import revision_scan

            def generate(output):
                with source.owner.reader(role, revision=revision, include_profile=False) as reader:
                    revision_scan(reader, recipe, conditions).write_evidence(output, recipe, visualization=kind)

            anchor_role, anchor_revision, anchor_version = anchor
            store.save_stream(generate, title=title, section=section, role=anchor_role,
                              revision=anchor_revision, version_id=anchor_version, calculation=asdict(recipe),
                              scope={"source_table": source.identity[1], "source_sha256": source.identity[2],
                                     "source_role": role, "source_revision": revision,
                                     "conditions": [asdict(item) for item in conditions], "visualization": kind,
                                     "presentation": presentation or {}})
        return len(store.receipts) > before

    save_with_feedback(save)


def saved_evidence(source):
    from metricverity.disk_workspace_ui import download_lease

    store = source.owner.evidence
    if not store.receipts:
        return
    with st.container(border=True):
        st.subheader("Saved analytical evidence")
        key = st.selectbox("Saved analytical report", tuple(store.receipts),
                           format_func=lambda item: f"{store.receipts[item].section} · {store.receipts[item].title}")
        receipt = store.receipts[key]
        st.caption(f"{receipt.role} · Revision {receipt.revision} · {receipt.size:,} evidence bytes")
        configs = st.session_state.get("saved-report-configurations", {}).get(source.identity, ())
        referenced = any(key in config.entries for config in configs)
        if st.button("Remove saved analytical report", disabled=referenced,
                     help="This evidence is used by a saved Business Report." if referenced else None):
            store.remove(key)
            st.session_state.pop("disk-evidence-link", None)
            st.rerun()
        individual, pack = st.columns(2)
        download = individual.button("Prepare saved evidence download")
        all_reports = pack.button("Prepare saved Evidence Pack")
        if download or all_reports:
            lease = download_lease("evidence")
            lease.close()
            st.session_state.pop("disk-evidence-link", None)
            try:
                if all_reports:
                    with TemporaryDirectory(prefix="metricverity-report-pack-") as folder:
                        path = Path(folder) / "evidence.zip"
                        store.pack(path, source.identity[2])
                        link, revoke = issue(path, "metricverity-evidence.zip")
                else:
                    link, revoke = issue(store.path(key), safe_filename(receipt.title, "jsonl"))
                if link:
                    lease.callback(revoke)
                st.session_state["disk-evidence-link"] = source.identity, key, link, all_reports
            except (OSError, ValueError):
                st.error("The saved evidence download could not be prepared.")
        prepared = st.session_state.get("disk-evidence-link")
        if prepared and prepared[:2] == (source.identity, key):
            label = "Download saved Evidence Pack" if prepared[3] else "Download saved evidence"
            if prepared[2]:
                st.markdown(f"[{label}]({prepared[2]})")
