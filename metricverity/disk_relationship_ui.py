"""Connection and confirmation of immutable disk-backed reference datasets."""

from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import file_digest, sha256
from pathlib import Path
from shutil import disk_usage
from tempfile import TemporaryDirectory

import streamlit as st

from metricverity.derived_tables import DERIVED_TABLES, active_references, change
from metricverity.derived_tables_ui import derived_table_history, reference_name
from metricverity.browser_upload import BrowserUpload
from metricverity.browser_upload_ui import render_browser_upload
from metricverity.relationship_ui import relationship_controls, relationship_diagrams, relationship_report, sync_relationship_model
from metricverity.dataset_state import DiskSource
from metricverity.ingestion import FileInputError
from metricverity.remote_csv import download_csv
from metricverity.staged_dataset import DatasetQueryError, open_staged_dataset


@dataclass(frozen=True)
class ColumnSource:
    source: object
    role: str
    revision: int
    columns: tuple


def column_values(table, column):
    if not isinstance(table, ColumnSource):
        yield from table[column]
        return
    with table.source.owner.reader(table.role, revision=table.revision, include_profile=False) as reader:
        for record in reader.iter_records(columns=(column,)):
            yield record.values[0]


@st.cache_resource(scope="session", on_release=BrowserUpload.close, show_spinner=False)
def reference_transfer(scope="main"):
    return BrowserUpload(reference=True)


class LegacyReferences:
    """Own independent staged resources for a DataFrame primary."""

    def __init__(self):
        self.primary = None
        self.resources = {}

    def close(self):
        for resource in self.resources.values():
            resource.close()
        self.resources.clear()

    def retire(self, identity):
        if identity != self.primary:
            self.close()
            self.primary = identity

    def adopt(self, source, resources, activate):
        key = source.identity[1:]
        if key in self.resources:
            raise DatasetQueryError("This source table is already connected.")
        activate(source)
        self.resources[key] = resources.pop_all()

    def remove(self, key):
        if resources := self.resources.pop(key, None):
            resources.close()


@st.cache_resource(scope="session", on_release=LegacyReferences.close, show_spinner=False)
def legacy_references():
    return LegacyReferences()


def reference_uploader(source, scope="main"):
    upload = reference_transfer(scope)
    key = f"disk-reference-transfer-primary:{scope}"
    if st.session_state.get(key) != source.identity:
        upload.reset()
        st.session_state[key] = source.identity
    render_browser_upload(reference_upload=upload, reference_scope=scope)
    return upload


def adopt_model_reference(primary, reference, resources, activate):
    if reference.identity[2:] == primary.identity[2:]:
        raise DatasetQueryError("This source table is already connected.")
    state = st.session_state
    if isinstance(primary, DiskSource):
        primary.owner.adopt_reference(reference, resources, activate)
        key = reference.identity[2]
    else:
        tables = state["integration-references"]
        key = reference.identity[1:]
        if any(connected.identity[2:] == reference.identity[2:] for connected, _ in tables.values()):
            raise DatasetQueryError("This source table is already connected.")
        holder = legacy_references()
        holder.retire(primary.identity)

        def register(connected):
            activate(connected)
            fields = tuple(item[0] for item in connected.schema)
            tables[key] = connected, ColumnSource(connected, "Original", 0, fields)

        holder.adopt(reference, resources, register)
        state["legacy-reference-owner"] = True
    state.setdefault("integration-new-references", set()).add(key)


def stage_public_reference(url, resources):
    directory = Path(resources.enter_context(TemporaryDirectory(prefix="metricverity-remote-reference-")))
    path = directory / "source.csv"
    path.touch(mode=0o600, exist_ok=False)
    with path.open("r+b") as output:
        filename = download_csv(url, output, max_bytes=disk_usage(directory).free // 4)
        output.seek(0)
        fingerprint = file_digest(output, "sha256").hexdigest()
        token = sha256(url.strip().encode()).hexdigest()
        identity = (("Upload File", f"public-url:{token}"), filename, fingerprint, None)
        output.seek(0)
        owner = resources.enter_context(open_staged_dataset(output, identity, scalable=True))
    owner.enable_versions()
    with owner.reader("Original", include_profile=False) as reader:
        schema = tuple((field, "str", "") for field in reader.info.columns)
    return DiskSource(identity, owner, path, path.stat().st_size, schema)


def connect_public_reference(primary, scope):
    with st.form(f"{scope}:reference-url"):
        url = st.text_input("Public HTTPS CSV URL", max_chars=4096)
        submit = st.form_submit_button("Connect URL Reference")
    if submit:
        try:
            with ExitStack() as resources, st.spinner("Downloading and validating the reference CSV…"):
                reference = stage_public_reference(url, resources)
                adopt_model_reference(primary, reference, resources, lambda _: None)
        except (FileInputError, DatasetQueryError, OSError, ValueError) as error:
            st.error(str(error) if isinstance(error, (FileInputError, ValueError)) else
                     "The reference CSV could not be connected.")
        else:
            st.rerun()


def connect_disk_reference(source, scope="main"):
    panel = st.expander("Connect Another Table" if scope == "main" else "Upload / Connect Another Table",
                        on_change="rerun", key=f"connect-disk-reference:{scope}")
    if panel.open:
        with panel:
            if len(source.owner.references) >= 8:
                st.info("This workspace supports up to eight connected references.")
                return
            kind = st.radio("Table source", ("Upload File", "Public HTTPS CSV URL"),
                            horizontal=True, key=f"{scope}:reference-kind")
            if kind == "Public HTTPS CSV URL":
                connect_public_reference(source, scope)
                return
            upload = reference_uploader(source, scope)
            if upload.owner is not None and st.button("Connect Reference Table", type="primary", key=f"{scope}:disk-connect"):
                try:
                    upload.promote(lambda _: None, adopt=lambda reference, resources, activate:
                                   adopt_model_reference(source, reference, resources, activate))
                    st.rerun()
                except (DatasetQueryError, ValueError) as error:
                    st.error(str(error))
            if upload.owner is not None and st.button("Discard staged reference", key=f"{scope}:disk-discard"):
                upload.reset()
                st.rerun()


def disk_relationship_workspace(source, versions):
    owner = source.owner
    state = st.session_state
    history = state.get(DERIVED_TABLES, {})
    live_references = active_references(owner.references, history, lambda reference: reference)
    with st.container(border=True, key="disk-connected-tables"):
        st.subheader("Connected Tables", anchor=False)
        st.text(source.identity[1])
        st.caption("Active Table")
        for identity, reference in live_references.items():
            name, action = st.columns([8, 1])
            name.text(reference_name(reference, reference.identity[1]))
            name.caption("Reference Table · Original Dataset")
            if action.button("×", key=f"disk-remove-reference:{identity}", help=f"Remove {reference.identity[1]}"):
                if entry := history.get(identity):
                    history[identity] = change(entry, "remove")
                    st.rerun()
                owner.remove_reference(identity)
                for key in ("integration-relationships", "integration-relationship-scans"):
                    state.get(key, {}).pop(identity, None)
                st.rerun()
        connect_disk_reference(source)
        derived_table_history()
    with st.container(border=True, key="disk-relationship-model"):
        heading, actions = st.columns([3, 1], vertical_alignment="center")
        heading.subheader("Relationship Database", anchor=False)
        report_requested = actions.button("Add to Report", width="stretch", key="relationship-database:report")
        role = state.get("active-version", "Original")
        version = versions.original if role == "Original" else versions.working
        with owner.reader(role, include_profile=False) as reader:
            active = ColumnSource(source, role, int(reader.info.revision), reader.info.columns)
        pin = (version.version_id, str(active.revision))
        references = {
            identity: (ref, ColumnSource(ref, "Original", 0, tuple(item[0] for item in ref.schema)))
            for identity, ref in live_references.items()
        }
        sync_relationship_model(pin, active, references, values=column_values, retained=owner.references)
        diagram = relationship_diagrams(source.identity[1], active.columns, references, pin, lambda ref: reference_name(ref, ref.identity[1]))
        relationship_report(report_requested, active, source.identity[1], references, pin, role, active.revision,
                            lambda ref: reference_name(ref, ref.identity[1]), diagram, values=column_values)
        relationship_controls(source.identity, pin, active, references,
                              lambda ref: reference_name(ref, ref.identity[1]), values=column_values, source_name=source.identity[1])
