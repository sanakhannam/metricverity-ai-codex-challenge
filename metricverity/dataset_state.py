"""Resolve session-local dataset versions against a protected imported baseline."""

from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pandas as pd

from metricverity.calculated_columns import exact_values
from metricverity.ingestion import file_extension
from metricverity.review import Review
from metricverity.schema import valid_role_name

if TYPE_CHECKING:
    from metricverity.workspace import WorkspaceSource

CSV_PARSER_CONTEXT = "MetricVerity csv ingestion; text cells; imported record order"


def _revision(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ProtectedRawSource:
    source: "WorkspaceSource"
    format: str
    parser_context: str
    schema: tuple
    _baseline: pd.DataFrame = field(repr=False, compare=False)
    snapshot_id: str = field(default_factory=lambda: uuid4().hex, compare=False)

    @classmethod
    def capture(cls, source, parsed):
        _, filename, digest, worksheet = source.identity
        if sha256(source.content).hexdigest() != digest:
            raise ValueError("Dataset fingerprint does not match.")
        extension = file_extension(filename)
        lineage = "physical worksheet rows" if worksheet is not None else "imported record order"
        declared = parsed.attrs.get("source_types", {})
        schema = tuple((column, str(dtype), declared.get(column)) for column, dtype in parsed.dtypes.items())
        context = CSV_PARSER_CONTEXT if extension == "csv" and worksheet is None else (
            f"MetricVerity {extension} ingestion; text cells; {lineage}")
        return cls(source, extension, context, schema, parsed.copy(deep=False))

    @property
    def identity(self):
        return self.source.identity

    @property
    def source_row_ids(self):
        return tuple(self._baseline.index)

    def frame(self):
        # Pandas 3 copy-on-write isolates writes through ordinary DataFrame APIs.
        return self._baseline.copy(deep=False)


@dataclass(frozen=True)
class DiskSource:
    """A verified Original backed by a session-owned stage and source file."""

    identity: tuple
    owner: object = field(repr=False, compare=False)
    source_path: Path = field(repr=False, compare=False)
    size_bytes: int
    schema: tuple

    @property
    def source(self):
        return self

    def frame(self):
        raise ValueError("This operation requires a DataFrame. Use the disk-backed Original in Profile & Validate Data.")


@dataclass(frozen=True)
class VersionIdentity:
    version_id: str
    role: str
    initialized_at: datetime
    parent_version_id: str | None = None
    parent_revision: str | None = None


@dataclass(frozen=True)
class DatasetVersions:
    raw: ProtectedRawSource | DiskSource
    original: VersionIdentity
    working: VersionIdentity | None = None
    migrated_from_v1: bool = False

    original_review: Review = field(default_factory=Review)
    fork_sequence: int = 0

    def fork_review(self):
        return Review(history=self.original_review.history[:self.fork_sequence])

    def fork_frame(self):
        frame = self.raw.frame()
        return self.fork_review().materialize(frame)[0] if self.fork_sequence else frame

    @property
    def baseline_revision(self):
        return _revision(self.raw.identity)

    @classmethod
    def initialize(cls, raw, *, working_copy=False, migrated_from_v1=False):
        versions = cls(raw, VersionIdentity(uuid4().hex, "Original", datetime.now(timezone.utc)),
                       migrated_from_v1=migrated_from_v1, original_review=Review(dataset=repr(raw.identity)))
        return versions.with_working_copy() if working_copy else versions

    def effective_revision(self, review=None):
        if review is None:
            return self.baseline_revision
        return _effective_revision(self.baseline_revision, self.raw.frame(), review)

    def with_working_copy(self):
        return replace(self, fork_sequence=len(self.original_review.history), working=VersionIdentity(
            uuid4().hex, "Cleaned", datetime.now(timezone.utc),
            self.original.version_id, self.effective_revision(self.original_review),
        ))


class WorkingReview(Review):
    """Replay local events against the fixed Original fork, even after Original changes."""

    def __init__(self, raw, inherited, local):
        super().__init__(local.history, local.dataset, local.policy)
        self.raw = raw
        self.inherited = inherited

    def baseline(self):
        if self.inherited.history:
            return self.inherited.source_view(self.raw.frame())
        return self.raw.frame(), set()

    def source_view(self, raw, *, omit=None):
        base, inherited = self.baseline()
        frame, rejected = super().source_view(base, omit=omit)
        for _, change in self.decision_entries(omit=omit):
            inherited.discard(change.finding)
        return frame, inherited | rejected

    def materialize(self, raw):
        clean, rejected = self.source_view(raw)
        for definitions in (self.inherited.calculated_columns(), self.calculated_columns()):
            for name, batch in definitions.items():
                clean[name] = exact_values(batch.calculated.formula.evaluate(clean))
        return clean, rejected

    def applied_name(self, formula):
        return super().applied_name(formula) or self.inherited.applied_name(formula)

    def approve_column(self, raw, *args, **kwargs):
        return super().approve_column(self.baseline()[0], *args, **kwargs)

    def audit_rows(self, raw):
        return super().audit_rows(self.baseline()[0])


@dataclass(frozen=True)
class ResolvedDataset:
    raw: ProtectedRawSource | DiskSource
    version: VersionIdentity
    data_revision: str
    audit_sequence: int
    mapping: tuple
    mapping_revision: str
    review: Review | None = field(repr=False, compare=False)
    _materialized: pd.DataFrame | None = field(default=None, repr=False, compare=False)

    @property
    def frame(self):
        if self._materialized is None:
            return self.raw.frame()
        return self._materialized.copy(deep=False)

    @property
    def raw_backed(self):
        """Only the resolver's direct, copy-on-write raw view carries this proof."""
        return self._materialized is None


def bind_dataset_versions(state):
    """Attach the imported or restored source to its session-local version identities."""
    loaded = state.get("loaded-dataset")
    identity = loaded[0].identity if loaded else None
    activate_dataset(state, identity)
    if loaded is None:
        return None
    versions = state.get("dataset_versions")
    source, parsed = loaded
    if versions is None:
        raw = source if isinstance(source, DiskSource) else ProtectedRawSource.capture(source, parsed)
        versions = DatasetVersions.initialize(raw)
        # Keep the legacy session entry usable without exposing the protected handle.
        if not isinstance(source, DiskSource):
            state["loaded-dataset"] = (source, raw.frame())
    elif source is not versions.raw.source:
        # Reimporting the same identity should not retain a second parsed table.
        state["loaded-dataset"] = (versions.raw.source, versions.raw.frame())
    if versions.working is None and "cleaning_review" in state:
        # Version 1 restore supplies the existing review, but has no version IDs.
        versions = versions.with_working_copy()
    state["dataset_versions"] = versions
    return versions


def create_working_copy(state):
    versions = bind_dataset_versions(state)
    if versions is None or versions.working is not None:
        return False
    if isinstance(versions.raw, DiskSource):
        parent_revision = versions.raw.owner.versions.fork()
        state["dataset_versions"] = replace(versions, working=VersionIdentity(
            uuid4().hex, "Cleaned", datetime.now(timezone.utc),
            versions.original.version_id, str(parent_revision),
        ))
        if "confirmed_mapping" in state:
            state.setdefault("version-mappings", {})["Cleaned"] = dict(state["confirmed_mapping"])
        return True
    versions = versions.with_working_copy()
    state["dataset_versions"] = versions
    state["cleaning_review"] = WorkingReview(
        versions.raw, versions.fork_review(),
        Review(dataset=repr(versions.raw.identity), policy=deepcopy(versions.original_review.policy)),
    )
    if "confirmed_mapping" in state:
        state.setdefault("version-mappings", {})["Cleaned"] = dict(state["confirmed_mapping"])
    return True


def activate_disk_source(state, source):
    """Publish a validated disk Original through the normal version state."""
    versions = DatasetVersions.initialize(source)
    activate_dataset(state, source.identity)
    state["loaded-dataset"] = (source, None)
    state["dataset_versions"] = versions


def _effective_revision(baseline_revision, baseline, review):
    # Match Review.source_view ordering, including multiple effective decisions on one cell.
    edits, excluded = {}, set()
    for _, change in review.decision_entries():
        if change.action == "Reject":
            continue
        row = int(change.finding.row)
        if change.column is None:
            excluded.add(row)
        else:
            edits[row, change.column] = change.after
    cells = [(row, column, value) for (row, column), value in sorted(edits.items())
             if row not in excluded and baseline.at[row, column] != value]
    columns = [(name, asdict(batch.calculated.formula)) for name, batch in review.calculated_columns().items()]
    if not (cells or excluded or columns):
        return baseline_revision
    return _revision((baseline_revision, cells, sorted(excluded), columns))


def resolve_dataset(state, role=None):
    """Read the selected version and its context without creating a Working Copy."""
    versions = bind_dataset_versions(state)
    if versions is None:
        return None
    role = state.get("active-version", "Original") if role is None else role
    version, frame, review = versions.original, None, None
    revision = versions.baseline_revision
    if isinstance(versions.raw, DiskSource):
        if role == "Cleaned" and versions.working is not None:
            version = versions.working
        elif role != "Original":
            raise ValueError(f"Dataset version is unavailable: {role}.")
        with versions.raw.owner.reader(role, include_profile=False) as reader:
            revision = reader.info.revision
    elif role == "Cleaned" and versions.working is not None:
        version, review = versions.working, state["cleaning_review"]
        revision = _effective_revision(version.parent_revision, versions.fork_frame(), review)
        frame, _ = review.materialize(versions.raw.frame())
    elif role == "Original" and versions.original_review.history:
        review = versions.original_review
        revision = versions.effective_revision(review)
        if revision != versions.baseline_revision:
            frame, _ = review.materialize(versions.raw.frame())
    elif role != "Original":
        raise ValueError(f"Dataset version is unavailable: {role}.")
    mapping = (state.get("confirmed_mapping", {}) if role == state.get("active-version", "Original") else
               state.get("version-mappings", {}).get(role, {}))
    bindings, mapping_revision = mapping_context(
        mapping, None, role,
        frame.columns if frame is not None else tuple(column for column, _, _ in versions.raw.schema))
    return ResolvedDataset(versions.raw, version, revision, len(review.history) if review else 0,
                           bindings, mapping_revision, review, frame)


def mapping_context(mapping, scope, role, columns):
    mapping = mapping if scope is None or scope == role else {}
    bindings = tuple(sorted((key, col) for key, col in mapping.items()
                            if valid_role_name(key) and col in columns))
    return bindings, _revision(bindings)


def activate_dataset(state, identity):
    if identity == state.get("active_dataset"):
        return
    for key in (
        "confirmed_mapping", "mapping_version", "version-mappings", "mapping_draft", "custom_mapping_roles", "cleaning_review",
        "submitted_analyst_question", "cleaning_step", "cleaning-findings", "column_notice", "workspace_preferences", "active-version",
        "integration-references", "derived-table-history", "relationship-layout", "integration-relationships", "integration-relationship-scans", "integration-dismissed-suggestions", "integration-new-references", "integration-visible-suggestions", "integration-stage", "integration-result", "integration-chart",
        "integration-drafts", "integration-reference-notice", "saved-calculation-recipes",
        "workspace4-sql-capture", "workspace4-sql-download", "sql-updated-frame", "sql-connected-notice",
        "profile-version", "disk-cleaning-version", "disk-bulk-preview", "disk-review-notice", "working-copy-error",
        "insights-result", "insights-replay", "dataset-summary", "open-dataset-views",
        "analytics-results", "analytics-dashboard", "analytics-undo", "analytics-redo", "dataset_versions",
        "frame-cleaning-findings", "frame-profile-data", "frame-profile-schema",
        "saved-workspace-link", "saved-workspace-action", "library:selected", "library:save-name", "workspace-saved-content",
        "disk-workspace-linked-entry", "disk-workspace-saved-content", "disk-workspace:name",
        "disk-workspace:confirm-new", "disk-workspace:notice", "disk-download-link",
        "workspace-choice-defaults", "reset-download-entry", "reset-download-clicked", "confirm_workspace_reset",
    ):
        state.pop(key, None)
    state["active_dataset"] = identity


def clear_mapping_confirmation(state):
    state.pop("confirmed_mapping", None)
    state.pop("mapping_version", None)


def set_active_version(state, version):
    if version != state.get("active-version", "Original"):
        state.pop("mapping_draft", None)
        state.pop("custom_mapping_roles", None)
        mappings = state.setdefault("version-mappings", {})
        old = state.get("active-version", "Original")
        if "confirmed_mapping" in state:
            mappings[old] = dict(state["confirmed_mapping"])
        else:
            mappings.pop(old, None)
        clear_mapping_confirmation(state)
        if version in mappings:
            state["confirmed_mapping"] = dict(mappings[version])
            state["mapping_version"] = version
        state.pop("cleaning-findings", None)
    state["active-version"] = version


def confirmed_business_roles(state, role):
    """Read the active role's confirmations, including targets the binder must flag."""
    if state.get("mapping_version", role) != role:
        return {}
    return {name: column for name, column in state.get("confirmed_mapping", {}).items()
            if valid_role_name(name)}


def confirmed_columns(state, headers):
    """Retain confirmed roles whose source columns still exist."""
    confirmed = state.get("confirmed_mapping", {})
    available = {role: column for role, column in confirmed.items()
                 if valid_role_name(role) and column in headers}
    if available != confirmed:
        if state.get("mapping_version") is not None:
            clear_mapping_confirmation(state)
            return {}
        state["confirmed_mapping"] = available
    return available
