"""Outgoing completion webhooks: payload shape, SSRF refusal, fire-and-forget.

Hermetic: the only socket bound is a loopback listener, and it is used to
PROVE the SSRF guard refuses loopback (no request may reach it). Delivery
tests inject a ``webhook_sender``, so nothing leaves the machine.
"""
from __future__ import annotations

import http.server
import json
import os
import threading
import time
import urllib.error

import pytest

from core.server import jobs as jobs_mod
from core.server import netguard
from core.server.jobs import (
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_FINISHED,
    Job,
    JobManager,
    post_webhook,
    webhook_payload,
)

from tests.timing import HANG_TIMEOUT


# --- helpers -----------------------------------------------------------------

def _writing_transcribe(task, progress_cb=None, log_cb=None, language_cb=None):
    base, _ = os.path.splitext(task.file_path)
    with open(f"{base}.srt", "w", encoding="utf-8") as f:
        f.write("dummy srt")
    task.output_paths = [f"{base}.srt"]
    if progress_cb:
        progress_cb(100)


def _make_manager(tmp_path, *, transcribe=_writing_transcribe, **kw) -> JobManager:
    mgr = JobManager(
        transcribe,
        jobs_root=str(tmp_path / "server_jobs"),
        record_history=False,
        **kw,
    )
    mgr.start()
    return mgr


@pytest.fixture
def webhook_threads(monkeypatch):
    """Allow negative delivery checks after all dispatched sends finish."""
    threads = []
    start = threading.Thread.start

    def track(thread):
        start(thread)
        if thread.name == "server-webhook":
            threads.append(thread)

    monkeypatch.setattr(threading.Thread, "start", track)
    return threads


def _join_webhook_threads(threads):
    # Call after stopping the manager, so it cannot dispatch any later sends.
    for thread in threads:
        thread.join(timeout=HANG_TIMEOUT)
        assert not thread.is_alive()


def _wait_terminal(mgr: JobManager, job_id: str, timeout: float = HANG_TIMEOUT) -> Job | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = mgr.get(job_id)
        if job is not None and job.status in (
            STATUS_FINISHED, STATUS_ERROR, STATUS_CANCELLED,
        ):
            return job
        time.sleep(0.02)
    return mgr.get(job_id)


def _start_recorder():
    """A loopback HTTP listener that records POSTed (path, body) pairs."""
    received: list[tuple[str, dict]] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length)
            try:
                parsed = json.loads(body.decode("utf-8"))
            except ValueError:
                parsed = {"raw": body.decode("utf-8", "replace")}
            received.append((self.path, parsed))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, format, *args):  # noqa: A002
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, received


class _Recorder:
    def __enter__(self):
        self.server, self.received = _start_recorder()
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/hook"
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


# --- payload -----------------------------------------------------------------

def test_webhook_payload_finished_shape():
    job = Job(
        job_id="abc", kind="upload", formats=["srt", "txt"], language="en",
        source="clip.mp4", status=STATUS_FINISHED, detected_language="fr",
        outputs=[("srt", "/tmp/x/clip.srt"), ("txt", "/tmp/x/clip.txt")],
        created_at=100.0, finished_at=200.0,
    )
    payload = webhook_payload(job)
    assert payload["event"] == "job.finished"
    assert payload["status"] == STATUS_FINISHED
    assert payload["job_id"] == "abc"
    assert payload["source"] == "clip.mp4"
    # Detected language wins over the requested one.
    assert payload["language"] == "fr"
    assert payload["formats"] == ["srt", "txt"]
    assert payload["outputs"] == [
        {"fmt": "srt", "name": "clip.srt"},
        {"fmt": "txt", "name": "clip.txt"},
    ]
    assert payload["error"] == ""
    assert payload["created_at"] == 100.0
    assert payload["finished_at"] == 200.0


def test_webhook_payload_error_shape():
    job = Job(job_id="x", kind="url", formats=["srt"], language="en",
              source="https://example.com/v", status=STATUS_ERROR,
              error="boom")
    payload = webhook_payload(job)
    assert payload["event"] == "job.error"
    assert payload["error"] == "boom"


def test_webhook_payload_carries_the_job_warnings():
    job = Job(job_id="w", kind="upload", formats=["srt"], language="en", source="a.wav",
              status=STATUS_FINISHED)
    job.add_warning("The GPU could not be used, so transcription is running on the CPU.")
    job.add_warning("Second note.")
    payload = webhook_payload(job)
    assert payload["warnings"] == ["The GPU could not be used, so transcription is running on the CPU.",
                                   "Second note."]
    # The very list GET /api/jobs/<id> and the MCP job_status tool show.
    assert payload["warnings"] == job.public_dict()["warnings"]


def test_webhook_payload_always_has_a_warnings_list():
    job = Job(job_id="w", kind="upload", formats=["srt"], status=STATUS_FINISHED)
    assert webhook_payload(job)["warnings"] == []
    failed = Job(job_id="x", kind="url", formats=["srt"], status=STATUS_ERROR, error="boom")
    failed.add_warning("Running on the CPU.")
    assert webhook_payload(failed)["warnings"] == ["Running on the CPU."]


def test_webhook_payload_warnings_are_bounded_deduplicated_and_json():
    job = Job(job_id="w", kind="upload", formats=["srt"], status=STATUS_FINISHED)
    for n in range(30):
        job.add_warning(f"note {n % 12}")
    payload = webhook_payload(job)
    assert len(payload["warnings"]) == jobs_mod.MAX_JOB_WARNINGS
    assert len(set(payload["warnings"])) == len(payload["warnings"])
    assert json.loads(json.dumps(payload))["warnings"] == payload["warnings"]


def test_webhook_payload_warnings_show_no_local_paths():
    job = Job(job_id="w", kind="upload", formats=["srt"], status=STATUS_FINISHED)
    job.add_warning("The GPU library failed: [Errno 2] No such file: "
                    "'C:\\Users\\Owner\\AppData\\x\\cublas.dll'")
    job.add_warning("Could not read /home/someone/models/fa.bin")
    shown = " ".join(webhook_payload(job)["warnings"])
    assert "Owner" not in shown and "AppData" not in shown and "someone" not in shown
    assert "cublas.dll" in shown and "fa.bin" in shown


# --- SSRF guard --------------------------------------------------------------

def test_post_webhook_refuses_loopback_target():
    with _Recorder() as rec:
        post_webhook(rec.url, {"event": "job.finished"})
        assert rec.received == [], "loopback webhook target must be refused"


def test_post_webhook_refuses_metadata_ip():
    # No listener involved: the guard rejects the literal address before any
    # connection attempt, so this must simply return.
    post_webhook("http://169.254.169.254/latest/meta-data/", {"x": 1})


def test_post_webhook_delivers_when_guard_allows(monkeypatch):
    with _Recorder() as rec:
        monkeypatch.setattr(jobs_mod, "is_safe_url", lambda url: True)
        # The receiver is a loopback listener: lift the connect-time check too.
        monkeypatch.setattr(
            netguard, "address_blocked", lambda ip, allow_private=True: False)
        post_webhook(rec.url, {"event": "job.finished", "job_id": "abc"})
        deadline = time.monotonic() + HANG_TIMEOUT
        while time.monotonic() < deadline and not rec.received:
            time.sleep(0.02)
        assert rec.received == [
            ("/hook", {"event": "job.finished", "job_id": "abc"}),
        ]


def test_post_webhook_does_not_follow_redirects(monkeypatch):
    """A 30x must not bounce an allowed URL into an internal address."""
    with _Recorder() as target:
        redirects: list[int] = []

        class _RedirectHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or 0)
                self.rfile.read(length)
                redirects.append(1)
                self.send_response(302)
                self.send_header("Location", target.url)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format, *args):  # noqa: A002
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), _RedirectHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setattr(jobs_mod, "is_safe_url", lambda url: True)
            # The receiver is a loopback listener: lift the connect-time check too.
            monkeypatch.setattr(
                netguard, "address_blocked", lambda ip, allow_private=True: False)
            with pytest.raises(urllib.error.HTTPError):
                post_webhook(
                    f"http://127.0.0.1:{server.server_address[1]}/hook", {})
            assert redirects, "the first endpoint should have been hit"
            assert target.received == [], "redirect target must not be hit"
        finally:
            server.shutdown()
            server.server_close()


# --- JobManager integration --------------------------------------------------

def test_manager_fires_webhook_on_finish(tmp_path):
    calls: list[tuple[str, dict]] = []
    done = threading.Event()

    def sender(url, payload):
        calls.append((url, payload))
        done.set()

    mgr = _make_manager(
        tmp_path, webhook_url="https://example.com/hook",
        webhook_sender=sender)
    try:
        jid = mgr.submit_upload("clip.mp4", b"d", ["srt"])
        assert _wait_terminal(mgr, jid) is not None
        assert done.wait(HANG_TIMEOUT), "webhook was not delivered"
        assert calls[0][0] == "https://example.com/hook"
        assert calls[0][1]["event"] == "job.finished"
        assert calls[0][1]["job_id"] == jid
    finally:
        mgr.stop()


def test_manager_webhook_carries_the_warnings_a_job_collected(tmp_path):
    def warns(task, progress_cb=None, log_cb=None, language_cb=None):
        task.add_warning("Running on the CPU because the GPU could not be used.")
        _writing_transcribe(task, progress_cb, log_cb, language_cb)

    calls: list[dict] = []
    done = threading.Event()

    def sender(url, payload):
        calls.append(payload)
        done.set()

    mgr = _make_manager(tmp_path, transcribe=warns, webhook_url="https://example.com/hook",
                        webhook_sender=sender)
    try:
        jid = mgr.submit_upload("clip.mp4", b"d", ["srt"])
        assert _wait_terminal(mgr, jid) is not None
        assert done.wait(HANG_TIMEOUT), "webhook was not delivered"
        assert calls[0]["warnings"] == ["Running on the CPU because the GPU could not be used."]
        assert calls[0]["warnings"] == mgr.get(jid).public_dict()["warnings"]
    finally:
        mgr.stop()


@pytest.mark.parametrize(("flag", "message"), [
    ("speaker_labels_failed", "Local speaker detection failed or was unavailable."),
    ("speaker_labels_missing", "Speaker detection found no labels for the transcribed speech."),
])
def test_speaker_problem_reaches_status_and_webhook_without_losing_text(tmp_path, flag, message):
    def transcribe(task, *callbacks):
        task.add_warning("Running on the CPU.")
        task.route_warning = "Using the general model."
        setattr(task, flag, True)
        _writing_transcribe(task, *callbacks)

    calls = []
    done = threading.Event()

    def sender(url, payload):
        calls.append(payload)
        done.set()

    mgr = _make_manager(tmp_path, transcribe=transcribe, webhook_url="https://example.com/hook",
                        webhook_sender=sender)
    try:
        jid = mgr.submit_upload("clip.wav", b"audio", ["srt"], options={"diarization_enabled": True})
        job = _wait_terminal(mgr, jid)
        assert job is not None and job.status == STATUS_FINISHED
        assert done.wait(HANG_TIMEOUT)
        status = job.public_dict()
        assert status["warning"] == "Using the general model."
        assert status["warnings"] == calls[0]["warnings"] == ["Running on the CPU.", message]
        with open(mgr.output_path(jid, "srt"), encoding="utf-8") as text:
            assert text.read() == "dummy srt"
    finally:
        mgr.stop()


def test_manager_webhook_of_a_quiet_job_has_an_empty_warnings_list(tmp_path):
    calls: list[dict] = []
    done = threading.Event()

    def sender(url, payload):
        calls.append(payload)
        done.set()

    mgr = _make_manager(tmp_path, webhook_url="https://example.com/hook", webhook_sender=sender)
    try:
        jid = mgr.submit_upload("clip.mp4", b"d", ["srt"])
        assert _wait_terminal(mgr, jid) is not None
        assert done.wait(HANG_TIMEOUT)
        assert calls[0]["warnings"] == []
    finally:
        mgr.stop()


def test_manager_fires_webhook_on_error(tmp_path):
    def boom(task, progress_cb=None, log_cb=None, language_cb=None):
        raise RuntimeError("kaboom")

    calls: list[dict] = []
    done = threading.Event()

    def sender(url, payload):
        calls.append(payload)
        done.set()

    mgr = JobManager(
        boom, jobs_root=str(tmp_path / "server_jobs"),
        record_history=False, webhook_url="https://example.com/hook",
        webhook_sender=sender)
    mgr.start()
    try:
        jid = mgr.submit_upload("clip.mp4", b"d", ["srt"])
        assert _wait_terminal(mgr, jid) is not None
        assert done.wait(HANG_TIMEOUT)
        assert calls[0]["event"] == "job.error"
        assert "kaboom" in calls[0]["error"]
    finally:
        mgr.stop()


def test_manager_does_not_fire_webhook_on_cancel(tmp_path, webhook_threads):
    entered = threading.Event()
    release = threading.Event()

    def slow(task, progress_cb=None, log_cb=None, language_cb=None):
        entered.set()
        if release.wait(HANG_TIMEOUT):
            _writing_transcribe(task, progress_cb, log_cb, language_cb)

    calls: list[dict] = []
    mgr = _make_manager(
        tmp_path, transcribe=slow, webhook_url="https://example.com/hook",
        webhook_sender=lambda url, payload: calls.append(payload))
    try:
        first_id = mgr.submit_upload("a.mp4", b"d", ["srt"])
        assert entered.wait(HANG_TIMEOUT)
        jid = mgr.submit_upload("b.mp4", b"d", ["srt"])
        assert mgr.cancel(jid) is True
        release.set()
        cancelled = _wait_terminal(mgr, jid)
        assert cancelled is not None and cancelled.status == STATUS_CANCELLED
        finished = _wait_terminal(mgr, first_id)
        assert finished is not None and finished.status == STATUS_FINISHED
    finally:
        release.set()
        mgr.stop()
    _join_webhook_threads(webhook_threads)
    assert all(c["job_id"] != jid for c in calls)
    assert [c["job_id"] for c in calls] == [first_id]


def test_manager_does_not_fire_when_no_url(tmp_path, webhook_threads):
    calls: list[dict] = []
    mgr = _make_manager(
        tmp_path, webhook_sender=lambda url, payload: calls.append(payload))
    try:
        jid = mgr.submit_upload("clip.mp4", b"d", ["srt"])
        finished = _wait_terminal(mgr, jid)
        assert finished is not None and finished.status == STATUS_FINISHED
    finally:
        mgr.stop()
    _join_webhook_threads(webhook_threads)
    assert calls == []


def test_webhook_sender_exception_is_swallowed(tmp_path):
    def sender(url, payload):
        raise RuntimeError("endpoint down")

    mgr = _make_manager(
        tmp_path, webhook_url="https://example.com/hook",
        webhook_sender=sender)
    try:
        jid = mgr.submit_upload("clip.mp4", b"d", ["srt"])
        job = _wait_terminal(mgr, jid)
        assert job is not None and job.status == STATUS_FINISHED
    finally:
        mgr.stop()


def test_slow_webhook_does_not_block_job_completion(tmp_path):
    """A hanging endpoint must not stall the single job worker."""
    release = threading.Event()
    entered = threading.Event()

    def sender(url, payload):
        entered.set()
        release.wait(HANG_TIMEOUT)

    mgr = _make_manager(
        tmp_path, webhook_url="https://example.com/hook",
        webhook_sender=sender)
    try:
        jid = mgr.submit_upload("clip.mp4", b"d", ["srt"])
        job = _wait_terminal(mgr, jid)
        # The job reached its terminal state while the sender is still hung.
        assert job is not None and job.status == STATUS_FINISHED
        assert entered.wait(HANG_TIMEOUT)
        assert not release.is_set()
    finally:
        release.set()
        mgr.stop()


def test_manager_default_sender_refuses_loopback(tmp_path, webhook_threads):
    """The production sender (no injection) must apply the SSRF guard."""
    with _Recorder() as rec:
        mgr = _make_manager(tmp_path, webhook_url=rec.url)
        try:
            jid = mgr.submit_upload("clip.mp4", b"d", ["srt"])
            finished = _wait_terminal(mgr, jid)
            assert finished is not None and finished.status == STATUS_FINISHED
        finally:
            mgr.stop()
        assert len(webhook_threads) == 1
        _join_webhook_threads(webhook_threads)
        assert rec.received == []

@pytest.mark.parametrize("render", ["", "raw", "uvr:abc"])
def test_voice_fallback_reaches_phone(tmp_path, render):
    def transcribe(task, *callbacks):
        task.vocal_render = render
        _writing_transcribe(task, *callbacks)

    mgr = _make_manager(tmp_path, transcribe=transcribe)
    try:
        jid = mgr.submit_upload("clip.wav", b"audio", ["srt"], options={"demucs_enabled": bool(render)})
        job = _wait_terminal(mgr, jid)
        assert job.status == STATUS_FINISHED
        assert job.public_dict().get("warnings", []) == (
            ["The voice could not be separated from the music"] if render == "raw" else [])
    finally:
        mgr.stop()
