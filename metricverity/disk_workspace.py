"""Portable disk workspace archives with streamed source and revision records."""

from contextlib import ExitStack
from dataclasses import asdict, replace
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4
import zipfile
from zipfile import ZipFile, ZIP_STORED

from metricverity.relationship_layout import validate_layout
from metricverity.derived_tables import validate_history as validate_derived_history
from metricverity.cleaning_rules import validate_policy
from metricverity.disk_evidence import MAX_REPORTS
from metricverity.report_configuration import configurations_from
from metricverity.disk_transform import bound_transforms
from metricverity.dataset_state import DatasetVersions, DiskSource, VersionIdentity
from metricverity.preferences import validate_preferences
from metricverity.relationship_analysis import relationship_links, validate_relationship
from metricverity.staged_dataset import open_staged_dataset
from metricverity.workspace import WorkspaceError

EXTENSION = "mvdisk"
BLOCK = 1024**2
META_LIMIT = BLOCK
# Bounded record metadata. Dataset and ledger sizes are governed by disk capacity.
LINE_LIMIT = 64 * BLOCK
TABLES = {
    "version_heads": "role head",
    "version_revisions": "id role parent action note created",
    "version_rows": "role source_id payload excluded",
    "version_events": "revision source_id before after before_excluded after_excluded",
    "version_transforms": "revision definition",
    "version_redo": "role revision",
    "version_navigation": "id role previous current action created",
    "review_decisions": "revision row col kind issue status result",
}
MEMBERS = {"manifest.json", "source", "ledger.ndjson"}
REFERENCE_MEMBERS = {f"reference-{index}" for index in range(8)}
INTEGER_FIELDS = {"id", "head", "parent", "revision", "row", "source_id", "excluded", "before_excluded",
                  "after_excluded", "previous", "current"}


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def require(condition, message="The portable disk workspace contains invalid data."):
    if not condition:
        raise WorkspaceError(message)


def _stream(source, target):
    digest = sha256()
    while block := source.read(BLOCK):
        digest.update(block)
        target.write(block)
    return digest.hexdigest()


def _version(identity):
    if identity is None:
        return None
    return {**asdict(identity), "initialized_at": identity.initialized_at.isoformat()}


def write_archive(path, source, versions, settings, name, *, include_reports=True):
    """Write a consistent snapshot to a private caller-owned destination."""
    references = tuple(source.owner.references.values())
    reports = source.owner.evidence.receipts if include_reports else {}
    payload_size = source.size_bytes + sum(ref.size_bytes for ref in references) + sum(report.size for report in reports.values())
    require(shutil.disk_usage(path.parent).free > 2 * payload_size,
            "There is insufficient disk space to save this workspace.")
    store = source.owner.versions
    with ZipFile(path, "w", compression=ZIP_STORED) as archive, store.transaction() as db:
        with source.source_path.open("rb") as original, archive.open("source", "w", force_zip64=True) as out:
            original_hash = _stream(original, out)
        require(original_hash == source.identity[2], "The original source failed its integrity check.")
        digest = sha256()
        with archive.open("ledger.ndjson", "w", force_zip64=True) as out:
            for table, names in TABLES.items():
                for row in db.execute(f"SELECT {','.join(names.split())} FROM {table}"):
                    line = encode([table, row]) + b"\n"
                    require(len(line) < LINE_LIMIT, "One revision record exceeds the archive record capacity.")
                    out.write(line)
                    digest.update(line)
        for index, reference in enumerate(references):
            with reference.source_path.open("rb") as original, archive.open(f"reference-{index}", "w", force_zip64=True) as out:
                require(_stream(original, out) == reference.identity[2], "A reference failed its integrity check.")
        for key, receipt in reports.items():
            with source.owner.evidence.path(key).open("rb") as evidence, archive.open(f"report-{key}", "w", force_zip64=True) as out:
                require(_stream(evidence, out) == receipt.sha256, "A saved report failed its evidence integrity check.")
        manifest = encode({"format": 1,
                           **({"reports": {key: asdict(receipt) for key, receipt in reports.items()}} if reports else {}),

                           **({"references": [ref.identity for ref in references]} if references else {}),
                           "name": name, "identity": source.identity,
                           "original": _version(versions.original), "working": _version(versions.working),
                           "ledger_sha256": digest.hexdigest(), "settings": settings})
        require(len(manifest) <= META_LIMIT, "Workspace settings exceed the metadata limit.")
        archive.writestr("manifest.json", manifest)


def manifest_from(archive):
    entries = archive.infolist()
    names = {entry.filename for entry in entries}
    report_members = {name for name in names if re.fullmatch(r"report-[0-9a-f]{64}", name)}
    require(len(entries) == len(names) and MEMBERS <= names <= MEMBERS | REFERENCE_MEMBERS | report_members,
            "The archive contains missing, duplicate or unexpected entries.")
    require(all(entry.compress_type == ZIP_STORED and entry.file_size == entry.compress_size and
                not entry.flag_bits & 1 and not entry.is_dir() for entry in entries),
            "The archive must contain uncompressed, unencrypted workspace entries.")
    require(archive.getinfo("manifest.json").file_size <= META_LIMIT)
    manifest = json.loads(archive.read("manifest.json"))
    require(isinstance(manifest, dict) and manifest.get("format") == 1)
    refs = manifest.get("references", [])
    require(isinstance(refs, list) and len(refs) <= 8
            and names - MEMBERS - report_members == {f"reference-{index}" for index in range(len(refs))})
    reports = manifest.get("reports", {})
    require(isinstance(reports, dict) and len(reports) <= MAX_REPORTS
            and report_members == {f"report-{key}" for key in reports})
    return manifest


def open_archive(path):
    """Bound central directory parsing before the standard ZIP reader indexes entries."""
    with path.open("rb") as source:
        # CPython's bounded end-record parser also handles ZIP64 offsets.
        end = zipfile._EndRecData(source)
    require(end is not None and end[zipfile._ECD_DISK_NUMBER] == 0 and end[zipfile._ECD_DISK_START] == 0
            and len(MEMBERS) <= end[zipfile._ECD_ENTRIES_TOTAL] <= len(MEMBERS) + len(REFERENCE_MEMBERS) + MAX_REPORTS
            and end[zipfile._ECD_SIZE] <= META_LIMIT,
            "The archive contains missing, duplicate or unexpected entries.")
    return ZipFile(path)


def _lineage(db, manifest):
    check = [
        "SELECT 1 FROM version_heads WHERE role NOT IN ('Original','Cleaned') "
        "OR (head<>0 AND NOT EXISTS(SELECT 1 FROM version_revisions r WHERE r.id=head AND r.role=version_heads.role))",
        "SELECT 1 FROM version_revisions r WHERE role NOT IN ('Original','Cleaned') OR id<1 OR parent<0 OR parent>=id "
        "OR (parent<>0 AND NOT EXISTS(SELECT 1 FROM version_revisions p WHERE p.id=r.parent AND p.role=r.role))",
        "SELECT 1 FROM version_events e WHERE NOT EXISTS(SELECT 1 FROM version_revisions WHERE id=e.revision) "
        "OR NOT EXISTS(SELECT 1 FROM records r WHERE r.source_id=e.source_id)",
        "SELECT 1 FROM version_rows v WHERE NOT EXISTS(SELECT 1 FROM version_heads WHERE role=v.role) "
        "OR NOT EXISTS(SELECT 1 FROM records r WHERE r.source_id=v.source_id)",
        "SELECT 1 FROM review_decisions d WHERE NOT EXISTS(SELECT 1 FROM version_revisions WHERE id=d.revision) "
        "OR NOT EXISTS(SELECT 1 FROM records WHERE source_id=d.row)",
        "SELECT 1 FROM version_redo d WHERE NOT EXISTS(SELECT 1 FROM version_revisions r WHERE r.id=d.revision AND r.role=d.role)",
        "SELECT 1 FROM version_revisions r WHERE NOT EXISTS(SELECT 1 FROM version_heads h WHERE r.role=h.role)",
    ]
    for query in check:
        require(db.execute(query + " LIMIT 1").fetchone() is None, "The workspace revision lineage is invalid.")
    require(db.execute("""SELECT 1 FROM version_transforms t LEFT JOIN version_revisions r ON r.id=t.revision
                       WHERE r.id IS NULL OR r.action<>'Apply calculated column' LIMIT 1""").fetchone() is None)
    require(db.execute("""SELECT 1 FROM version_revisions r LEFT JOIN version_transforms t ON t.revision=r.id
                       WHERE r.action='Apply calculated column' AND t.revision IS NULL LIMIT 1""").fetchone() is None)
    roles = {row[0] for row in db.execute("SELECT role FROM version_heads")}
    working = manifest["working"]
    require(roles == ({"Original", "Cleaned"} if working else {"Original"}))
    forks = db.execute("SELECT role,previous,current FROM version_navigation WHERE action='Fork' LIMIT 2").fetchall()
    require(forks == ([("Cleaned", int(working["parent_revision"]), 0)] if working else []))
    if working:
        require(working["parent_version_id"] == manifest["original"]["version_id"])
        fork = int(working["parent_revision"])
        require(fork == 0 or db.execute("SELECT 1 FROM version_revisions WHERE id=? AND role='Original'", (fork,)).fetchone())
    # Compare the restored sparse projection with the latest events along each active lineage.
    for role in roles:
        head = db.execute("SELECT head FROM version_heads WHERE role=?", (role,)).fetchone()[0]
        inherited = int(working["parent_revision"]) if role == "Cleaned" else 0
        mismatch = db.execute("""WITH RECURSIVE chain(id) AS (
            SELECT ? UNION SELECT ? UNION SELECT r.parent FROM version_revisions r JOIN chain ON r.id=chain.id
        ), events AS (
            SELECT e.*,row_number() OVER(PARTITION BY source_id ORDER BY revision DESC) AS n
            FROM version_events e JOIN chain ON e.revision=chain.id
        ), touched AS (
            SELECT source_id FROM events UNION SELECT source_id FROM version_rows WHERE role=?
        )
        SELECT 1 FROM touched t JOIN records b USING(source_id)
        LEFT JOIN events e ON e.source_id=t.source_id AND e.n=1
        LEFT JOIN version_rows v ON v.source_id=t.source_id AND v.role=?
        WHERE coalesce(v.payload,b.payload)<>coalesce(e.after,b.payload)
        OR coalesce(v.excluded,0)<>coalesce(e.after_excluded,0) LIMIT 1""", (head, inherited, role, role)).fetchone()
        require(mismatch is None, "The saved rows do not match the active revision history.")


def _ledger(archive, owner, manifest):
    store = owner.versions
    digest = sha256()
    total_columns = len(store.headers)
    payloads = {"version_rows": (2,), "version_events": (2, 3)}
    with archive.open("ledger.ndjson") as stream, store.transaction() as db:
        db.execute("DELETE FROM version_heads")
        while line := stream.readline(LINE_LIMIT):
            require(len(line) < LINE_LIMIT and line.endswith(b"\n"))
            digest.update(line)
            table, row = json.loads(line)
            require(isinstance(table, str) and table in TABLES and isinstance(row, list))
            fields = TABLES[table].split()
            require(len(fields) == len(row) and all(
                type(item) is int if field in INTEGER_FIELDS else
                item is None or isinstance(item, str) if field == "result" else
                isinstance(item, str)
                for field, item in zip(fields, row, strict=True)
            ))
            for index in payloads.get(table, ()):
                values = json.loads(row[index])
                require(isinstance(values, list) and len(values) == total_columns and
                        all(isinstance(value, str) and "\x00" not in value for value in values))
            if table in payloads:
                flags = row[-2:] if table == "version_events" else row[-1:]
                require(all(type(value) is int and value in (0, 1) for value in flags))
            if table == "review_decisions":
                issue = json.loads(row[4])
                require(isinstance(issue, dict) and issue.keys() == {"row", "column", "kind", "value", "proposed", "peer", "safe", "detail"}
                        and issue["row"] == row[1] and (issue["column"] or "") == row[2] and issue["kind"] == row[3]
                        and isinstance(issue["value"], str) and isinstance(issue["detail"], str)
                        and (issue["proposed"] is None or isinstance(issue["proposed"], str))
                        and (issue["peer"] is None or type(issue["peer"]) is int)
                        and type(issue["safe"]) is bool and row[5] in ("Approved", "Rejected", "Manually Corrected")
                        and (row[6] is None or isinstance(row[6], str)))
            db.execute(f"INSERT INTO {table} VALUES ({','.join('?' for _ in fields)})", row)
        require(digest.hexdigest() == manifest["ledger_sha256"], "The revision ledger failed its integrity check.")
        _lineage(db, manifest)
        fork = int(manifest["working"]["parent_revision"]) if manifest["working"] else 0
        fork_columns, _ = bound_transforms(db, store.headers, fork, 0)
        known = {"Original": set(store.headers), "Cleaned": set(fork_columns)}
        for revision, role in db.execute("SELECT revision,role FROM version_transforms JOIN version_revisions ON revision=id"):
            columns, _ = bound_transforms(db, store.headers, revision, fork if role == "Cleaned" else 0)
            known[role].update(columns)
        for role, bindings in manifest["settings"]["mappings"].items():
            require(set(bindings.values()) <= known[role])


def _restore_references(archive, owner, versions, manifest, settings):
    for index, identity in enumerate(manifest.get("references", [])):
        require(isinstance(identity, list) and len(identity) == 4)
        location, name, digest, selection = identity
        require(isinstance(location, list) and len(location) == 2 and location[0] == "Upload File"
                and isinstance(name, str) and 1 <= len(name) <= 255 and name.lower().endswith((".csv", ".tsv", ".xlsx", ".json", ".jsonl", ".ndjson"))
                and all(c.isprintable() and c not in "/\\" for c in name)
                and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
                and (isinstance(selection, str) and 0 < len(selection) <= 4096
                     if name.lower().endswith((".xlsx", ".json", ".jsonl", ".ndjson")) else selection is None)
                and digest not in owner.references)
        identity = (("Upload File", uuid4().hex), name, digest, selection)
        member = f"reference-{index}"
        size = archive.getinfo(member).file_size
        with ExitStack() as resources:
            folder = Path(resources.enter_context(TemporaryDirectory(prefix="metricverity-reference-")))
            require(size > 0 and shutil.disk_usage(folder).free > size * 2,
                    "There is insufficient temporary disk space to restore a reference.")
            path = folder / "source"
            with archive.open(member) as stream, path.open("xb") as out:
                require(_stream(stream, out) == digest, "A reference failed its integrity check.")
            with path.open("rb") as stream:
                stage = resources.enter_context(open_staged_dataset(stream, identity, scalable=True))
            stage.enable_versions()
            with stage.reader(include_profile=False) as reader:
                schema = tuple((column, "str", "") for column in reader.info.columns)
            owner.adopt_reference(DiskSource(identity, stage, path, size, schema), resources, lambda _: None)

    links = settings.get("relationships", {})
    require(isinstance(links, dict) and links.keys() <= owner.references.keys())
    version_roles = {versions.original.version_id: "Original"}
    if versions.working is not None:
        version_roles[versions.working.version_id] = "Cleaned"
    for key, value in links.items():
        require(isinstance(value, list) and 0 < len(value) <= 512)
        restored = []
        for link in relationship_links(value):
            require(isinstance(link, list) and len(link) == 4)
            left, right, cardinality, pin = link
            require(isinstance(left, str) and isinstance(right, str) and cardinality in ("1:1", "1:*", "*:1", "*:*")
                    and isinstance(pin, list) and len(pin) == 2 and isinstance(pin[0], str)
                    and pin[0] in version_roles and isinstance(pin[1], str) and re.fullmatch(r"[0-9]{1,18}", pin[1]))
            require(right in {column for column, *_ in owner.references[key].schema})
            with (owner.reader(version_roles[pin[0]], revision=int(pin[1]), include_profile=False) as reader,
                  owner.references[key].owner.reader(revision=0, include_profile=False) as reference):
                require(left in reader.info.columns)
                evidence = validate_relationship(
                    (record.values[0] for record in reader.iter_records(columns=(left,))),
                    (record.values[0] for record in reference.iter_records(columns=(right,))),
                )
                require(evidence.cardinality == cardinality, "The saved relationship does not match the source records.")
            entry = (left, right, cardinality, tuple(pin))
            require(entry not in restored)
            restored.append(entry)
        links[key] = restored[0] if isinstance(value[0], str) else tuple(restored)

    dismissed = settings.get("dismissed_relationships", {})
    require(isinstance(dismissed, dict) and dismissed.keys() <= owner.references.keys())
    for key, pairs in dismissed.items():
        fields = {column for column, *_ in owner.references[key].schema}
        require(isinstance(pairs, list) and len(pairs) <= 512 and all(
            isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], str)
            and 0 < len(pair[0]) <= 4096 and isinstance(pair[1], str) and pair[1] in fields
            for pair in pairs
        ))


def read_archive(path, stack: ExitStack):
    """Validate into new private resources. The caller publishes only after success."""
    with open_archive(path) as archive:
        manifest = manifest_from(archive)
        location, name, digest, sheet = manifest["identity"]
        require(isinstance(location, list) and len(location) == 2 and location[0] in ("Upload File", "Database Connection", "API Connection"))
        require(isinstance(name, str) and 1 <= len(name) <= 255 and name.lower().endswith((".csv", ".tsv", ".xlsx", ".json", ".jsonl", ".ndjson", ".pdf", ".mvdb"))
                and all(c.isprintable() and c not in "/\\" for c in name))
        require((isinstance(sheet, str) and 1 <= len(sheet) <= 4096 if name.lower().endswith((".xlsx", ".json", ".jsonl", ".ndjson", ".pdf")) else sheet is None)
                and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest))
        require(name.lower().endswith(".mvdb") == (location[0] == "Database Connection"))
        identity = ((location[0], uuid4().hex), name, digest, sheet)
        directory = Path(stack.enter_context(TemporaryDirectory(prefix="metricverity-restore-")))
        size = archive.getinfo("source").file_size
        require(size > 0 and shutil.disk_usage(directory).free > 2 * (size + archive.getinfo("ledger.ndjson").file_size),
                "There is insufficient temporary disk space to restore this workspace.")
        source_path = directory / "source"
        with archive.open("source") as source, source_path.open("xb") as out:
            require(_stream(source, out) == digest, "The original source failed its integrity check.")
        with source_path.open("rb") as source_file:
            owner = stack.enter_context(open_staged_dataset(source_file, identity, scalable=True))
        with owner.reader() as reader:
            columns = reader.info.columns
            schema = tuple((col, "str", field.expected) for col, field in reader.profile()["schema"].items())
        source = DiskSource(identity, owner, source_path, size, schema)
        versions = DatasetVersions.initialize(source)
        def version(data, role):
            require(data["role"] == role and isinstance(data["version_id"], str) and
                    re.fullmatch(r"[0-9a-f]{32}", data["version_id"]))
            timestamp = datetime.fromisoformat(data["initialized_at"])
            require(timestamp.tzinfo is not None)
            return VersionIdentity(**{**data, "initialized_at": timestamp})
        original = version(manifest["original"], "Original")
        working = version(manifest["working"], "Cleaned") if manifest["working"] else None
        require(working is None or (working.version_id != original.version_id and
                                    re.fullmatch(r"[0-9]{1,18}", working.parent_revision or "")))
        versions = replace(versions, original=original, working=working)
        settings = manifest["settings"]
        require(settings["role"] in (("Original", "Cleaned") if working else ("Original",)))
        settings["display"] = validate_preferences(settings["display"])
        require(isinstance(settings["mappings"], dict) and isinstance(settings["policies"], dict))
        for role, bindings in settings["mappings"].items():
            require(role in ("Original", "Cleaned") and isinstance(bindings, dict) and
                    all(isinstance(col, str) for col in bindings.values()))
        for role, policy in settings["policies"].items():
            require(role in ("Original", "Cleaned"))
            validate_policy(policy, columns)
        owner.enable_versions()
        _ledger(archive, owner, manifest)
        _restore_references(archive, owner, versions, manifest, settings)
        validate_derived_history(settings.get("derived_tables", {}), owner.references)
        validate_layout(settings.get("relationship_layout", {}), owner.references)
        roles = {"Original": versions.original}
        if versions.working:
            roles["Cleaned"] = versions.working
        if "benchmarks" in settings:
            from metricverity.benchmarks import validate_history

            with owner.reader("Original", revision=0, include_profile=False) as reader:
                source_records = reader.info.source_records
            runs = validate_history(settings["benchmarks"], identity, roles, 0, source_records, disk=True)
            with owner.versions.transaction() as db:
                for row in runs:
                    owner.versions.select_revision(db, row["version"], row["revision"])
                    require(row["records"] <= source_records, "Invalid benchmark record coverage.")
            settings["benchmarks"] = runs
        for key, receipt in manifest.get("reports", {}).items():
            require(isinstance(receipt, dict) and isinstance(receipt.get("role"), str)
                    and receipt["role"] in roles and receipt.get("version_id") == roles[receipt["role"]].version_id
                    and type(receipt.get("revision")) is int and receipt["revision"] >= 0
                    and isinstance(receipt.get("title"), str) and 0 < len(receipt["title"]) <= 4096
                    and isinstance(receipt.get("section"), str) and 0 < len(receipt["section"]) <= 128
                    and isinstance(receipt.get("calculation"), dict) and isinstance(receipt.get("scope"), dict))
            with owner.reader(receipt["role"], revision=receipt["revision"], include_profile=False):
                pass
            secondary = receipt["scope"].get("working_revision")
            if secondary is not None:
                require(versions.working is not None and type(secondary) is int and secondary >= 0
                        and receipt["scope"].get("working_version_id") == versions.working.version_id)
                with owner.reader("Cleaned", revision=secondary, include_profile=False):
                    pass
            with archive.open(f"report-{key}") as evidence:
                owner.evidence.restore(key, receipt, evidence)
        if "business_report_configurations" in settings:
            settings["business_report_configurations"] = configurations_from(
                settings["business_report_configurations"], owner.evidence.receipts)
        if "report_draft" in settings:
            from metricverity.report_configuration import validate_selection_draft
            validate_selection_draft(settings["report_draft"], owner.evidence.receipts)
        if "automation" in settings:
            from metricverity.automation_config import dataset_key, restore_automation
            automation = settings["automation"]
            restore_automation(automation, (tuple(location), name, digest, sheet), roles,
                               owner.evidence.receipts, {role: columns for role in roles})
            rebound = dataset_key(source.identity)
            for config in automation["configs"]:
                config["dataset"] = rebound
            for run in automation["runs"]:
                run["dataset"] = rebound
                if "configuration" in run:
                    run["configuration"]["dataset"] = rebound
        return source, versions, settings
