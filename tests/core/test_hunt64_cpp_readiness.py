"""A successful import alone cannot make whisper.cpp ready to transcribe."""

from core.backends import availability, whisper_cpp


def test_deep_probe_requires_the_model_the_worker_will_open(tmp_path, monkeypatch):
    monkeypatch.setattr(whisper_cpp, "is_available", lambda: True)
    monkeypatch.setattr(whisper_cpp, "default_model_path", lambda: tmp_path / "missing.bin")

    status = availability.engine_status("whisper_cpp", {}, deep=True)
    backend = whisper_cpp.WhisperCppBackend()
    assert not backend.load()
    assert "missing" in backend.get_error().lower()
    assert not status.ready, availability.format_engine_status(status)
    assert status.blocked
    assert not availability.engine_status("whisper_cpp", {}, deep=False).ready
    monkeypatch.setattr(whisper_cpp, "DEFAULT_MODEL_SIZE_BYTES", 4)
    whisper_cpp.default_model_path().write_bytes(b"done")
    assert availability.engine_status("whisper_cpp", {}, deep=True).ready


def test_engine_pickers_stay_usable_before_any_download():
    from types import SimpleNamespace

    from app.app import App
    from app.dialogs.advanced import AdvancedDialog
    from tests.core.test_engine_greying import _bare_app, _Combo, _Var

    pending = {
        name: availability.EngineStatus(name, False, blocked=name != "faster_whisper")
        for name in availability.KNOWN_ENGINES
    }
    label = availability.VALUE_TO_LABEL["faster_whisper"]
    combo = _Combo(state="disabled")
    app = _bare_app(App, engine_label=label, engine_combo=combo, deep=pending)
    App._refresh_engine_picker_labels(app)
    assert combo.state == "readonly"
    dialog = SimpleNamespace(
        _engine_combo=_Combo(state="disabled"), _engine_deep_statuses=pending,
        _effective_config=lambda: {}, _selected_backend=lambda: "faster_whisper",
        _backend_display=_Var(label),
    )
    AdvancedDialog._refresh_engine_combo_values(dialog)
    assert dialog._engine_combo.state == "readonly"


def test_download_refreshes_main_picker_after_advanced_closed(monkeypatch):
    from types import SimpleNamespace

    from app.dialogs.advanced import AdvancedDialog
    from core import _threads

    posted, refreshed = [], []
    app = SimpleNamespace(app_config={}, post_to_main=posted.append, log_threadsafe=lambda text: None,
                          _refresh_engine_selector=lambda: refreshed.append(True))
    dialog = SimpleNamespace(app=app, winfo_exists=lambda: False)
    monkeypatch.setattr(_threads, "safe_thread", lambda fn, name: fn())
    monkeypatch.setattr(whisper_cpp, "download_default_model", lambda log, dest: "model")
    AdvancedDialog._download_whisper_cpp_model(dialog)
    assert len(posted) == 1
    posted[0]()
    assert refreshed == [True]
