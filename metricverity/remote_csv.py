"""Fetch public CSV data over HTTPS with a bounded, address-pinned transport."""

import http.client
import ipaddress
import json
import re
import socket
import ssl
from email.message import Message
from pathlib import Path
from queue import Empty, Queue
from shutil import disk_usage
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore, Thread, Timer
from time import monotonic
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import certifi

from metricverity.ingestion import FileInputError
from metricverity.staged_csv import read_staged_upload, upload_memory_budget


_TIMEOUT = 10
_MAX_REDIRECTS = 3
_DOWNLOAD_CHUNK = 64 * 1024
_PROGRESS_INTERVAL = 1024 * 1024
_DNS_SLOTS = BoundedSemaphore(4)
_CSV_TYPES = {"text/csv", "application/csv", "text/plain", "application/octet-stream"}
_TIMEOUT_MESSAGE = "The dataset download timed out. Try again or upload the CSV file."
_PRIVATE_MESSAGE = "Local and private network destinations are blocked."
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)


def _require_public_ip(ip):
    if (not ip.is_global or ip.is_multicast or ip.is_reserved
            or getattr(ip, "ipv4_mapped", None) or getattr(ip, "sixtofour", None)
            or ip in ipaddress.ip_network("64:ff9b::/96")):
        raise FileInputError(_PRIVATE_MESSAGE)


def _parse_url(url):
    if (not url or len(url) > 4096 or "\\" in url
            or any(ord(char) <= 32 or ord(char) == 127 for char in url)):
        raise FileInputError("Enter a valid public HTTPS CSV URL.")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        valid = (parts.scheme == "https" and host and parts.port in {None, 443}
                 and parts.username is None and parts.password is None
                 and not parts.fragment and "[" not in parts.netloc
                 and len(host) <= 253 and all(_HOST.fullmatch(label) for label in host.split(".")))
    except ValueError:
        valid = False
    if not valid:
        raise FileInputError("Use a public HTTPS URL without credentials, a fragment or a custom port.")
    if "." not in host or host.endswith((".localhost", ".local", ".internal")):
        raise FileInputError(_PRIVATE_MESSAGE)
    return parts


def _normalize_url(url):
    parts = _parse_url(url)
    if parts.hostname != "github.com":
        return url
    segments = parts.path.split("/")
    if len(segments) < 6 or segments[3] not in {"blob", "raw"}:
        raise FileInputError("Open a CSV file on GitHub and copy its file link.")
    path = "/".join([*segments[:3], *segments[4:]])
    if not unquote(path).lower().endswith(".csv"):
        raise FileInputError("Choose a CSV file on GitHub.")
    return urlunsplit(("https", "raw.githubusercontent.com", path, "", ""))


def _remaining(deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise FileInputError(_TIMEOUT_MESSAGE)
    return remaining


def _public_address(host, deadline):
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        _require_public_ip(literal)
    # System DNS has no per-call deadline. Bound both the wait and outstanding lookups.
    if not _DNS_SLOTS.acquire(blocking=False):
        raise FileInputError("URL lookups are busy. Try again shortly.")
    result = Queue(maxsize=1)

    def lookup():
        try:
            name = host if literal is not None else host + "."
            result.put(socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM))
        except OSError as error:
            result.put(error)
        finally:
            _DNS_SLOTS.release()

    Thread(target=lookup, daemon=True).start()
    try:
        addresses = result.get(timeout=_remaining(deadline))
    except Empty as error:
        raise FileInputError(_TIMEOUT_MESSAGE) from error
    if isinstance(addresses, OSError) or not addresses:
        raise FileInputError("The dataset hostname could not be resolved.")
    for _, _, _, _, address in addresses:
        _require_public_ip(ipaddress.ip_address(address[0]))
    return addresses[0]


def _interrupt(transport):
    try:
        transport.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def request_https(parts, deadline, headers, handle_response, *, resolve=None, context=None, method="GET", body=None):
    """Run one address-pinned GET and consume its response before closing the socket."""
    family, kind, protocol, _, address = (resolve or _public_address)(parts.hostname, deadline)
    if context is None:
        trust = ssl.get_default_verify_paths()
        context = ssl.create_default_context(cafile=None if trust.cafile else certifi.where())
    with socket.socket(family, kind, protocol) as tcp:
        tcp.settimeout(_remaining(deadline))
        tcp.connect(address)
        tcp.settimeout(_remaining(deadline))
        with context.wrap_socket(tcp, server_hostname=parts.hostname) as tls:
            # A wall-clock deadline also covers slow headers and chunked responses.
            timer = Timer(_remaining(deadline), _interrupt, args=(tls,))
            timer.daemon = True
            timer.start()
            try:
                connection = http.client.HTTPConnection(parts.hostname, 443)
                connection.sock = tls
                path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
                query = quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
                target = f"{path}?{query}" if query else path
                connection.request(method, target, body=body, headers=headers)
                with connection.getresponse() as response:
                    return handle_response(response)
            finally:
                timer.cancel()


def _request(parts, deadline, target_file, max_bytes, progress):
    return request_https(parts, deadline, {
        "Accept": "text/csv, text/plain, application/octet-stream",
        "Accept-Encoding": "identity",
        "Connection": "close",
    }, lambda response: _read_response(response, parts, target_file, max_bytes, progress))


def _read_response(response, parts, target_file, max_bytes, progress=None):
    if response.status in {301, 302, 303, 307, 308}:
        location = response.getheader("Location")
        if not location:
            raise FileInputError("The server returned a redirect without a destination.")
        return location
    if response.status != 200:
        raise FileInputError(f"The dataset could not be downloaded (HTTP {response.status}).")
    transfer_encoding = response.getheader("Transfer-Encoding")
    if (response.getheader("Content-Range") is not None
            or transfer_encoding and (transfer_encoding.strip().lower() != "chunked"
                                      or response.getheader("Content-Length") is not None)):
        raise FileInputError("The server did not send a complete, unambiguous CSV response.")

    media_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
    filename = unquote(parts.path.rsplit("/", 1)[-1])
    if (media_type not in _CSV_TYPES
            or (not filename.lower().endswith(".csv") and media_type not in {"text/csv", "application/csv"})
            or response.getheader("Content-Encoding", "identity").strip().lower() != "identity"):
        raise FileInputError("The URL must return an uncompressed CSV file. Check for a direct download link.")
    if not filename.lower().endswith(".csv"):
        disposition = Message()
        disposition["Content-Disposition"] = response.getheader("Content-Disposition", "")
        filename = disposition.get_filename() or ""
    if (not filename.lower().endswith(".csv") or len(filename) > 255
            or any(char in "/\\" or not char.isprintable() for char in filename)):
        filename = "dataset.csv"

    declared = response.length
    budget_error = "The CSV download exceeds this session's available storage or memory budget."
    if declared is not None and declared > max_bytes:
        raise FileInputError(budget_error)
    received = 0
    reported = 0
    prefix = bytearray()
    try:
        while chunk := response.read(min(_DOWNLOAD_CHUNK, max_bytes - received + 1)):
            received += len(chunk)
            if received > max_bytes:
                raise FileInputError(budget_error)
            if len(prefix) < _DOWNLOAD_CHUNK:
                prefix.extend(chunk[:_DOWNLOAD_CHUNK - len(prefix)])
            try:
                target_file.write(chunk)
            except OSError as error:
                raise FileInputError("Temporary storage could not hold the CSV download.") from error
            if progress and received - reported >= _PROGRESS_INTERVAL:
                progress(received, declared)
                reported = received
    except http.client.IncompleteRead as error:
        raise FileInputError("The server did not send the complete CSV file.") from error
    if declared is not None and received != declared:
        raise FileInputError("The server did not send the complete CSV file.")
    if progress and received != reported:
        progress(received, declared)
    prefix = bytes(prefix).removeprefix(b"\xef\xbb\xbf").lstrip()
    if re.match(rb"<(?:[!?]|/?[a-z][a-z0-9:_-]*(?:[\s/>]))", prefix, re.IGNORECASE):
        raise FileInputError("The URL returned a web page or markup. Choose a direct CSV download.")
    if prefix.startswith((b"{", b"[")):
        try:
            json.loads(prefix)
        except (ValueError, RecursionError):
            pass
        else:
            raise FileInputError("The URL returned JSON. Choose a direct CSV download.")
    return filename, received


def download_csv(url, target_file, *, max_bytes, progress=None):
    """Stream a complete public CSV into a caller-owned temporary file."""
    deadline = monotonic() + _TIMEOUT
    url = url.strip()
    try:
        for _ in range(_MAX_REDIRECTS + 1):
            parts = _parse_url(_normalize_url(url))
            result = _request(parts, deadline, target_file, max_bytes, progress)
            _remaining(deadline)
            if isinstance(result, tuple):
                return result[0]
            # Validate before the next DNS lookup, including relative and scheme-relative locations.
            if "\\" in result or any(ord(char) <= 32 or ord(char) == 127 for char in result):
                raise FileInputError("The server returned an unsafe redirect URL.")
            url = urljoin(parts.geturl(), result)
            _parse_url(url)
    except ssl.SSLCertVerificationError as error:
        raise FileInputError("The server's HTTPS certificate could not be verified.") from error
    except TimeoutError as error:
        raise FileInputError(_TIMEOUT_MESSAGE) from error
    except (OSError, http.client.HTTPException, ValueError) as error:
        if isinstance(error, FileInputError):
            raise
        _remaining(deadline)
        raise FileInputError("Could not download the CSV. Check the URL and server availability.") from error
    raise FileInputError("The dataset URL redirected too many times.")


def import_public_csv(url, *, download_progress=None, parse_progress=None):
    """Download and stage privately before returning a complete workspace candidate."""
    memory_budget = upload_memory_budget()
    try:
        with TemporaryDirectory(prefix="metricverity-remote-") as directory:
            max_bytes = min(disk_usage(directory).free // 2, memory_budget // 2)
            if max_bytes < 1:
                raise FileInputError("There is insufficient temporary storage or memory to download the CSV.")
            with (Path(directory) / "source.csv").open("w+b") as source:
                filename = download_csv(url, source, max_bytes=max_bytes, progress=download_progress)
                raw = read_staged_upload(source, "csv", memory_budget=memory_budget, progress=parse_progress)
                source.seek(0)
                return filename, source.read(), raw
    except (OSError, MemoryError) as error:
        raise FileInputError("The URL import could not complete within the available processing resources.") from error
