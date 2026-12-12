"""The release check must not discard a real job while preparing a fixture."""

import sys
import time
from types import SimpleNamespace

import pytest

from core import _checkpoint
from tools import e2e_cancel_pause as check


@pytest.mark.parametrize("complete", [False, True])
def test_existing_checkpoint_survives_worker_start_failure(tmp_path, monkeypatch, complete):
    video = tmp_path / "interview.mp4"
    video.write_bytes(b"fixture")
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "profile"))
    monkeypatch.setattr(check, "VIDEO", video)
    monkeypatch.setattr(_checkpoint, "_RUN_IDENTITY", {})
    path = _checkpoint.write_checkpoint(
        str(video), backend="faster_whisper", model_name="tiny", language="en",
        language_probability=1.0, cfg_fingerprint="previous", last_end_time=4.0,
        segments=[{"start": 0.0, "end": 4.0, "text": "original interview"}],
        checkpoint_time=time.time(), owner_run_id="a" * 16, transcription_completed=complete,
    )
    assert path.is_relative_to(tmp_path)
    saved = _checkpoint.load_checkpoint(str(video))
    assert saved and saved["owner_run_id"] == "a" * 16
    assert not _checkpoint.validate_checkpoint(
        saved, backend="faster_whisper", model_name="tiny", cfg_fingerprint="previous",
    )
    previous = path.read_bytes()

    class WorkerUnavailable(OSError):
        pass

    def refuse_start(*args, **kwargs):
        raise WorkerUnavailable("worker could not start")

    monkeypatch.setitem(sys.modules, "core.transcriber", SimpleNamespace(
        has_resumable_checkpoint=_checkpoint.has_checkpoint,
    ))
    monkeypatch.setattr(check, "subprocess", SimpleNamespace(
        Popen=refuse_start, PIPE=-1, STDOUT=-2, CREATE_NO_WINDOW=0,
    ))
    try:
        check.main()
    except WorkerUnavailable:
        pass
    assert path.is_file()
    assert path.read_bytes() == previous
