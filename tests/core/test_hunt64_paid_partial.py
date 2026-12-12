"""Keep paid speech when the source volume fills before a provider failure."""

import errno
from pathlib import Path
import wave

import pytest

from core import _checkpoint, convert, transcriber as tr
from core.backends.base import PartialResultError
from core.task import TranscriptionTask


@pytest.mark.parametrize("profile_full", [False, True])
def test_paid_prefix_survives_full_media_volume(tmp_path, monkeypatch, profile_full):
    profile = tmp_path / "profile"
    media = tmp_path / "media"
    profile.mkdir()
    media.mkdir()
    source = media / "talk.wav"
    with wave.open(str(source), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        for _ in range(10):
            stream.writeframes(bytes(60 * 32000))

    class Backend:
        def transcribe_to_segments(self, *args, **kwargs):
            raise PartialResultError(
                "chunk 2 failed (chunk 1 finished)",
                [{"start": 0.0, "end": 1.0, "text": "Paid opening remarks"}],
                "en",
            )

    stage = convert._stage_output

    def stage_on_volume(target, payload):
        if profile_full or Path(target).parent == media:
            raise OSError(errno.ENOSPC, "media volume full", target)
        return stage(target, payload)

    monkeypatch.setattr(convert, "_stage_output", stage_on_volume)
    monkeypatch.setattr(_checkpoint, "user_data_dir", lambda: profile)
    monkeypatch.setattr(tr, "config", {"transcribe_backend": "cloud_stt"})
    monkeypatch.setattr(tr, "_prepare_transcription_audio", lambda *args: 600.0)
    task = TranscriptionTask(str(source))

    with pytest.raises(PartialResultError, match="chunk 2 failed") as caught:
        tr._transcribe_via_alt_backend("cloud_stt", task, None, None, None, backend=Backend())

    assert not task.output_paths
    if profile_full:
        assert "could not save" in str(caught.value)
        assert "Recovery data:" not in str(caught.value)
        return
    kept, = profile.rglob("*.output-recovery.json")
    assert str(kept) in str(caught.value)
    assert any(
        b"Paid opening remarks" in path.read_bytes()
        for path in profile.rglob("*")
        if path.is_file() and path.suffix in {".srt", ".json", ".txt"}
    )
