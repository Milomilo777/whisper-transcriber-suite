"""Windowless model failure, retry and low-space resume checks."""
import io
import threading
import urllib.error
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import model_download as ui
from core import model_download as md, verified_download as vd
from tests.core.test_model_download import PAYLOAD, REPO, Server, entry


@pytest.mark.parametrize("cause,advice", [
    ("HTTP 404", "another model"),
    ("HTTP 429", "Wait a moment"),
    ("HTTP 503", "Wait a moment"),
    ("download does not match its pinned checksum", "verification"),
    ("[WinError 10061] blocked", "network"),
    ("[WinError 10050] A socket operation encountered a dead network", "network"),
    ("[WinError 10053] An established connection was aborted", "network"),
    ("[WinError 10054] An existing connection was forcibly closed by the remote host", "network"),
    ("[WinError 10060] The connected party did not properly respond", "network"),
    ("Remote end closed connection without response", "network"),
])
def test_explain_failure(cause, advice):
    error = f"Model download (example) failed: {cause}. Tried: huggingface.co."
    assert ui.classify_model_download_error(error) == "network"
    assert advice in ui.model_download_next_step("network", error)
    assert ui.classify_model_download_error("HTTP 4040") == "unknown"


@pytest.mark.parametrize("status", [404, 503])
def test_one_private_log_line(tmp_path, monkeypatch, caplog, status):
    folder = tmp_path / "private-می‌خواهم-中文"
    cfg = {"model": {"name": "fixture", "hf_repo": REPO}, "model_path": str(folder)}
    monkeypatch.setattr(ui, "load_config", lambda: cfg)
    monkeypatch.setattr(md, "load_manifest", lambda: {REPO: entry()})
    dialog = SimpleNamespace(events=Queue(), cancel_event=threading.Event(), not_writable_dir=None)
    with Server(actions=[{"status": status}] * 8) as server:
        client = md.ModelDownloader(hosts=[server.url], retry_delays=())
        monkeypatch.setattr(md, "ModelDownloader", lambda: client)
        ui.ModelDownloadDialog._worker(dialog)
    lines = [s for s in caplog.messages if "class=network" in s]
    assert len(lines) == 1 and f"http={status}" in lines[0] and "host=127.0.0.1" in lines[0]
    assert "private" not in lines[0] and REPO not in lines[0]


@pytest.mark.parametrize("header,first", [("20", 20), ("60", 60), ("bad", 1)])
def test_retry_after_and_shared_budget(tmp_path, monkeypatch, header, first):
    now = [0.]
    monkeypatch.setattr(md, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: 0))
    client = md.ModelDownloader()
    requests = []
    waits = []

    def fail(url, headers, cancel, *, probe=False):
        if not probe:
            requests.append(now[0])
        raise urllib.error.HTTPError(url, 429, "", {} if probe else {"Retry-After": header}, io.BytesIO())

    def wait(delay, cancel):
        waits.append(delay)
        now[0] += delay

    monkeypatch.setattr(client, "_open", fail)
    monkeypatch.setattr(client, "_wait", wait)
    with pytest.raises(md.mm.HuggingFaceDownloadError, match="HTTP 429"):
        client.download(REPO, tmp_path, entry())
    assert now[0] <= 60 and waits[0] == first
    assert client.retrying.is_set()
    if first == 20:
        assert requests[:2] == [0, 20]


@pytest.mark.parametrize("damaged", [True, False])
def test_only_tail_space_needed(tmp_path, monkeypatch, damaged):
    prefix = PAYLOAD[:-1024]
    part = tmp_path / "model.bin.part"
    part.write_bytes(b"x" * len(prefix) if damaged else prefix)
    free = vd._FREE_SPACE_MARGIN + 1024
    monkeypatch.setattr(vd.shutil, "disk_usage", lambda _: SimpleNamespace(free=free))
    with Server() as server:
        client = md.ModelDownloader(hosts=[server.url])
        if damaged:
            with pytest.raises(md.mm.InsufficientDiskSpace):
                client.download(REPO, tmp_path, entry())
            assert not (tmp_path / "model.bin").exists()
        else:
            assert client.download(REPO, tmp_path, entry())
            assert (tmp_path / "model.bin").read_bytes() == PAYLOAD
        assert [r for _, r in server.gets] == [f"bytes={len(prefix)}-"]


def test_slow_notice_before_rate_floor(monkeypatch):
    now = [0.]
    client = md.ModelDownloader()
    monkeypatch.setattr(md, "time", SimpleNamespace(monotonic=lambda: now[0]))
    client._rate_clock = lambda: now[0]

    def moving(*args):
        for second in range(1, 120):
            now[0] = second
            client._rate.received += 1024
            client._rate.check()
            if second == 14:
                assert client.retrying.is_set()

    monkeypatch.setattr(client, "_fetch", moving)
    client._transfer("https://example.org", md.Path("absent-test.part"), entry().files["model.bin"], None)


def test_retry_notice_survives_feed_and_cancel_wins():
    dialog = ui.ModelDownloadDialog.__new__(ui.ModelDownloadDialog)
    dialog.status_var = Mock()
    dialog.size_var = Mock()
    dialog._rates = []
    dialog.cancel_event = threading.Event()
    dialog.cancel_btn = Mock()
    dialog._apply_progress({"retrying": True})
    tick = dict(downloaded=100, total=200, retained=100, status="Downloading model...")
    dialog._apply_progress(tick)
    assert "Still trying" in dialog.status_var.set.call_args.args[0]
    dialog.cancel()
    dialog._apply_progress(tick)
    assert "Cancelling" in dialog.status_var.set.call_args.args[0]


def test_changed_prefix_must_not_be_truncated(tmp_path, monkeypatch):
    path = tmp_path / "model.bin.part"
    path.write_bytes(b"saved")
    monkeypatch.setattr(vd.shutil, "disk_usage", lambda _: SimpleNamespace(free=vd._FREE_SPACE_MARGIN))
    identity = vd.prepare_part(path, 5)
    with path.open("ab") as stream:
        stream.write(b" new")
    with pytest.raises(vd.DownloadError):
        with vd.open_part(path, 5, prepared=identity):
            pass
    assert path.read_bytes() == b"saved new"


def test_copy_time_is_not_idle_network_time(tmp_path, monkeypatch):
    now = [0.]
    monkeypatch.setattr(md, "time", SimpleNamespace(monotonic=lambda: now[0]))
    (tmp_path / "model.bin.part").write_bytes(PAYLOAD[:1024])
    copy = vd._copy_prefix

    def slow(*args, **kwargs):
        now[0] += 65
        return copy(*args, **kwargs)

    monkeypatch.setattr(vd, "_copy_prefix", slow)
    with Server() as server:
        assert md.ModelDownloader(hosts=[server.url]).download(REPO, tmp_path, entry())


def test_head_retry_after_preserves_status(tmp_path, monkeypatch):
    now = [0.]
    monkeypatch.setattr(md, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: 0))
    client = md.ModelDownloader()

    def probe(url, headers, cancel, *, probe=False):
        assert probe
        now[0] += 2
        raise urllib.error.HTTPError(url, 503, "", {"Retry-After": "60"}, io.BytesIO())

    monkeypatch.setattr(client, "_open", probe)
    monkeypatch.setattr(client, "_wait", lambda delay, cancel: now.__setitem__(0, now[0] + delay))
    with pytest.raises(md.mm.HuggingFaceDownloadError, match="HTTP 503"):
        client.download(REPO, tmp_path, entry())
    assert client.http_status == 503 and now[0] <= 60


def test_nonlocal_prefix_does_not_use_space_shortcut(tmp_path, monkeypatch):
    path = tmp_path / "model.bin.part"
    path.write_bytes(b"saved")
    monkeypatch.setattr(vd, "_local_prefix", lambda *args: False)
    monkeypatch.setattr(vd.shutil, "disk_usage", lambda _: SimpleNamespace(free=vd._FREE_SPACE_MARGIN))
    with pytest.raises(vd.DownloadError, match="free disk space"):
        vd.prepare_part(path, 5)
    assert path.read_bytes() == b"saved"


def test_cancel_during_connection_setup(tmp_path, monkeypatch):
    waiting, release, cancel = threading.Event(), threading.Event(), threading.Event()
    result = []

    def block(self):
        waiting.set()
        release.wait(5)
        raise TimeoutError

    monkeypatch.setattr(md.http.client.HTTPConnection, "connect", block)
    client = md.ModelDownloader(hosts=["http://127.0.0.1:1"])
    worker = threading.Thread(target=lambda: result.append(client.download(
        REPO, tmp_path, entry(), cancel_event=cancel)))
    worker.start()
    try:
        assert waiting.wait(3)
        cancel.set()
        worker.join(1)
        assert result == [False]
    finally:
        release.set()
        worker.join(3)


def test_fast_small_chunks_clear_retry(tmp_path):
    with Server(actions=[{"status": 503}]) as server:
        client = md.ModelDownloader(hosts=[server.url], retry_delays=(0,), chunk_size=8192)
        events = []
        client.on_retry = events.append
        assert client.download(REPO, tmp_path, entry())
        assert events == [True, False]


def test_expired_probe_does_not_send_late_head(monkeypatch):
    now = [0.]
    monkeypatch.setattr(md, "time", SimpleNamespace(monotonic=lambda: now[0]))
    connect = md.socket.create_connection

    def slow(*args, **kwargs):
        now[0] += 6
        return connect(*args, **kwargs)

    monkeypatch.setattr(md.socket, "create_connection", slow)
    with Server() as server:
        assert not md.ModelDownloader()._probe(server.url, server.url, None)
    assert not server.heads


def test_slow_digest_of_stale_prefix_still_allows_clean_get(tmp_path, monkeypatch):
    now = [0.]
    monkeypatch.setattr(md, "time", SimpleNamespace(monotonic=lambda: now[0]))
    (tmp_path / "model.bin.part").write_bytes(b"x" * len(PAYLOAD))
    with Server() as server:
        client = md.ModelDownloader(hosts=[server.url])
        digest = client._digest

        def slow(*args):
            now[0] += 65
            return digest(*args)

        monkeypatch.setattr(client, "_digest", slow)
        assert client.download(REPO, tmp_path, entry())
        assert [r for _, r in server.gets] == [None]
        assert (tmp_path / "model.bin").read_bytes() == PAYLOAD
