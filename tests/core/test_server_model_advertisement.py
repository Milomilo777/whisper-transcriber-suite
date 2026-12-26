"""Only advertise a ready language route when the same host accepts it."""

import json

import pytest

from core import transcriber
from tests.core.test_server_language_model import _HEADERS, _installed, _upload
from tests.core.test_server_result_eviction import _Server


@pytest.mark.parametrize("model", ["tiny.en", "tiny"])
def test_ready_persian_model_and_upload_admission_agree(tmp_path, monkeypatch, model):
    monkeypatch.setitem(transcriber.config, "transcribe_backend", "faster_whisper")
    monkeypatch.setitem(transcriber.config, "whisper_model", model)
    _installed(monkeypatch, True)
    with _Server(tmp_path) as server:
        status, payload = server.request("GET", "/api/options")
        assert status == 200
        note = json.loads(payload)["language_models"].get("fa", {})
        if model == "tiny.en":
            assert "fa" not in json.loads(payload)["languages"]
            assert not note
            for code in ("fa", "FA-IR"):
                status, body = server.request("POST", f"/api/language-models/{code}/download", b"")
                assert status == 409 and "English only" in json.loads(body)["error"]
            status, _ = server.request("POST", "/api/language-models/xx/download", b"")
            assert status == 404
        else:
            assert note["ready"] and note["state"] == "ready"
        status, body = server.request("POST", "/api/jobs", _upload({
            "formats": "json", "language": "fa",
        }), _HEADERS)
        assert status == (400 if model == "tiny.en" else 202), body
        if note.get("ready") or note.get("state") == "ready":
            assert status == 202, (note, body)
            job = server.manager.get(json.loads(body)["job_id"])
            assert job.language_model_name == note["name"]


def test_uninstallable_web_offer(monkeypatch):
    from core import optional_deps
    from core.backends import nvidia_asr
    from core.server.httpd import language_model_notes

    monkeypatch.setitem(transcriber.config, "transcribe_backend", "faster_whisper")
    monkeypatch.setattr(nvidia_asr, "_deps_available", lambda: False)
    monkeypatch.setattr(optional_deps, "can_install", lambda: False)
    notes = language_model_notes()
    assert "fa" not in notes and "zh" in notes
    monkeypatch.setattr(optional_deps, "can_install", lambda: True)
    assert "fa" in language_model_notes()
