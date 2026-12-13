"""Start over may fail or pause, but it must not silently reuse old speech."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import voice_clone_tab as tab
from core import tts_job, tts_plan
from tests.core.test_tts_job import TEXT, FakeEngine, _open


def test_start_over_does_not_reuse_undeleted_voice_pieces(tmp_path, monkeypatch):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    monkeypatch.setattr(tts_plan, "free_bytes", lambda path: 10**10)
    monkeypatch.setattr(tts_plan, "output_root", lambda: tmp_path)
    cancel = threading.Event()
    with pytest.raises(tts_job.Cancelled):
        tts_job.run(_open(tmp_path), FakeEngine(2, cancel), cancel_event=cancel)
    job = _open(tmp_path)
    assert len(job.done) == 2
    estimate = tts_plan.estimate(TEXT, "kokoro", "cpu")
    plan = SimpleNamespace(job=job, estimate=estimate, resume_done=2,
                           disk=tts_plan.check_disk(estimate), reference_hashes=())
    app = SimpleNamespace(vc_confirm_open=True, vc_plan=plan, vc_status_var=Mock())
    engine = FakeEngine()
    original = tts_job.shutil.rmtree

    def refuse(path, ignore_errors=False, **kwargs):
        assert path == job.parts_dir
        if not ignore_errors:
            raise PermissionError("Cannot remove saved pieces")

    def start(owner):
        with monkeypatch.context() as restored:
            restored.setattr(tts_job.shutil, "rmtree", original)
            tts_job.run(owner.vc_plan.job, engine)

    monkeypatch.setattr(tts_job.shutil, "rmtree", refuse)
    monkeypatch.setattr(tab, "_close_confirm", Mock())
    monkeypatch.setattr(tab, "_finish", Mock())
    monkeypatch.setattr(tab, "show_error", Mock())
    monkeypatch.setattr(tab, "_start", start)
    tab._confirm_restart(app)
    assert not engine.spoken or engine.spoken == [piece.strip() for piece in job.pieces]
    assert app.vc_status_var.set.called
    assert app.vc_plan is None
    tab._close_confirm.assert_called_once_with(app)
    assert set(_open(tmp_path).done) == {0, 1}


def test_read_error_during_restart_retires_the_finished_offer(tmp_path, monkeypatch):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    monkeypatch.setattr(tts_plan, "output_root", lambda: tmp_path)
    monkeypatch.setattr(tts_plan, "free_bytes", lambda path: 10**10)
    tts_job.run(_open(tmp_path), FakeEngine())
    job = _open(tmp_path)
    previous = job.output_path.read_bytes()
    assert job.finished
    plan = SimpleNamespace(job=job, estimate=tts_plan.estimate(TEXT, "kokoro", "cpu"),
                           resume_done=0, reference_hashes=())
    app = SimpleNamespace(vc_confirm_open=True, vc_plan=plan, vc_status_var=Mock())
    monkeypatch.setattr(job, "_load_finished", Mock(side_effect=PermissionError("busy")))
    monkeypatch.setattr(tab, "_close_confirm", Mock())
    monkeypatch.setattr(tab, "_finish", Mock())
    monkeypatch.setattr(tab, "_start", Mock())
    tab._confirm_restart(app)
    tab._confirm_start(app)
    tab._close_confirm.assert_called_once_with(app)
    tab._start.assert_not_called()
    assert app.vc_plan is None
    assert job.output_path.read_bytes() == previous
