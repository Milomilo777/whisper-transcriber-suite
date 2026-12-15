"""Assistant clients should be able to read a completed, retained transcript."""
from pathlib import Path

from core.server import mcp
from core.server.jobs import JobManager, STATUS_ERROR, STATUS_FINISHED


def _call(manager, tool, job_id):
    return mcp.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": tool, "arguments": {"job_id": job_id}}},
        manager, app_version="test", client_address="stdio",
    )["result"]


def _write_transcript(task, *_args):
    result = Path(task.file_path).with_suffix(".txt")
    result.write_text("complete transcript", encoding="utf-8")
    task.output_paths = [str(result)]


def test_temporary_read_lock_at_settlement_does_not_lose_verified_result(tmp_path, monkeypatch):
    import pytest
    from unittest.mock import Mock

    from core import history, transcriber
    from core.server import jobs

    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "history.db")
    real_open = open
    locked = set()

    def render(task, *_):
        task.output_paths = transcriber._write_outputs(
            str(Path(task.file_path).with_suffix("")),
            [{"start": 0, "end": 1, "text": "Original"}],
            task.file_path, formats=["txt"], template="{base}.{ext}",
        )
        locked.update(task.output_paths)

    def fail_read(file, mode="r", *args, **kwargs):
        if "r" in mode and str(file) in locked:
            raise PermissionError("temporarily locked")
        return real_open(file, mode, *args, **kwargs)

    manager = JobManager(render, jobs_root=str(tmp_path / "jobs"), max_jobs=1)
    try:
        job_id = manager.submit_upload("talk.wav", b"audio", ["txt"])
        job = manager.get(job_id)
        with monkeypatch.context() as fault:
            fault.setattr(jobs, "_copy_output_atomic", Mock(side_effect=PermissionError("locked")))
            fault.setattr("builtins.open", fail_read)
            manager._run_one(job)
        live, = manager.output_candidates(job, "txt")
        assert live in locked and job.warning
        assert _call(manager, "get_result", job_id)["content"][0]["text"].strip() == "Original"
        manager.submit_upload("next.wav", b"audio", ["txt"])

        def candidates():
            return manager.output_candidates(job, "txt")

        archived, data = jobs.read_output(job, candidates(), refresh=candidates)
        assert archived != live and data.decode("utf-8-sig").strip() == "Original"
        Path(archived).write_bytes(b"later edit")
        with pytest.raises(FileNotFoundError):
            jobs.read_output(job, candidates(), refresh=candidates)
    finally:
        manager.stop()


def test_incomplete_local_result_stays_unavailable_after_export_failure(tmp_path):
    def fail_after_write(task, *_args):
        _write_transcript(task)
        raise RuntimeError("engine stopped before completion")

    source = tmp_path / "talk.wav"
    source.write_bytes(b"original")
    manager = JobManager(fail_after_write, jobs_root=str(tmp_path / "jobs"), record_history=False)
    try:
        job_id = manager.submit_local(str(source), str(tmp_path), ["txt"])
        source.rename(tmp_path / "moved.wav")
        manager._run_one(manager.get(job_id))
        status = _call(manager, "job_status", job_id)["structuredContent"]
        assert status["status"] == STATUS_ERROR and status["outputs"]
        assert "saving beside the original failed" in status["warning"]
        assert _call(manager, "get_result", job_id)["isError"]
    finally:
        manager.stop()


def test_get_result_after_local_export_failed(tmp_path):
    source = tmp_path / "talk.wav"
    source.write_bytes(b"original")
    manager = JobManager(_write_transcript, jobs_root=str(tmp_path / "jobs"),
                         record_history=False)
    try:
        job_id = manager.submit_local(str(source), str(tmp_path), ["txt"])
        source.rename(tmp_path / "moved.wav")  # The staged copy is already safe.
        manager._run_one(manager.get(job_id))
        status = _call(manager, "job_status", job_id)["structuredContent"]
        assert status["status"] == STATUS_ERROR
        assert "saving beside the original failed" in status["warning"]
        assert [row["fmt"] for row in status["outputs"]] == ["txt"]
        result = _call(manager, "get_result", job_id)
        assert not result["isError"], result["content"]
        assert result["content"][0]["text"] == "complete transcript"
    finally:
        manager.stop()


def test_get_result_with_legacy_manager_and_job(tmp_path):
    from types import SimpleNamespace

    path = tmp_path / "talk.txt"
    path.write_bytes(b"completed")
    manager = SimpleNamespace(get=lambda key: SimpleNamespace(status=STATUS_FINISHED),
                              output_path=lambda key, fmt: str(path))
    result = _call(manager, "get_result", "legacy")
    assert result["content"][0]["text"] == "completed"


def test_get_result_uses_original_if_evicted_during_read(tmp_path, monkeypatch):
    from core import history
    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "history.db")
    manager = JobManager(_write_transcript, jobs_root=str(tmp_path / "jobs"), max_jobs=1)
    try:
        job_id = manager.submit_upload("talk.wav", b"audio", ["txt"])
        job = manager.get(job_id)
        manager._run_one(job)
        live, archive = manager.output_candidates(job, "txt")
        Path(archive).write_text("private edit", encoding="utf-8")
        real_open = open

        def evict(path, *args, **kwargs):
            if path == live:
                monkeypatch.setattr("builtins.open", real_open)
                manager.submit_upload("next.wav", b"audio", ["txt"])
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr("builtins.open", evict)
        result = _call(manager, "get_result", job_id)
        assert manager.get(job_id) is None
        assert result["content"][0]["text"] == "complete transcript"
        assert Path(archive).read_text(encoding="utf-8") == "private edit"
    finally:
        manager.stop()


def test_locked_live_output_never_exposes_history_edits(tmp_path, monkeypatch):
    from core import history
    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "history.db")
    manager = JobManager(_write_transcript, jobs_root=str(tmp_path / "jobs"))
    try:
        job_id = manager.submit_upload("talk.wav", b"audio", ["txt"])
        job = manager.get(job_id)
        manager._run_one(job)
        live, archive = manager.output_candidates(job, "txt")
        real_open = open

        def locked(path, *args, **kwargs):
            if path == live:
                raise PermissionError("live copy in use")
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr("builtins.open", locked)
        assert not _call(manager, "get_result", job_id)["isError"]
        Path(archive).write_text("private edit", encoding="utf-8")
        result = _call(manager, "get_result", job_id)
        assert result["isError"] and "private edit" not in str(result)
    finally:
        manager.stop()


def test_failed_archive_never_substitutes_an_older_result(tmp_path, monkeypatch):
    from core import history

    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "history.db")
    manager = JobManager(_write_transcript, jobs_root=str(tmp_path / "jobs"))
    job_id = manager.submit_upload("talk.wav", b"audio", ["txt"])
    job = manager.get(job_id)
    previous = Path(manager._outputs_root) / job_id[:12] / "talk.txt"
    previous.parent.mkdir(parents=True)
    previous.write_bytes(b"unrelated result")
    manager._run_one(job)
    live = manager.output_path(job_id, "txt")
    assert job.status == STATUS_FINISHED and job.warning
    assert _call(manager, "get_result", job_id)["content"][0]["text"] == "complete transcript"
    with history.HistoryDB() as db:
        assert db.list_transcriptions()[0]["output_paths"] == [live]
    assert manager.output_candidates(job, "txt") == [live]
    Path(live).write_bytes(b"corrected transcript")
    assert _call(manager, "get_result", job_id)["isError"]
    assert manager._discard_dir(job.work_dir, job)
    with history.HistoryDB() as db:
        saved, = db.list_transcriptions()[0]["output_paths"]
    assert Path(saved).read_bytes() == b"corrected transcript"
    assert previous.read_bytes() == b"unrelated result"
    assert _call(manager, "get_result", job_id)["isError"]


def test_read_refreshes_after_first_archive_succeeds_during_eviction(tmp_path, monkeypatch):
    from core.server import jobs

    manager = JobManager(_write_transcript, jobs_root=str(tmp_path / "jobs"), max_jobs=1, record_history=False)
    job_id = manager.submit_upload("talk.wav", b"audio", ["txt"])
    job = manager.get(job_id)
    with monkeypatch.context() as fault:
        def full(*args, **kwargs):
            raise OSError("archive full")

        fault.setattr(jobs, "_copy_output_atomic", full)
        manager._run_one(job)
    live, = manager.output_candidates(job, "txt")
    real_open = open

    def evict(path, *args, **kwargs):
        if path == live:
            monkeypatch.setattr("builtins.open", real_open)
            manager.submit_upload("next.wav", b"audio", ["txt"])
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", evict)
    result = _call(manager, "get_result", job_id)
    assert manager.get(job_id) is None
    assert result["content"][0]["text"] == "complete transcript"


def test_get_result_uses_archive_if_live_copy_is_locked(tmp_path, monkeypatch):
    manager = JobManager(_write_transcript, jobs_root=str(tmp_path / "jobs"),
                         outputs_root=str(tmp_path / "archive"), record_history=False)
    try:
        job_id = manager.submit_upload("talk.wav", b"audio", ["txt"])
        job = manager.get(job_id)
        manager._run_one(job)
        assert job.status == STATUS_FINISHED
        live, archive = map(Path, manager.output_candidates(job, "txt"))
        assert archive.read_text(encoding="utf-8") == "complete transcript"
        real_open = open
        reads = []

        def locked(path, *args, **kwargs):
            if not isinstance(path, int) and Path(path) in (live, archive):
                reads.append(Path(path))
            if not isinstance(path, int) and Path(path) == live:
                raise PermissionError("live copy in use")
            return real_open(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr("builtins.open", locked)
            patch.setattr("io.open", locked)
            result = _call(manager, "get_result", job_id)
        assert live in reads
        assert not result["isError"], result["content"]
        assert archive in reads
        assert result["content"][0]["text"] == "complete transcript"

        archive.unlink()
        with monkeypatch.context() as patch:
            patch.setattr("builtins.open", locked)
            failed = _call(manager, "get_result", job_id)
        assert failed["isError"] and "live copy in use" in failed["content"][0]["text"]
    finally:
        manager.stop()


def test_unheld_job_reuses_unchanged_history_archive(tmp_path, monkeypatch):
    from core import history

    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "history.db")
    archive = tmp_path / "outputs"
    manager = JobManager(_write_transcript, jobs_root=str(tmp_path / "jobs"),
                         outputs_root=str(archive), max_jobs=1)
    try:
        first = manager.submit_upload("talk.wav", b"audio", ["txt"])
        manager._run_one(manager.get(first))
        with history.HistoryDB() as db:
            saved, = db.list_transcriptions()[0]["output_paths"]
        manager.submit_upload("next.wav", b"audio", ["txt"])
        assert manager.get(first) is None
        assert list(archive.rglob("*.txt")) == [Path(saved)]
        assert Path(saved).read_text(encoding="utf-8") == "complete transcript"
    finally:
        manager.stop()
