"""Finished text survives everything between the decoder and the written files."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core import _checkpoint as cp, transcriber as tr
from core.backends.base import LanguageInfo
from tests.core.test_transcription_endpoint_bounds import (  # noqa: F401
    Segment, endpoint_case, install_model, output_task,
)

_real_post = tr._run_post_pipeline
_WHOLE = [{"start": 0.0, "end": 1.0, "text": "whole file"}]


def _kept() -> list[Path]:
    return sorted((cp.user_data_dir() / "transcript-recovery").glob("*.output-recovery.json"))


class _Engine:
    def transcribe_to_segments(self, *args, **kwargs):
        return [{"start": 0.0, "end": 1.0, "text": "last words"}], LanguageInfo("en", 0.9)


def _run(engine: str, task, monkeypatch, log=None) -> None:
    if engine == "whisper":
        install_model(monkeypatch, [Segment(0.0, 1.0)], duration=1.988)
        tr.transcribe(task, log_cb=log)
    else:
        tr._transcribe_via_alt_backend(engine, task, None, log, None, backend=_Engine())


def _clip_task(case):
    task = output_task(case)
    task.clip_start = 0.5
    return task


def _whole_file_checkpoint(case) -> bytes:
    task = output_task(case)
    tr._write_periodic_checkpoint(task, list(_WHOLE), 1.0, "en", 0.9, None)
    path = cp.checkpoint_path(str(case.audio))
    return path.read_bytes()


@pytest.mark.parametrize("engine", ["whisper", "whisper_cpp", "cloud_stt"])
def test_a_time_range_is_on_disk_before_the_post_steps(endpoint_case, monkeypatch, engine):
    before = _whole_file_checkpoint(endpoint_case)
    task = _clip_task(endpoint_case)
    seen = []

    def post(*args, **kwargs):
        seen.extend(json.loads(path.read_text(encoding="utf-8")) for path in _kept())
        return 0

    monkeypatch.setattr(tr, "_run_post_pipeline", post)
    _run(engine, task, monkeypatch)
    record, = seen
    assert record["segments"][0]["text"] == "last words"
    assert record["segments"][0]["start"] == pytest.approx(0.5)
    assert record["source_path"] == str(endpoint_case.audio)
    assert record["run"]["clip_start"] == 0.5 and record["run"]["clip_end"] is None
    assert record["run"]["source_size"] == endpoint_case.audio.stat().st_size
    # The written files replace the copy; the whole-file progress is not ours.
    assert task.output_paths and not _kept()
    assert cp.checkpoint_path(str(endpoint_case.audio)).read_bytes() == before


@pytest.mark.parametrize("engine", ["whisper", "whisper_cpp"])
def test_cancel_during_speaker_detection_keeps_the_time_range(endpoint_case, monkeypatch, engine):
    before = _whole_file_checkpoint(endpoint_case)
    task = _clip_task(endpoint_case)

    def post(*args, **kwargs):
        task.cancelled = True
        return 0

    monkeypatch.setattr(tr, "_run_post_pipeline", post)
    _run(engine, task, monkeypatch)
    saved = Path(task.output_paths.by_format["partial_srt"])
    assert "last words" in saved.read_text(encoding="utf-8")
    assert not _kept(), "one readable copy is enough"
    assert cp.checkpoint_path(str(endpoint_case.audio)).read_bytes() == before


def test_cancel_keeps_the_copy_when_the_subtitles_cannot_be_written(endpoint_case, monkeypatch):
    task = _clip_task(endpoint_case)

    def post(*args, **kwargs):
        task.cancelled = True
        return 0

    def refuse(*args, **kwargs):
        raise OSError("read-only folder")

    monkeypatch.setattr(tr, "_run_post_pipeline", post)
    monkeypatch.setattr(tr, "get_writer", refuse)
    _run("whisper", task, monkeypatch)
    assert any("last words" in path.read_text(encoding="utf-8") for path in _kept())


def test_a_death_in_the_post_steps_leaves_the_text_and_says_where(endpoint_case, monkeypatch):
    task = _clip_task(endpoint_case)
    log = []

    def die(*args, **kwargs):
        raise SystemExit(3)

    monkeypatch.setattr(tr, "_run_post_pipeline", die)
    with pytest.raises(SystemExit):
        _run("whisper", task, monkeypatch, log.append)
    kept, = _kept()
    assert any(str(kept) in line for line in log)


@pytest.mark.parametrize("engine", ["whisper", "whisper_cpp"])
def test_a_whole_file_whose_checkpoint_failed_is_kept_too(endpoint_case, monkeypatch, engine):
    task = output_task(endpoint_case)
    seen = []

    def refuse(*args, **kwargs):
        raise OSError("checkpoint folder is full")

    monkeypatch.setattr(cp, "write_checkpoint", refuse)
    monkeypatch.setattr(tr, "_run_post_pipeline", lambda *a, **kw: seen.extend(_kept()) or 0)
    _run(engine, task, monkeypatch)
    assert len(seen) == 1 and not _kept()


def test_a_saved_whole_file_needs_no_second_copy(endpoint_case, monkeypatch):
    seen = []
    monkeypatch.setattr(tr, "_run_post_pipeline", lambda *a, **kw: seen.extend(_kept()) or 0)
    _run("whisper", output_task(endpoint_case), monkeypatch)
    assert not seen


def test_a_decoder_error_in_a_time_range_keeps_the_text_before_it(endpoint_case, monkeypatch):
    def broken():
        yield Segment(0.0, 1.0)
        raise RuntimeError("damaged packet")

    install_model(monkeypatch, broken(), duration=1.988)
    with pytest.raises(RuntimeError, match="damaged packet"):
        tr.transcribe(_clip_task(endpoint_case))
    kept, = _kept()
    assert "last words" in kept.read_text(encoding="utf-8")


_POST_STEPS = tr._run_post_pipeline  # the fixture replaces it


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("tail", [False, True])
def test_a_cancel_after_the_corrections_does_not_apply_them_twice(endpoint_case, monkeypatch, tail):
    """Two rules that swap names would swap them back on a resume."""
    monkeypatch.setitem(tr.config, "corrections", "Ali = Reza\nReza = Ali")

    def cancelled_after(task, *args, **kwargs):
        _POST_STEPS(task, *args, **kwargs)
        task.cancelled = True
        return 0

    if tail:  # the first run ended after one line; a resume adds the second
        before = output_task(endpoint_case)
        tr._write_periodic_checkpoint(
            before, [{"start": 0.0, "end": 0.5, "text": "Ali met Reza."}], 0.5, "en", 0.9, None)
    monkeypatch.setattr(tr, "_run_post_pipeline", cancelled_after)
    install_model(monkeypatch, [Segment(0.0, 1.0, "Ali met Reza.", [])])
    task = output_task(endpoint_case)
    if tail:
        assert tr.resume_transcription(task)
    else:
        tr.transcribe(task)
    assert not endpoint_case.writes

    monkeypatch.setattr(tr, "_run_post_pipeline", _POST_STEPS)
    assert tr.resume_transcription(output_task(endpoint_case))
    assert [line["text"] for line in endpoint_case.writes[-1]] == ["Reza met Ali."] * (1 + tail)


def test_the_app_is_told_where_the_kept_text_is(endpoint_case, monkeypatch):
    task = _clip_task(endpoint_case)
    told = []
    task.kept_text_cb = lambda path: told.append((path, bool(path) and Path(path).is_file()))
    _run("whisper", task, monkeypatch)
    assert told[0][1] and told[1:] == [("", False)]


@pytest.mark.parametrize("event", [
    {"event": "worker_exit", "return_code": 3},
    {"event": "error", "message": "The decoder failed."},
])
def test_a_failed_job_names_its_kept_text(tmp_path, event):
    from core.history import HistoryDB
    from core.task import TranscriptionTask
    from tests.core.test_worker_lifecycle_c251b import _app, _svc

    kept = tmp_path / "output-1.output-recovery.json"
    task = TranscriptionTask(str(tmp_path / "talk.mp3"))
    task.status = "running"
    db = HistoryDB(tmp_path / "history.db")
    try:
        task.history_id = db.insert_transcription(task.file_path)
        app = _app(queue=[task], history=db)
        service = _svc(app)
        service.start_worker()
        worker, = app.workers
        worker.update(task=task, ready=True)
        where = {"_worker_id": worker["id"], "_token": worker["token"], "_pid": worker["process"].pid}
        app.worker_events.put({"event": "text_kept", "path": str(kept), "task_id": task.task_id, **where})
        kept.write_text("[]", encoding="utf-8")
        app.worker_events.put({**event, **where})
        service._poll_once()
        assert task.status == "error"
        assert str(kept) in task.error_reason
        assert str(kept) in db.list_transcriptions()[0]["error"]
    finally:
        db.close()


def test_the_worker_sends_the_place_of_the_kept_text(monkeypatch, capsys):
    from tests.core.test_worker_error_outputs import _run as run_worker

    def transcribe(task, *args, **kwargs):
        task.kept_text_cb("copy.json")

    sent = [e for e in run_worker(monkeypatch, capsys, transcribe) if e["event"] == "text_kept"]
    assert [(e["path"], e["file_path"]) for e in sent] == [("copy.json", "/tmp/x.wav")]


@pytest.mark.parametrize("stop,edit", [(True, False), (False, False), (False, True)])
def test_text_available_during_speakers(endpoint_case, monkeypatch, stop, edit):
    from core import diarization

    task = output_task(endpoint_case)
    seen = []
    monkeypatch.setitem(tr.config, "diarization_enabled", True)
    monkeypatch.setattr(tr, "_run_post_pipeline", _real_post)
    monkeypatch.setattr(diarization, "is_available", lambda: True)
    monkeypatch.setattr(tr, "_release_asr_for_diarization", lambda: None)

    def speakers(*args, **kwargs):
        seen.extend(Path(p) for p in task.output_paths or [])
        if edit:
            seen[0].write_text("ویرایش‌شده", encoding="utf-8")
        task.cancelled = stop
        return [diarization.DiarSegment(0., 1., "SPEAKER_00")]

    monkeypatch.setattr(diarization, "diarize", speakers)
    _run("whisper", task, monkeypatch)
    early, = seen
    if stop:
        assert "last words" in early.read_text(encoding="utf-8")
        assert str(early) in task.output_paths
        assert cp.checkpoint_path(task.file_path).exists()
    else:
        if edit:
            assert early.read_text(encoding="utf-8") == "ویرایش‌شده"
            assert str(early) not in task.output_paths
        else:
            assert not early.exists()
        final = next(Path(p) for p in task.output_paths if p.endswith(".json"))
        assert "SPEAKER_00" in final.read_text(encoding="utf-8")
        assert task.has_speaker_labels
        assert "last words" in final.with_suffix(".srt").read_text(encoding="utf-8")



def test_speaker_copy_keeps_audio_track(endpoint_case):
    task = output_task(endpoint_case)
    task.audio_track = 1
    task.repair_name = "repaired"
    tr._save_before_speakers(task, _WHOLE, "en", None)
    row, = json.loads(Path(task.output_paths[0]).read_text("utf-8"))
    assert row["audio_track"] == 1 and row["audio_repaired"]


def test_editor_wins_after_preview_check(endpoint_case, monkeypatch):
    from core import convert
    task = output_task(endpoint_case)
    tr._save_before_speakers(task, _WHOLE, "en", None)
    early = Path(task.output_paths[0])
    check = convert._copied_output_matches

    def edited(path, *args):
        result = check(path, *args)
        if result and Path(path) == early:
            early.write_text("edited", encoding="utf-8")
        return result

    monkeypatch.setattr(convert, "_copied_output_matches", edited)
    tr._write_task_outputs(task, str(endpoint_case.audio.with_suffix("")), _WHOLE, task.file_path, ["srt"])
    assert early.read_text(encoding="utf-8") == "edited"
