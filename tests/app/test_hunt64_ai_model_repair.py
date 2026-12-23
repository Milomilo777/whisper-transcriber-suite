"""Install AI model must distinguish the pinned model from a partial restore."""
import dataclasses
import hashlib
import io
from types import SimpleNamespace

import pytest

from app.dialogs import transcript_viewer as tv
from core import llama_runtime, llm


def _model(tmp_path, monkeypatch, content: bytes) -> llm.LocalModel:
    monkeypatch.setattr(llm, "model_dir", lambda: tmp_path)
    monkeypatch.setattr(llm.offline, "require_online", lambda *args: None)
    model = dataclasses.replace(
        llm.LOCAL_MODELS[0], size=len(content), sha256=hashlib.sha256(content).hexdigest())
    monkeypatch.setattr(llm, "LOCAL_MODELS", (model,))
    monkeypatch.setattr(llm, "_total_ram_mb", lambda: 16_000)
    monkeypatch.setattr(llama_runtime, "unsupported_reason", lambda *_a: "")
    return model


def test_a_truncated_model_is_not_ready_and_is_downloaded_again(tmp_path, monkeypatch):
    model = _model(tmp_path, monkeypatch, b"verified default")
    model.path.write_bytes(b"verified")
    monkeypatch.setattr(llama_runtime, "installed_server", lambda: tmp_path / "llama-server")
    monkeypatch.setattr(llm, "runtime_available", lambda: False)
    state = SimpleNamespace(
        _llm_runner=None, _llm_runner_cache_key=None,
        _app_config=lambda: {"ai_enabled": True, "llm_provider": "local"},
    )
    runner, reason = tv.TranscriptViewer._get_llm_runner(state)
    assert runner is None and reason
    plan = llm.local_ai_plan()
    assert not plan.model_present and plan.size == model.size


def test_install_repairs_wrong_bytes_once_and_reuses_verified_default(tmp_path, monkeypatch):
    expected = b"verified default"
    model = _model(tmp_path, monkeypatch, expected)
    model.path.write_bytes(b"x" * len(expected))
    requests = []

    class Response(io.BytesIO):
        status = 200
        headers = {"content-length": str(len(expected))}

        def getheader(self, name, default=None):
            return self.headers.get(name.lower(), default)

    def download(*args, **kwargs):
        requests.append(True)
        return Response(expected)

    monkeypatch.setattr(llm.verified_download, "_opener", SimpleNamespace(open=download))
    plan = llm.LocalAIPlan(None, model, llm.is_model_present(model.path))
    assert plan.model_present
    llm.install_local_ai(plan)
    assert model.path.read_bytes() == expected
    llm.install_local_ai(plan)
    assert requests == [True]


def test_an_engine_that_does_not_start_is_told_before_the_model_every_time(tmp_path, monkeypatch):
    model = _model(tmp_path, monkeypatch, b"verified default")
    engine = SimpleNamespace(size=10)
    monkeypatch.setattr(llama_runtime, "install_runtime", lambda **_kw: tmp_path / "llama-server")
    monkeypatch.setattr(llama_runtime, "installed_server", lambda: tmp_path / "llama-server")

    def broken(_exe):
        raise RuntimeError("VC++ runtime")

    monkeypatch.setattr(llama_runtime, "server_version", broken)
    monkeypatch.setattr(llm.verified_download, "download_verified", lambda *_a, **_kw: pytest.fail("downloaded"))
    for part in (engine, None):  # the second try finds the engine unpacked
        with pytest.raises(RuntimeError, match="VC"):
            llm.install_local_ai(llm.LocalAIPlan(part, model, False))  # type: ignore[arg-type]


def test_a_corrupt_model_that_cannot_be_downloaded_stays_reported(tmp_path, monkeypatch):
    model = _model(tmp_path, monkeypatch, b"verified default")
    model.path.write_bytes(b"x" * model.size)

    def refuse(*args, **kwargs):
        raise OSError("download unavailable")

    monkeypatch.setattr(llm.verified_download, "_opener", SimpleNamespace(open=refuse))
    with pytest.raises(RuntimeError, match="download unavailable"):
        llm.install_local_ai(llm.LocalAIPlan(None, model, True))
    assert model.path.read_bytes() == b"x" * model.size
