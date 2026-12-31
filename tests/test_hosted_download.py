"""Focused download protocol and local route security checks."""

import asyncio
from base64 import b64decode
from hashlib import sha256
from types import SimpleNamespace

from metricverity import hosted_download, workspace_download


def start(transfer, mode="disk"):
    return transfer.exchange({"action": "start", "token": transfer.token, "mode": mode})


def test_large_file_chunks_and_session_isolation(tmp_path):
    path = tmp_path / "large.csv"
    block = b"1234567\n" * (hosted_download.CHUNK_BYTES // 8)
    with path.open("wb") as output:
        for _ in range(33):
            output.write(block)
        output.write(b"end\n")
    transfer = hosted_download.Download(path, path.name)
    other = hosted_download.Download(path, path.name)
    path.unlink()
    try:
        assert start(transfer, "blob") == {}
        assert other.exchange({"action": "start", "token": transfer.token, "mode": "disk"}) == {}
        first = packet = start(transfer)
        assert transfer.exchange({"action": "ack", "token": transfer.token, "offset": 1}) == {}
        digest = sha256()
        offset = 0
        while "bytes" in packet:
            chunk = b64decode(packet["bytes"], validate=True)
            assert packet["offset"] == offset
            assert len(chunk) <= hosted_download.CHUNK_BYTES
            assert packet["sha256"] == sha256(chunk).hexdigest()
            digest.update(chunk)
            offset += len(chunk)
            packet = transfer.exchange({"action": "ack", "token": transfer.token, "offset": offset})
        assert first["offset"] == 0 and packet == {"complete": True}
        assert offset == transfer.size > hosted_download.BLOB_LIMIT
        assert digest.digest() == sha256(block * 33 + b"end\n").digest()
        assert transfer.stream.closed
    finally:
        transfer.close()
        other.close()


def test_cancel_expire_and_short_read(tmp_path, monkeypatch):
    path = tmp_path / "data.csv"
    path.write_bytes(b"abc")
    transfer = hosted_download.Download(path, path.name)
    assert transfer.exchange({"action": "cancel", "token": transfer.token}) == {"status": "Cancelled."}
    assert transfer.stream.closed and start(transfer) == {}
    monkeypatch.setattr(hosted_download, "LIFETIME_SECONDS", 0)
    transfer = hosted_download.Download(path, path.name)
    transfer.timer.join(timeout=1)
    assert transfer.stream.closed and start(transfer) == {}
    monkeypatch.setattr(hosted_download, "LIFETIME_SECONDS", 600)
    transfer = hosted_download.Download(path, path.name)
    path.write_bytes(b"a")
    assert start(transfer) == {"status": "The prepared file changed. Prepare it again."}
    assert transfer.stream.closed


def test_local_route_refuses_public_or_cross_site_requests(tmp_path, monkeypatch):
    monkeypatch.setenv("METRICVERITY_STREAM_DOWNLOAD", "1")
    path = tmp_path / "receipt"
    path.write_bytes(b"complete")
    url, revoke = workspace_download.issue(path, "receipt")
    token = url.rsplit("/", 1)[1]

    def request(client, host, site):
        return SimpleNamespace(client=SimpleNamespace(host=client),
                               headers={"host": host, "sec-fetch-site": site},
                               path_params={"token": token})

    try:
        for args in [("127.0.0.1", "public.streamlit.app", "same-origin"),
                     ("192.0.2.1", "127.0.0.1:8882", "same-origin"),
                     ("127.0.0.1", "127.0.0.1:8882", "cross-site")]:
            assert asyncio.run(workspace_download.download(request(*args))).status_code == 404
        local = request("127.0.0.1", "127.0.0.1:8882", "same-origin")

        async def read():
            response = await workspace_download.download(local)
            return b"".join([block async for block in response.body_iterator])

        assert asyncio.run(read()) == b"complete"
        assert asyncio.run(workspace_download.download(local)).status_code == 404
    finally:
        revoke()
