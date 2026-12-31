"""Collect revision-pinned Workspace 4 calculation and integration evidence."""

from dataclasses import asdict
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

import streamlit as st

from metricverity.dataset_state import DiskSource, resolve_dataset
from metricverity.reports import JSON, DatasetRevision, ReportFile, ReportScope, StoredReportFile, json_bytes, snapshot
from metricverity.reports_ui import collect_report, save_with_feedback


def collect_model_result(title, role, revision, formula, columns, result, context, *, key, evidence=None, stream_rows=None, requested=None, limitations=None):
    if requested is None:
        requested = st.button("Add to Report", key=f"{key}:collect")
    if not requested:
        return
    state = st.session_state
    source = state["loaded-dataset"][0]
    calculation = {"formula": formula, "columns": list(columns)}
    limitations = limitations or [
        "The receipt summary includes a preview of up to 25 rows and complete result counts."
        if stream_rows else "The receipt retains up to 25 result rows with full-result counts."
    ]
    metadata = {"kind": "workspace-4-result", "context": context, "result": asdict(result), "limitations": limitations}
    if isinstance(source, DiskSource):
        versions = state["dataset_versions"]
        version = versions.original if role == "Original" else versions.working
        store = source.owner.evidence
        # Pin the receipt to its result values as well as the source revision and operation.
        scope = {**metadata, "result": {name: value for name, value in metadata["result"].items() if name != "rows"}}

        def generate(output):
            output.write(json.dumps(metadata, ensure_ascii=False, allow_nan=False) + "\n")
            if evidence is not None:
                for row in evidence():
                    output.write(json.dumps(row, ensure_ascii=False) + "\n")
            if stream_rows is not None:
                stream_rows(lambda row: output.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n"))

        def save():
            before = len(store.receipts)
            store.save_stream(generate, title=title, section="Data Integration & Modelling",
                              role=role, revision=revision, version_id=version.version_id,
                              calculation=calculation, scope=scope)
            return len(store.receipts) > before

        save_with_feedback(save)
    else:
        resolved = resolve_dataset(state, role)
        dataset = DatasetRevision.from_state(state, resolved.review, dict(resolved.mapping))
        scope = ReportScope(title, tuple(columns), formula=formula, filters=context, limitations=tuple(limitations))
        if evidence is not None:
            metadata["source_evidence"] = list(evidence())
        files = [ReportFile("result.json", JSON, json_bytes(metadata))]
        if stream_rows is not None:
            try:
                files.append(_store_result_rows(stream_rows))
            except (ValueError, OSError, sqlite3.Error) as error:
                st.error(str(error) if isinstance(error, ValueError) else "The result evidence could not be prepared.")
                return
        report = snapshot(title, "Data Integration & Modelling", role, dataset, scope, files)
        collect_report(report)


def _store_result_rows(stream_rows):
    owner = TemporaryDirectory(prefix="metricverity-integration-evidence-")
    path = Path(owner.name) / "rows.json"
    size = 2
    first = True
    try:
        with path.open("xb") as output:
            output.write(b"[")

            def write(row):
                nonlocal size, first
                data = json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8")
                prefix = b"" if first else b","
                first = False
                size += len(prefix) + len(data)
                # The array envelope adds one byte over an equivalent JSONL capture.
                if size > 32 * 1024**2 + 1:
                    raise ValueError("Complete result evidence exceeds the 32 MiB DataFrame workspace receipt limit.")
                output.write(prefix)
                output.write(data)

            stream_rows(write)
            output.write(b"]")
        return StoredReportFile("integration-rows.json", JSON, path, size, owner)
    except BaseException:
        owner.cleanup()
        raise
