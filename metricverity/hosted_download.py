"""Bounded file transfers over the originating Streamlit session."""

from base64 import b64encode
from hashlib import sha256
from os import fstat
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from threading import Lock, Timer

import streamlit as st

CHUNK_BYTES = 1024**2
BLOB_LIMIT = 32 * CHUNK_BYTES
LIFETIME_SECONDS = 600
KEY = "metricverity-hosted-download"


class Download:
    def __init__(self, path, name):
        self.stream = path.open("rb")
        try:
            self.size = fstat(self.stream.fileno()).st_size
        except OSError:
            self.stream.close()
            raise
        self.name = name
        self.token = token_hex(32)
        self.lock = Lock()
        self.offset = 0
        self.pending = 0
        self.started = False
        self.response = {}
        self.timer = Timer(LIFETIME_SECONDS, self.close)
        self.timer.daemon = True
        self.timer.start()

    def close(self):
        with self.lock:
            self.timer.cancel()
            self.stream.close()
            self.response = {}

    def exchange(self, packet):
        with self.lock:
            if self.stream.closed or packet.get("token") != self.token:
                return {}
            action = packet.get("action")
            if action == "cancel":
                self.stream.close()
                self.timer.cancel()
                return {"status": "Cancelled."}
            if action == "start" and not self.started:
                if packet.get("mode") not in ("disk", "blob"):
                    return {}
                if packet["mode"] == "blob" and self.size > BLOB_LIMIT:
                    return {}
                self.started = True
            elif action == "ack" and self.started and self.pending:
                if type(packet.get("offset")) is not int or packet["offset"] != self.offset + self.pending:
                    return {}
                self.offset += self.pending
                self.pending = 0
            else:
                return {}

            if self.offset == self.size:
                self.stream.close()
                self.timer.cancel()
                return {"complete": True}
            expected = min(CHUNK_BYTES, self.size - self.offset)
            block = self.stream.read(expected)
            if len(block) != expected:
                self.stream.close()
                self.timer.cancel()
                return {"status": "The prepared file changed. Prepare it again."}
            self.pending = len(block)
            return {"offset": self.offset, "bytes": b64encode(block).decode("ascii"),
                    "sha256": sha256(block).hexdigest()}


class SessionTransfer:
    def __init__(self):
        self.active = None

    def close(self):
        if self.active is not None:
            self.active.close()
            self.active = None


@st.cache_resource(scope="session", on_release=SessionTransfer.close)
def session_transfer():
    return SessionTransfer()


def prepare(path, name):
    transfer = session_transfer()
    transfer.close()
    transfer.active = Download(path, name)
    st.toast("Download prepared. Use the file control below the workspace.")
    return "", transfer.active.close


def prepare_bytes(data, name):
    with TemporaryDirectory(prefix="metricverity-download-") as directory:
        path = Path(directory) / "export"
        path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        prepare(path, name)


def prepare_csv(frame, name):
    from metricverity.exports import write_records_csv

    with TemporaryDirectory(prefix="metricverity-download-") as directory:
        path = Path(directory) / "export"
        with path.open("w", encoding="utf-8-sig", newline="") as output:
            write_records_csv(output, frame.index.name, frame.columns,
                              frame.itertuples(index=True, name=None))
        prepare(path, name)


def render():
    transfer = session_transfer().active
    if transfer is None:
        return
    metadata = {"token": transfer.token, "name": transfer.name, "size": transfer.size,
                "limit": BLOB_LIMIT}
    packet = st.session_state.get(KEY, {}).get("packet")
    if isinstance(packet, dict):
        response = transfer.exchange(packet)
        if response:
            transfer.response = response
    if not transfer.stream.closed or transfer.response.get("complete") or transfer.response.get("status"):
        metadata.update(transfer.response)
    if transfer.stream.closed and not (metadata.get("complete") or metadata.get("status")):
        metadata["status"] = "This download expired. Prepare it again."
    component(key=KEY, data=metadata, on_packet_change=lambda: None)


component = st.components.v2.component(
    "metricverity.hosted_download",
    html='<button type="button" data-save>Download</button> '
         '<button type="button" data-cancel hidden>Cancel</button>'
         '<p role="status" aria-live="polite"></p>',
    js=(Path(__file__).resolve().parents[1] / "assets/components/chunked-download.js").read_text(),
)
