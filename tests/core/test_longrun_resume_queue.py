"""A bulk recovery should not make a filesystem query for every pair of jobs."""
from types import SimpleNamespace

import pytest

from app import app as ui
from core.history import HistoryDB
from core.task import TranscriptionTask


def test_reenqueue_does_not_recheck_every_pair_of_distinct_sources(tmp_path, monkeypatch):
    paths = [tmp_path / f"lecture-{i}.wav" for i in range(64)]
    for path in paths:
        path.touch()
    ready = []
    comparisons = 0
    same_file = ui._same_file

    def counted(a, b):
        nonlocal comparisons
        comparisons += 1
        return same_file(a, b)

    monkeypatch.setattr(ui, "_same_file", counted)
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *args, **kwargs: True)
    with HistoryDB(tmp_path / "history.db") as db:
        with db._txn() as conn:
            conn.executemany(
                "INSERT INTO transcriptions(file_path, status) VALUES (?, 'interrupted')",
                ((str(path),) for path in paths),
            )
        app = SimpleNamespace(
            history=db, queue=[], log=lambda message: None, refresh=lambda: None,
            _when_worker_ready=lambda callback, **kwargs: ready.append(callback),
        )
        ui.App._maybe_offer_crash_resume(app)
        callback, = ready
        callback()
        assert sorted(task.file_path for task in app.queue) == sorted(map(str, paths))
        # All distinct, all local, and no pre-existing queue. Even allowing
        # eight pair probes per source should leave room for alias checks.
        assert comparisons <= 8 * len(paths), comparisons


def test_mixed_clip_stays_interrupted_until_a_compatible_engine_is_selected(tmp_path, monkeypatch):
    media = tmp_path / "pair.wav"
    media.touch()
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
    with HistoryDB(tmp_path / "history.db") as db:
        row = db.insert_transcription(str(media), run_options={
            "languages": ["en", "fr"], "clip_start": 2.0, "clip_end": 5.0,
        })
        db.mark_interrupted()
        app = SimpleNamespace(
            history=db, queue=[], app_config={"transcribe_backend": "mlx_whisper"},
            log=lambda message: None, refresh=lambda: None, _when_worker_ready=lambda ready, **kw: ready(),
        )
        ui.App._maybe_offer_crash_resume(app)
        assert not app.queue
        assert [saved["id"] for saved in db.list_interrupted_transcriptions()] == [row]


def test_existing_zero_id_sources_do_not_merge_on_a_folded_name(tmp_path, monkeypatch):
    from core import paths

    # Model a case-sensitive volume with no file IDs and colliding lookup keys.
    first, second = tmp_path / "first.wav", tmp_path / "second.wav"
    first.touch()
    second.touch()
    monkeypatch.setattr(paths, "path_key", lambda path: "folded")
    monkeypatch.setattr(ui, "_resume_source_id", lambda path: None)
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *args, **kwargs: True)
    with HistoryDB(tmp_path / "history.db") as db:
        db.insert_transcription(str(second))
        db.mark_interrupted()
        app = SimpleNamespace(
            history=db, queue=[TranscriptionTask(str(first))], log=lambda message: None,
            refresh=lambda: None, _when_worker_ready=lambda ready, **kw: ready(),
        )
        ui.App._maybe_offer_crash_resume(app)
        assert [t.file_path for t in app.queue] == [str(first), str(second)]


@pytest.mark.parametrize("file_ids", [True, False])
def test_bulk_resume_checks_aliases_and_ignores_completed_tasks(tmp_path, monkeypatch, file_ids):
    original = tmp_path / "lecture.wav"
    original.touch()
    other = tmp_path / "other.wav"
    other.touch()
    alias = original
    if file_ids:
        alias = tmp_path / "hardlink.wav"
        alias.hardlink_to(original)
    else:
        monkeypatch.setattr(ui, "_resume_source_id", lambda path: None)
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *args, **kwargs: True)
    with HistoryDB(tmp_path / "history.db") as db:
        skipped = db.insert_transcription(str(alias))
        pending = db.insert_transcription(str(other))
        db.mark_interrupted()
        ready = []
        app = SimpleNamespace(
            history=db, queue=[], log=lambda message: None, refresh=lambda: None,
            _when_worker_ready=lambda callback, **kwargs: ready.append(callback),
        )
        ui.App._maybe_offer_crash_resume(app)
        completed = TranscriptionTask(str(other))
        completed.status = "finished"
        app.queue.extend([completed, TranscriptionTask(str(original))])
        ready[0]()
        assert [t.file_path for t in app.queue[2:]] == [str(other)]
        assert app.queue[2].resume_interrupted_ids == (pending,)
        assert {row["id"] for row in db.list_interrupted_transcriptions()} == {skipped, pending}
        db.insert_transcription(str(other), resume_interrupted_ids=app.queue[2].resume_interrupted_ids)
        assert [row["id"] for row in db.list_interrupted_transcriptions()] == [skipped]
