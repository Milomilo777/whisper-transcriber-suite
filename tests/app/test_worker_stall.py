"""A breathing worker may have stopped transcribing."""
import time
from unittest.mock import Mock

import pytest

from app.services.transcription_service import TranscriptionService
from app.widgets import notice
from tests.app.test_transcription_service_lifecycle_audit import MockApp, MockTask, _worker, _LiveProc


@pytest.fixture
def rig(monkeypatch, tmp_path):
    app = MockApp()
    svc = TranscriptionService(app)
    task = MockTask(file_path=str(tmp_path / "می‌روم.wav"), history_id=2, start_time=time.time())
    app.queue = [task, MockTask(status="waiting", file_path=str(tmp_path / "第三.wav"))]
    app.history.insert_transcription.return_value = 3
    worker = _worker(task, _LiveProc())
    app.workers.append(worker)
    svc._stop_in_background = Mock()
    svc._dispatch_command_async = Mock()
    svc.start_worker = lambda temporary: app.workers.append(_worker(None, _LiveProc(), id=2))
    svc._work_sample = Mock(return_value=(0, 0))
    monkeypatch.setattr(notice, "notify", Mock())
    monkeypatch.setattr(notice, "discard_notice", Mock())
    clock = [1000]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])

    def tick(seconds, kind="heartbeat", **fields):
        for _ in range(seconds // 5):
            clock[0] += 5
            app.worker_events.put(dict(event=kind, _token="test-token", _worker_id=1,
                                       _pid=1234, **fields))
            if len(app.workers) > 1:
                app.worker_events.put(dict(event="heartbeat", _token="second", _worker_id=2, _pid=1234))
            svc._poll_once()

    return svc, worker, task, tick


def test_breathing_only(rig):
    svc, w, task, tick = rig
    tick(185, last_stage="language")
    assert "می‌روم" in notice.notify.call_args.args[1]
    assert task.status == "running"
    task.status, task.cancelled = "cancelled", True
    tick(60)
    notice.discard_notice.assert_called_once()
    svc._stop_in_background.assert_not_called()
    tick(5)
    svc._stop_in_background.assert_called_once()
    svc.dispatch_waiting()
    assert svc.app.queue[1].status == "running"
    assert svc.app.workers[0] is not w and task.status == "cancelled"


def test_the_process_table_is_not_read_while_reports_arrive(rig):
    svc, w, task, tick = rig
    for i in range(24):
        tick(5, "progress", percent=i)
    svc._work_sample.assert_not_called()
    tick(40)
    svc._work_sample.assert_called()


@pytest.mark.parametrize("field", ["cpu", "bytes", "percent"])
def test_moving(rig, field):
    svc, w, task, tick = rig
    for i in range(125):
        svc._work_sample.return_value = (i if field == "cpu" else 0, i * 8192 if field == "bytes" else 0)
        tick(5, "progress", percent=i / 2 if field == "percent" else 0)
    notice.notify.assert_not_called()
    task.status, task.cancelled = "cancelled", True
    for i in range(20):
        svc._work_sample.return_value = (200 + i, 0)
        tick(5)
    svc._stop_in_background.assert_not_called()


def test_repeat_and_recovery(rig):
    svc, w, task, tick = rig
    tick(190, "progress", percent=0)
    notice.notify.assert_called_once()
    tick(5, "progress", percent=1)
    notice.discard_notice.assert_called_once()
    task.status = "paused"
    tick(600)
    notice.notify.assert_called_once()


def test_loading_cancel(rig):
    svc, w, task, tick = rig
    w.update(task=None, ready=False)
    task.status = "waiting"
    tick(305)
    notice.notify.assert_called_once()
    task.status, task.cancelled = "cancelled", True
    assert not svc.send_control(task, "cancel")
    tick(65)
    assert w not in svc.app.workers


def test_second_stall_after_resume(rig):
    svc, w, task, tick = rig
    tick(185)
    tick(5, "progress", percent=5)
    tick(180)
    assert notice.notify.call_count == 2


def test_slow_cpu_and_stage_change(rig):
    svc, w, task, tick = rig
    for i in range(50):
        svc._work_sample.return_value = (i * 0.02, 0)
        tick(5, last_stage="language")
    notice.notify.assert_not_called()
    tick(150)
    tick(150, last_stage="write")
    notice.notify.assert_not_called()


def test_paid_request_and_stale_progress(rig):
    svc, w, task, tick = rig
    task.run_id = "new"
    for i in range(40):
        tick(5, "progress", run_id="old", percent=i)
    notice.notify.assert_called_once()
    w["spawn_backend"] = "cloud_stt"
    task.status, task.cancelled = "cancelled", True
    tick(200)
    svc._stop_in_background.assert_not_called()


def test_healthy_loader_is_not_retired_on_cancel(rig):
    svc, w, task, tick = rig
    w.update(task=None, ready=False)
    task.status = "waiting"
    tick(5)
    task.status, task.cancelled = "cancelled", True
    svc.send_control(task, "cancel")
    for i in range(20):
        svc._work_sample.return_value = (i, 0)
        tick(5)
    assert w in svc.app.workers


def test_two_loaders(rig):
    svc, w, task, tick = rig
    w.update(task=None, ready=False)
    task.status = "waiting"
    other = _worker(None, _LiveProc(), id=2, token="second", ready=False)
    svc.app.workers.append(other)
    svc._work_sample.side_effect = lambda p: (time.monotonic() if p is w["process"] else 0, 0)
    tick(305)
    assert "第三" in notice.notify.call_args.args[1]
    second = svc.app.queue[1]
    second.status, second.cancelled = "cancelled", True
    svc.send_control(second, "cancel")
    tick(65)
    assert svc.app.workers == [w]


def test_loader_exit_withdraws_notice(rig):
    svc, w, task, tick = rig
    w.update(task=None, ready=False)
    task.status = "waiting"
    tick(305)
    tick(5, "worker_exit", return_code=1)
    notice.discard_notice.assert_called_once()


def test_unreadable_counters_during_save(rig):
    svc, w, task, tick = rig
    svc._work_sample.return_value = None
    task.status, task.cancelled = "cancelled", True
    tick(90, last_stage="write")
    svc._stop_in_background.assert_not_called()


def test_loader_adopted_after_cancel(rig):
    svc, w, task, tick = rig
    w.update(task=None, ready=False)
    task.status = "waiting"
    tick(5)
    task.status, task.cancelled = "cancelled", True
    svc.send_control(task, "cancel")
    tick(55)
    assert w in svc.app.workers
    svc._load_waiters.append({"worker_id": 1})
    tick(20)
    assert w in svc.app.workers


def test_no_io_on_mac(rig, monkeypatch):
    from types import SimpleNamespace
    import psutil
    svc, w, task, tick = rig
    del svc._work_sample
    root = SimpleNamespace(children=lambda recursive: [], cpu_times=lambda: SimpleNamespace(user=1, system=1))
    monkeypatch.setattr(psutil, "Process", lambda pid: root)
    task.status, task.cancelled = "cancelled", True
    tick(90, last_stage="write")
    svc._stop_in_background.assert_not_called()


def test_long_stage_and_sleep(rig):
    svc, w, task, tick = rig
    tick(200, last_stage="decode")
    svc._last_poll_at -= 3600
    tick(100, last_stage="decode")
    notice.notify.assert_not_called()


def test_real_tree_counters(rig, monkeypatch):
    from types import SimpleNamespace
    import psutil
    svc, w, task, tick = rig
    del svc._work_sample
    child = SimpleNamespace(cpu_times=lambda: SimpleNamespace(user=time.monotonic(), system=0))
    root = SimpleNamespace(children=lambda recursive: [child], cpu_times=lambda: SimpleNamespace(user=0, system=0))
    monkeypatch.setattr(psutil, "Process", lambda pid: root)
    tick(360)
    notice.notify.assert_not_called()


@pytest.mark.parametrize("kind, key", [("cues", "first"), ("progress", "downloaded_bytes")])
def test_text_and_download_activity(rig, kind, key):
    svc, w, task, tick = rig
    task.run_id = "current"
    task.draft_cues = []
    for i in range(50):
        tick(5, kind, run_id="current", items=[(i, i + 1, "سلام")], **{key: i})
    notice.notify.assert_not_called()


def test_stop_starts_before_history_disk_io(rig):
    svc, w, task, tick = rig
    task.status, task.cancelled = "cancelled", True
    stopped = []
    svc._adopt_owned_checkpoint = lambda task: stopped.append(svc._stop_in_background.called)
    tick(65)
    assert stopped == [True]
    svc._stop_in_background.assert_called_once()


def test_first_words(rig, monkeypatch):
    from app.widgets.tabs import queue_status_cell, running_job_line

    _, _, task, tick = rig
    task.run_id = "current"
    task.start_time = 100
    monkeypatch.setattr(time, "time", lambda: 165)
    for stage, label in [("other", "Preparing..."), ("decode", "Preparing audio"), ("language", "Finding the language"),
                         ("transcribe", "Listening for the first words")]:
        tick(5, run_id="current", last_stage=stage)
        tick(5, run_id="old", last_stage="write")
        tick(5, last_stage="write")
        line = running_job_line("", [task])[1]
        assert label in line and "1:05" in line and "می‌روم" in line
        assert label in queue_status_cell(task)
    task.language = "fa"
    tick(5, run_id="current", last_stage="language")
    assert "Finding" not in queue_status_cell(task)
    task.draft_cues = [(0, 1, "سلام")]
    assert "Listening" not in running_job_line("", [task])[1] + queue_status_cell(task)
    task.draft_cues, task.progress = [], 25
    assert "25%" in running_job_line("", [task])[1] and "25%" in queue_status_cell(task)


def test_cpp_running_exit(rig):
    _, worker, task, tick = rig
    worker["spawn_backend"] = "whisper_cpp"
    tick(5, "worker_exit", return_code=-4)
    assert "Faster-Whisper" in task.error_reason


def test_opening_line_rtl(rig, monkeypatch):
    from app import i18n
    from app.widgets.tabs import running_job_line

    _, _, task, tick = rig
    task.run_id = "current"
    task.start_time = 100
    monkeypatch.setattr(time, "time", lambda: 165)
    tick(5, run_id="current", last_stage="language")
    previous = i18n.current_language()
    try:
        i18n.set_language("fa")
        stage = i18n._("Finding the language")
        assert running_job_line("", [task])[1] == i18n.display(f"{stage} · 1:05 — می‌روم.wav")
    finally:
        i18n.set_language(previous)


def test_old_progress_cannot_hide_stage(rig):
    _, _, task, tick = rig
    task.run_id = "current"
    tick(5, "progress", run_id="old", percent=37)
    assert task.progress == 0
    tick(5, "progress", run_id="current", percent=37)
    assert task.progress == 37


def test_resume_language_stage(rig):
    from app.widgets.tabs import queue_status_cell

    _, _, task, tick = rig
    task.run_id, task.resume = "current", True
    tick(5, run_id="current", last_stage="language")
    assert "Listening" in queue_status_cell(task)


def test_single_language_stage(rig):
    from app.widgets.tabs import queue_status_cell

    _, worker, task, tick = rig
    worker["model_name"] = "belle-large-v3-turbo-zh"
    task.run_id = "current"
    tick(5, run_id="current", last_stage="language")
    assert "Listening" in queue_status_cell(task)


def test_a_hanging_process_table_does_not_hold_the_window(rig):
    import threading
    svc, w, task, tick = rig
    free, calls = threading.Event(), []

    def hang(process):
        calls.append(process)
        free.wait(30)

    svc._work_sample = hang
    began = time.perf_counter()
    try:
        tick(185, last_stage="language")
        assert time.perf_counter() - began < 15
        assert len(calls) == 1
        notice.notify.assert_called_once()
    finally:
        free.set()


def test_the_job_line_says_what_the_notice_said(rig):
    from app.domain.queue_estimate import estimate
    from app.widgets.tabs import queue_status_cell, running_job_line
    svc, w, task, tick = rig
    task.progress, task.live_eta_s = 33, 120.0
    tick(185, last_stage="language")
    assert running_job_line("", [task])[1] == notice.notify.call_args.args[1]
    assert "33%" in queue_status_cell(task) and "left" not in queue_status_cell(task)
    assert estimate([task], {}, 1) is None
    tick(5, "progress", percent=34)
    assert task.stall_text == ""
    task.live_eta_s = 120.0
    assert "left" in running_job_line("", [task])[1] and "left" in queue_status_cell(task)


def test_a_slow_process_table_still_shows_that_the_worker_works(rig):
    svc, w, task, tick = rig
    svc.SAMPLE_WAIT_S = 0
    cpu = [0]

    def slow(process):
        cpu[0] += 1
        time.sleep(0.02)
        return cpu[0], 0

    svc._work_sample = slow
    for _ in range(80):
        tick(5, last_stage="language")
        if w.get("late_sample"):
            w["late_sample"][1].join()
    notice.notify.assert_not_called()

def test_stall_overrides_waiting_path_and_speed_until_progress(rig):
    from app.widgets.tabs import transcribe_job, queue_detail_line
    from app.domain.speed_text import speed_cell_text
    from core.task import TranscriptionTask
    _, _, task, tick = rig
    waiting = TranscriptionTask("می‌روم.wav")
    task.progress, task.live_speed_x, task.live_eta_s = 33, 2.0, 20.0
    tick(185, last_stage="language")
    assert transcribe_job(waiting.file_path, [waiting, task]) == (task, task.stall_text, False)
    assert speed_cell_text(task) == queue_detail_line([task]) == task.stall_text
    tick(5, "progress", percent=34)
    assert transcribe_job(waiting.file_path, [waiting, task])[0] is waiting
    task.live_speed_x, task.live_eta_s = 2.0, 20.0
    assert "left" in queue_detail_line([task])
