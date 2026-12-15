"""An existing viewer should identify the provider that handles its next action."""
from types import SimpleNamespace

from app.dialogs import advanced, transcript_viewer as tv
from core import _threads, config, llm
from tests.app.test_ai_worker_startup import viewer
from tests.core.test_advanced_model_change import _V, _advanced_fake, _fake_app


def test_saved_provider_change_reaches_open_viewer_status(tmp_path, monkeypatch):
    cfg = dict(ai_enabled=True, llm_provider="local", whisper_model="small",
               transcribe_backend="faster_whisper", telemetry_opt_in=False)
    app, _ = _fake_app(cfg)
    state = viewer()
    state.master = app
    state.language = "en"
    state._llm_runner = state._llm_runner_cache_key = None
    labels = []
    state._ai_status_var = SimpleNamespace(set=labels.append)
    for name in ("_app_config", "_refresh_ai_status", "_get_llm_runner",
                 "_full_transcript_text", "_run_ai_task"):
        setattr(state, name, getattr(tv.TranscriptViewer, name).__get__(state))
    monkeypatch.setitem(tv._OPEN_VIEWERS, "talk", state)
    state.winfo_exists = lambda: True
    state._refresh_ai_status()
    assert "local" in labels[-1]

    dialog = _advanced_fake(app, chosen_label="Small", slug_map={"Small": "small"})
    dialog._ai_enabled = _V(True)
    dialog._llm_provider_display = _V(advanced._llm_provider_label("remote"))
    dialog._llm_remote_model = _V("new-model")
    dialog._llm_remote_base_url = _V("https://example.invalid/v1")
    monkeypatch.setattr(advanced, "save_config", lambda cfg: None)
    advanced.AdvancedDialog._save_and_close(dialog)
    assert cfg["llm_provider"] == "remote"
    assert "remote" in labels[-1] and "new-model" in labels[-1]

    seen = []

    def respond(self, url, request):
        seen.append((self.cfg.model, labels[-1]))
        return b'{"choices":[{"message":{"content":"Summary"}}]}'

    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kw: target())
    monkeypatch.setattr(llm.offline, "is_offline", lambda *args: False)
    monkeypatch.setattr(llm.RemoteLLMRunner, "_post_once", respond)
    tv.TranscriptViewer._run_summarise(state)
    assert len(seen) == 1 and seen[0][0] == "new-model"
    assert "remote" in seen[0][1] and "new-model" in seen[0][1]


def test_active_request_keeps_its_provider_until_finished(monkeypatch):
    cfg = dict(ai_enabled=True, llm_provider="remote", llm_remote_model="current",
               llm_remote_base_url="https://example.invalid/v1")
    state = viewer()
    state.master = SimpleNamespace(app_config=cfg)
    state._llm_runner = state._llm_runner_cache_key = None
    labels = []
    state._ai_status_var = SimpleNamespace(set=labels.append)
    state.winfo_exists = lambda: True
    for name in ("_app_config", "_refresh_ai_status", "_get_llm_runner"):
        setattr(state, name, getattr(tv.TranscriptViewer, name).__get__(state))
    monkeypatch.setitem(tv._OPEN_VIEWERS, "current", state)
    state._set_ai_buttons_busy(True)
    cfg["llm_provider"] = "local"
    tv.refresh_ai_status(state.master)
    assert "remote" in labels[-1]
    assert isinstance(state._get_llm_runner()[0], llm.RemoteLLMRunner)
    state._set_ai_buttons_busy(False)
    assert "local" in labels[-1]
