from datetime import datetime

from app.domain.queue_estimate import estimate, move_waiting, remember, summary
from core.task import TranscriptionTask


def job(name, seconds=120, status="waiting", model="tiny"):
    t = TranscriptionTask(name)
    t.media_seconds = seconds
    t.queue_selection = model
    t.status = status
    return t


def test_no_rate_no_guess_and_no_time_for_unknown_length():
    rates = {}
    current = job("now", status="running")
    next_job = job("next")
    assert estimate([current, next_job], rates, 1) is None
    current.live_speed_x = 2
    current.live_eta_s = 30
    assert estimate([current, next_job], rates, 1) == (2, 90)
    assert estimate([current, next_job], rates, 2) == (2, 60)
    assert estimate([current, job("unknown", None)], rates, 1) is None
    assert estimate([current, job("other", model="base")], rates, 1) is None
    assert estimate([current, job("paused", status="paused")], rates, 1) is None


def test_selection_stops_estimating_once_too_many_models_are_unknown(monkeypatch):
    from app.domain import queue_estimate

    unknown = [job(str(i), model="") for i in range(1000)]
    rates = {("tiny", False): [2]}
    known = [job(f"ready-{i}") for i in range(4)]
    assert estimate(unknown[:3] + known, rates, 2) == (4, 120)

    calls = []
    key = queue_estimate._key

    def counted(task, speakers):
        calls.append(task)
        return key(task, speakers)

    monkeypatch.setattr(queue_estimate, "_key", counted)
    assert estimate(unknown, rates, 2) is None
    assert len(calls) <= 4


def test_completed_speed_uses_whole_job_and_matching_settings():
    done = job("finished", status="finished")
    done.speed_audio_s, done.start_time, done.end_time = 120, 10, 250
    done.speed_x = 5
    rates = {}
    remember(rates, done)
    other = job("next", 7200)
    other.clip_start, other.clip_end = 80, 115
    assert estimate([other], rates, 1) == (1, 70)
    line = summary([other], rates, 1, datetime(2026, 1, 1, 23, 59))
    assert "about" in line and "2026-01-02 00:01" in line
    other.task_settings = {"diarization_enabled": True}
    assert estimate([other], rates, 1) is None
    other.task_settings = {}
    other.queue_selection = "base"
    assert estimate([other], rates, 1) is None
    done.speed_resumed = True
    rates.clear()
    remember(rates, done)
    assert not rates


def test_do_next_and_adjacent_moves_preserve_other_slots():
    a, b, c = job("一"), job("درس‌دو"), job("三")
    running, paused = job("live", status="running"), job("paused", status="paused")
    queue = [running, a, paused, b, c]
    assert move_waiting(queue, c, 0)
    assert queue == [running, c, paused, a, b]
    assert move_waiting(queue, c, 1)
    assert queue == [running, a, paused, c, b]
    assert move_waiting(queue, b, -1)
    assert not move_waiting(queue, a, -1)
    assert not move_waiting(queue, paused, 0)
    assert queue == [running, a, paused, b, c]

def test_restore_reads_only_local_lengths(tmp_path, monkeypatch):
    from app.domain.queue_estimate import restore_lengths
    import app.services.folder_scan as fs
    import core.watcher as watcher
    tasks = [job("online", None), job("local", None)]
    monkeypatch.setattr(fs, "is_local_file", lambda path: path == "local")
    seen = []
    monkeypatch.setattr(watcher, "media_duration", lambda path: seen.append(path) or 7)
    restore_lengths(tasks)
    assert seen == ["local"]
    assert [t.media_seconds for t in tasks] == [None, 7]


def test_partial_summary_counts_only_known_jobs_without_a_finish_time():
    now = datetime(2026, 1, 1, 13, 30)
    rates = {("tiny", False): [2]}
    known = [job(str(i)) for i in range(5)]
    unknown = [job("نام‌شخص", None), job("ไทย", model="base")]
    line = summary(known + unknown, rates, 1, now)
    assert "5 of 7" in line and "about" in line.lower() and "ready" not in line.lower()
    assert not summary(known + unknown * 2, rates, 1, now)
    assert not summary(known[:2] + unknown, rates, 1, now)
    assert not summary(known + [job("paused", status="paused")], rates, 1, now)
    assert "Ready around" in summary(known, rates, 1, now)


def test_no_parallel_finish_time_for_ranges_or_cached_aliases(tmp_path):
    rates = {("tiny", False): [1]}
    tasks = [job(str(tmp_path / f"درس‌{i}.wav"), 14400) for i in range(4)]
    for i, task in enumerate(tasks):
        task.clip_start, task.clip_end = 3600 * i, 3600 * (i + 1)
    assert estimate(tasks, rates, 4) == (4, 3600)
    tasks[0].queue_file_id = tasks[2].queue_file_id = (10, 4)
    assert estimate(tasks, rates, 4) is None
    tasks[2].queue_file_id = None
    tasks[1].file_path = str(tmp_path / "sub" / ".." / "درس‌0.wav")
    assert estimate(tasks, rates, 4) is None
    assert estimate(tasks, rates, 1) == (4, 14400)
    tasks[0].status = "finished"
    assert estimate(tasks, rates, 4) == (3, 3600)
