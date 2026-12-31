"""Private local storage for validated portable workspaces."""

from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import unicodedata
from uuid import uuid4

from metricverity.ingestion import MAX_COLUMNS
from metricverity.workspace import MAGIC, MAX_FILE_BYTES, VERSION, WorkspaceError, restore_workspace, save_workspace


DATA_DIR_ENV = "METRICVERITY_WORKSPACE_DATA_DIR"
ENABLE_ENV = "METRICVERITY_LOCAL_WORKSPACE_STORAGE"
DATABASE_NAME = "metricverity-workspaces.sqlite3"
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
MAX_CATALOG_ENTRIES = 128
DISK_RESERVE = 16 * 1024**2
BLOB_CHUNK = 1024**2


class WorkspaceStorageError(WorkspaceError):
    """An unavailable store, invalid saved snapshot, or unsafe storage operation."""


class WorkspaceConflict(WorkspaceStorageError):
    """The selected catalog revision is no longer current."""


@dataclass(frozen=True)
class StorageLimits:
    snapshot_bytes: int = MAX_FILE_BYTES
    total_bytes: int = 384 * 1024**2
    entries: int = 32

    def __post_init__(self):
        if (any(type(value) is not int or value <= 0 for value in
                (self.snapshot_bytes, self.total_bytes, self.entries))
                or self.snapshot_bytes > MAX_FILE_BYTES or self.entries > MAX_CATALOG_ENTRIES):
            raise WorkspaceStorageError("Configure valid workspace storage limits.")


@dataclass(frozen=True)
class SavedWorkspace:
    workspace_id: str
    name: str
    created_at: str
    saved_at: str
    format_version: int
    size_bytes: int
    sha256: str
    revision: int
    source_records: int
    source_columns: int
    working_copy: bool


_FIELDS = ("workspace_id, name, created_at, saved_at, format_version, size_bytes, sha256, revision, "
           "source_records, source_columns, working_copy")
_SELECT = f"SELECT {_FIELDS} FROM catalog"
_SCHEMA = (
    """CREATE TABLE catalog (
        workspace_id TEXT PRIMARY KEY NOT NULL,
        name TEXT NOT NULL, created_at TEXT NOT NULL, saved_at TEXT NOT NULL,
        format_version INTEGER NOT NULL CHECK(format_version = 2),
        size_bytes INTEGER NOT NULL CHECK(size_bytes > 0), sha256 TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision > 0),
        source_records INTEGER NOT NULL, source_columns INTEGER NOT NULL,
        working_copy INTEGER NOT NULL CHECK(working_copy IN (0, 1))
    ) STRICT""",
    "CREATE INDEX catalog_saved_order ON catalog(saved_at DESC, workspace_id)",
    """CREATE TABLE snapshots (
        workspace_id TEXT NOT NULL UNIQUE REFERENCES catalog(workspace_id) ON DELETE CASCADE,
        payload BLOB NOT NULL
    ) STRICT""",
)


def _default_root():
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/MetricVerity/workspaces"
    xdg = Path(os.environ.get("XDG_DATA_HOME", ""))
    base = xdg if xdg.is_absolute() else Path.home() / ".local/share"
    return base / "metricverity/workspaces"


def _display_name(value):
    if (not isinstance(value, str) or len(value) > 120
            or any(unicodedata.category(char).startswith("C") for char in value)):
        raise WorkspaceStorageError("Enter a workspace display name of 1 to 120 characters without control characters.")
    name = value.strip()
    if not 1 <= len(name) <= 120 or name in {".", ".."} or "/" in name or "\\" in name:
        raise WorkspaceStorageError("Enter a workspace display name of 1 to 120 characters without path separators.")
    return name


def _workspace_id(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{32}", value) is None:
        raise WorkspaceStorageError("The saved-workspace ID is invalid.")
    return value


def _timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _valid_timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.utcoffset() == timezone.utc.utcoffset(None) and parsed.isoformat(timespec="microseconds") == value
    except (TypeError, ValueError):
        return False


def _catalog_entry(row):
    try:
        entry = SavedWorkspace(*row[:-1], bool(row[-1]))
        _workspace_id(entry.workspace_id)
        if (_display_name(entry.name) != entry.name or not _valid_timestamp(entry.created_at)
                or not _valid_timestamp(entry.saved_at) or entry.format_version != int(VERSION)
                or not 1 <= entry.size_bytes <= MAX_FILE_BYTES or not re.fullmatch(r"[0-9a-f]{64}", entry.sha256)
                or entry.revision < 1 or not 1 <= entry.source_records <= entry.size_bytes
                or not 1 <= entry.source_columns <= MAX_COLUMNS
                or row[-1] not in (0, 1)):
            raise ValueError
    except (TypeError, ValueError) as error:
        raise WorkspaceStorageError("The saved-workspace catalog contains invalid metadata.") from error
    return entry


def _summary(workspace):
    return len(workspace.raw), len(workspace.raw.columns), workspace.working_copy


class WorkspaceStore:
    """Local single-user backend. The caller owns the active application session."""

    @classmethod
    def from_environment(cls, *, local_single_user=False, limits=None):
        if local_single_user is not True or os.environ.get(ENABLE_ENV) != "1":
            raise WorkspaceStorageError("Persistent workspace storage requires explicit local single-user configuration.")
        root = os.environ.get(DATA_DIR_ENV)
        return cls(Path(root) if root is not None else _default_root(), limits=limits)

    def __init__(self, root, *, limits=None):
        self.limits = limits if limits is not None else StorageLimits()
        if os.name != "posix":
            raise WorkspaceStorageError("Private local workspace storage currently requires POSIX permissions.")
        try:
            requested = Path(root).expanduser()
            if not requested.is_absolute() or ".." in requested.parts or requested.is_symlink():
                raise WorkspaceStorageError("Choose an absolute, dedicated workspace storage directory.")
            self.root = requested.resolve()
            if self.root.is_relative_to(REPOSITORY_ROOT) or any(
                ancestor.exists() and ancestor.samefile(REPOSITORY_ROOT) for ancestor in (self.root, *self.root.parents)
            ):
                raise WorkspaceStorageError("Choose workspace storage outside the project repository.")
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.database = self.root / DATABASE_NAME
            self._check_permissions(allow_missing=True)
            try:
                fd = os.open(self.database, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        except OSError as error:
            raise WorkspaceStorageError("The local workspace storage directory is unavailable.") from error

        with self._transaction(write=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0 and not db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
            ).fetchone():
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute("PRAGMA user_version = 1")
            elif version != 1:
                raise WorkspaceStorageError("The local workspace storage schema is unsupported.")

    def _check_permissions(self, *, allow_missing=False):
        directory = self.root.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                or stat.S_IMODE(directory.st_mode) != 0o700):
            raise WorkspaceStorageError("Workspace storage must use a private directory owned by the local user (0700).")
        for suffix in ("", "-journal", "-wal", "-shm"):
            try:
                file = self.database.with_name(DATABASE_NAME + suffix).lstat()
            except FileNotFoundError:
                if suffix or allow_missing:
                    continue
                raise
            if (not stat.S_ISREG(file.st_mode) or file.st_nlink != 1 or file.st_uid != os.getuid()
                    or stat.S_IMODE(file.st_mode) & 0o077):
                raise WorkspaceStorageError("Workspace database files must be private, locally owned regular files.")

    @contextmanager
    def _transaction(self, *, write=False):
        try:
            self._check_permissions()
            with closing(sqlite3.connect(self.database.as_uri() + "?mode=rw", uri=True, timeout=5)) as db, db:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("PRAGMA trusted_schema = OFF")
                db.execute("PRAGMA synchronous = FULL")
                if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                    raise WorkspaceStorageError("Workspace storage requires SQLite rollback-journal mode.")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        except sqlite3.Error as error:
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                message = "Workspace storage is busy. Try again."
            elif code == sqlite3.SQLITE_FULL:
                message = "Workspace storage has insufficient disk space."
            else:
                message = "The workspace storage transaction could not complete."
            raise WorkspaceStorageError(message) from error
        except OSError as error:
            raise WorkspaceStorageError("The local workspace storage files are unavailable.") from error

    def _entry(self, db, workspace_id):
        row = db.execute(_SELECT + " WHERE workspace_id = ?", (_workspace_id(workspace_id),)).fetchone()
        if row is None:
            raise WorkspaceStorageError("The saved workspace was not found.")
        return _catalog_entry(row)

    def _check_revision(self, entry, expected_revision):
        if type(expected_revision) is not int or expected_revision != entry.revision:
            raise WorkspaceConflict("The saved workspace changed. Refresh the catalog and try again.")

    def _check_capacity(self, db, size, previous):
        count, total = db.execute("SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM catalog").fetchone()
        old_size = previous.size_bytes if previous else 0
        if size > self.limits.snapshot_bytes:
            raise WorkspaceStorageError("The snapshot exceeds the individual saved-workspace limit.")
        if previous is None and count >= self.limits.entries:
            raise WorkspaceStorageError("The saved-workspace catalog is full.")
        if total - old_size + size > self.limits.total_bytes:
            raise WorkspaceStorageError("The saved-workspace storage quota would be exceeded.")
        # Reserve room for replacement pages, rollback journal and SQLite overhead.
        if shutil.disk_usage(self.root).free < 2 * size + old_size + DISK_RESERVE:
            raise WorkspaceStorageError("Insufficient disk space for the snapshot and its temporary write overhead.")

    def _write_snapshot(self, db, workspace_id, data):
        row_id, = db.execute(
            """INSERT INTO snapshots(workspace_id, payload) VALUES (?, zeroblob(?))
               ON CONFLICT(workspace_id) DO UPDATE SET payload = excluded.payload RETURNING rowid""",
            (workspace_id, len(data)),
        ).fetchone()
        with db.blobopen("snapshots", "payload", row_id) as blob:
            view = memoryview(data)
            for offset in range(0, len(view), BLOB_CHUNK):
                blob.write(view[offset:offset + BLOB_CHUNK])

    def _serialize(self, workspace):
        try:
            data = save_workspace(workspace)
        except (ValueError, TypeError, ArithmeticError, RecursionError) as error:
            raise WorkspaceStorageError("The workspace could not be serialized as a valid portable snapshot.") from error
        if len(data) > self.limits.snapshot_bytes:
            raise WorkspaceStorageError("The snapshot exceeds the individual saved-workspace limit.")
        return data

    def _publish(self, data, workspace, *, name=None, workspace_id=None, expected_revision=None):
        size, digest = len(data), sha256(data).hexdigest()
        summary = _summary(workspace)
        with self._transaction(write=True) as db:
            previous = self._entry(db, workspace_id) if workspace_id is not None else None
            if previous is not None:
                self._check_revision(previous, expected_revision)
            self._check_capacity(db, size, previous)
            now = _timestamp()
            if previous is None:
                workspace_id = uuid4().hex
                db.execute(f"INSERT INTO catalog ({_FIELDS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (workspace_id, name, now, now, int(VERSION), size, digest, 1, *summary))
            else:
                db.execute("""UPDATE catalog SET saved_at = ?, size_bytes = ?, sha256 = ?, revision = revision + 1,
                              source_records = ?, source_columns = ?, working_copy = ? WHERE workspace_id = ?""",
                           (now, size, digest, *summary, workspace_id))
            self._write_snapshot(db, workspace_id, data)
            return self._entry(db, workspace_id)

    def save_new(self, workspace, name):
        name = _display_name(name)
        data = self._serialize(workspace)
        return self._publish(data, restore_workspace(data), name=name)

    def update(self, workspace_id, expected_revision, workspace):
        _workspace_id(workspace_id)
        data = self._serialize(workspace)
        return self._publish(data, restore_workspace(data), workspace_id=workspace_id,
                             expected_revision=expected_revision)

    def save_as(self, workspace_id, expected_revision, name):
        """Clone the selected saved revision. Use save_new to save an active draft separately."""
        name = _display_name(name)
        if type(expected_revision) is not int:
            raise WorkspaceConflict("Choose the saved workspace revision to copy.")
        data, workspace = self._validated_snapshot(workspace_id, expected_revision=expected_revision)
        return self._publish(data, workspace, name=name)

    def publish_disk_snapshot(self, snapshot, *, linked=None):
        """Publish a prepared disk archive under the same local library write lock."""
        with self._transaction(write=True):
            if linked is None:
                target = self.root / f"{uuid4().hex}.mvdisk"
            else:
                target, expected_mtime = linked
                if (target.parent != self.root or target.is_symlink() or not target.is_file()
                        or target.stat().st_mtime_ns != expected_mtime):
                    raise WorkspaceConflict("The saved disk workspace changed. Resume the latest copy or use a different name.")
            snapshot.replace(target)
            return target, target.stat().st_mtime_ns

    def list(self):
        with self._transaction() as db:
            rows = db.execute(_SELECT + " ORDER BY saved_at DESC, workspace_id LIMIT ?",
                              (MAX_CATALOG_ENTRIES + 1,)).fetchall()
        if len(rows) > MAX_CATALOG_ENTRIES:
            raise WorkspaceStorageError("The saved-workspace catalog has too many entries.")
        return tuple(_catalog_entry(row) for row in rows)

    def _validated_snapshot(self, workspace_id, *, expected_revision=None):
        with self._transaction() as db:
            entry = self._entry(db, workspace_id)
            if expected_revision is not None:
                self._check_revision(entry, expected_revision)
            row = db.execute("SELECT rowid, length(payload) FROM snapshots WHERE workspace_id = ?",
                             (workspace_id,)).fetchone()
            if row is None or row[1] != entry.size_bytes:
                raise WorkspaceStorageError("The saved snapshot is missing or its size is inconsistent.")
            with db.blobopen("snapshots", "payload", row[0], readonly=True) as blob:
                data = blob.read(entry.size_bytes)
        if (len(data) != entry.size_bytes or sha256(data).hexdigest() != entry.sha256
                or not data.startswith(MAGIC + b"\n" + VERSION + b"\n")):
            raise WorkspaceStorageError("The saved snapshot failed its integrity or format check.")
        workspace = restore_workspace(data)
        if _summary(workspace) != (entry.source_records, entry.source_columns, entry.working_copy):
            raise WorkspaceStorageError("The saved snapshot does not match the catalog dataset summary.")
        return data, replace(workspace, name=entry.name)

    def resume(self, workspace_id, *, expected_revision=None):
        """Return a fully validated candidate for the application's existing restore boundary."""
        return self._validated_snapshot(workspace_id, expected_revision=expected_revision)[1]

    def download(self, workspace_id, *, expected_revision=None):
        return self._validated_snapshot(workspace_id, expected_revision=expected_revision)[0]

    def rename(self, workspace_id, expected_revision, name):
        name = _display_name(name)
        with self._transaction(write=True) as db:
            self._check_revision(self._entry(db, workspace_id), expected_revision)
            db.execute("UPDATE catalog SET name = ?, revision = revision + 1 WHERE workspace_id = ?",
                       (name, workspace_id))
            return self._entry(db, workspace_id)

    def delete(self, workspace_id, expected_revision):
        with self._transaction(write=True) as db:
            self._check_revision(self._entry(db, workspace_id), expected_revision)
            db.execute("DELETE FROM catalog WHERE workspace_id = ?", (workspace_id,))

    def import_workspace(self, data, name):
        name = _display_name(name)
        if not isinstance(data, bytes):
            raise WorkspaceStorageError("Import a portable workspace as bytes.")
        workspace = restore_workspace(data)
        if not data.startswith(MAGIC + b"\n" + VERSION + b"\n"):
            data = self._serialize(workspace)
            workspace = restore_workspace(data)
        return self._publish(data, workspace, name=name)
