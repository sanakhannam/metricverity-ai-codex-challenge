"""Revision-aware lifecycle for the opt-in read-only CSV workspace sidecar."""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from io import BytesIO
import os
import sqlite3
from threading import Lock

import streamlit as st

from metricverity import staged_dataset
from metricverity.dataset_state import CSV_PARSER_CONTEXT, ResolvedDataset
from metricverity.ingestion import CsvInputError
from metricverity.profiling import BUSINESS_COLUMNS
from metricverity.staged_csv import StagingError
from metricverity.staged_dataset import DatasetQueryError

FLAG = "METRICVERITY_EXPERIMENTAL_STAGED_READS"
STAGED_LABEL = "Experimental staged read · Original Dataset"
STALE_READ = "The active dataset or version changed. Reopen View Data to inspect it."
STAGE_UNAVAILABLE = "Staged read unavailable for this source. Showing the existing Original Dataset DataFrame."


def enabled():
    return os.environ.get(FLAG) == "1"


def analytical_mapping(state, dataset):
    if state.get("mapping_version", dataset.version.role) != dataset.version.role:
        return ()
    return tuple(sorted((role, column) for role, column in state.get("confirmed_mapping", {}).items()
                        if role in BUSINESS_COLUMNS))


@dataclass(frozen=True)
class ProfileRead:
    """One Profile render. Old fragment callbacks must still own the published context."""

    dataset: ResolvedDataset
    mapping: tuple
    experimental: bool
    stage_key: tuple | None
    notice: str | None

    def current(self, state):
        dataset = self.dataset
        versions = state.get("dataset_versions")
        loaded = state.get("loaded-dataset")
        role = dataset.version.role
        ledger = versions.original_review if versions and role == "Original" else state.get("cleaning_review")
        owns_review = ledger is not None and dataset.audit_sequence == len(ledger.history) and (
            dataset.review is ledger or role == "Original" and dataset.review is None and not ledger.history)
        return (state.get("profile-read") is self and "pending_workspace" not in state
                and state.get("workspace-page") == "Dataset profile"
                and enabled() == self.experimental
                and loaded is not None and loaded[0] is dataset.raw.source
                and state.get("active_dataset") == dataset.raw.identity
                and versions is not None and versions.raw is dataset.raw
                and state.get("active-version", "Original") == role
                and (versions.original if role == "Original" else versions.working) == dataset.version
                and analytical_mapping(state, dataset) == self.mapping
                and owns_review)


def profile_read(state, dataset):
    """Publish the canonical active context and decide if it can own a raw CSV stage."""
    experiment = enabled()
    raw = dataset.raw
    mapping = analytical_mapping(state, dataset)
    key, notice = None, None
    if experiment:
        if dataset.version.role == "Cleaned":
            notice = "Working Copy uses the existing DataFrame path so reviewed changes stay visible."
        elif raw.format != "csv" or raw.identity[3] is not None:
            notice = "Experimental staged reads support CSV Original Dataset only. Showing the existing DataFrame."
        elif (dataset.version.role != "Original" or not dataset.raw_backed
              or dataset.data_revision != state["dataset_versions"].baseline_revision
              or raw.parser_context != CSV_PARSER_CONTEXT):
            notice = "This Original Dataset revision could not be verified against the raw source. Showing the current DataFrame."
        else:
            key = (raw.snapshot_id, raw.identity, dataset.version.version_id, dataset.data_revision, mapping)
    read = ProfileRead(dataset, mapping, experiment, key, notice)
    state["profile-read"] = read
    if not read.current(state):
        state.pop("profile-read", None)
        sync_stage()
        return read
    sync_stage(key)
    return read


class SessionStage:
    """Own one sidecar per session while allowing retired leases to finish privately."""

    def __init__(self):
        self._lock = Lock()
        self._owned = ExitStack()
        self._owner = None
        self._active_key = None
        self._stage_id = None
        self._released = False

    def _retire(self):
        self._owner = None
        self._stage_id = None
        self._owned.close()

    def sync(self, key=None):
        with self._lock:
            if key != self._active_key:
                self._active_key = key
                self._retire()

    def close(self):
        with self._lock:
            self._released = True
            self._active_key = None
            self._retire()

    def current(self, key, stage_id):
        with self._lock:
            return (not self._released and stage_id is not None
                    and (key, stage_id) == (self._active_key, self._stage_id))

    @contextmanager
    def reader(self, read):
        key = read.stage_key
        with ExitStack() as lease:
            with self._lock:
                if self._released or key is None or key != self._active_key:
                    raise DatasetQueryError("The staging context is no longer active.")
                if self._owner is None:
                    raw = read.dataset.raw
                    baseline = raw.frame()
                    expected_rows = ((row[0], row[1:]) for row in baseline.itertuples(index=True, name=None))
                    with ExitStack() as candidate:
                        owner = candidate.enter_context(staged_dataset.open_staged_dataset(
                            BytesIO(raw.source.content), raw.identity, mapping=dict(read.mapping),
                            expected_original_rows=expected_rows,
                        ))
                        reader = lease.enter_context(owner.reader())
                        if reader.info.identity != raw.identity or reader.info.columns != tuple(baseline.columns):
                            raise DatasetQueryError("Staged source or schema differs from the protected baseline.")
                        self._owned = candidate.pop_all()
                    self._owner, self._stage_id = owner, reader.info.stage_id
                else:
                    try:
                        reader = lease.enter_context(self._owner.reader())
                    except sqlite3.Error:
                        self._retire()
                        raise
            yield reader


@st.cache_resource(scope="session", on_release=SessionStage.close, show_spinner=False)
def session_stage():
    return SessionStage()


def sync_stage(key=None):
    # Retire a prior opt-in owner even when this run has staging disabled.
    session_stage().sync(key)


def can_publish(read, stage_id=None):
    if not read.current(st.session_state):
        return False
    return stage_id is None or session_stage().current(read.stage_key, stage_id)


@contextmanager
def experimental_reader(read):
    """Lease only an eligible current context, or fall back to its canonical frame."""
    if not can_publish(read):
        yield None, STALE_READ
        return
    if read.stage_key is None:
        yield None, read.notice
        return
    with ExitStack() as lease:
        try:
            reader = lease.enter_context(session_stage().reader(read))
        except (CsvInputError, DatasetQueryError, StagingError, OSError, sqlite3.Error):
            yield None, STAGE_UNAVAILABLE
        else:
            yield reader, None
