"""A finished result can expire between planning and confirmation."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import voice_clone_tab as tab
from core import _threads, config, tts_job, tts_kokoro, tts_plan, voice_clone
from tests.core.test_tts_job import TEXT, VOICE, FakeEngine, _open
from tests.core.test_voice_clone_sweep_ownership import _age


def test_use_finished_file_never_reports_a_vanished_wav(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "user_cache_dir", lambda: tmp_path)
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    monkeypatch.setattr(tts_kokoro, "is_downloaded", lambda: True)
    job = _open(tts_plan.output_root())
    tts_job.run(job, FakeEngine())
    _age(job.folder, days=6)
    plan = tab._make_plan("kokoro", TEXT, 1.0, VOICE)
    assert plan.job.finished and plan.job.output_path.is_file()

    app = SimpleNamespace(vc_plan=plan, vc_confirm_open=True, vc_last_output=None,
                          post_to_main=lambda fn: fn(),
                          vc_progress=Mock(), vc_play_btn=Mock(), vc_save_btn=Mock(),
                          vc_status_var=Mock())
    for name in ("_finish", "_close_confirm", "_show_confirm", "show_error", "_start"):
        monkeypatch.setattr(tab, name, Mock())
    _age(job.folder, days=8)
    voice_clone.sweep_old_session_dirs()
    assert not job.output_path.exists()
    monkeypatch.setattr(_threads, "safe_thread", lambda fn, **kw: fn())
    tab._confirm_start(app)
    assert app.vc_last_output is None or Path(app.vc_last_output).is_file()
    tab.show_error.assert_called_once()
    tab._start.assert_not_called()


@pytest.mark.parametrize("error", [PermissionError(), OverflowError("invalid frame count")])
def test_finished_recheck_always_delivers_read_errors(monkeypatch, error):
    job = SimpleNamespace(reuse_finished=Mock(side_effect=error))
    plan = SimpleNamespace(job=job)
    app = SimpleNamespace(vc_status_var=Mock(), post_to_main=lambda fn: fn())
    monkeypatch.setattr(_threads, "safe_thread", lambda fn, **kw: fn())
    monkeypatch.setattr(tab, "_generate_failed", Mock())
    monkeypatch.setattr(tab, "_use_finished", Mock())
    tab._check_finished(app, plan)
    assert not app.vc_planning
    tab._generate_failed.assert_called_once()
    assert tab._generate_failed.call_args.args[1]
    tab._use_finished.assert_not_called()
