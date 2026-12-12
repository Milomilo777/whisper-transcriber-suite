"""A Start over decision belongs to the take displayed at confirmation."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import voice_clone_tab as tab
from core import tts_job, tts_kokoro, tts_plan
from tests.core.test_tts_job import TEXT, VOICE, FakeEngine, _open


def test_restart_of_finished_take_keeps_later_cancelled_attempt(tmp_path, monkeypatch):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    monkeypatch.setattr(tts_plan, "output_root", lambda: tmp_path)
    monkeypatch.setattr(tts_plan, "free_bytes", lambda path: 10**10)
    monkeypatch.setattr(tts_plan, "load_calibration", lambda *args: None)
    monkeypatch.setattr(tts_kokoro, "is_downloaded", lambda: True)
    tts_job.run(_open(tmp_path), FakeEngine())
    plan = tab._make_plan("kokoro", TEXT, 1.0, VOICE)
    assert plan.job.finished and plan.resume_done == 0
    app = SimpleNamespace(vc_plan=plan, vc_confirm_open=True, vc_status_var=Mock())

    other = _open(tmp_path)
    other.discard()
    cancel = threading.Event()
    with pytest.raises(tts_job.Cancelled):
        tts_job.run(other, FakeEngine(2, cancel), cancel_event=cancel)
    assert set(_open(tmp_path).done) == {0, 1}
    saved = [other.piece_path(i).read_bytes() for i in (0, 1)]

    # Stop at the handoff to synthesis so no new piece can mask deletion.
    monkeypatch.setattr(tab, "_confirm_start", Mock())
    monkeypatch.setattr(tab, "_confirm_cancelled", Mock())
    tab._confirm_restart(app)
    tab._confirm_start.assert_not_called()
    tab._confirm_cancelled.assert_called_once_with(app)
    assert set(_open(tmp_path).done) == {0, 1}
    assert [other.piece_path(i).read_bytes() for i in (0, 1)] == saved


def test_restart_detects_another_attempt_with_the_same_piece_count(tmp_path, monkeypatch):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    for _ in range(2):
        job = _open(tmp_path)
        job.discard()
        cancel = threading.Event()
        with pytest.raises(tts_job.Cancelled):
            tts_job.run(job, FakeEngine(1, cancel), cancel_event=cancel)
        if _ == 0:
            old = _open(tmp_path)
    with pytest.raises(tts_job.JobChanged):
        old.discard()
    assert set(_open(tmp_path).done) == {0}
