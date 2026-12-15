"""Ordinary eviction should not revisit every output in History."""
import json
from pathlib import Path
from types import SimpleNamespace

from core import history
from core.server.jobs import JobManager, STATUS_FINISHED


def test_eviction_checks_both_windows_comparison_key_formats(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    original, result = (str(tmp_path / name) for name in ("old.json", "NEW.json"))
    with history.HistoryDB(path) as db:
        monkeypatch.setattr(history.sys, "platform", "win32")
        db.record_transcript_comparison(original, result)
        assert history.has_transcript_comparison(path, [result])
        with db._txn() as conn:
            conn.execute("UPDATE transcript_comparisons SET result_key=?", (history.path_key(result).lower(),))
        assert history.has_transcript_comparison(path, [result])
        assert not history.has_transcript_comparison(path, [str(tmp_path / "other.json")])


def test_evicting_already_archived_job_does_not_parse_unrelated_history(tmp_path, monkeypatch):
    def transcribe(task, *_):
        path = Path(task.file_path).with_suffix(".txt")
        path.write_text("complete", encoding="utf-8")
        task.output_paths = [str(path)]

    with history.HistoryDB() as db:
        with db._txn() as conn:
            conn.executemany(
                "INSERT INTO transcriptions(file_path, status, output_paths) VALUES (?, 'finished', ?)",
                ((f"prior-{n}.wav", json.dumps([str(tmp_path / f"prior-{n}.txt")])) for n in range(1000)),
            )
    manager = JobManager(transcribe, jobs_root=str(tmp_path / "jobs"), max_jobs=1)
    first = manager.submit_upload("lecture.wav", b"audio", ["txt"])
    job = manager.get(first)
    assert job is not None
    manager._run_one(job)
    assert job.status == STATUS_FINISHED
    with history.HistoryDB() as db:
        archived, = db.list_transcriptions(limit=1)[0]["output_paths"]
    assert archived != manager.output_path(first, "txt")
    assert Path(archived).read_text(encoding="utf-8") == "complete"

    unrelated = 0

    def counted(raw, *args, **kwargs):
        nonlocal unrelated
        if "prior-" in raw:
            unrelated += 1
        return json.loads(raw, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(history, "json", SimpleNamespace(loads=counted, dumps=json.dumps))
        manager.submit_upload("next.wav", b"audio", ["txt"])
    assert manager.get(first) is None
    assert Path(archived).read_text(encoding="utf-8") == "complete"
    assert unrelated == 0, f"parsed {unrelated} unrelated History rows during submission"


def test_archived_job_still_moves_a_comparison_of_its_working_file(tmp_path):
    def transcribe(task, *_):
        path = Path(task.file_path).with_suffix(".json")
        path.write_text("[]", encoding="utf-8")
        task.output_paths = [str(path)]

    manager = JobManager(transcribe, jobs_root=str(tmp_path / "jobs"), max_jobs=1)
    first = manager.submit_upload("lecture.wav", b"audio", ["json"])
    job = manager.get(first)
    assert job is not None
    manager._run_one(job)
    work = manager.output_path(first, "json")
    assert work and Path(work).is_file()
    other = tmp_path / "other.json"
    other.write_text("[]", encoding="utf-8")
    with history.HistoryDB() as db:
        db.record_transcript_comparison(str(other), work)
        db.prefer_transcript(str(other), work, work)
    manager.submit_upload("next.wav", b"audio", ["txt"])
    assert not Path(work).exists()
    with history.HistoryDB() as db:
        original, result, preferred = db.transcript_comparison_for(str(other))
        assert original == str(other)
        assert result == preferred and Path(result).read_bytes() == b"[]"
