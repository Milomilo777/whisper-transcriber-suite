"""Reference validation can finish after the confirmation panel is locked."""
from app.widgets import voice_clone_tab as tab
from core import _threads, synthetic_audio, voice_clone
from tests.app.test_voice_clone_tab import (
    LONG, _build, _confirm_shown, _engine, _tick, fakes, no_dialogs, root,
)
from tests.core.test_tts_job import _write_wav


def test_replacing_a_checked_clip_requires_reselection(root, fakes, tmp_path, monkeypatch, no_dialogs):
    app = _build(root, fakes)
    _engine(app, tab._ENGINE_OMNI, LONG, mode=tab._MODE_CLONE)
    monkeypatch.setattr(voice_clone, "validate_reference_sample", lambda path: None)
    path = str(tmp_path / "sample.wav")
    _write_wav(path, 5, value=1)
    tab._validate_and_add_sample(app, path)
    for _ in range(2):
        _tick(app)
        _write_wav(path, 5, value=2)
        app.vc_generate_btn.invoke()
        assert not app.vc_consent_var.get()
        assert not _confirm_shown(app)
        assert not fakes["generate"]


def test_late_clip_cannot_change_locked_selection_under_start(
        root, fakes, tmp_path, monkeypatch, no_dialogs):
    app = _build(root, fakes)
    _engine(app, tab._ENGINE_OMNI, LONG, mode=tab._MODE_CLONE)
    monkeypatch.setattr(synthetic_audio, "consent_log_path", lambda: tmp_path / "consent.jsonl")
    monkeypatch.setattr(voice_clone, "validate_reference_sample", lambda path: None)
    a, b = str(tmp_path / "a.wav"), str(tmp_path / "b.wav")
    _write_wav(a, 5, value=1)
    _write_wav(b, 5, value=2)
    tab._validate_and_add_sample(app, a)
    _tick(app)
    assert app.vc_samples == [a] and app.vc_consent_var.get()

    checks = []
    with monkeypatch.context() as pending:
        pending.setattr(_threads, "safe_thread", lambda fn, **kwargs: checks.append(fn))
        tab._validate_and_add_sample(app, b)
    app.vc_generate_btn.invoke()
    assert not fakes["generate"]
    check, = checks
    check()
    assert not no_dialogs
    if not _confirm_shown(app) or app.vc_confirm_start_btn.instate(["disabled"]):
        assert not fakes["generate"]
        return  # Waiting for validation or asking the user again is safe.

    shown = [synthetic_audio.sha256_file(path) for path in app.vc_samples]
    accepted = app.vc_consent_var.get()
    app.vc_confirm_start_btn.invoke()
    assert not no_dialogs
    assert fakes["generate"]
    request = fakes["generate"][0]
    used = [synthetic_audio.sha256_file(path) for path in request["samples"]]
    assert (used, request["consent_accepted"]) == (shown, accepted)
    assert app.vc_samples == [a, b]
    assert not app.vc_consent_var.get()
