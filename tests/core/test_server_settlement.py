"""Results must survive interruption and be trustworthy before publication."""
from pathlib import Path

import pytest

from core import history, transcriber as tr
from core.server import jobs
from tests.core.test_transcription_endpoint_bounds import (
    Segment, endpoint_case, install_model,  # noqa: F401
)


def _manager(tmp_path, engine, **kwargs):
    return jobs.JobManager(engine, jobs_root=str(tmp_path / "jobs"),
                           outputs_root=str(tmp_path / "archive"), **kwargs)


def _write(task, *_):
    task.output_paths = tr._write_outputs(
        str(Path(task.file_path).with_suffix("")),
        [{"start": 0.0, "end": 1.0, "text": "می‌شود"}],
        task.file_path, task.output_formats, template="{base}.{ext}")


def _history():
    with history.HistoryDB() as db:
        return sorted(db.list_transcriptions(), key=lambda row: row["id"])


@pytest.mark.parametrize("clip_end", [None, 0.9])
@pytest.mark.parametrize("stop", ["decode", "post"])
def test_cancelled_upload_keeps_accepted_speech_before_cleanup(
        tmp_path, endpoint_case, monkeypatch, clip_end, stop):
    def decode(task, *_):
        def cues():
            yield Segment(0, 0.32, "first")
            yield Segment(0.4, 0.82, "می‌شود")
            if stop == "decode":
                task.cancelled = True

        def cancel_post(*args, **kwargs):
            task.cancelled = True
            return 0

        install_model(monkeypatch, cues())
        monkeypatch.setattr(tr, "_run_post_pipeline", cancel_post)
        tr.transcribe(task)

    manager = _manager(tmp_path, decode)
    jid = manager.submit_upload("中文.wav", endpoint_case.audio.read_bytes(), ["txt"], clip_end=clip_end)
    job = manager.get(jid)
    manager._run_one(job)
    row, = _history()
    assert row["status"] == job.status == "cancelled"
    saved, = row["output_paths"]
    assert Path(saved).is_relative_to(tmp_path / "archive")
    assert saved.endswith(".partial.srt")
    text = Path(saved).read_text(encoding="utf-8")
    assert text.count("first") == text.count("می‌شود") == 1
    assert manager.output_path(jid, "srt") is None
    assert Path(manager.output_path(jid, "partial_srt")).read_bytes() == Path(saved).read_bytes()
    assert not Path(job.media_path).exists()


@pytest.mark.parametrize("fault", ["replace", "missing", "corrupt_copy", "after_copy", "stable"])
def test_history_only_publishes_verified_uploads(tmp_path, monkeypatch, fault):
    def write(task, *_):
        _write(task)
        result = Path(task.output_paths.by_format["srt"])
        if fault == "replace":
            result.write_text("其他", encoding="utf-8")
        if fault == "missing":
            result.rename(result.with_suffix(".found"))

    copy = jobs.shutil.copy2

    def corrupt(source, target, *args, **kwargs):
        copy(source, target, *args, **kwargs)
        if str(source).endswith(".srt"):
            Path(target).write_text("其他", encoding="utf-8")

    publish = jobs._copy_output_atomic

    def overwrite(source, target, **kwargs):
        publish(source, target, **kwargs)
        if str(source).endswith(".srt"):
            Path(target).write_text("edited after publication", encoding="utf-8")

    manager = _manager(tmp_path, write)
    sample = (Path(__file__).resolve().parents[2] / "assets" / "sample_clip.mp3").read_bytes()
    jid = manager.submit_upload("می‌شود.mp3", sample, ["srt", "txt"])
    job = manager.get(jid)
    if fault == "corrupt_copy":
        monkeypatch.setattr(jobs.shutil, "copy2", corrupt)
    if fault == "after_copy":
        monkeypatch.setattr(jobs, "_copy_output_atomic", overwrite)
    manager._run_one(job)
    row, = _history()
    assert row["status"] == job.status == ("finished" if fault == "stable" else "error")
    paths = [Path(p) for p in row["output_paths"]]
    assert {p.suffix for p in paths} == ({".txt", ".srt"} if fault == "stable" else {".txt"})
    assert all("می‌شود" in p.read_text(encoding="utf-8") for p in paths)
    if fault != "stable":
        assert not manager.output_path(jid, "srt")
        assert job.warning and job.error and str(tmp_path) not in job.error
        assert job.work_dir in row["error"]
        assert Path(job.media_path).read_bytes() == sample
        existing = list((tmp_path / "archive").rglob("*.srt"))
        if fault == "after_copy":
            assert existing[0].read_text(encoding="utf-8") == "edited after publication"
        else:
            assert not existing
        assert not manager._discard_dir(job.work_dir, job)
        assert Path(job.media_path).read_bytes() == sample


@pytest.mark.parametrize("bad", [True, False])
@pytest.mark.parametrize("offline", [True, False])
def test_webhook_preparation_cannot_resettle_or_stop_queue(tmp_path, monkeypatch, bad, offline):
    def engine(task, *_):
        _write(task)
        if bad and task.file_path.endswith("first.wav"):
            raise RuntimeError("decoder failed")

    calls = []

    def prepare(*args):
        calls.append(args)
        if len(calls) == 1:
            raise MemoryError
        return False if offline else {}

    if offline:
        monkeypatch.setattr(jobs.offline, "is_offline", prepare)
    else:
        monkeypatch.setattr(jobs, "webhook_payload", prepare)
        monkeypatch.setattr(jobs.offline, "is_offline", lambda: False)
    manager = _manager(tmp_path, engine, webhook_url="https://example.invalid",
                       webhook_sender=lambda *_: None)
    ids = [manager.submit_upload(f"{name}.wav", b"audio", ["srt"]) for name in ("first", "next")]
    status = manager._set_status

    def until_second(job, state):
        status(job, state)
        if job.job_id == ids[1] and state in jobs._TERMINAL:
            manager._stop.set()

    monkeypatch.setattr(manager, "_set_status", until_second)
    manager._drain()
    assert len(calls) == 2
    rows = _history()
    assert [row["status"] for row in rows] == ["error" if bad else "finished", "finished"]
    assert [manager.get(jid).status for jid in ids] == [row["status"] for row in rows]
    assert all(Path(row["output_paths"][0]).is_file() for row in rows)


@pytest.mark.parametrize("message", ["broken path x\udcff", "می‌شود"])
def test_history_accepts_diagnostic(tmp_path, message):
    def fail(task, *_):
        _write(task)
        raise RuntimeError(message)

    manager = _manager(tmp_path, fail)
    jid = manager.submit_upload("中文.wav", b"audio", ["srt"])
    job = manager.get(jid)
    manager._run_one(job)
    row, = _history()
    assert row["status"] == job.status == "error"
    assert row["error"] == message.replace("\udcff", "\ufffd")
    assert Path(row["output_paths"][0]).is_file()


@pytest.mark.parametrize("record", [True, False])
def test_download_uses_verified_archive_when_working_copy_changes(tmp_path, record):
    manager = _manager(tmp_path, _write, record_history=record)
    jid = manager.submit_upload("中文.wav", b"audio", ["srt"])
    job = manager.get(jid)
    manager._run_one(job)

    def candidates():
        return manager.output_candidates(job, "srt")

    working, archive = candidates()
    assert jobs.read_output(job, candidates(), refresh=candidates)[0] == working
    Path(working).write_bytes(b"foreign")
    assert jobs.read_output(job, candidates(), refresh=candidates)[0] == archive
    Path(archive).write_bytes(b"another edit")
    with pytest.raises(FileNotFoundError):
        jobs.read_output(job, candidates(), refresh=candidates)


def test_upload_with_read_only_destination_names_local_recovery(tmp_path, endpoint_case, monkeypatch):
    import json
    from core import convert

    publish = convert._publish_new_output

    def read_only(path, payload):
        if path.endswith(".partial.srt"):
            raise PermissionError("read-only")
        return publish(path, payload)

    def stop(task, *_):
        task.cancelled = True
        tr._save_partial_subtitles(task, [dict(start=0., end=.4, text="می‌شود 中文")], None)

    monkeypatch.setattr(convert, "_publish_new_output", read_only)
    manager = _manager(tmp_path, stop)
    jid = manager.submit_upload("中文.wav", endpoint_case.audio.read_bytes(), ["srt"])
    job = manager.get(jid)
    manager._run_one(job)
    row, = _history()
    assert row["status"] == job.status == "cancelled"
    saved, = tmp_path.rglob("*.output-recovery.json")
    assert json.loads(saved.read_bytes())["segments"][0]["text"] == "می‌شود 中文"
    assert str(saved) in row["error"]
    assert job.warning and str(tmp_path) not in job.warning


@pytest.mark.parametrize("mode", ["both_full", "same", "changed", "removed", "ok", "corrected",
                                  "full_after_raw", "full_after_missing", "full_after_broken", "full_after_edit"])
def test_partial_retry_and_recovery_copies(tmp_path, endpoint_case, monkeypatch, mode):
    import json
    from core import convert

    publish = convert._publish_new_output
    full = mode == "both_full"

    def save(path, payload):
        if full or (mode not in ("ok", "corrected") and path.endswith(".srt")):
            raise OSError(28, "disk full")
        return publish(path, payload)

    def stop(task, *_):
        def post(task, lines, *args, **kwargs):
            nonlocal full
            if mode.startswith("full_after_"):
                full = True
                raw = Path(task._finished_copy)
                if mode == "full_after_missing":
                    raw.unlink()
                if mode == "full_after_broken":
                    raw.write_bytes(b"{")
                if mode == "full_after_edit":
                    record = json.loads(raw.read_bytes())
                    record["segments"][0]["text"] = "other"
                    raw.write_text(json.dumps(record), encoding="utf-8")
            if mode in ("changed", "corrected") or mode.startswith("full_after_"):
                lines[0] = dict(lines[0], text="中文")
            if mode == "removed":
                Path(task._finished_copy).unlink()
            task.cancelled = True
            return 0

        install_model(monkeypatch, [Segment(.1, .5, "می‌شود")])
        monkeypatch.setattr(tr, "_run_post_pipeline", post)
        tr.transcribe(task)

    manager = _manager(tmp_path, stop)
    data = endpoint_case.audio.read_bytes()
    job = manager.get(manager.submit_upload("中文.wav", data, ["srt"], clip_end=.8))
    monkeypatch.setattr(convert, "_publish_new_output", save)
    manager._run_one(job)
    row, = _history()
    assert job.status == row["status"] == "cancelled"
    copies = list(tmp_path.rglob("*.output-recovery.json"))
    if full:
        assert not job.outputs
        if mode in ("both_full", "full_after_missing"):
            assert not copies
        if mode == "full_after_raw":
            saved, = copies
            assert json.loads(saved.read_bytes())["segments"][0]["text"] == "می‌شود"
            assert str(saved) in row["error"]
            assert "earlier" in job.public_dict()["warning"].lower()
        else:
            assert "recovery" not in row["error"].lower()
            assert "earlier" not in job.public_dict()["warning"].lower()
        assert "could not save" in job.public_dict()["warning"].lower()
        assert str(tmp_path) not in str(job.public_dict())
        assert job.work_dir in row["error"] and "could not save" in row["error"].lower()
        assert not manager._discard_dir(job.work_dir, job)
        assert not _manager(tmp_path, stop)._discard_dir(job.work_dir)
        assert Path(job.media_path).read_bytes() == data
    elif mode == "ok":
        assert job.outputs and not copies and not job.warning and not Path(job.media_path).exists()
    elif mode == "corrected":
        saved, = copies
        assert "中文" in Path(row["output_paths"][0]).read_text("utf-8")
        assert str(saved) in row["error"]
        assert json.loads(saved.read_bytes())["segments"][0]["text"] == "می‌شود"
    else:
        assert len(copies) == (2 if mode == "changed" else 1)
        assert all(str(p) in row["error"] for p in copies)
        assert {json.loads(p.read_bytes())["segments"][0]["text"] for p in copies} == (
            {"می‌شود", "中文"} if mode == "changed" else {"می‌شود"})


@pytest.mark.parametrize("lock", ["brief", "busy", "replaced", "history_edit", "archive_edit"])
def test_locked_archive_requires_a_verified_original(tmp_path, monkeypatch, lock):
    import builtins
    from contextlib import ExitStack
    manager = _manager(tmp_path, _write, max_jobs=1)
    exclusive = lock in ("busy", "history_edit", "archive_edit") and jobs.os.name == "nt"
    job = manager.get(manager.submit_upload("ไทย.wav", b"media", ["srt"]))
    save = manager._archive_outputs
    attempts = []
    real_open = builtins.open

    def archive(job):
        result = save(job)
        if exclusive:
            import ctypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateFileW.restype = ctypes.c_void_p
            handle = kernel.CreateFileW(result[0], 0x80000000, 0, None, 3, 128, None)
            assert handle not in (None, ctypes.c_void_p(-1).value)
            handles.callback(kernel.CloseHandle, ctypes.c_void_p(handle))
        if lock == "replaced":
            Path(job.outputs[0][1]).write_bytes(b"replacement")

        def busy(file, *args, **kwargs):
            if str(file) == result[0] and args and args[0] == "rb":
                attempts.append(file)
                if exclusive:
                    return real_open(file, *args, **kwargs)
                if lock != "brief" or len(attempts) < 2:
                    raise PermissionError("sharing violation")
            return real_open(file, *args, **kwargs)
        monkeypatch.setattr(builtins, "open", busy)
        return result

    monkeypatch.setattr(manager, "_archive_outputs", archive)
    with ExitStack() as handles:
        manager._run_one(job)
    row, = _history()
    assert 2 <= len(attempts) <= 5
    if lock == "replaced":
        assert job.status == "error" and not row["output_paths"] and Path(job.media_path).is_file()
    else:
        assert job.status == row["status"] == "finished"
        assert not Path(job.media_path).exists()
        saved, = row["output_paths"]
        assert Path(saved).is_relative_to(tmp_path / ("archive" if lock == "brief" else "jobs"))
        assert bool(job.warning) == (lock != "brief")
        monkeypatch.setattr(builtins, "open", real_open)
        if lock in ("history_edit", "archive_edit"):
            from app.dialogs import viewer_exports

            def candidates():
                return manager.output_candidates(job, "srt")

            working, published = candidates()
            assert working == saved and working in job.output_digests
            original = Path(published).read_bytes()
            target = saved if lock == "history_edit" else published
            edited = "می‌شود 中文".encode()
            viewer_exports.write_atomically(target, edited, expect_stamp=viewer_exports.file_stamp(target))
            held = candidates()
            manager.submit_upload("second.wav", b"media", ["srt"])
            assert manager.get(job.job_id) is None and not Path(saved).exists()
            moved, = _history()[0]["output_paths"]
            assert Path(moved).read_bytes() == (edited if lock == "history_edit" else original)
            assert Path(published).read_bytes() == (original if lock == "history_edit" else edited)
            assert jobs.read_output(job, held, refresh=candidates)[1] == original
            return
        assert _manager(tmp_path, _write)._discard_dir(job.work_dir)
        moved, = _history()[0]["output_paths"]
        assert "می‌شود" in Path(moved).read_text("utf-8")


@pytest.mark.parametrize("partial", [True, False])
def test_local_export_marks_partial_even_after_shortening(tmp_path, endpoint_case, partial):
    def stop(task, *_):
        if partial:
            task.cancelled = True
            tr._save_partial_subtitles(task, [dict(start=0., end=.4, text="中文")], None)
        else:
            _write(task)
    source = tmp_path / ("中文" * 40 + ".wav")
    source.write_bytes(endpoint_case.audio.read_bytes())
    manager = _manager(tmp_path, stop)
    job = manager.get(manager.submit_local(str(source), str(tmp_path), ["srt"]))
    manager._run_one(job)
    output, = tmp_path.glob("*.srt")
    assert len(output.name.encode("utf-8")) <= 255
    assert output.name.endswith(".partial.srt") == partial
    assert output.read_bytes() == Path(job.outputs[0][1]).read_bytes()


@pytest.mark.parametrize("fault", ["none", "owner", "content", "archive", "arrow", "words", "metadata"])
def test_only_duplicate_server_checkpoint_retires(tmp_path, endpoint_case, monkeypatch, fault):
    import json
    from core import _checkpoint as cp

    def decode(task, *_):
        def cues():
            yield Segment(.1, .5, "می‌شود --> 中文")
            task.cancelled = True
        install_model(monkeypatch, cues())
        tr.transcribe(task)

    manager = _manager(tmp_path, decode)
    job = manager.get(manager.submit_upload("中文.wav", endpoint_case.audio.read_bytes(), ["srt"]))
    path = cp.checkpoint_path(job.media_path)
    save = manager._archive_outputs
    before = []
    def archive(job):
        data = json.loads(path.read_bytes())
        if fault == "owner":
            data["owner_run_id"] = "a" * 16
        if fault == "content":
            data["segments"][0]["text"] = "different"
        if fault == "arrow":
            data["segments"][0]["text"] = "می‌شود → 中文"
        if fault == "words":
            data["segments"][0]["words"] = [{"start": .1, "end": .4, "word": "different"}]
        if fault == "metadata":
            data["language"] = "vi"
        if fault in ("arrow", "words", "metadata"):
            assert tr.get_writer("srt")(data["segments"]).encode() == Path(job.outputs[0][1]).read_bytes()
        path.write_text(json.dumps(data), encoding="utf-8")
        before.append(path.read_bytes())
        if fault == "archive":
            return job.retained_paths()
        return save(job)
    monkeypatch.setattr(manager, "_archive_outputs", archive)
    manager._run_one(job)
    assert job.status == "cancelled" and before
    if fault == "none":
        assert not path.exists()
    else:
        assert path.read_bytes() == before[0]
