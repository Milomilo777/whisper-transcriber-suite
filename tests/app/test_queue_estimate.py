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
