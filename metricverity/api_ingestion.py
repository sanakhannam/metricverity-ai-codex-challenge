"""Normalize complete API pages into a portable streaming JSON Lines source."""

from dataclasses import dataclass, field
from hashlib import file_digest, sha256
from io import TextIOWrapper
from itertools import islice
import os
from pathlib import Path
import re
from shutil import disk_usage
from tempfile import TemporaryFile
from time import monotonic, sleep
from urllib.parse import parse_qsl, urlencode
from uuid import uuid4

from metricverity.api_xml import xml_paths, xml_records
from metricverity.api_transport import RateLimited, download_page, same_origin_url
from metricverity.database_ingestion import DatabaseImport
from metricverity.ingestion import FileInputError, _delimited_records
from metricverity.remote_csv import _parse_url
from metricverity.staged_csv import upload_memory_budget
from metricverity.staged_json import ROOT, compact, record_paths, scan


@dataclass(frozen=True)
class APISettings:
    url: str = field(repr=False)
    headers: dict = field(repr=False)
    mode: str = "None"
    parameter: str = "page"
    first: int = 1
    page_size: int = 1000
    limit_parameter: str = "limit"
    continuation_path: str = ""
    method: str = "GET"
    body: bytes | None = field(default=None, repr=False)
    content_type: str = "application/json"


def replace_query(url, updates):
    parts = _parse_url(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key not in updates]
    return _parse_url(parts._replace(query=urlencode(query + list(updates.items()))).geturl()).geturl()


def first_url(settings):
    if settings.mode not in {"None", "Page", "Offset", "Cursor", "Next URL"}:
        raise FileInputError("Choose a supported pagination mode.")
    if settings.mode in {"Page", "Offset", "Cursor"} and not settings.parameter.strip():
        raise FileInputError("Set a pagination parameter name.")
    if settings.mode in {"Page", "Offset"}:
        updates = {settings.parameter: settings.first}
        if settings.mode == "Offset":
            if not settings.limit_parameter.strip() or settings.limit_parameter == settings.parameter:
                raise FileInputError("Offset and limit require distinct query parameter names.")
            updates[settings.limit_parameter] = settings.page_size
        return replace_query(settings.url, updates)
    return _parse_url(settings.url).geturl()


def next_url(settings, current, metadata, page_number, count):
    if settings.mode == "Next URL":
        if metadata.get("continuation"):
            return same_origin_url(_parse_url(metadata["url"]), metadata["continuation"]).geturl()
        links = re.findall(r'<([^<>]+)>\s*;\s*rel\s*=\s*(?:"next"|next)(?=\s*[,;]|\s*$)',
                           metadata.get("link", ""), re.IGNORECASE)
        if len(links) > 1:
            raise FileInputError("The API returned multiple next-page links.")
        if links:
            return same_origin_url(_parse_url(metadata["url"]), links[0]).geturl()
    if settings.mode == "Cursor":
        cursor = metadata.get("continuation") or metadata.get("cursor")
        if cursor:
            return replace_query(settings.url, {settings.parameter: cursor})
    if count and settings.mode == "Page":
        return replace_query(settings.url, {settings.parameter: settings.first + page_number})
    if count and settings.mode == "Offset":
        return replace_query(settings.url, {settings.parameter: current + count,
                                            settings.limit_parameter: settings.page_size})
    return None


def page_download(url, stream, settings, maximum, check, fetch):
    for attempt in range(3):
        metadata = {}
        try:
            media, size = fetch(url, stream, headers=settings.headers, max_bytes=maximum,
                                check=check, response_metadata=metadata, method=settings.method,
                                body=settings.body, content_type=settings.content_type)
            return media, size, metadata
        except RateLimited as error:
            if attempt == 2 or error.retry_after > 30:
                raise FileInputError("The API is rate limiting requests. Wait and retry the import.") from None
            deadline = monotonic() + max(1, error.retry_after)
            while monotonic() < deadline:
                check()
                sleep(min(0.2, max(0, deadline - monotonic())))


def csv_records(source):
    wrapper = TextIOWrapper(source, encoding="utf-8-sig", newline="")
    def dimensions(_, columns):
        if not 1 <= columns <= 1000:
            raise FileInputError("API CSV responses require between 1 and 1,000 columns.")

    try:
        lines = _delimited_records(wrapper, "csv", check_dimensions=dimensions)
        columns = next(lines)
        if len(set(columns)) != len(columns):
            raise FileInputError("API CSV column names must be unique.")
        for row in lines:
            yield dict(zip(columns, row, strict=True))
    except UnicodeError:
        raise FileInputError("The API CSV response must use UTF-8.") from None
    finally:
        wrapper.detach()


def records(source, media, collection, continuation_path="", metadata=None):
    source.seek(0)
    if media in {"text/csv", "application/csv"}:
        if collection != ROOT:
            raise FileInputError("The selected JSON collection is unavailable in this CSV response.")
        yield from csv_records(source)
        return
    if media.endswith(("/xml", "+xml")):
        if continuation_path:
            raise FileInputError("Use response headers for XML pagination continuations.")
        yield from xml_records(source, collection)
        return
    found = False

    def array(path):
        nonlocal found
        found |= path == collection

    def scalar(path, value):
        if continuation_path and path == continuation_path:
            if value is not None and not isinstance(value, str):
                raise FileInputError("The API continuation field must contain a string or null.")
            metadata["continuation"] = value

    for path, row in scan(source, "json", on_array=array, on_scalar=scalar):
        if path == collection:
            if not isinstance(row, dict) or not row:
                raise FileInputError("The selected API collection must contain nonempty objects.")
            yield row
    if not found:
        raise FileInputError("The selected record collection is missing from an API page.")


def inspect_response(settings, fetch=download_page):
    with TemporaryFile() as source:
        media, size, _ = page_download(first_url(settings), source, settings, page_budget(), lambda: None, fetch)
        if media in {"text/csv", "application/csv"}:
            choices = (ROOT,)
        elif media.endswith(("/xml", "+xml")):
            choices = xml_paths(source)
        else:
            choices = record_paths(source, "json")
        with_preview = records(source, media, choices[0])
        try:
            preview = tuple(compact(record)[:1024] for record in islice(with_preview, 5))
        finally:
            with_preview.close()
        return media, size, choices, preview


def api_budget(name, default, maximum):
    value = os.environ.get(f"METRICVERITY_API_{name}", str(default))
    if not re.fullmatch(r"[0-9]{1,12}", value) or not 1 <= int(value) <= maximum:
        raise FileInputError(f"Set METRICVERITY_API_{name} to an integer between 1 and {maximum:,}.")
    return int(value)


def page_budget():
    return min(api_budget("PAGE_BYTES", 64 * 1024**2, 1024**3),
               max(1, upload_memory_budget() // 8))


def collect(path, settings, collection, check, report, *, fetch=download_page, max_pages=None):
    url = first_url(settings)
    seen_urls = set()
    seen_bodies = set()
    deadline = monotonic() + api_budget("IMPORT_SECONDS", 1800, 86400)
    max_pages = max_pages if max_pages is not None else api_budget("MAX_PAGES", 10000, 100000)
    available = disk_usage(path.parent).free // 3
    total, size, offset = 0, 0, settings.first
    expected_media = None
    response_budget = page_budget()
    with path.open("xb") as output:
        for page_number in range(1, max_pages + 1):
            check()
            if monotonic() >= deadline:
                raise FileInputError("API import exceeded its processing time budget.")
            signature = sha256(url.encode()).digest()
            if signature in seen_urls:
                raise FileInputError("API pagination repeated a request URL.")
            seen_urls.add(signature)
            with TemporaryFile(dir=path.parent) as source:
                media, _, metadata = page_download(url, source, settings, response_budget, check, fetch)
                if expected_media is not None and media != expected_media:
                    raise FileInputError("The API response format changed during pagination.")
                expected_media = media
                source.seek(0)
                body = file_digest(source, "sha256").digest()
                if settings.mode in {"Page", "Offset"} and body in seen_bodies:
                    raise FileInputError("The API repeated a response body. Check pagination parameters.")
                seen_bodies.add(body)
                count = 0
                for record in records(source, media, collection, settings.continuation_path, metadata):
                    check()
                    line = (compact(record) + "\n").encode("utf-8")
                    size += len(line)
                    if size > available:
                        raise FileInputError("Temporary disk space is insufficient for the API dataset.")
                    output.write(line)
                    count += 1
                if settings.continuation_path and "continuation" not in metadata:
                    raise FileInputError("The configured continuation field is missing from an API page.")
                total += count
            report(f"Received {total:,} records from {page_number:,} API pages…")
            url = next_url(settings, offset, metadata, page_number, count)
            offset += count
            if url is None:
                if not total:
                    raise FileInputError("The selected API collection contains no records.")
                return size
        raise FileInputError("The API exceeded the pagination limit. Use a narrower query.")


class APIImport(DatabaseImport):
    def prepare(self, settings, collection, unused, directory, check, report):
        path = Path(directory) / "source"
        size = collect(path, settings, collection, check, report)
        with path.open("rb") as source:
            digest = file_digest(source, "sha256").hexdigest()
        return path, size, (("API Connection", uuid4().hex), "api-records.ndjson", digest, ROOT)
