"""A CPU retry can fail before the first decoded window reports progress."""
import pytest

from core import server, transcriber, worker
from core.backends import nvidia_asr
from core.server import jobs, mcp
from tests.core.test_gpu_fallback_warning import _run_worker
from tests.core.test_nvidia_cpu_warning import _gpu_backend, _select
from tests.core.test_server_jobs import _make_manager, _wait_terminal


@pytest.fixture(params=["profile", "task_settings"])
def failed_retry(monkeypatch, request):
    backend = _gpu_backend(monkeypatch, ooms=(1, 2), rnnt=False)
    _select(monkeypatch, backend)
    if request.param == "task_settings":
        monkeypatch.setattr(transcriber, "_apply_runtime_overrides", lambda task, overrides: {})
        monkeypatch.setattr("core.config.load_project_overrides", lambda path: {})

    def cpu_inference(*args, **kwargs):
        raise MemoryError("CPU retry exhausted memory")

    monkeypatch.setattr(nvidia_asr, "_build_pipeline", lambda *a, **kw: cpu_inference)

    def decode(task, progress_cb, log_cb, language_cb=None):
        def run():
            backend.transcribe_to_segments(
                task.file_path, duration=12, progress_cb=progress_cb, log_cb=log_cb,
            )

        if request.param == "task_settings":
            # A task can override word timing but cannot switch the loaded engine.
            task.task_settings = {"transcribe_backend": "faster_whisper", "word_timestamps": True}
            with transcriber._runtime_overrides_scope(task):
                assert transcriber.config["transcribe_backend"] == "nvidia_asr"
                assert transcriber.config["word_timestamps"] is True
                run()
        else:
            run()

    monkeypatch.setattr(worker, "transcribe", decode)
    monkeypatch.setattr(transcriber, "transcribe", decode)
    return backend


def test_worker_reports_cpu_switch_before_failed_retry(monkeypatch, capsys, failed_retry):
    # The worker runs in-process here. Keep pytest's logging handlers in place.
    monkeypatch.setattr(worker, "setup_logging", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_install_log_filters", lambda: None)
    events = _run_worker(
        monkeypatch, capsys, [{"action": "transcribe", "file_path": "talk.wav"}],
        effective=transcriber.get_effective_device,
    )
    assert failed_retry.downgraded and failed_retry.device == "cpu"
    error = next(e for e in events if e["event"] == "error")
    assert "CPU retry exhausted memory" in str(error)
    codes = [e["code"] for e in events[:events.index(error)] if e["event"] == "warning"]
    assert codes == ["gpu_fallback_cpu"]


def test_failed_retry_keeps_cpu_switch_in_status_and_webhook(tmp_path, failed_retry):
    manager = _make_manager(tmp_path, server._real_transcribe)
    try:
        job_id = manager.submit_upload("talk.wav", b"RIFF", ["srt"])
        job = _wait_terminal(manager, job_id)
        assert job.status == jobs.STATUS_ERROR and "CPU retry exhausted memory" in job.error
        assert failed_retry.downgraded and failed_retry.device == "cpu"
        status = mcp._job_status({"job_id": job_id}, manager)["structuredContent"]
        webhook = jobs.webhook_payload(job)
        notes = transcriber.gpu_fallback_warning(transcriber.get_effective_device("nvidia_asr"))
        assert notes is not None
        expected = [notes["message"]]
        assert (status.get("warnings", []), webhook["warnings"]) == (expected, expected)
    finally:
        manager.stop()


@pytest.mark.parametrize("probe_fails", [False, True])
def test_final_probe_preserves_the_original_error_and_never_duplicates(monkeypatch, probe_fails):
    from tests.core.test_server_gpu_warning import _eff, _job

    job = _job()
    failure = RuntimeError("decode stopped")

    def decode(task, progress, *args):
        progress(20)
        raise failure

    def probe():
        if probe_fails:
            raise OSError("probe failed")
        return _eff()

    monkeypatch.setattr(transcriber, "release_language_model", lambda: None)
    monkeypatch.setattr(transcriber, "transcribe", decode)
    monkeypatch.setattr(transcriber, "get_effective_device", probe)
    with pytest.raises(RuntimeError) as caught:
        server._real_transcribe(jobs._ServerTask(job))
    assert caught.value is failure
    assert len(job.warnings) == (0 if probe_fails else 1)
