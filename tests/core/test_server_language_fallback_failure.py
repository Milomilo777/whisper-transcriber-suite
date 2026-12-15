"""Language model fallback must remain visible across later job failures."""

from pathlib import Path

import pytest

from core import server, transcriber
from core.server import jobs


@pytest.mark.parametrize("failure", ["decode", "archive"])
def test_later_failure_preserves_language_model_fallback(tmp_path, monkeypatch, failure):
    ran = []

    def unavailable(*args):
        raise transcriber.LanguageModelLoadError("cannot load model")

    def general(task, *_):
        ran.append("general")
        if failure == "decode":
            raise RuntimeError("decode failed")
        result = Path(task.file_path).with_suffix(".txt")
        result.write_bytes(b"transcript")
        task.output_paths = [str(result)]

    def full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(transcriber, "transcribe_with_language_model", unavailable)
    monkeypatch.setattr(transcriber, "release_language_model", lambda: None)
    monkeypatch.setattr(transcriber, "transcribe", general)
    monkeypatch.setattr(server, "_note_gpu_fallback", lambda *_: None)
    monkeypatch.setattr(jobs, "_copy_output_atomic", full)
    manager = jobs.JobManager(server._real_transcribe, jobs_root=str(tmp_path / "jobs"),
                              record_history=False)
    jid = manager.submit_upload("call.wav", b"audio", ["txt"], language="fa",
                                language_model=("test-fa", "Persian model"))
    job = manager.get(jid)
    manager._run_one(job)
    assert ran == ["general"]
    info = job.public_dict()
    notes = " ".join([info.get("warning", ""), *info.get("warnings", [])])
    if failure == "archive":
        assert info["status"] == "finished"
        assert "Download them now" in notes
    else:
        assert info["status"] == "error"
    assert info.get("language_model") != "Persian model"
    assert "general model" in notes.lower()
