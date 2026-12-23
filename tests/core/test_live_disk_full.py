"""The disk fills while listening: what was said before must stay on it, and the tab must say so."""
import errno
from pathlib import Path
import threading

import pytest

from core import live
from tests.core.test_live_quiet_microphone import finish, hear, mic  # noqa: F401 (fixture)
from tests.core.test_live_quiet_playback import spoken
from tests.timing import HANG_TIMEOUT


@pytest.mark.parametrize("when", ["every sentence", "last sentence"])
def test_no_room_for_a_sentence_file(mic, monkeypatch, when):  # noqa: F811
    lost = []
    write = live._write_pcm_wav

    def write_wav(target, *args):
        if hasattr(target, "name"):  # the other caller only builds a copy in memory to compare
            lost.append(target.name)
            if when == "every sentence" or len(lost) == 3:
                target.write(b"RIFF")
                raise OSError(errno.ENOSPC, "No space left on device")
        write(target, *args)

    monkeypatch.setattr(live, "_write_pcm_wav", write_wav)
    hear(mic, spoken(6.9, .05))
    kept = finish(mic)
    mic.transcript_saved = True
    kept = kept or mic.finish_recording()
    assert len(lost) == 3
    assert kept == mic.recording_path and Path(kept).exists()
    assert "failed" in mic.incomplete_reason
    assert any(event.kind == "error" and "No space" in event.detail for event in mic.drain_events(100))


def test_stop_and_exit_while_the_last_sentence_is_decoded(mic):  # noqa: F811
    decoding, go_on = threading.Event(), threading.Event()

    def decode(path):
        decoding.set()
        assert go_on.wait(HANG_TIMEOUT)
        return "last words"

    mic.transcribe_chunk = decode
    mic._consumer = threading.Thread(target=mic._consume, daemon=True)
    mic._consumer.start()
    try:
        hear(mic, spoken(1.5, .05))
        mic.stop_capture()
        assert decoding.wait(HANG_TIMEOUT)
        # The exit path: a short wait, then the files are released.
        mic.stop(timeout=.05)
        assert mic.finish_recording() == ""
        assert Path(mic.recording_path).exists(), "deleted while its last sentence was still open"
    finally:
        go_on.set()
    assert mic.wait_drained(HANG_TIMEOUT)
    assert [e.text for e in mic.drain_events(100) if e.kind == "text"] == ["last words"]
    assert mic.unsaved_text and Path(mic.journal_path).read_text(encoding="utf-8").strip() == "last words"
