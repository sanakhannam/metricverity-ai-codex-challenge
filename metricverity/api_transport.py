"""Address-pinned HTTPS transport for read-only API requests."""

from base64 import b64encode
import http.client
import os
import re
import ssl
from time import monotonic
from urllib.parse import urljoin

from metricverity.ingestion import FileInputError
from metricverity.remote_csv import _parse_url, request_https

_HEADER = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_RESERVED = {
    "host", "connection", "content-length", "transfer-encoding", "expect",
    "upgrade", "te", "trailer", "accept-encoding", "accept", "authorization",
    "cookie", "forwarded",
}
_MEDIA = {"application/json", "application/csv", "text/csv", "application/xml", "text/xml"}


def request_headers(custom=(), *, auth="None", token="", username=""):
    headers = {"Accept": "application/json, text/csv, application/xml, text/xml", "Accept-Encoding": "identity", "Connection": "close"}
    seen = set(_RESERVED)
    for name, value in custom:
        key = name.casefold()
        if (not _HEADER.fullmatch(name) or key in seen or key.startswith(("proxy-", "x-forwarded-"))
                or len(value) > 8192 or any(not 32 <= ord(character) < 127 for character in value)):
            raise FileInputError("Use unique custom API headers with valid names and printable ASCII values.")
        headers[name] = value
        seen.add(key)
        if len(headers) > 35:
            raise FileInputError("Use at most 32 custom API headers.")
    if auth in {"Bearer Token", "OAuth access token"}:
        if not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,8192}", token):
            raise FileInputError("Enter a valid bearer access token.")
        headers["Authorization"] = "Bearer " + token
    elif auth == "Basic Auth":
        if (not username or ":" in username or len(username) + len(token) > 4096
                or any(ord(character) < 32 or ord(character) == 127 for character in username + token)):
            raise FileInputError("Enter valid API Basic Auth credentials.")
        headers["Authorization"] = "Basic " + b64encode(f"{username}:{token}".encode()).decode()
    elif auth not in {"None", "API Key"}:
        raise FileInputError("Choose a supported API authentication method.")
    return headers


def same_origin_url(current, destination):
    if not destination or "\\" in destination or any(ord(char) <= 32 or ord(char) == 127 for char in destination):
        raise FileInputError("The API returned an unsafe redirect or next-page URL.")
    next_parts = _parse_url(urljoin(current.geturl(), destination))
    if next_parts.hostname != current.hostname:
        raise FileInputError("A redirect or next page changed API origin. Check the endpoint and pagination configuration.")
    return next_parts


class RateLimited(FileInputError):
    def __init__(self, retry_after):
        super().__init__("The API rate limit has been reached.")
        self.retry_after = retry_after


def download_page(url, target, *, headers, max_bytes, check=lambda: None, transport=request_https,
                  response_metadata=None, method="GET", body=None, content_type="application/json"):
    """Write one complete JSON or CSV response. The caller owns the temporary file."""
    parts = _parse_url(url)
    deadline = monotonic() + 30
    if method not in {"GET", "POST"} or method == "GET" and body is not None:
        raise FileInputError("Use GET, or an operator-approved read-only POST endpoint.")
    if method == "POST":
        if (not isinstance(body, bytes) or len(body) > 256 * 1024
                or content_type not in {"application/json", "application/x-www-form-urlencoded"}):
            raise FileInputError("Read-only POST requires a JSON or form body of at most 256 KiB.")
        headers = {**headers, "Content-Type": content_type}

    def authorize_post(parts):
        allowed = {value.strip() for value in os.environ.get("METRICVERITY_API_READONLY_POST", "").split(",")}
        endpoint = parts._replace(query="", fragment="").geturl()
        if endpoint not in allowed:
            raise FileInputError("This POST route is not approved for read-only use. Ask the application operator to allowlist it.")

    def consume(response):
        if response.status in {301, 302, 303, 307, 308}:
            if method == "POST" and response.status not in {307, 308}:
                raise FileInputError("Read-only POST requires redirects that preserve the request method.")
            location = response.getheader("Location")
            if not location:
                raise FileInputError("The API redirect has no destination.")
            return location
        if response.status == 429:
            delay = response.getheader("Retry-After", "")
            raise RateLimited(int(delay) if delay.isascii() and delay.isdecimal() and len(delay) <= 5 else 2)
        if response.status != 200:
            raise FileInputError(f"The API returned HTTP {response.status}.")
        media = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        if media not in _MEDIA and not (media.startswith("application/") and media.endswith(("+json", "+xml"))):
            raise FileInputError("The API must return JSON, CSV or XML.")
        encoding = response.getheader("Transfer-Encoding")
        if (response.getheader("Content-Range") is not None
                or response.getheader("Content-Encoding", "identity").lower() != "identity"
                or encoding and (encoding.lower() != "chunked" or response.getheader("Content-Length") is not None)):
            raise FileInputError("The API response framing is unsupported or incomplete.")
        declared = response.length
        received = 0
        if declared is not None and declared > max_bytes:
            raise FileInputError("The API response exceeds the configured byte budget.")
        while True:
            check()
            chunk = response.read(min(64 * 1024, max_bytes - received + 1))
            if not chunk:
                break
            received += len(chunk)
            if received > max_bytes:
                raise FileInputError("The API response exceeds the configured byte budget.")
            target.write(chunk)
        if declared is not None and received != declared:
            raise FileInputError("The API response ended before all data arrived.")
        if response_metadata is not None:
            response_metadata.update(url=parts.geturl(), link=response.getheader("Link", ""),
                                     cursor=response.getheader("X-Next-Cursor", ""))
        return media, received

    visited = set()
    try:
        for _ in range(4):
            check()
            if parts.geturl() in visited:
                raise FileInputError("The API redirect repeats a previously requested URL.")
            visited.add(parts.geturl())
            if method == "POST":
                authorize_post(parts)
                result = transport(parts, deadline, headers, consume, method=method, body=body)
            else:
                result = transport(parts, deadline, headers, consume)
            if isinstance(result, tuple):
                return result
            parts = same_origin_url(parts, result)
    except ssl.SSLCertVerificationError:
        raise FileInputError("The API server's HTTPS certificate could not be verified.") from None
    except (OSError, http.client.HTTPException):
        raise FileInputError("The API connection failed or returned an incomplete response.") from None
    raise FileInputError("The API redirected too many times.")
