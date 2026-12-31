"""Persist a join result as an independently staged connected table."""

from contextlib import ExitStack
from hashlib import file_digest
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import streamlit as st

from metricverity.derived_tables import DERIVED_TABLES, valid_name
from metricverity.dataset_state import DiskSource
from metricverity.disk_relationship_ui import ColumnSource, legacy_references
from metricverity.ingestion import MAX_COLUMNS
from metricverity.staged_dataset import open_staged_dataset


def save_connected_result(name, generate, provenance, columns):
    source = st.session_state["loaded-dataset"][0]
    name = name.strip()
    if not valid_name(name) or len(name) > 96:
        raise ValueError("Enter a table name of up to 96 printable characters without path separators.")
    if any(column.strip().casefold() == "integration lineage" for column in columns):
        raise ValueError("Rename the reserved Integration lineage field before saving the result.")
    if len(columns) + 1 > MAX_COLUMNS:
        raise ValueError(f"The result and its lineage exceed the {MAX_COLUMNS}-column table limit.")
    references = source.owner.references if isinstance(source, DiskSource) else st.session_state["integration-references"]
    if len(references) >= 8:
        raise ValueError("Remove a connected table before saving another result.")
    with ExitStack() as resources:
        folder = Path(resources.enter_context(TemporaryDirectory(prefix="metricverity-connected-result-")))
        path = folder / "source"
        generate(path, json.dumps(provenance, ensure_ascii=False, sort_keys=True))
        with path.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        if digest == source.identity[2] or any(
            getattr(reference if isinstance(source, DiskSource) else reference[0], "identity")[2] == digest
            for reference in references.values()
        ):
            raise ValueError("This result is already connected.")
        filename = f"{name}.csv"
        identity = (("Upload File", uuid4().hex), filename, digest, None)
        with path.open("rb") as stream:
            owner = resources.enter_context(open_staged_dataset(stream, identity, scalable=True))
        owner.enable_versions()
        with owner.reader("Original", include_profile=False) as reader:
            headers = reader.info.columns
        result = DiskSource(identity, owner, path, path.stat().st_size, tuple((header, "str", "") for header in headers))
        if isinstance(source, DiskSource):
            source.owner.adopt_reference(result, resources, lambda _: None)
        else:
            holder = legacy_references()
            holder.retire(source.identity)
            st.session_state["legacy-reference-owner"] = True

            def attach(connected):
                references[identity[1:]] = connected, ColumnSource(connected, "Original", 0, headers)

            holder.adopt(result, resources, attach)
        st.session_state.setdefault(DERIVED_TABLES, {})[digest] = {
            "revisions": [filename], "cursor": 0,
            "parent": json.loads(json.dumps(provenance, ensure_ascii=False)),
        }
