"""Pressure at the boundary between completed speech and public exports."""
import errno
import json
from pathlib import Path

import pytest

from core import _checkpoint, convert, transcriber
from core.task import TranscriptionTask


@pytest.mark.parametrize("code,windows", [(errno.ENETDOWN, None), (errno.ESTALE, None),
                                         (errno.EINVAL, 64), (errno.EINVAL, 121),
                                         (errno.EHOSTDOWN, None), (errno.EINVAL, 1236)])
@pytest.mark.parametrize("partial", [False, True])
def test_disconnected_share_retries_only_unsaved_formats(tmp_path, monkeypatch, code, windows, partial):
    share = tmp_path / "网络"
    share.mkdir()
    source = tmp_path / "音声.wav"
    source.touch()
    task = TranscriptionTask(str(source))
    transcriber._note_run_identity(task)
    install = convert._install_new_output

    def disconnected(staged, target, **kwargs):
        if Path(target).parent == share and (not partial or target.endswith(".json")):
            failure = OSError(code, "lost network drive")
            if windows:
                failure.winerror = windows
            raise failure
        return install(staged, target, **kwargs)

    monkeypatch.setattr(convert, "_install_new_output", disconnected)
    segments = [{"start": 360001.0, "end": 360002.0, "text": "آخرین جمله"}]
    saved = transcriber._write_task_outputs(
        task, str(share / "音声"), segments, str(source), ["srt", "json"], template="{base}.{ext}",
    )
    assert task.output_paths == saved
    srt, data = map(Path, saved)
    assert srt.parent == (share if partial else data.parent)
    assert data.parent.parent == _checkpoint.user_data_dir() / "transcript-recovery"
    assert "100:00:01,000" in srt.read_text(encoding="utf-8")
    assert json.loads(data.read_text(encoding="utf-8"))[0]["text"] == segments[0]["text"]
    assert list(share.iterdir()) == ([srt] if partial else [])
