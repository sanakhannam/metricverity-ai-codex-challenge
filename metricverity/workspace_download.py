"""Short-lived, single-use streaming downloads for the local launcher."""

from secrets import token_hex
from threading import Lock, Timer
from urllib.parse import quote

import os
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

_lock = Lock()
_downloads = {}


def local_streaming():
    return os.environ.get("METRICVERITY_STREAM_DOWNLOAD") == "1"


def issue(path, filename):
    if not local_streaming():
        from metricverity.hosted_download import prepare

        return prepare(path, filename)
    token = token_hex(32)
    stream = path.open("rb")
    with _lock:
        _downloads[token] = (stream, filename, os.fstat(stream.fileno()).st_size)

    def revoke():
        with _lock:
            record = _downloads.pop(token, None)
        if record:
            record[0].close()

    timer = Timer(120, revoke)
    timer.daemon = True
    timer.start()
    return f"./metricverity-download/{token}", revoke


async def download(request):
    if (not local_streaming() or not request.client or request.client.host != "127.0.0.1"
            or not request.headers.get("host", "").startswith("127.0.0.1:")
            or request.headers.get("sec-fetch-site") != "same-origin"):
        return Response(status_code=404)
    with _lock:
        record = _downloads.pop(request.path_params["token"], None)
    if record is None:
        return Response(status_code=404)
    stream, name, size = record

    def blocks():
        with stream:
            yield from iter(lambda: stream.read(1024**2), b"")

    return StreamingResponse(blocks(), media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
        "Content-Length": str(size), "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
    })


ROUTE = Route("/metricverity-download/{token}", download, methods=["GET"])


def prepared_link_available(href):
    with _lock:
        return href.rsplit("/", 1)[-1] in _downloads


def download_button(label, data, file_name, mime, *, key=None, disabled=False,
                    on_click="ignore", width="content", container=None, frame=None):
    """Use the existing local widget or prepare a session-bound hosted file."""
    import streamlit as st

    container = st if container is None else container
    if local_streaming():
        return container.download_button(label, data, file_name, mime, key=key,
                                         disabled=disabled, on_click=on_click, width=width)
    if not container.button(label, key=key, disabled=disabled, width=width):
        return False
    from metricverity.hosted_download import prepare_bytes, prepare_csv

    try:
        if frame is None:
            prepare_bytes(data() if callable(data) else data, file_name)
        else:
            prepare_csv(frame() if callable(frame) else frame, file_name)
    except (OSError, ValueError):
        st.error("The download could not be prepared. Check available storage and try again.")
    return True
