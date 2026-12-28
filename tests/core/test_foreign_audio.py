"""Channel identity and zero input. Behaviour from https://github.com/SYSTRAN/faster-whisper
and https://github.com/ggml-org/whisper.cpp. No external media required.
"""
from struct import pack
import wave

import pytest

from core.media_audio import (
    AudioPreparationCancelled, AudioPreparationError, prepare_audio_track,
)


@pytest.mark.parametrize("mode", ["stereo", "empty", "cancel"])
def test_selection_keeps_exact_stereo_and_cleans_failures(tmp_path, mode):
    source = tmp_path / "می‌روم [中文].wav"
    pcm = b"" if mode == "empty" else b"".join(
        pack("<hh", i, -i) for i in range(16003)
    )
    with wave.open(str(source), "wb") as f:
        f.setparams((2, 2, 16000, 0, "NONE", "not compressed"))
        f.writeframes(pcm)
    original = source.read_bytes()

    def prepare():
        return prepare_audio_track(str(source), 0, tmp_path, lambda: mode == "cancel", stereo=True)

    if mode == "stereo":
        with wave.open(str(prepare()), "rb") as f:
            assert f.getparams()[:4] == (2, 2, 16000, 16003)
            assert f.readframes(16003) == pcm
    else:
        with pytest.raises(AudioPreparationCancelled if mode == "cancel" else AudioPreparationError):
            prepare()
        assert list(tmp_path.iterdir()) == [source]
    assert source.read_bytes() == original
