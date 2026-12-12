"""Only advertise a ready language route when the same host accepts it."""

import json

from core import transcriber
from tests.core.test_server_language_model import _HEADERS, _installed, _upload
from tests.core.test_server_result_eviction import _Server


def test_ready_persian_model_and_upload_admission_agree(tmp_path, monkeypatch):
    monkeypatch.setitem(transcriber.config, "transcribe_backend", "faster_whisper")
    monkeypatch.setitem(transcriber.config, "whisper_model", "tiny.en")
    _installed(monkeypatch, True)
    with _Server(tmp_path) as server:
        status, payload = server.request("GET", "/api/options")
        assert status == 200
        note = json.loads(payload)["language_models"].get("fa", {})
        status, body = server.request("POST", "/api/jobs", _upload({
            "formats": "json", "language": "fa",
        }), _HEADERS)
        assert status in (202, 400), body
        if note.get("ready") or note.get("state") == "ready":
            assert status == 202, (note, body)
            job = server.manager.get(json.loads(body)["job_id"])
            assert job.language_model_name == note["name"]
