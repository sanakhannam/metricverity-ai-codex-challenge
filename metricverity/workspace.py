"""Versioned, bounded workspace files. Decode fully before changing session state."""

import base64
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
import re

import pandas as pd

from metricverity.relationship_layout import validate_layout
from metricverity.derived_tables import validate_history as validate_derived_history
from metricverity.aligned_columns import ALIGNED_CAPTURE_LIMIT
from metricverity.benchmarks import validate_history
from metricverity.preferences import validate_preferences
from metricverity.automation import effective_mapping
from metricverity.automation_config import label, restore_automation
from metricverity.automation_recipes import check_analytics, check_calculation, replay_component, replay_dashboard
from metricverity.formulas import FormulaInputs
from metricverity.calculated_columns import ApprovedColumn, Calculation
from metricverity.cleaning import DATE, DUPLICATE, MISSING, NUMBER, SPACE, valid_value
from metricverity.cleaning_rules import CATEGORY, FORMAT, KEY, KINDS, POTENTIAL, RuleBook, normal, validate_policy
from metricverity.dataset_state import DatasetVersions, DiskSource, ProtectedRawSource, VersionIdentity, WorkingReview, mapping_context, _effective_revision
from metricverity.executive_report import section_from
from metricverity.ingestion import MAX_BYTES, MAX_RECORDS, file_extension, open_excel, read_upload
from metricverity.staged_csv import read_staged_upload, upload_memory_budget
from metricverity.schema import valid_role_name, value_kind
from metricverity.report_configuration import REPORT_TYPES, SECTIONS, ReportConfiguration, configurations_from
from metricverity.reports import INSIGHTS_ORIGIN, CSV, JSON, XLSX, DatasetRevision, Report, ReportFile, ReportScope
from metricverity.operation_catalog import CATALOG
from metricverity.navigation import ALIASES
from metricverity.questions import QUESTION_LIMIT
from metricverity.review import Batch, Decision, Finding, Review, approve, reject, remove_repeat

EXTENSION = "mvworkspace"
MAX_FILE_MIB = 96
MAX_FILE_BYTES = MAX_FILE_MIB * 1024 * 1024
MAGIC = b"MetricVerity Workspace"
LEGACY_VERSION = b"1"
VERSION = b"2"
WORKSPACES = (
    "Dataset profile", "Cleaning and audit", "Business impact", "Overview",
    "Formula Studio", "Analytics & Calculation Studio", "modelling", "Ask AI Analyst", "Export & Reports",
)
CLEANING_STEPS = (
    "Original Raw Dataset", "Recommended Solutions",
    "Cleaned Dataset", "Step-by-Step Cleaning Explanation",
)
VERSIONS = ("Cleaned", "Original")
FORMULA_MODES = ("Templates", "Custom calculated column")
FIXED_PREFERENCES = {
    "cleaning-step": CLEANING_STEPS,
    "mapping-version": VERSIONS,
    "overview-version": VERSIONS,
    "active-version": VERSIONS,
    "formula-version": VERSIONS,
    "analyst-version": VERSIONS,
    "formula-mode": FORMULA_MODES,
    "integration-technology": tuple(CATALOG),
    "integration-code": tuple(CATALOG),
}
FORMULA_PREFERENCES = frozenset({"category", "template", "first", "second", "group", "grain"})


class WorkspaceError(ValueError):
    """A workspace file could not be prepared or restored."""


@dataclass(frozen=True)
class WorkspaceSource:
    identity: tuple
    content: bytes

    def read(self):
        locator, name, digest, worksheet = self.identity
        require(sha256(self.content).hexdigest() == digest, "Dataset fingerprint does not match.")
        if isinstance(locator, tuple) and locator[1].startswith("staged-reference:"):
            from metricverity.staged_dataset import open_staged_dataset

            with BytesIO(self.content) as stream, open_staged_dataset(stream, self.identity, scalable=True) as owner:
                with owner.reader(include_profile=False) as reader:
                    budget = upload_memory_budget() // 2
                    size = 0
                    rows = []
                    for record in reader.iter_records():
                        size += 96 + sum(64 + 4 * len(value) for value in record.values)
                        require(size <= budget, "This reference needs more memory than legacy workspace restore can allocate.")
                        rows.append(record.values)
                    return pd.DataFrame(rows, columns=reader.info.columns, index=range(1, len(rows) + 1))
        if file_extension(name) == "xlsx":
            with open_excel(self.content) as excel:
                return excel.read(worksheet)
        require(worksheet is None)
        if _staged_delimited(locator, name):
            with BytesIO(self.content) as stream:
                return read_staged_upload(stream, file_extension(name), memory_budget=upload_memory_budget())
        return read_upload(name, self.content)


@dataclass(frozen=True)
class Workspace:
    source: WorkspaceSource
    raw: pd.DataFrame
    review: Review
    mapping: dict | None
    reports: dict[str, Report]
    page: str
    preferences: dict
    question: str | None
    objective: str | None = None
    objective_generated: bool = False
    saved_reports: tuple[ReportConfiguration, ...] = ()
    name: str | None = None
    working_copy: bool = True
    automation: dict | None = None
    calculations: dict | None = None
    analytics: dict | None = None
    references: tuple = ()
    report_draft: dict | None = None
    display_preferences: dict | None = None
    benchmarks: list | None = None
    live_analytics: tuple | None = None
    versions: DatasetVersions | None = None

    version_mappings: dict | None = None
    relationships: tuple = ()
    dismissed_relationships: tuple = ()
    derived_tables: dict | None = None
    relationship_layout: dict | None = None

    @property
    def active_version(self):
        return self.preferences.get("active-version", self.preferences.get("mapping-version", "Original"))


def require(condition, message="Workspace content is malformed or inconsistent."):
    if not condition:
        raise WorkspaceError(message)


def shape(value, cls):
    require(isinstance(value, dict) and value.keys() == {field.name for field in fields(cls)})
    return value


def text(value, *, optional=False):
    if optional and value is None:
        return
    require(isinstance(value, str))
    value.encode("utf-8")


def timestamp(value):
    text(value)
    require(datetime.fromisoformat(value).utcoffset() == timezone.utc.utcoffset(None))


def digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def json_object(pairs):
    value = dict(pairs)
    require(len(value) == len(pairs), "Workspace JSON contains duplicate keys.")
    return value


def invalid_constant(_):
    raise WorkspaceError("Workspace JSON must contain finite values.")


def finite_float(value):
    number = float(value)
    require(isfinite(number), "Workspace JSON must contain finite values.")
    return number


def load_json(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=json_object,
                      parse_constant=invalid_constant, parse_float=finite_float)


def decode_bytes(value, limit):
    text(value)
    require(len(value) <= ((limit + 2) // 3) * 4, "A workspace file component exceeds its size limit.")
    data = base64.b64decode(value, validate=True)
    require(0 < len(data) <= limit, "A workspace file component is empty or exceeds its size limit.")
    return data


def encode_bytes(value):
    return base64.b64encode(value).decode("ascii")


def table_data(frame):
    return {
        "source_index": frame.index.name, "source_rows": frame.index.tolist(),
        "columns": frame.columns.tolist(),
        "records": frame.values.tolist(),
    }


def _staged_delimited(locator, name):
    if not isinstance(locator, tuple):
        return False
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return ((locator[0] == "Upload File" and extension in {"csv", "tsv"})
            or (locator[0] == "Import from URL" and extension == "csv"))


def source_from(data):
    require(isinstance(data, dict) and data.keys() == {"identity", "content"})
    require(isinstance(data["identity"], list) and len(data["identity"]) == 4)
    source, name, fingerprint, sheet = data["identity"]
    text(name)
    text(sheet, optional=True)
    require(bool(name.strip()) and len(name) <= 1024 and not any(ord(c) < 32 for c in name))
    require(digest(fingerprint))
    if isinstance(source, list):
        kind, locator = source
        require((kind == "Upload File" and isinstance(locator, str) and 0 < len(locator) <= 256) or
                (kind == "Import from URL" and digest(locator)))
        text(locator)
        source = (kind, locator)
    else:
        require(source == "Sample datasets")
    staged_reference = isinstance(source, tuple) and source[1].startswith("staged-reference:")
    limit = MAX_FILE_BYTES if staged_reference or _staged_delimited(source, name) else MAX_BYTES
    return WorkspaceSource((source, name, fingerprint, sheet), decode_bytes(data["content"], limit))


def replay_budget():
    remaining = 12_000_000

    def consume(amount):
        nonlocal remaining
        remaining -= amount
        require(remaining >= 0, "Workspace review replay exceeds its validation limit.")

    return consume


def review_from(history, raw, identity, *, review=None, budget=None):
    require(isinstance(history, list))
    require(len(history) <= MAX_RECORDS, "Workspace review history exceeds its limit.")
    if review is None:
        review = Review(dataset=repr(identity))
    active, redo = {}, []
    row_ids, columns = set(raw.index), set(raw.columns)
    corrections, excluded = {}, set()
    rulebooks = {}
    if budget is None:
        budget = replay_budget()

    def apply(decision):
        if decision.action == "Reject":
            return
        row = decision.finding.row
        if decision.column is None:
            excluded.add(row)
        else:
            corrections[row, decision.column] = decision.after

    def projection():
        frame = raw.drop(index=excluded)
        for (row, column), value in corrections.items():
            if row not in excluded:
                frame.at[row, column] = value
        return frame

    new_fields = {"redo_of": None, "replaces": None, "validation": None, "reversible": True}
    for number, entry in enumerate(history, 1):
        require(isinstance(entry, dict))
        legacy = not (new_fields.keys() & entry.keys())
        entry = shape({**new_fields, **entry}, Batch)
        require(type(entry["number"]) is int and entry["number"] == number and type(entry["bulk"]) is bool)
        require(type(entry["reversible"]) is bool)
        timestamp(entry["timestamp"])
        changes = entry["decisions"]
        require(isinstance(changes, list) and len(changes) <= max(raw.size, len(raw) * 2))
        undo, redone, calculated = entry["undo_of"], entry["redo_of"], entry["calculated"]
        replacement, validation = entry["replaces"], entry["validation"]
        require(sum((bool(changes), undo is not None, redone is not None, calculated is not None)) == 1)
        require(changes or (replacement is None and validation is None and not entry["bulk"]))
        receipt, decisions = None, ()
        if undo is not None:
            require(type(undo) is int and undo in active)
            target = active[undo]
            if legacy and target.calculated:
                entry["reversible"] = False
            if entry["reversible"]:
                require(undo == max(active))
                redo.append(undo)
            else:
                require(target.calculated and not any(
                    batch.calculated and target.calculated.name in batch.calculated.formula.columns
                    for batch in active.values()
                ))
                redo.clear()
            del active[undo]
        elif redone is not None:
            require(type(redone) is int and redo and redo[-1] == redone and entry["reversible"])
            active[redone] = review.history[redo.pop() - 1]
        elif calculated is not None:
            budget(4 * len(raw) * (1 + sum(batch.calculated is not None for batch in active.values())))
            receipt = approval_from(calculated, review, raw)
            review.history.pop()  # Preserve the captured event timestamp below.
        else:
            decisions = tuple(decision_from(change, row_ids, columns) for change in changes)
            budget(len(decisions))
            if validation is None:
                require(replacement is None and all(d.action != "Set missing" and
                        d.finding.kind in {DUPLICATE, SPACE, MISSING, DATE, NUMBER} for d in decisions))
                require(not entry["bulk"] or all(d.finding.safe and d.action == "Approve" for d in decisions))
            else:
                require(isinstance(validation, dict) and validation.keys() == {"policy", "mapping"})
                key = json.dumps(validation, sort_keys=True)
                if key not in rulebooks:
                    budget(raw.size)
                    rulebooks[key] = RuleBook(raw, mapping_from(validation["mapping"], columns), validation["policy"])
            rules = rulebooks[key] if validation is not None else None
            if replacement is None:
                for decision in decisions:
                    check_decision(decision, raw, corrections, excluded, rules)
                if rules is not None and any(d.action != "Reject" for d in decisions):
                    needs_frame = (rules.key or rules.relationships or rules.comparisons or
                                   any(d.column is None and d.action != "Reject" for d in decisions))
                    if needs_frame:
                        budget(raw.size + len(corrections))
                    rules.validate_changes(projection() if needs_frame else raw, decisions)
                for decision in decisions:
                    apply(decision)
            else:
                require(isinstance(replacement, list) and len(replacement) == 2 and
                        all(type(value) is int for value in replacement) and len(decisions) == 1 and
                        validation is not None and not entry["bulk"])
                replacement = tuple(replacement)
                budget(raw.size + number)
                previous, frame = review.edit_context(raw, replacement)
                require(decisions[0].finding == previous.finding)
                check_decision(decisions[0], frame, {}, row_ids.difference(frame.index), rules)
                rules.validate_amendment(projection(), frame, decisions[0])
        batch = Batch(number, entry["timestamp"], decisions, undo, entry["bulk"], receipt,
                      redone, replacement, validation, entry["reversible"])
        review.history.append(batch)
        if undo is None and redone is None:
            require(entry["reversible"])
            active[number] = batch
            redo.clear()
        if undo is not None or redone is not None or replacement is not None:
            budget(number + sum(len(item.decisions) for item in active.values()))
            corrections.clear()
            excluded.clear()
            for _, decision in review.decision_entries():
                apply(decision)
    return review


def decision_from(data, rows, columns):
    shape(data, Decision)
    info = data["finding"]
    require(isinstance(info, dict))
    finding = Finding(**shape({"detail": "", **info}, Finding))
    require(type(finding.row) is int and finding.row in rows and type(finding.safe) is bool)
    text(finding.value)
    text(finding.proposed, optional=True)
    text(finding.detail)
    require(finding.kind in KINDS and (finding.detail or finding.kind in {DUPLICATE, SPACE, MISSING, DATE, NUMBER}))
    if finding.kind in {DUPLICATE, POTENTIAL, KEY}:
        require(finding.column is None and finding.proposed is None and not finding.safe and
                type(finding.peer) is int and finding.peer in rows and finding.peer < finding.row)
    else:
        require(finding.column in columns and finding.peer is None)
        if finding.kind == SPACE:
            require(finding.proposed == finding.value.strip())
        elif finding.kind == FORMAT:
            require(value_kind(finding.value.strip()) == "Grouped number" and
                    finding.proposed == finding.value.strip().replace(",", ""))
        elif finding.kind == CATEGORY and finding.proposed is not None:
            require(normal(finding.proposed) == normal(finding.value))
        else:
            require(finding.proposed is None)
        require(not finding.safe or finding.kind == SPACE)
    decision = Decision(**{**data, "finding": finding})
    if decision.action == "Approve":
        require(decision == approve(finding))
    elif decision.action == "Reject":
        require(decision == reject(finding))
    elif decision.action == "Remove repeat":
        text(decision.note)
        require(decision == remove_repeat(finding, decision.note))
    else:
        require(decision.action in {"Manual edit", "Set missing"} and decision.column in columns and
                (finding.column is None or decision.column == finding.column))
        for value in (decision.before, decision.after, decision.note):
            text(value)
        require((decision.after == "" if decision.action == "Set missing" else bool(decision.after.strip())) and
                decision.after != decision.before and decision.note.strip() and
                (finding.column is None or decision.before == finding.value))
    return decision


def check_decision(decision, raw, corrections, excluded, rules=None):
    finding = decision.finding
    row = finding.row
    require(row not in excluded and row in raw.index)

    def current(source_row, column):
        key = source_row, column
        return corrections[key] if key in corrections else raw.at[key]

    if finding.column is None:
        row_fields = {column: current(row, column) for column in raw}
        require(finding.value == json.dumps(row_fields, ensure_ascii=False))
        if finding.kind == DUPLICATE:
            require(finding.peer not in excluded and
                    all(current(finding.peer, column) == value for column, value in row_fields.items()))
        elif decision.action == "Remove repeat":
            require(rules is not None and finding.peer not in excluded)
            if finding.kind == POTENTIAL:
                require(all(normal(current(finding.peer, column)) == normal(value)
                            for column, value in row_fields.items()))
            else:
                require(bool(rules.key) and all(row_fields[column].strip() and
                        current(finding.peer, column) == row_fields[column] for column in rules.key))
    else:
        require(finding.value == current(row, finding.column))
    if decision.column is not None:
        require(decision.before == current(row, decision.column))
    if decision.action == "Manual edit":
        if rules is None and finding.kind in (DATE, NUMBER):
            require(valid_value(decision.after.strip(), finding.kind))
        if finding.kind == SPACE:
            require(decision.after == decision.after.strip())


def approval_from(data, review, raw):
    shape(data, ApprovedColumn)
    require(isinstance(data["formula"], dict))
    formula = shape({"mode": "row", "percentile": 50, **data["formula"]}, Calculation)
    data = {**data, "formula": formula}
    require(formula["mode"] in {"row", "broadcast", "group"} and
            type(formula["percentile"]) is int and 0 <= formula["percentile"] <= 100 and
            isinstance(formula["columns"], list) and
            type(formula["window"]) is int and 2 <= formula["window"] <= MAX_RECORDS)
    text(formula["custom"])
    text(data["name"])
    limit = 8500 if formula["key"] == "captured_sql_scalar" else 160
    if formula["key"] == "captured_aligned":
        limit = ALIGNED_CAPTURE_LIMIT
    require(len(formula["custom"]) <= limit and all(isinstance(col, str) for col in formula["columns"]))
    rule = Calculation(**{**formula, "columns": tuple(formula["columns"])})
    review.approve_column(raw, rule, data["name"], dataset=review.dataset,
                          revision=len(review.history), approved=True)
    receipt = review.history[-1].calculated
    require(isinstance(data["contributors"], list) and all(type(row) is int for row in data["contributors"]))
    require(json.loads(json.dumps(asdict(receipt))) == data, "Calculated-column evidence does not match its inputs.")
    return receipt


def mapping_from(data, columns=None):
    require(isinstance(data, dict) and len(data) <= 100 and all(map(valid_role_name, data)) and
            all(isinstance(value, str) and (columns is None or value in columns) for value in data.values()) and
            len(set(data.values())) == len(data))
    return data


def report_file_from(data, remaining):
    require(isinstance(data, dict) and data.keys() == {"name", "mime", "content", "sha256"})
    name, mime = data["name"], data["mime"]
    require(isinstance(name, str) and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,100}", name) is not None and
            mime == {"csv": CSV, "json": JSON, "xlsx": XLSX, "pdf": "application/pdf", "zip": "application/zip"}.get(name.rsplit(".", 1)[-1]) and
            mime in (CSV, JSON, XLSX, "application/pdf", "application/zip") and name != "report-metadata.json")
    content = decode_bytes(data["content"], remaining)
    require(sha256(content).hexdigest() == data["sha256"], "A collected report file failed its integrity check.")
    return ReportFile(name, mime, content)


def report_from(data, dataset, remaining):
    shape(data, Report)
    require(digest(data["key"]) and data["version"] in (*VERSIONS, "Original and Cleaned") and
            data["origin"] in ("Dataset exports", "Formula Studio", "Ask AI Analyst", "Data Integration & Modelling", "Analytics, KPIs & Dashboards", "Benchmark Lab", "Profile & Validate Data", "Clean & Transform Data", "Automation & Workspace Management", INSIGHTS_ORIGIN) and
            type(data["uses_mapping"]) is bool)
    text(data["name"])
    timestamp(data["created_at"])
    metadata = data["dataset"]
    require(isinstance(metadata, dict) and metadata.keys() == {
        "name", "source", "worksheet", "sha256", "source_locator_sha256", "source_row_definition",
    })
    require((metadata["name"], metadata["source"], metadata["worksheet"], metadata["sha256"],
             metadata["source_locator_sha256"]) ==
            (dataset.filename, dataset.source, dataset.worksheet, dataset.digest, dataset.source_locator_sha256),
            "A collected report belongs to a different dataset.")
    text(metadata["source_row_definition"])
    revision = data["revision"]
    token = dataset.token(data["version"], data["uses_mapping"])
    require(isinstance(revision, dict) and revision.keys() - {"original_revision", "fork_revision"} == token.keys() - {"original_revision", "fork_revision"} and
            ("fork_revision" not in revision or data["version"] != "Original" and digest(revision["fork_revision"])) and
            ("original_revision" not in revision or data["version"] != "Cleaned" and digest(revision["original_revision"])) and
            revision["source_sha256"] == dataset.digest)
    latest, number, batches = (revision[key] for key in
                               ("latest_review_event_utc", "review_number", "active_review_batches"))
    require(isinstance(batches, list))
    if data["version"] == "Original":
        require(latest is None and number is None and not batches)
    else:
        require(type(number) is int and 0 <= number and (latest is None) == (number == 0) and
                all(type(batch) is int and 1 <= batch <= number for batch in batches) and
                batches == sorted(set(batches)))
        if latest is not None:
            timestamp(latest)
    mapping_from(revision["confirmed_mappings"])
    require(data["uses_mapping"] or not revision["confirmed_mappings"])
    scope = shape(data["scope"], ReportScope)
    for key in ("calculation", "formula", "question", "duplicate_policy"):
        text(scope[key])
    for key in ("columns", "limitations"):
        require(isinstance(scope[key], list) and all(isinstance(field, str) for field in scope[key]))
    require(isinstance(scope["bindings"], list) and all(
        isinstance(binding, list) and len(binding) == 2 and all(isinstance(field, str) for field in binding)
        for binding in scope["bindings"]))
    require(scope["filters"] is None or isinstance(scope["filters"], dict))
    require(isinstance(data["files"], list) and 1 <= len(data["files"]) <= 8)
    restored_files = {}
    for item in data["files"]:
        file = report_file_from(item, remaining)
        require(file.name not in restored_files)
        restored_files[file.name] = file
        remaining -= len(file.content)
    require(not any(file.mime == XLSX for file in restored_files.values()) or
            any(file.mime == CSV for file in restored_files.values()))
    report = Report(**{**data, "revision": {**revision, "active_review_batches": tuple(batches)},
                       "scope": ReportScope(**{**scope, "columns": tuple(scope["columns"]),
                                              "limitations": tuple(scope["limitations"]),
                                              "bindings": tuple(map(tuple, scope["bindings"]))}),
                       "files": tuple(restored_files.values())})
    # Use the existing report reader to check the structure consumed by previews.
    section_from(report, dataset, evidence=True, visualizations=True)
    return report, remaining


def preferences_from(value):
    require(isinstance(value, dict) and len(value) <= 100)
    for key, selected in value.items():
        if key in FIXED_PREFERENCES:
            require(selected in FIXED_PREFERENCES[key])
        else:
            prefix, _, field = key.rpartition(":")
            require(prefix.startswith("formula:") and field in FORMULA_PREFERENCES and len(key) <= 100)
            text(selected, optional=True)
    return value


def source_data(source):
    if isinstance(source, DiskSource):
        require(source.size_bytes <= MAX_FILE_BYTES,
                "This reference exceeds the legacy portable workspace capacity. Use a disk-backed primary workspace.")
        _, name, fingerprint, selection = source.identity
        identity = (("Upload File", f"staged-reference:{fingerprint}"), name, fingerprint, selection)
        return {"identity": identity, "content": encode_bytes(source.source_path.read_bytes())}
    return {"identity": source.identity, "content": encode_bytes(source.content)}


def version_data(workspace, versions, clean):
    """Bind the portable metadata to the existing source, replay and mapping payload."""
    require(versions.raw.source == workspace.source and
            (versions.working is not None) == workspace.working_copy,
            "Dataset versions do not match the workspace source and review.")
    scope = workspace.preferences.get("mapping-version")
    require(scope in (None, "Original") or scope == "Cleaned" and versions.working is not None,
            "The Semantic Mapping version is unavailable.")

    def entry(identity, frame, review=None):
        inactive = workspace.version_mappings or {}
        mapping = inactive.get(identity.role, workspace.mapping or {})
        _, mapping_revision = mapping_context(mapping, None if identity.role in inactive else scope,
                                              identity.role, frame.columns)
        return {
            **asdict(identity), "initialized_at": identity.initialized_at.isoformat(),
            "effective_revision": (_effective_revision(identity.parent_revision, versions.fork_frame(), review)
                                   if identity.role == "Cleaned" else versions.effective_revision(review)),
            "audit_sequence": len(review.history) if review else 0,
            "mapping_revision": mapping_revision,
        }

    original_frame = versions.original_review.materialize(versions.raw.frame())[0] if versions.original_review.history else versions.raw.frame()
    if workspace.mapping is not None:
        mapping_columns = original_frame.columns if scope == "Original" else clean.columns
        if scope is None and versions.original_review.history and workspace.active_version == "Original":
            mapping_columns = original_frame.columns
        mapping_from(workspace.mapping, mapping_columns)
    original = entry(versions.original, original_frame, versions.original_review)
    working = entry(versions.working, clean, workspace.review) if versions.working is not None else None
    selected = {"Original": original, "Cleaned": working}.get(workspace.active_version)
    require(selected is not None, "The active dataset version is unavailable.")
    raw = versions.raw
    return {
        "raw": {
            "format": raw.format, "parser_context": raw.parser_context, "schema": raw.schema,
            "lineage_sha256": sha256(json.dumps(
                (workspace.raw.index.name, raw.source_row_ids), ensure_ascii=False).encode("utf-8")).hexdigest(),
        },
        "original": original,
        "working_copy": working,
        "active_version_id": selected["version_id"],
        "migrated_from_v1": versions.migrated_from_v1,
    }


def versions_from(data, workspace, clean, raw, original_review, fork_sequence):
    require(isinstance(data, dict) and data.keys() == {
        "raw", "original", "working_copy", "active_version_id", "migrated_from_v1",
    } and type(data["migrated_from_v1"]) is bool, "Dataset version metadata is incomplete.")

    def identity(value, role):
        fields_by_name = {item.name for item in fields(VersionIdentity)}
        require(isinstance(value, dict) and value.keys() == fields_by_name | {
            "effective_revision", "audit_sequence", "mapping_revision",
        }, "Dataset version identity is incomplete.")
        version_id = value["version_id"]
        require(isinstance(version_id, str) and re.fullmatch(r"[0-9a-f]{32}", version_id) and value["role"] == role,
                "Dataset version ID or role is invalid.")
        require(type(value["audit_sequence"]) is int, "Dataset audit sequence must be an integer.")
        timestamp(value["initialized_at"])
        return VersionIdentity(version_id, role, datetime.fromisoformat(value["initialized_at"]),
                               value["parent_version_id"], value["parent_revision"])

    original = identity(data["original"], "Original")
    require(original.parent_version_id is None and original.parent_revision is None,
            "Original Dataset cannot have a parent version.")
    working = identity(data["working_copy"], "Cleaned") if data["working_copy"] is not None else None
    versions = DatasetVersions(raw, original, working, data["migrated_from_v1"], original_review, fork_sequence)
    if working is not None:
        require(working.version_id != original.version_id, "Dataset version IDs must be distinct.")
        require((working.parent_version_id, working.parent_revision) ==
                (original.version_id, versions.effective_revision(versions.fork_review())), "Working Copy fork lineage is invalid.")
    expected = version_data(workspace, versions, clean)
    # Normalize only the bounded, reconstructed metadata (including tuples) for comparison.
    require(data == json.loads(json.dumps(expected)),
            "Dataset version metadata does not match the source, replay, active selection or mapping.")
    return versions


def workspace_extras(data, source, raw, clean, review, mapping, preferences, reports, *, versions=None):
    keys = {"name", "working_copy", "automation", "calculations", "analytics", "references", "relationships", "dismissed_relationships", "report_draft", "display_preferences", "benchmarks", "derived_tables", "relationship_layout"}
    require(isinstance(data, dict) and data.keys() <= keys)
    name = data.get("name")
    working_copy = data.get("working_copy", True)
    require((name is None or label(name, 120)) and type(working_copy) is bool)
    require(working_copy or (not review.history and preferences.get("active-version", "Original") == "Original"
            and preferences.get("mapping-version") != "Cleaned"), "The workspace requires a Working Copy.")
    columns = {"Original": raw.columns, **({"Cleaned": clean.columns} if working_copy else {})}
    if "automation" in data:
        restore_automation(data["automation"], source.identity, columns, reports, columns)

    calculations = data.get("calculations", {})
    require(isinstance(calculations, dict) and calculations.keys() <= columns.keys())
    for version, recipe in calculations.items():
        check_calculation(recipe, columns[version])
        require(recipe["version"] == version, "A saved calculation uses a different dataset version.")

    references = data.get("references", [])
    require(isinstance(references, list) and len(references) <= 8)
    loaded = []
    identities = {source.identity[1:]}
    for item in references:
        reference = source_from(item)
        require(reference.identity[1:] not in identities, "A reference table is duplicated.")
        identities.add(reference.identity[1:])
        loaded.append((reference, reference.read()))

    relationships = data.get("relationships", [])
    require(isinstance(relationships, list) and len(relationships) <= 512)
    seen_relationships = set()
    for link in relationships:
        require(isinstance(link, dict) and set(link) == {"reference", "left", "right", "cardinality", "version", "revision"})
        index = link["reference"]
        require(type(index) is int and 0 <= index < len(loaded) )
        require(label(link["right"], 4096) and link["right"] in loaded[index][1].columns
                and label(link["left"], 4096))
        require(link["cardinality"] in ("1:1", "1:*", "*:1", "*:*"))
        require(all(isinstance(link[key], str) and re.fullmatch(r"[0-9a-f]{16,64}", link[key])
                    for key in ("version", "revision")))
        key = (index, link["left"], link["right"], link["version"], link["revision"])
        require(key not in seen_relationships)
        seen_relationships.add(key)

    dismissed = data.get("dismissed_relationships", [])
    require(isinstance(dismissed, list) and len(dismissed) <= 512)
    for item in dismissed:
        require(isinstance(item, list) and len(item) == 3 and type(item[0]) is int
                and 0 <= item[0] < len(loaded)
                and label(item[1], 4096) and item[2] in loaded[item[0]][1].columns)

    analytics = data.get("analytics")
    live_analytics = None
    if analytics is not None:
        version = preferences.get("active-version", "Original")
        frame = clean if version == "Cleaned" else raw
        check_analytics(analytics, columns[version])
        confirmed = effective_mapping(frame.columns, mapping or {})
        revision = DatasetRevision.from_state({"active_dataset": source.identity, "dataset_versions": versions}, review, confirmed)
        context = (source.identity, version, revision.token(version, True))
        inputs = FormulaInputs(frame, confirmed)
        slots = {slot: replay_component(spec, inputs, context)[0] for slot, spec in analytics["slots"].items()}
        dashboard = replay_dashboard(analytics["dashboard"], inputs, context) if analytics["dashboard"] else None
        live_analytics = (slots, dashboard)

    draft = data.get("report_draft")
    if draft is not None:
        required = {"title", "author", "kind", "order", "selection"}
        require(isinstance(draft, dict) and required <= draft.keys() <= required | {"component_order", "removed_components", "unchecked_components"})
        for key in ("component_order", "removed_components", "unchecked_components"):
            entries = draft.get(key, [])
            require(isinstance(entries, list) and len(entries) <= 1000 and all(digest(item) for item in entries)
                    and len(set(entries)) == len(entries))
        require(draft["kind"] in REPORT_TYPES and all(isinstance(draft[key], str) and len(draft[key]) <= limit
                for key, limit in (("title", 160), ("author", 120))))
        require(isinstance(draft["order"], list) and len(draft["order"]) == len(SECTIONS)
                and set(draft["order"]) == set(SECTIONS) and isinstance(draft["selection"], list)
                and set(draft["selection"]) <= set(SECTIONS) and len(set(draft["selection"])) == len(draft["selection"]))
    settings = validate_preferences(data["display_preferences"]) if "display_preferences" in data else None
    benchmarks = validate_history(data["benchmarks"], source.identity, columns, len(review.history),
                                  len(versions.raw.source_row_ids) if versions else len(raw),
                                  original_events=len(versions.original_review.history) if versions else 0) if "benchmarks" in data else None
    digests = tuple(ref.identity[2] for ref, _ in loaded)
    derived_tables = validate_derived_history(data.get("derived_tables", {}), digests)
    relationship_layout = validate_layout(data.get("relationship_layout", {}), digests)
    return {"name": name, "working_copy": working_copy, "automation": data.get("automation"),
            "derived_tables": derived_tables, "relationship_layout": relationship_layout,
            "display_preferences": settings, "benchmarks": benchmarks,
            "calculations": calculations, "references": tuple(loaded), "relationships": tuple(relationships), "dismissed_relationships": tuple(map(tuple, dismissed)),
            "analytics": analytics,
            "live_analytics": live_analytics, "report_draft": draft}


def save_workspace(workspace):
    reference_size = sum(ref.size_bytes if isinstance(ref, DiskSource) else len(ref.content)
                         for ref, _ in workspace.references)
    require(reference_size * 4 // 3 < MAX_FILE_BYTES,
            "Connected references exceed the legacy archive capacity. Use a disk-backed primary workspace.")
    clean, _ = workspace.review.materialize(workspace.raw)
    versions = workspace.versions
    if versions is None:
        versions = DatasetVersions.initialize(ProtectedRawSource.capture(workspace.source, workspace.raw),
                                              working_copy=workspace.working_copy)
    original_review = versions.original_review
    if not workspace.working_copy and original_review.history:
        clean = original_review.materialize(versions.raw.frame())[0]
    payload = {
        "source": source_data(workspace.source),
        "cleaned": table_data(clean),
        "dataset_versions": version_data(workspace, versions, clean),
        "history": [asdict(batch) for batch in workspace.review.history],
        **({"cleaning_policy": workspace.review.policy} if workspace.review.policy else {}),
        "mapping": workspace.mapping,
        "reports": [{
            **asdict(replace(report, files=())),
            "files": [{"name": file.name, "mime": file.mime, "content": encode_bytes(content),
                       "sha256": sha256(content).hexdigest()}
                      for file in report.files for content in (file.content,)],
        } for report in workspace.reports.values()],
        "page": workspace.page, "preferences": workspace.preferences, "question": workspace.question,
        **({"objective": workspace.objective} if workspace.objective is not None else {}),
        **({"objective_generated": True} if workspace.objective_generated else {}),
        **({"saved_reports": [asdict(report) for report in workspace.saved_reports]} if workspace.saved_reports else {}),
    }
    if original_review.history or original_review.policy or workspace.version_mappings:
        payload["version_edits"] = {
            "original_history": [asdict(batch) for batch in original_review.history],
            "original_policy": original_review.policy, "fork_sequence": versions.fork_sequence,
            "mappings": workspace.version_mappings or {},
        }
    extras = {
        "name": workspace.name, "working_copy": False if not workspace.working_copy else None,
        "automation": workspace.automation, "calculations": workspace.calculations or None,
        "analytics": workspace.analytics, "references": [source_data(source) for source, _ in workspace.references] or None,
        "report_draft": workspace.report_draft, "display_preferences": workspace.display_preferences,
        "relationships": workspace.relationships or None,
        "dismissed_relationships": workspace.dismissed_relationships or None,
        "derived_tables": workspace.derived_tables or None,
        "relationship_layout": workspace.relationship_layout or None,
        "benchmarks": workspace.benchmarks,
    }
    if any(value is not None for value in extras.values()):
        payload["workspace_management"] = {key: value for key, value in extras.items() if value is not None}
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    data = b"\n".join((MAGIC, VERSION, sha256(body).hexdigest().encode("ascii"), body))
    require(len(data) <= MAX_FILE_BYTES, f"Workspace files must be at most {MAX_FILE_MIB} MiB.")
    return data


def restore_workspace(data):
    require(len(data) <= MAX_FILE_BYTES, f"Workspace files must be at most {MAX_FILE_MIB} MiB.")
    try:
        magic, version, checksum, body = data.split(b"\n", 3)
        require(magic == MAGIC, "Choose a MetricVerity workspace file.")
        require(version in (LEGACY_VERSION, VERSION), "This workspace format version is unsupported.")
        require(sha256(body).hexdigest().encode("ascii") == checksum, "The workspace file failed its integrity check.")
        payload = load_json(body)
        required = {
            "source", "cleaned", "history", "mapping", "reports", "page", "preferences", "question",
        }
        if version == VERSION:
            required.add("dataset_versions")
        if version == VERSION and isinstance(payload, dict) and "version_edits" in payload:
            required.add("version_edits")
        require(isinstance(payload, dict) and payload.keys() -
                {"cleaning_policy", "objective", "objective_generated", "saved_reports", "workspace_management"} == required)
        source = source_from(payload["source"])
        raw = source.read()
        protected = ProtectedRawSource.capture(source, raw)
        edits = payload.get("version_edits", {"original_history": [], "original_policy": {}, "fork_sequence": 0, "mappings": {}})
        require(isinstance(edits, dict) and edits.keys() == {"original_history", "original_policy", "fork_sequence", "mappings"})
        require(isinstance(edits["original_history"], list) and isinstance(payload["history"], list) and
                len(edits["original_history"]) + len(payload["history"]) <= MAX_RECORDS,
                "Workspace review history exceeds its limit.")
        budget = replay_budget()
        original_review = review_from(edits["original_history"], raw, source.identity, budget=budget)
        original_review.policy = validate_policy(edits["original_policy"], raw.columns)
        fork_sequence = edits["fork_sequence"]
        require(type(fork_sequence) is int and 0 <= fork_sequence <= len(original_review.history))
        working_copy = payload.get("workspace_management", {}).get("working_copy", True)
        require(working_copy or not fork_sequence)
        inherited = Review(history=original_review.history[:fork_sequence])
        base = inherited.source_view(raw)[0] if fork_sequence else raw
        original = original_review.materialize(raw)[0] if original_review.history else raw
        local = Review(dataset=repr(source.identity))
        review = WorkingReview(protected, inherited, local) if working_copy else local
        review_from(payload["history"], base, source.identity, review=review, budget=budget)
        review.policy = validate_policy(payload.get("cleaning_policy", {}), base.columns)
        clean = review.materialize(base)[0] if working_copy else original
        saved_clean = payload["cleaned"]
        require(isinstance(saved_clean, dict) and isinstance(saved_clean.get("source_rows"), list) and
                all(type(row) is int for row in saved_clean["source_rows"]) and table_data(clean) == saved_clean,
                "Cleaned records do not match the source and review history.")
        mapping = payload["mapping"]
        if mapping is not None:
            scope = payload["preferences"].get("mapping-version")
            columns = original.columns if scope == "Original" else clean.columns
            if scope is None and original_review.history and payload["preferences"].get("active-version", "Original") == "Original":
                columns = original.columns
            mapping_from(mapping, columns)
        page = payload["page"]
        text(page)
        if page not in WORKSPACES:
            page = ALIASES.get(page, page)
        require(page in WORKSPACES)
        objective = payload.get("objective")
        text(objective, optional=True)
        require(objective is None or len(objective) <= QUESTION_LIMIT)
        generated = payload.get("objective_generated", False)
        require(type(generated) is bool and (not generated or bool(objective and objective.strip())))
        preferences = preferences_from(payload["preferences"])
        question = payload["question"]
        text(question, optional=True)
        require(isinstance(payload["reports"], list))
        reports = {}
        remaining = MAX_FILE_BYTES
        dataset = DatasetRevision.from_state({"active_dataset": source.identity}, review, mapping or {})
        for item in payload["reports"]:
            report, remaining = report_from(item, dataset, remaining)
            require(report.key not in reports)
            reports[report.key] = report
        saved_reports = configurations_from(payload.get("saved_reports", []), reports)
        mappings = edits["mappings"]
        require(isinstance(mappings, dict) and mappings.keys() <= ({"Original", "Cleaned"} - {preferences.get("active-version", "Original")} if working_copy else set()))
        for role, bindings in mappings.items():
            mapping_from(bindings, original.columns if role == "Original" else clean.columns)
        workspace = Workspace(source, raw, review, mapping, reports, page, preferences, question, objective, generated,
                              saved_reports, working_copy=working_copy, version_mappings=mappings or None)
        if version == LEGACY_VERSION:
            versions = DatasetVersions.initialize(protected, working_copy=working_copy, migrated_from_v1=True)
            version_data(workspace, versions, clean)
        else:
            versions = versions_from(payload["dataset_versions"], workspace, clean, protected, original_review, fork_sequence)
        extra = workspace_extras(payload.get("workspace_management", {}), source, original, clean,
                                 review, mapping, preferences, reports, versions=versions)
        workspace = replace(workspace, **extra)
        return replace(workspace, versions=versions, review=review)
    except WorkspaceError:
        raise
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, ArithmeticError) as error:
        raise WorkspaceError("Workspace content could not be read. Choose a valid MetricVerity workspace file.") from error
