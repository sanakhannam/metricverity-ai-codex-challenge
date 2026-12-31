"""Dataset-owned analytical report receipts and streamed evidence files."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from shutil import copyfileobj, disk_usage
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile, ZIP_STORED

from metricverity.analytics import revision_scan


MAX_REPORTS = 512
BLOCK = 1024**2


@dataclass(frozen=True)
class EvidenceReceipt:
    title: str
    section: str
    role: str
    revision: int
    version_id: str
    calculation: dict
    scope: dict
    sha256: str
    size: int


def _report_key(metadata):
    return sha256(json.dumps(metadata, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class EvidenceStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.receipts = {}
        self.last_saved_key = None

    def path(self, key):
        return self.directory / key

    def remaining(self):
        budget = disk_usage(self.directory.parent).free // 3
        configured = os.environ.get("METRICVERITY_EVIDENCE_BYTES")
        if configured is not None:
            if not re.fullmatch(r"[0-9]{1,15}", configured) or not int(configured):
                raise ValueError("Set METRICVERITY_EVIDENCE_BYTES to a positive whole number.")
            budget = min(budget, int(configured) - sum(item.size for item in self.receipts.values()))
        return budget

    def save(self, source, *, title, section, role, revision, version_id, recipe, conditions, kind=None, presentation=None):
        calculation = asdict(recipe)
        scope = {"conditions": [asdict(item) for item in conditions], "visualization": kind}
        if presentation is not None:
            scope["presentation"] = presentation
        def generate(output):
            with source.owner.reader(role, revision=int(revision), include_profile=False) as reader:
                revision_scan(reader, recipe, conditions).write_evidence(output, recipe, visualization=kind)

        return self.save_stream(generate, title=title, section=section, role=role, revision=revision,
                                version_id=version_id, calculation=calculation, scope=scope)

    def save_stream(self, generate, *, title, section, role, revision, version_id, calculation, scope):
        metadata = (title, section, role, int(revision), version_id, calculation, scope)
        key = _report_key(metadata)
        if key in self.receipts:
            self.last_saved_key = key
            return key
        if len(self.receipts) >= MAX_REPORTS:
            raise ValueError("The workspace report manifest is full. Remove a report before adding another.")
        remaining = self.remaining()
        self.directory.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=self.directory) as folder:
            path = Path(folder) / "evidence"
            digest = sha256()
            size = 0
            with path.open("xb") as output:
                def write(text):
                    nonlocal size
                    data = text.encode("utf-8")
                    size += len(data)
                    if size > remaining:
                        raise ValueError("Available report evidence storage is insufficient. Existing reports were preserved.")
                    output.write(data)
                    digest.update(data)

                generate(SimpleNamespace(write=write))
            path.replace(self.path(key))
            self.receipts[key] = EvidenceReceipt(*metadata, digest.hexdigest(), size)
        self.last_saved_key = key
        return key

    def restore(self, key, data, stream):
        if not re.fullmatch(r"[0-9a-f]{64}", key) or key in self.receipts:
            raise ValueError("Invalid disk report identity.")
        receipt = EvidenceReceipt(**data)
        metadata = (receipt.title, receipt.section, receipt.role, receipt.revision, receipt.version_id,
                    receipt.calculation, receipt.scope)
        if _report_key(metadata) != key:
            raise ValueError("The report calculation or revision failed its metadata integrity check.")
        if (type(receipt.size) is not int or not 0 < receipt.size <= self.remaining()
                or not isinstance(receipt.sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", receipt.sha256)):
            raise ValueError("Invalid evidence receipt or insufficient storage.")
        self.directory.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=self.directory) as folder:
            path = Path(folder) / "evidence"
            digest = sha256()
            size = 0
            with path.open("xb") as out:
                while block := stream.read(BLOCK):
                    size += len(block)
                    if size > receipt.size:
                        raise ValueError("An evidence file exceeds its saved size.")
                    digest.update(block)
                    out.write(block)
            if size != receipt.size or digest.hexdigest() != receipt.sha256:
                raise ValueError("A saved report failed its evidence integrity check.")
            path.replace(self.path(key))
            self.receipts[key] = receipt

    def remove(self, key):
        self.path(key).unlink()
        del self.receipts[key]

    def pack(self, destination, source_sha256):
        if disk_usage(destination.parent).free // 2 <= sum(item.size for item in self.receipts.values()):
            raise ValueError("There is insufficient temporary space for the Evidence Pack.")
        with ZipFile(destination, "w", compression=ZIP_STORED) as archive:
            for key in self.receipts:
                name = f"reports/{key}.jsonl"
                with self.path(key).open("rb") as source, archive.open(name, "w", force_zip64=True) as out:
                    copyfileobj(source, out, BLOCK)
            archive.writestr("manifest.json", json.dumps({
                "source_sha256": source_sha256,
                "reports": {key: asdict(receipt) for key, receipt in self.receipts.items()},
            }, ensure_ascii=False))
