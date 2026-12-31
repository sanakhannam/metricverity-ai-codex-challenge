"""Snapshot and package verified exports for the active browser session."""

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from shutil import disk_usage
from tempfile import TemporaryDirectory, gettempdir
from zipfile import ZIP_DEFLATED, ZipFile

from metricverity.cleaning import inspect, validation_rules
from metricverity.exports import cleaned_csv
from metricverity.ingestion import WORKSHEET_ROW_DEFINITION
from metricverity.profiling import BUSINESS_COLUMNS, profile_columns


INSIGHTS_ORIGIN = "Business Insights & Root Cause"
INLINE_REPORT_BYTES = 1024 * 1024
JSON = "application/json"
CSV = "text/csv"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def json_bytes(value):
    def exact(item):
        if isinstance(item, Decimal):
            return str(item)
        raise TypeError(f"Unsupported report value: {type(item).__name__}")

    return json.dumps(value, ensure_ascii=False, indent=2, default=exact, allow_nan=False).encode("utf-8")


@dataclass(frozen=True)
class DatasetRevision:
    """Bind evidence to its source, effective Original or fork revision, and local review scope."""

    source: str
    filename: str
    digest: str
    worksheet: str | None
    review_timestamp: str | None
    review_number: int
    mappings: tuple
    active_batches: tuple
    source_locator_sha256: str | None = None
    original_revision: str | None = None
    fork_revision: str | None = None
    inactive_role: str | None = None
    inactive_mapping: tuple = ()

    @classmethod
    def from_state(cls, state, review, mapping):
        source, filename, digest, worksheet = state["active_dataset"]
        source_label = source[0] if isinstance(source, tuple) else source
        versions = state.get("dataset_versions")
        original = versions.effective_revision(versions.original_review) if versions and versions.original_review.history else None
        if versions and original == versions.baseline_revision:
            original = None
        inactive = None
        inactive_mapping = ()
        if versions and versions.working and "loaded-dataset" in state:
            inactive = "Cleaned" if state.get("active-version", "Original") == "Original" else "Original"
            inactive_mapping = tuple(sorted(state.get("version-mappings", {}).get(inactive, {}).items()))
        return cls(source_label, filename, digest, worksheet,
                   review.history[-1].timestamp if review and review.history else None,
                   len(review.history) if review else 0, tuple(sorted(mapping.items())),
                   tuple(batch.number for batch in review.active()) if review else (),
                   source[1] if source_label == "Import from URL" else None, original,
                   versions.working.parent_revision if versions and versions.working and
                   versions.working.parent_revision != versions.baseline_revision else None, inactive, inactive_mapping)

    def token(self, version, uses_mapping):
        return {
            **({"original_revision": self.original_revision} if self.original_revision and version != "Cleaned" else {}),
            **({"fork_revision": self.fork_revision} if self.fork_revision and version != "Original" else {}),
            "source_sha256": self.digest,
            "latest_review_event_utc": self.review_timestamp if version != "Original" else None,
            "review_number": self.review_number if version != "Original" else None,
            "active_review_batches": self.active_batches if version != "Original" else (),
            "confirmed_mappings": dict(self.inactive_mapping if version == self.inactive_role else self.mappings) if uses_mapping else {},
        }


@dataclass(frozen=True)
class ReportFile:
    name: str
    mime: str
    content: bytes

    @property
    def size(self):
        return len(self.content)

    def open(self):
        return BytesIO(self.content)


@dataclass(frozen=True)
class StoredReportFile:
    name: str
    mime: str
    path: Path
    size: int
    _owner: TemporaryDirectory

    def open(self):
        return self.path.open("rb")

    @property
    def content(self):
        """Compatibility for the bounded legacy workspace and report renderers."""
        return self.path.read_bytes()


@dataclass(frozen=True)
class ReportScope:
    calculation: str
    columns: tuple = ()
    bindings: tuple = ()
    formula: str = ""
    question: str = ""
    duplicate_policy: str = ""
    filters: dict | None = None
    limitations: tuple = ()


@dataclass(frozen=True)
class Report:
    key: str
    name: str
    origin: str
    version: str
    revision: dict
    dataset: dict
    scope: ReportScope
    files: tuple[ReportFile, ...]
    created_at: str
    uses_mapping: bool

    def is_current(self, dataset):
        token = dataset.token(self.version, self.uses_mapping)
        if self.origin != INSIGHTS_ORIGIN:
            token["confirmed_mappings"] = {role: column for role, column in token["confirmed_mappings"].items()
                                           if role in BUSINESS_COLUMNS or role in self.revision["confirmed_mappings"]}
        return self.revision == token

    def metadata(self, dataset):
        return {
            "name": self.name, "workspace": self.origin, "dataset": self.dataset,
            "version": self.version, "dataset_revision": self.revision,
            "created_at_utc": self.created_at, "calculation_scope": asdict(self.scope),
            "status": "Current" if self.is_current(dataset) else "Historical",
        }


def snapshot(name, origin, version, dataset, scope, files, *, uses_mapping=True):
    files = tuple(files)
    if not files or any(not file.size for file in files):
        raise ValueError("A report requires at least one nonempty file.")
    revision = dataset.token(version, uses_mapping)
    key = sha256(json_bytes([name, origin, version, revision, asdict(scope)])).hexdigest()
    return Report(key, name, origin, version, revision, {
        "name": dataset.filename, "source": dataset.source, "worksheet": dataset.worksheet,
        "sha256": dataset.digest, "source_locator_sha256": dataset.source_locator_sha256,
        "source_row_definition": (WORKSHEET_ROW_DEFINITION if dataset.worksheet is not None else
                                  "One-based input record number, excluding the header and blank lines."),
    }, scope, files, datetime.now(timezone.utc).isoformat(), uses_mapping)


def evidence_files(payload, rows, scope):
    """Export the same ledger in raw JSON and in the existing spreadsheet-safe CSV."""
    payload = {
        **payload,
        "calculation_scope": asdict(scope),
        "rows": [{"source_row": row, "fields": fields} for row, fields in rows.to_dict("index").items()],
    }
    return (ReportFile("result.json", JSON, json_bytes(payload)),
            ReportFile("source-rows.csv", CSV, cleaned_csv(rows)))


def profile_files(raw, mapping):
    quality = inspect(raw, validation_rules(raw, mapping), mapping)
    return (ReportFile("dataset-profile-and-quality.json", JSON, json_bytes({
        "record_count": len(raw), "column_count": len(raw.columns),
        "column_profile": profile_columns(raw).to_dict("records"),
        "duplicate_records": int(raw.duplicated().sum()),
        "trust_score_percent": quality.score, "trust_dimensions": {
            name: {"passing": counts[0], "applicable": counts[1]} for name, counts in quality.dimensions.items()
        },
        "findings": [{"source_row": finding.row, **asdict(finding)} for finding in quality.issues],
    })),)


def impact_scope(column, question=""):
    return ReportScope(
        "Revenue reconciliation across Original and Cleaned", (column,), (("Revenue", column),),
        "Net change = cleaned subtotal − original subtotal; percentage change = 100 × net change ÷ original subtotal",
        question, "Each retained record counts once. Approved exclusions affect Cleaned.",
        limitations=("Subtotals include usable amounts in source units. Missing and invalid inputs appear in the ledger.",
                     "A missing or zero original subtotal can make percentage change unavailable."),
    )


def impact_payload(result):
    return {name: getattr(result, name) for name in ("original", "cleaned", "difference", "percent_change")}


def store_report(collections, identity, report):
    return bool(store_reports(collections, identity, (report,)))


def store_reports(collections, identity, reports):
    group = collections.get(identity, {})
    pending = {report.key: report for report in reports if report.key not in group}
    if not pending:
        return 0
    new_bytes = sum(file.size for report in pending.values() for file in report.files
                    if isinstance(file, ReportFile) and file.size > INLINE_REPORT_BYTES)
    if new_bytes > disk_usage(gettempdir()).free // 3:
        raise ValueError("There is insufficient disk space for the report files.")
    configured = os.getenv("METRICVERITY_EVIDENCE_BYTES")
    if configured is not None:
        if not re.fullmatch(r"[0-9]{1,15}", configured) or not int(configured):
            raise ValueError("Set METRICVERITY_EVIDENCE_BYTES to a positive whole number.")
        used = sum(file.size for saved in collections.values() for item in saved.values() for file in item.files)
        if used + sum(file.size for report in pending.values() for file in report.files) > int(configured):
            raise ValueError("This browser session's report collection is full under the configured storage budget.")
    prepared = {}
    owners = []
    try:
        for key, report in pending.items():
            files = []
            for file in report.files:
                if isinstance(file, ReportFile) and file.size > INLINE_REPORT_BYTES:
                    owner = TemporaryDirectory(prefix="metricverity-collected-evidence-")
                    owners.append(owner)
                    path = Path(owner.name) / "evidence"
                    path.write_bytes(file.content)
                    files.append(StoredReportFile(file.name, file.mime, path, file.size, owner))
                else:
                    files.append(file)
            prepared[key] = replace(report, files=tuple(files))
    except OSError as error:
        for owner in owners:
            owner.cleanup()
        raise ValueError("The report files could not be stored. Existing reports were preserved.") from error
    collections.setdefault(identity, {}).update(prepared)
    return len(prepared)


def report_zip(reports, dataset, destination=None):
    if not reports:
        raise ValueError("Select at least one report.")
    manifest = {
        "manifest_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "known_limitations": [
            "JSON decimal results are strings at calculation-engine precision.",
            "CSV uses spreadsheet-safe escaping for potentially active fields. Excel data fields are stored as text.",
            "Historical snapshots preserve the captured results and revisions.",
        ],
        "reports": [],
    }
    output = BytesIO() if destination is None else destination
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for number, report in enumerate(reports, 1):
            files = []
            for file in report.files:
                path = f"report-{number:02d}/{file.name}"
                digest = sha256()
                with file.open() as source, archive.open(path, "w", force_zip64=True) as out:
                    while block := source.read(INLINE_REPORT_BYTES):
                        digest.update(block)
                        out.write(block)
                files.append({"path": path, "media_type": file.mime, "sha256": digest.hexdigest()})
            manifest["reports"].append({**report.metadata(dataset), "files": files})
        archive.writestr("manifest.json", json_bytes(manifest))
    return output.getvalue() if destination is None else None
