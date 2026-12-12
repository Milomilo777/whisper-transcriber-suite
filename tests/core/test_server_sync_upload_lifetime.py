"""The synchronous request should release its upload before waiting for inference."""

from pathlib import Path

from core.server.httpd import JobRequestHandler
from tests.core.test_server_openai import _RunningServer, _post_transcription


def test_upload_spool_is_gone_before_synchronous_wait(tmp_path, monkeypatch):
    receive = JobRequestHandler._receive_upload
    wait = JobRequestHandler._wait_for_job
    spool = []
    held = []

    def remember(self, boundary):
        upload = receive(self, boundary)
        spool.append(Path(upload.tmp_path))
        return upload

    def observe(self, job):
        held.append(spool[-1].exists())
        return wait(self, job)

    monkeypatch.setattr(JobRequestHandler, "_receive_upload", remember)
    monkeypatch.setattr(JobRequestHandler, "_wait_for_job", observe)
    with _RunningServer(tmp_path) as server:
        status, _, body = _post_transcription(server, {"model": "whisper-1"})
    assert status == 200, body
    assert held == [False]
