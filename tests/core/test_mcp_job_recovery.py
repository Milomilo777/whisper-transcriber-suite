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
