"""Session-owned, ordered browser chunks and transactional dataset staging."""

import base64
import binascii
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from secrets import token_hex
from shutil import disk_usage
from tempfile import TemporaryDirectory
from threading import Lock, Timer
from time import monotonic

from metricverity.dataset_state import DiskSource
from metricverity.ingestion import FileInputError
from metricverity.staged_dataset import open_staged_dataset
from metricverity.staged_xlsx import worksheet_names
from metricverity.staged_pdf import pdf_catalog
from metricverity.staged_json import JSON_EXTENSIONS, record_paths


CHUNK_BYTES = 1024**2
IDLE_SECONDS = 120


class BrowserUpload:
    """One transfer per Streamlit session, with no shared upload registry."""

    def __init__(self, archive=False, *, database=False, reference=False):
        self._lock = Lock()
        self._files = ExitStack()
        self._timer = None
        self._active = None
        self._active_files = ExitStack()
        self.archive = archive
        self.database = database
        self.reference = reference
        self.reset()

    def reset(self):
        with self._lock:
            self._clear()
            self.token = token_hex(16)
            self.error = None

    def close(self):
        self.reset()
        self.retire_inactive(None)

    def retire_inactive(self, source):
        with self._lock:
            if self._active is not None and self._active is not source:
                self._active_files.close()
                self._active = None

    def adopt(self, source, resources, activate):
        with self._lock:
            activate()
            previous = self._active_files
            self._active = source
            self._active_files = resources.pop_all()
            previous.close()

    def promote(self, activate, *, adopt=None):
        """Transfer ownership only after the verified candidate is activated."""
        with self._lock:
            if self.owner is None:
                raise FileInputError("Complete and validate the upload before activation.")
            if not self.source_path.is_file() or self.source_path.stat().st_size != self.size:
                raise FileInputError("The verified source file is unavailable. Upload it again before activation.")
            with self.owner.reader() as reader:
                if reader.record(1, columns=reader.info.columns[:1]) is None:
                    raise FileInputError("The staged records are unavailable. Upload the source again before activation.")
                schema = tuple((column, "str", item.expected) for column, item in reader.profile()["schema"].items())
                source = DiskSource(reader.info.identity, self.owner, self.source_path, self.size, schema)
            self.owner.enable_versions()
            if adopt is None:
                activate(source)
                previous = self._active_files
                self._active = source
                self._active_files = self._files.pop_all()
                previous.close()
            else:
                adopt(source, self._files, activate)
            self._clear()
            self.token = token_hex(16)

    def _clear(self):
        if self._timer:
            self._timer.cancel()
        self._files.close()
        self._timer = self.path = self.source_path = self.owner = self.name = self.last = None
        self.received = self.size = 0
        self.worksheets = self.json_paths = ()
        self.pdf_catalog = None
        self.pdf_catalog_seconds = None

    def _expire(self, token, received):
        with self._lock:
            if self.token == token and self.received == received and self.source_path is None:
                self._clear()
                self.token = token_hex(16)
                self.error = "The upload expired before the next chunk arrived. Select the file again."

    def _touch(self):
        if self._timer:
            self._timer.cancel()
        self._timer = Timer(IDLE_SECONDS, self._expire, args=(self.token, self.received))
        self._timer.daemon = True
        self._timer.start()

    def snapshot(self):
        with self._lock:
            return {"token": self.token, "received": self.received, "size": self.size, "chunkBytes": CHUNK_BYTES,
                    "error": self.error}

    def accept(self, packet, progress=None):
        with self._lock:
            if not isinstance(packet, dict) or packet.get("token") != self.token or self.source_path is not None:
                return
            try:
                self._accept(packet, progress)
            except (ValueError, OSError, MemoryError) as error:
                self._clear()
                self.token = token_hex(16)
                self.error = str(error) if isinstance(error, FileInputError) else (
                    "The upload could not be completed within the available processing resources."
                )
            except BaseException:
                self._clear()
                self.token = token_hex(16)
                raise

    def _accept(self, packet, progress):
        action = packet.get("action")
        if action == "start":
            from metricverity.sqlite_provider import SQLITE_EXTENSIONS

            extensions = (".mvdisk", ".mvworkspace") if self.archive else SQLITE_EXTENSIONS if self.database else (".csv", ".tsv", ".xlsx", ".json", ".jsonl", ".ndjson", ".pdf")
            if self.reference:
                extensions = tuple(item for item in extensions if item != ".pdf")
            name, size = packet.get("name"), packet.get("size")
            if (self.path is not None or not isinstance(name, str) or not 1 <= len(name) <= 255
                    or not name.lower().endswith(extensions)
                    or any(c in "/\\" or not c.isprintable() for c in name)
                    or type(size) is not int or size < 1):
                raise FileInputError("Choose a nonempty workspace archive." if self.archive else
                                     "Choose a nonempty .db, .sqlite or .sqlite3 file." if self.database else
                                     "Choose a nonempty CSV, TSV, XLSX, JSON, JSONL, NDJSON or PDF file.")
            if self.archive and name.lower().endswith(".mvworkspace"):
                from metricverity.workspace import MAX_FILE_BYTES, MAX_FILE_MIB

                if size > MAX_FILE_BYTES:
                    raise FileInputError(f"Workspace files must be at most {MAX_FILE_MIB} MiB.")
            directory = self._files.enter_context(TemporaryDirectory(prefix="metricverity-browser-upload-"))
            if size > disk_usage(directory).free // 2:
                raise FileInputError("There is insufficient temporary storage for this upload.")
            self.path = Path(directory) / "input"
            self.path.touch(mode=0o600, exist_ok=False)
            self.name, self.size, self.started = name, size, monotonic()
            self.digest = sha256()
            self.error = None
            self._touch()
            return
        if self.path is None:
            raise FileInputError("Start a file upload before sending file data.")
        if action == "chunk":
            self._append(packet)
        elif action == "finish":
            if self.received != self.size or self.path.stat().st_size != self.size:
                raise FileInputError("The upload is incomplete. Select the file again.")
            self.transfer_seconds = monotonic() - self.started
            start = monotonic()
            self._timer.cancel()
            if self.archive or self.database:
                self.source_path, self.path = self.path, None
                return
            if self.name.lower().endswith(".xlsx"):
                with self.path.open("rb") as source:
                    self.worksheets = worksheet_names(source, disk_usage(self.path.parent).free // 2)
                self.source_path, self.path = self.path, None
                return
            extension = self.name.rsplit(".", 1)[-1].lower()
            if extension == "pdf":
                with self.path.open("rb") as source:
                    self.pdf_catalog = pdf_catalog(source)
                self.pdf_catalog_seconds = monotonic() - start
                self.source_path, self.path = self.path, None
                return
            if extension in JSON_EXTENSIONS:
                with self.path.open("rb") as source:
                    self.json_paths = record_paths(source, extension)
                self.source_path, self.path = self.path, None
                return
            digest = self.digest.hexdigest()
            with self.path.open("rb") as source:
                self.owner = self._files.enter_context(open_staged_dataset(
                    source, (("Upload File", self.token), self.name, digest, None),
                    scalable=True, progress=progress,
                ))
            self.source_path = self.path
            self.path = None
            self.stage_seconds = monotonic() - start
        else:
            raise FileInputError("The upload request was not recognized.")

    def select_worksheet(self, worksheet, progress=None):
        self._select_collection(worksheet, self.worksheets, progress)

    def select_json_path(self, path, progress=None):
        self._select_collection(path, self.json_paths, progress)

    def select_pdf_table(self, key, first, last, progress=None):
        table = next((item for item in (self.pdf_catalog or {}).get("tables", ()) if item["key"] == key), None)
        if table and type(first) is int and type(last) is int and table["first"] <= first <= last <= table["last"]:
            selection = f"{key}@{first}-{last}"
            self._select_collection(selection, (selection,), progress)

    def _select_collection(self, selection, choices, progress):
        with self._lock:
            if self.owner is not None or selection not in choices or self.source_path is None:
                return
            self.error = None
            started = monotonic()
            try:
                with self.source_path.open("rb") as source:
                    self.owner = self._files.enter_context(open_staged_dataset(
                        source, (("Upload File", self.token), self.name, self.digest.hexdigest(), selection),
                        scalable=True, progress=progress,
                    ))
                self.stage_seconds = monotonic() - started
            except (ValueError, OSError, MemoryError) as error:
                self.error = str(error) if isinstance(error, ValueError) else (
                    "The selected records could not be staged within the available resources."
                )

    def _append(self, packet):
        offset, encoded = packet.get("offset"), packet.get("data")
        if (type(offset) is not int or offset < 0 or not isinstance(encoded, str)
                or len(encoded) > 4 * ((CHUNK_BYTES + 2) // 3)):
            raise FileInputError("The upload chunk is invalid.")
        try:
            chunk = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as error:
            raise FileInputError("The upload chunk could not be decoded.") from error
        checksum = sha256(chunk).hexdigest()
        if checksum != packet.get("sha256"):
            raise FileInputError("An upload chunk failed its integrity check.")
        if self.last == (offset, checksum):
            self._touch()
            return
        if offset != self.received or len(chunk) != min(CHUNK_BYTES, self.size - offset) or not chunk:
            raise FileInputError("An upload chunk is missing or out of order.")
        with self.path.open("ab") as target:
            target.write(chunk)
        self.digest.update(chunk)
        self.last = offset, checksum
        self.received += len(chunk)
        self._touch()
