"""A transient inability to read a saved take is not a Start over request."""
import threading
import wave
from types import SimpleNamespace

import pytest

from app.widgets import voice_clone_tab as tab
from core import synthetic_audio, tts_job, tts_kokoro, tts_plan
from tests.core.test_tts_job import VOICE, FakeEngine, _write_wav


def test_unreadable_output_is_not_automatically_replaced(tmp_path, monkeypatch):
    text = ("Please read this sentence. " * 90).strip()
    monkeypatch.setattr(tts_plan, "output_root", lambda: tmp_path)
    monkeypatch.setattr(tts_plan, "free_bytes", lambda path: 10**10)
    monkeypatch.setattr(tts_kokoro, "is_downloaded", lambda: True)
    calibration = tts_plan.Calibration("kokoro", "cpu", "v", "cpu", 160, 10, 2, 1, "run", "")
    monkeypatch.setattr(tts_plan, "load_calibration", lambda *args: calibration)
    job = tts_job.open_job("kokoro", text, VOICE, 1.0)
    assert len(job.pieces) > 1
    tts_job.run(job, FakeEngine())
    original = job.output_path.read_bytes()
    blocked = True
    open_wave = wave.open

    def locked(path, mode):
        if blocked and mode == "rb" and str(path) == str(job.output_path):
            raise PermissionError("Another program is using the result")
        return open_wave(path, mode)

    def speak(piece, path, progress):
        nonlocal blocked
        blocked = False
        _write_wav(path, 1, value=42)
        synthetic_audio.tag_wav(path)
        return 0.1

    monkeypatch.setattr(wave, "open", locked)
    monkeypatch.setattr(tab, "_show_confirm", lambda owner: None)  # No restart approved.
    monkeypatch.setattr(tab, "_start", lambda owner: tts_job.run(owner.vc_plan.job, speak))
    plan = tab._make_plan("kokoro", text, 1.0, VOICE)
    assert not tts_plan.needs_confirm(plan.estimate)
    tab._on_plan(SimpleNamespace(), plan, threading.Event())
    assert not tab._can_start(plan)
    with pytest.raises(PermissionError):
        tts_job.run(plan.job, speak)
    assert job.output_path.read_bytes() == original
