"""Provider-independent database snapshots and isolated import ownership."""

from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
from hashlib import sha256
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
from shutil import disk_usage
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

import streamlit as st

from metricverity.dataset_state import DiskSource
from metricverity.ingestion import FileInputError
from metricverity.workspace_download import local_streaming

PROVIDERS = ("PostgreSQL", "MySQL", "Microsoft SQL Server", "SQLite", "Oracle Database", "Snowflake", "Google BigQuery")
SNAPSHOT_EXTENSION = ".mvdb"
BATCH_SIZE = 250


@dataclass(frozen=True)
class ConnectionSettings:
    host: str
    port: int
    database: str
    username: str
    password: str = field(repr=False)
    tls: str = "verify-full"


@dataclass(frozen=True)
class Column:
    name: str
    data_type: str
    primary: bool = False


@dataclass(frozen=True)
class Table:
    schema: str
    name: str

    def filename(self):
        label = re.sub(r"[^A-Za-z0-9_. -]", "_", f"{self.schema}.{self.name}")[:200]
        return (label or "database-table") + SNAPSHOT_EXTENSION


def budget_value(name, default, highest):
    value = os.environ.get(f"METRICVERITY_DB_{name}", str(default))
    if not value.isascii() or not value.isdecimal() or len(value) > 16 or not 1 <= int(value) <= highest:
        raise FileInputError(f"Set METRICVERITY_DB_{name} to a whole number between 1 and {highest:,}.")
    return int(value)


def endpoint(settings):
    host = settings.host.strip()
    if not host or len(host) > 253 or not re.fullmatch(r"[a-zA-Z0-9._:-]+", host):
        raise FileInputError("Enter a single database hostname or IP address.")
    if not 1 <= settings.port <= 65535:
        raise FileInputError("Enter a valid database port.")
    if not settings.database.strip() or not settings.username.strip() or any(
        "\x00" in text for text in (settings.database, settings.username, settings.password)
    ) or "=" in settings.database or "://" in settings.database:
        raise FileInputError("Enter a database name and username, without a connection string.")
    allowed = {item.strip().casefold() for item in os.environ.get("METRICVERITY_DB_ALLOWED_HOSTS", "").split(",") if item.strip()}
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host.casefold() == "localhost"
    if loopback and (not local_streaming() or st.get_option("server.address") != "127.0.0.1"):
        raise FileInputError("Loopback database connections require the local launcher.")
    if not loopback and host.casefold() not in allowed:
        raise FileInputError("This endpoint is not approved. Add its exact hostname to METRICVERITY_DB_ALLOWED_HOSTS on the preview host.")
    if settings.tls not in ("verify-full", "disable") or settings.tls == "disable" and not loopback:
        raise FileInputError("Verify the TLS server certificate and hostname for non-loopback endpoints.")
    try:
        entries = socket.getaddrinfo(host, settings.port, type=socket.SOCK_STREAM)
    except OSError as error:
        raise FileInputError("The approved database host could not be resolved.") from error
    addresses = [ipaddress.ip_address(entry[4][0]) for entry in entries]
    for address in sorted(addresses, key=lambda value: value.version):
        ip = address
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            ip = address.ipv4_mapped
        if (ip.is_unspecified or ip.is_multicast or ip.is_link_local or (loopback and not ip.is_loopback)
                or (not loopback and ip.is_loopback)):
            continue
        return host, str(address)
    raise FileInputError("The approved hostname resolves to an unsupported destination.")


def write_snapshot(path, provider, settings, table, check, report):
    digest = sha256()
    available = disk_usage(path.parent).free // 3
    row_budget = budget_value("ROW_BYTES", 8 * 1024**2, 256 * 1024**2)
    byte_budget = min(available, budget_value("SNAPSHOT_BYTES", max(1, available), 10**15))
    deadline = monotonic() + budget_value("IMPORT_SECONDS", 1800, 86400)
    total, size = 0, 0

    def write(handle, data):
        nonlocal size
        line = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(line) > row_budget:
            raise FileInputError("A database row exceeds METRICVERITY_DB_ROW_BYTES. Select a narrower source table.")
        size += len(line)
        if size > byte_budget:
            raise FileInputError("The database snapshot exceeds the configured budget or available temporary storage.")
        handle.write(line)
        digest.update(line)

    with provider.rows(settings, table) as (columns, rows), path.open("xb") as handle:
        write(handle, {"format": 1, "provider": provider.name, "columns": [asdict(column) for column in columns]})
        for row in rows:
            check()
            if monotonic() > deadline:
                raise FileInputError("The database import exceeded its processing time budget.")
            write(handle, row)
            total += 1
            if total % BATCH_SIZE == 0:
                report(total)
    if not total:
        raise FileInputError("The selected table contains no readable records.")
    return size, digest.hexdigest()


def snapshot_batches(source, batch_rows, progress, metadata, details):
    limit = budget_value("ROW_BYTES", 8 * 1024**2, 256 * 1024**2)

    def read():
        line = source.readline(limit + 1)
        if not line:
            return None
        if len(line) > limit or not line.endswith(b"\n"):
            raise FileInputError("A database snapshot record exceeds the configured byte budget or is incomplete.")
        return json.loads(line)

    head = read()
    if not isinstance(head, dict) or head.get("format") != 1 or not isinstance(head.get("columns"), list):
        raise FileInputError("The database snapshot header is invalid.")
    provider = head.get("provider", "PostgreSQL")
    if provider not in PROVIDERS:
        raise FileInputError("The database snapshot provider is unsupported.")
    details["provider"] = provider
    columns = tuple(head["columns"])
    if not 1 <= len(columns) <= 1000 or any(
        not isinstance(col, dict) or set(col) != {"name", "data_type", "primary"}
        or not isinstance(col["name"], str) or not col["name"].strip() or "\x00" in col["name"]
        or not isinstance(col["data_type"], str) or type(col["primary"]) is not bool for col in columns
    ):
        raise FileInputError("The database snapshot column metadata is invalid or too wide.")
    headers = tuple(col["name"] for col in columns)
    if len(set(headers)) != len(headers):
        raise FileInputError("Database snapshots require unique column names.")
    metadata.extend(columns)
    batch, count, chars = [], 0, 0
    while (row := read()) is not None:
        if not isinstance(row, list) or len(row) != len(headers) or any(value is not None and not isinstance(value, str)
                                                                      for value in row):
            raise FileInputError("The database snapshot contains an invalid record.")
        batch.append(tuple("" if value is None else value for value in row))
        count += 1
        chars += sum(len(value) for value in batch[-1])
        if len(batch) >= batch_rows or chars >= 1024**2:
            if progress:
                progress(count)
            yield headers, batch
            batch, chars = [], 0
    if batch:
        if progress:
            progress(count)
        yield headers, batch


class DatabaseImport:
    """Run one cancellable import per browser session without mutating its active workspace."""

    def __init__(self):
        self._lock = Lock()
        self._stop = Event()
        self._worker = None
        self._resources = ExitStack()
        self.candidate = None
        self.error = None
        self.status = None
        self.elapsed = None

    def running(self):
        return self._worker is not None and self._worker.is_alive()

    def cancel(self):
        with self._lock:
            self._stop.set()
            self._resources.close()
            self.candidate = self.error = self.status = self.elapsed = None

    def start(self, provider, settings, table):
        if self.running():
            return
        self.cancel()
        self._stop = Event()
        self.status = "Streaming database rows…"
        self._worker = Thread(target=self._run, args=(provider, settings, table, self._stop), daemon=True)
        self._worker.start()

    def prepare(self, provider, settings, table, directory, check, report):
        path = Path(directory) / "snapshot"
        size, digest = write_snapshot(path, provider, settings, table, check,
                                      lambda rows: report(f"Received {rows:,} database records…"))
        return path, size, (("Database Connection", uuid4().hex), table.filename(), digest, None)

    def _run(self, provider, settings, table, stop):
        from metricverity.staged_dataset import open_staged_dataset

        started = monotonic()

        def check():
            if stop.is_set():
                raise FileInputError("The database import was cancelled.")

        def report(message):
            with self._lock:
                if not stop.is_set():
                    self.status = message

        try:
            with ExitStack() as resources:
                directory = resources.enter_context(TemporaryDirectory(prefix="metricverity-ingest-"))
                path, size, identity = self.prepare(provider, settings, table, directory, check, report)
                report("Staging the complete dataset…")

                def progress(rows):
                    check()
                    report(f"Staged {rows:,} database records…")

                with path.open("rb") as stream:
                    owner = resources.enter_context(open_staged_dataset(stream, identity, scalable=True, progress=progress))
                with owner.reader() as reader:
                    schema = tuple((column, "str", detail.expected) for column, detail in reader.profile()["schema"].items())
                owner.enable_versions()
                with self._lock:
                    if not stop.is_set():
                        self._resources = resources.pop_all()
                        self.candidate = DiskSource(identity, owner, path, size, schema)
                        self.elapsed = monotonic() - started
        except Exception as error:
            with self._lock:
                if not stop.is_set():
                    self.error = (str(error) if isinstance(error, FileInputError) else
                                  "The database import could not be staged. Check available disk space and retry.")
        finally:
            with self._lock:
                if not stop.is_set():
                    self.status = None

    def publish(self, adopt, activate):
        with self._lock:
            if self.candidate is None:
                raise FileInputError("Stage a complete database table before activation.")
            source = self.candidate
            resources = self._resources.pop_all()
            self.candidate = None
        with resources:
            adopt(source, resources, activate)
