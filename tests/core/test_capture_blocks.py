"""A recording is already playable when the capture thread disappears."""
import errno
import wave

import pytest

from core import recorder


def test_last_block_at_the_riff_limit_remains_recoverable(tmp_path, monkeypatch):
    from core import recording_recovery as recovery

    # Simulate a multi-hour take without creating a multi-gigabyte file.
    monkeypatch.setattr(recorder, "MAX_PCM_BYTES", 10)
    path = tmp_path / "voice_clone" / "take" / "sample_1.wav"
    capture = recorder.Recorder(str(path), recover_reference=True)
    with capture._open_wave(48000) as stream:
        stream.writeframes(b"\x01\x02" * 4)
        with pytest.raises(OSError, match="WAV size limit") as failure:
            stream.writeframes(b"\x03\x04" * 2)
        capture.last_error = str(failure.value)
    capture.stop()
    saved, = recovery.find_recordings(tmp_path)
    with wave.open(str(saved.save_copy(tmp_path)), "rb") as reader:
        assert reader.getnframes() == 5
        assert reader.readframes(5) == b"\x01\x02" * 4 + b"\x03\x04"
    assert path.stat().st_size == 54


@pytest.mark.parametrize("rate", [16000, 48000])
def test_every_block_is_readable_before_close(tmp_path, monkeypatch, rate):
    path = tmp_path / "take.wav"
    syncs = []
    monkeypatch.setattr(recorder.os, "fsync", syncs.append)
    expected = b""
    with recorder.Recorder(str(path))._open_wave(rate) as stream:
        for block in (b"\x01\x00" * 1024, b"\x02\x00" * rate, b"\x03\x00" * 3):
            stream.writeframes(block)
            expected += block
            with wave.open(str(path), "rb") as reader:
                assert reader.getframerate() == rate
                assert reader.getnframes() == len(expected) // 2
                assert reader.readframes(reader.getnframes()) == expected
        assert len(syncs) >= 2
    with wave.open(str(path), "rb") as final:
        assert final.getnframes() == len(expected) // 2


def test_sync_failure_leaves_the_last_complete_block(tmp_path, monkeypatch):
    path = tmp_path / "take.wav"
    stream = recorder.Recorder(str(path))._open_wave(16000)

    def fail(_fd):
        raise OSError("cannot sync")

    try:
        with monkeypatch.context() as faults:
            faults.setattr(recorder.os, "fsync", fail)
            with pytest.raises(OSError, match="cannot sync"):
                stream.writeframes(b"\x01\x00" * 128)
    finally:
        stream.close()
    with wave.open(str(path), "rb") as reader:
        assert reader.getnframes() == 128


def test_filesystem_without_sync_still_flushes_playable_audio(tmp_path, monkeypatch):
    def unsupported(_fd):
        raise OSError(errno.EINVAL, "sync unsupported")

    monkeypatch.setattr(recorder.os, "fsync", unsupported)
    path = tmp_path / "sample_1.wav"
    mic = recorder.Recorder(str(path), recover_reference=True)
    with mic._open_wave(16000) as stream:
        stream.writeframes(b"\x01\x00" * 64)
        with wave.open(str(path), "rb") as reader:
            assert reader.getnframes() == 64
    mic.stop()
    assert mic.last_error is None
