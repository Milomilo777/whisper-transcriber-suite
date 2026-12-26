"""Marks use the recording clock, even across a backlog or another take."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import live_tab as tab
from app.services.transcription_service import transcribe_command
from core import live, live_sidecar
from core.live_dual import DualSession
from tests.app.test_live_accurate import stopped, settle


@pytest.mark.parametrize("late", [True, False])
def test_mark_matches_only_this_take(tmp_path, monkeypatch, late):
    session = live.LiveSession(lambda _: "", str(tmp_path))
    session._on_frames(b"ab" * 40000, 16000)
    app = SimpleNamespace(live_session=session, live_lines=["你好"], _live_offset=10.,
                          _live_segments=[dict(start=0., end=10., text="你好")],
                          _live_session_start_line=1, live_text=None, log=Mock(), _live_saved_count=1)
    text = "می‌روم"
    session._publish_text({}, text, "fa", 0., 64000)
    if not late:
        tab._poll_once(app)
    tab._mark(app)
    session.wait_drained()
    tab._poll_once(app)
    assert session.marks == [1.]
    assert "★" in Path(session.journal_path).read_text(encoding="utf8")
    assert text in Path(session.journal_path).read_text(encoding="utf8")
    assert app.live_lines == ["你好", text]
    assert [s.get("marked") for s in app._live_segments] == [None, True]
    target = tmp_path / "گفت‌وگو.json"
    monkeypatch.setattr(tab.filedialog, "asksaveasfilename", lambda **kw: str(target))
    assert tab._save(app)
    assert json.loads(target.read_text(encoding="utf8"))[1]["marked"] is True
    app._live_draining = True
    tab._mark(app)
    assert session.marks == [1.]


def test_unmatched_dual_mark_logged(tmp_path, monkeypatch):
    session = DualSession(lambda _: "", str(tmp_path), clock=lambda: 123.5)
    session._started_at = 100.
    app = SimpleNamespace(live_session=session, live_lines=[], _live_offset=0., _live_segments=[],
                          live_status_var=Mock(), live_text=None, log=Mock())
    tab._mark(app)
    session.wait_drained()
    monkeypatch.setattr(tab, "_set_running", Mock())
    tab._stopped(app)
    assert session.marks == [22.]
    assert "22.00" in str(app.log.call_args_list)
    assert app.live_lines == []


def test_mark_crosses_queue_and_uses_nearest_interval(tmp_path, monkeypatch):
    app, session = stopped(tmp_path, monkeypatch)
    session.marks = [.7]
    app._live_offset = 600.
    tab._accurate(app)
    settle(app)
    task, = app._enqueue_checked_file.call_args.args
    assert transcribe_command(task)["live_marks"] == [.7]
    rows = [dict(start=0., end=.2, text="ไทย"), dict(start=.8, end=1., text="Việt")]
    live_sidecar.apply_marks(task.live_marks, rows)
    assert [row.get("marked") for row in rows] == [None, True]
    live_sidecar.apply_marks([.4], [])


def test_save_reentered_by_mark(tmp_path, monkeypatch):
    app, session = stopped(tmp_path, monkeypatch)
    app._live_offset = 0.
    def during(**_kw):
        tab._place_mark(app, .2)
        return str(tmp_path / "字.json")
    monkeypatch.setattr(tab.filedialog, "asksaveasfilename", during)
    assert tab._save(app)
    assert app._live_saved_count == 0
    assert Path(session.journal_path).exists()


@pytest.mark.parametrize("early", [True, False])
def test_only_first_journal_speaker_marked(tmp_path, early):
    session = live.LiveSession(lambda _: "", str(tmp_path))
    app = SimpleNamespace(live_session=session, live_lines=[], _live_offset=0.,
                          _live_segments=[], live_text=None, log=Mock())
    session._captured_bytes = 96000
    if early:
        session.mark()
        session.wait_drained()
    session._publish_text({}, "می‌روم", "fa", 0., 64000, "Me")
    session._publish_text({}, "你好", "zh", 1., 64000, "Computer")
    if not early:
        tab._poll_once(app)
        session.mark()
        session.wait_drained()
    tab._poll_once(app)
    assert [s.get("marked") for s in app._live_segments] == [True, None]
    assert "★ Computer" not in Path(session.journal_path).read_text(encoding="utf-8")


def test_no_fallback_star_on_another_utterance(tmp_path, monkeypatch):
    from core import live_mix
    from tests.core.test_live_mix import pair
    paths, clocks = pair(tmp_path, monkeypatch)
    app, session = stopped(tmp_path, monkeypatch)
    session.mode = "dual"
    session.labels = ("Me", "Computer")
    session.marks = [.85, 3., 6.85]
    session.hold_for_transcription = False
    session.deliver_recording = Mock()
    session.delivered_files = lambda ext: paths if ext == ".wav" else clocks
    app._enqueue_checked_batch = Mock()
    monkeypatch.setattr(live_mix, "_stage_output_chunks", Mock(side_effect=OSError("full")))
    tab._accurate(app)
    settle(app)
    (mic, computer), = app._enqueue_checked_batch.call_args.args
    assert computer.live_marks == pytest.approx([.15, 1.15])
    assert mic.live_marks == []
    assert "3.00" in str(app.log.call_args_list)


@pytest.mark.parametrize("missing_clock", [True, False])
def test_only_computer_survives(tmp_path, monkeypatch, missing_clock):
    from tests.core.test_live_mix import pair
    paths, clocks = pair(tmp_path, monkeypatch)
    app, session = stopped(tmp_path, monkeypatch)
    session.mode = "dual"
    session.marks = [6.85]
    session.hold_for_transcription = False
    session.deliver_recording = Mock()
    session.delivered_files = lambda ext: paths[1:] if ext == ".wav" else clocks[:1] if missing_clock else clocks
    for _ in range(2):
        tab._accurate(app)
        settle(app)
        task, = app._enqueue_checked_file.call_args.args
        assert task.live_marks == ([] if missing_clock else pytest.approx([1.15]))
        assert ("6.85" in str(app.log.call_args_list)) == missing_clock


def test_smaller_retry_retains_marks():
    from app.services.transcription_service import SmallerModelRetryPlan, prepare_smaller_model_retry_task
    from core.task import TranscriptionTask
    task = TranscriptionTask("meeting.wav")
    task.live_marks = [.7]
    task.source_identity = (11, 22, 33)
    retry = prepare_smaller_model_retry_task(task, SmallerModelRetryPlan("faster_whisper", "small", "small"))
    assert retry.source_identity == task.source_identity
    assert retry.live_marks == [.7] and retry.live_marks is not task.live_marks


def test_dispatched_marks_survive_history(tmp_path, monkeypatch):
    from core.task import TranscriptionTask, task_run_options, apply_run_options
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "profile"))
    app, session = stopped(tmp_path, monkeypatch)
    session.marks = [.7]
    tab._accurate(app)
    settle(app)
    task, = app._enqueue_checked_file.call_args.args
    from core.history import HistoryDB
    database = tmp_path / "history.db"
    db = HistoryDB(database)
    try:
        db.insert_transcription(task.file_path, language="fa", run_options=task_run_options(task, dispatched=True))
    finally:
        db.close()
    db = HistoryDB(database)
    try:
        db.mark_interrupted()
        options = db.list_transcriptions(limit=1)[0]["run_options"]
    finally:
        db.close()
    assert "live_marks" not in json.dumps(options)
    resumed = TranscriptionTask(task.file_path)
    apply_run_options(resumed, options)
    assert transcribe_command(resumed)["live_marks"] == [.7]
    other = TranscriptionTask(task.file_path)
    options["checkpoint_dispatch"]["owner"] = "a" * 16
    apply_run_options(other, options)
    assert "live_marks" not in transcribe_command(other)


def test_delayed_first_journal_line_keeps_its_mark(tmp_path):
    session = live.LiveSession(lambda _: "", str(tmp_path))
    app = SimpleNamespace(live_session=session, live_lines=[], _live_offset=0.,
                          _live_segments=[], live_text=None, log=Mock())
    cue = session._journal_speech("Computer: ไทย", 1., 64000)
    session._captured_bytes = 96000
    session.mark()
    session.wait_drained()
    session._publish_text({}, "می‌روم", "fa", 0., 64000, "Me")
    tab._poll_once(app)
    assert not app._live_segments[0].get("marked")
    session._publish_text({}, "ไทย", "th", 1., 64000, "Computer", journaled=cue)
    tab._poll_once(app)
    assert app._live_segments[1]["marked"] is True


def test_failed_mark_receipt_keeps_live_command(tmp_path, monkeypatch, caplog):
    from core.task import task_run_options
    from core import convert
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "profile"))
    app, session = stopped(tmp_path, monkeypatch)
    session.marks = [.7]
    tab._accurate(app)
    settle(app)
    task, = app._enqueue_checked_file.call_args.args
    monkeypatch.setattr(convert, "_stage_output_chunks", Mock(side_effect=OSError("full")))
    assert task_run_options(task, dispatched=True)["checkpoint_dispatch"]["source_identity"]
    assert "Could not preserve" in caplog.text
    assert transcribe_command(task)["live_marks"] == [.7]


@pytest.mark.parametrize("status", ["error", "cancelled", "finished"])
@pytest.mark.parametrize("change", ["same", "new", "unknown"])
def test_rerun_marks_belong_to_the_recording(tmp_path, status, change):
    from app.app import App
    from core.media_audio import repair_identity
    from core.task import TranscriptionTask

    path = tmp_path / "گفت‌وگو 中文.wav"
    path.write_bytes(b"first")
    old = TranscriptionTask(str(path))
    old.status = status
    old.live_marks = [.7, 1.2]
    if change != "unknown":
        old.source_identity = repair_identity(path)
    if change == "new":
        path.write_bytes(b"second recording")
    app = SimpleNamespace(queue=[old], app_config={}, log=Mock(), refresh=Mock(),
                          _run_input_check=lambda check, done: done(check()),
                          transcription_service=SimpleNamespace(ensure_worker_ready=lambda _: True))
    App._rerun_task(app, old)
    fresh = app.queue[-1]
    assert fresh is not old
    command = transcribe_command(fresh)
    if change == "same":
        assert command["live_marks"] == [.7, 1.2]
        assert fresh.live_marks is not old.live_marks
        assert command["source_identity"] == list(old.source_identity)
    else:
        assert "live_marks" not in command


@pytest.mark.parametrize("status", ["cancelled", "error"])
def test_missing_marked_rerun_only_offers_locate_for_errors(tmp_path, status):
    from app.app import App
    from core.task import TranscriptionTask

    old = TranscriptionTask(str(tmp_path / "missing.wav"))
    old.status = status
    old.live_marks = [.7]
    old.source_identity = (100, 200, 300)
    app = SimpleNamespace(queue=[old], app_config={}, log=Mock(), _locate_task_file=Mock(),
                          _run_input_check=lambda check, done: done(check()))
    App._rerun_task(app, old)
    assert app.queue == [old]
    assert app._locate_task_file.called is (status == "error")
    assert app.log.called is (status != "error")
