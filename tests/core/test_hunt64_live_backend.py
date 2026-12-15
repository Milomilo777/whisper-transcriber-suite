"""A worker reporting Ready must be able to run the Live chunk entry point."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import live_tab
from core import backends, hardware, live, live_model


@pytest.mark.parametrize(("choice", "device"), [("main", "cpu"), ("auto", "cuda")])
def test_ready_main_engine_can_decode_live_chunks(tmp_path, monkeypatch, choice, device):
    from core import transcriber

    cfg = dict(live_model=choice, whisper_model="tiny", transcribe_backend="whisper_cpp",
               hub_folder=str(tmp_path))
    app = SimpleNamespace(app_config=cfg)
    monkeypatch.setattr(live_tab, "_live_device", lambda config: device)
    slug = live_tab._prepare_live_model(app, "en")
    if slug:
        monkeypatch.setenv(live_model.LIVE_MODEL_ENV, slug)
    else:
        monkeypatch.delenv(live_model.LIVE_MODEL_ENV, raising=False)

    monkeypatch.setattr(transcriber, "config", cfg.copy())
    monkeypatch.setattr(transcriber, "MODEL", None)
    monkeypatch.setattr(transcriber, "MODEL_READY", False)
    monkeypatch.setattr(transcriber, "_ALT_BACKEND", None)
    monkeypatch.setattr(transcriber, "_ALT_BACKEND_NAME", "")
    backend = Mock(spec=backends.Backend)
    backend.name = "whisper_cpp"
    backend.load.return_value = True
    backend.is_ready.return_value = True
    backend.transcribe_to_segments.return_value = (
        [dict(start=0, end=1, text="hello")],
        backends.LanguageInfo(language="en", probability=1.0),
    )
    from core.backends import whisper_cpp

    monkeypatch.setattr(backends, "get_backend", lambda name: backend)
    monkeypatch.setattr(whisper_cpp, "WhisperCppBackend", lambda model_path=None: backend)
    live_model.apply_env_override(transcriber.config)
    assert transcriber.load_existing_model() and transcriber.MODEL_READY
    backend.load.assert_called_once()

    session = live.LiveSession(
        lambda path: transcriber.transcribe_chunk_to_text(path, language="en"),
        str(tmp_path / "session"),
    )
    for number in range(3):
        session._consume_one((number + 1, b"\x00\x10" * 32000, number * 2.0, 16000))
    events = session.drain_events()
    assert not [event.detail for event in events if event.kind == "fatal"]
    assert [event.text for event in events if event.kind == "text"] == ["hello"] * 3
    assert backend.transcribe_to_segments.call_count == 3
    assert backend.transcribe_to_segments.call_args.kwargs["language"] == "en"


@pytest.mark.parametrize("name", ["cloud_stt", "google_cloud_stt"])
def test_live_main_never_sends_capture_to_cloud(monkeypatch, name):
    from core import transcriber

    config = {"transcribe_backend": name}
    monkeypatch.delenv(live_model.LIVE_MODEL_ENV, raising=False)
    monkeypatch.setenv(live_model.LIVE_MAIN_ENV, live_model.main_model_identity(config))
    with pytest.raises(RuntimeError, match="local"):
        live_model.prepare_worker_model(config)
    backend = Mock()
    monkeypatch.setattr(transcriber, "config", config)
    monkeypatch.setattr(transcriber, "MODEL_READY", True)
    monkeypatch.setattr(transcriber, "MODEL", None)
    monkeypatch.setattr(transcriber, "_ALT_BACKEND", backend)
    monkeypatch.setattr(transcriber, "_ALT_BACKEND_NAME", name)
    with pytest.raises(RuntimeError, match="local"):
        transcriber.transcribe_chunk_to_text("private.wav")
    backend.transcribe_to_segments.assert_not_called()
