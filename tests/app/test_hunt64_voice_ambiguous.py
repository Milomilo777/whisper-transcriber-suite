"""A matching script and speed need not identify a unique saved voice."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import voice_clone_tab as tab
from core import synthetic_audio, tts_job, tts_plan
from tests.core.test_tts_job import FakeEngine, _write_wav


def test_no_implicit_voice_choice_when_two_jobs_match(tmp_path, monkeypatch):
    monkeypatch.setattr(tts_plan, "output_root", lambda: tmp_path)
    text = ("A sentence for the narrator. " * 45).strip()
    settings = {"mode": "clone", "language": ""}
    jobs = []
    for index in (1, 2):
        clip = tmp_path / f"speaker-{index}.wav"
        _write_wav(str(clip), 4, value=index)
        voice = dict(settings, references=[synthetic_audio.sha256_file(clip)])
        job = tts_job.open_job("omnivoice", text, voice, 1.0)
        job.keep_references([str(clip)])
        clip.unlink()
        jobs.append(job)
    first, second = sorted(jobs, key=lambda job: job.folder.name)
    tts_job.run(first, FakeEngine())
    stop = threading.Event()
    with pytest.raises(tts_job.Cancelled):
        tts_job.run(second, FakeEngine(1, stop), cancel_event=stop)
    assert first.finished and second.done

    app = SimpleNamespace(vc_samples=[], vc_mode_var=Mock(), vc_lang_value_var=Mock(),
                          vc_consent_var=Mock(), vc_samples_listbox=Mock(), vc_status_var=Mock())
    app.vc_mode_var.get.return_value = "clone"
    app.vc_lang_value_var.get.return_value = ""
    monkeypatch.setattr(tab, "_sync_generate_state", lambda owner: None)
    monkeypatch.setattr(tab, "show_error", Mock())
    assert not tab._offer_kept_clips(app, text, 1.0)
    app.vc_consent_var.set.assert_not_called()
    assert not app.vc_samples, "Neither saved speaker was selected by the user"
    assert tts_job.find_kept_references("omnivoice", text, settings, 1.0) is None
