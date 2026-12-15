"""Only the file associated with the captured audio can supply its captions."""
from pathlib import Path
import wave

from core import live


def test_replacement_after_dispatch_cannot_stand_in_for_session_audio(tmp_path):
    original = b"\x00\x20" * 16000
    unrelated = b"\x00\x30" * 16000
    other = tmp_path / "other.wav"
    live.write_wav(str(other), unrelated, 16000)

    def pending_decode(path):
        # A different file takes the name while the request waits for the worker.
        try:
            other.replace(path)
        except PermissionError:
            # Holding the original open may prevent replacement on Windows.
            pass
        with wave.open(path, "rb") as audio:
            content = audio.readframes(audio.getnframes())
        return "original speaker" if content == original else "different speaker"

    session = live.LiveSession(pending_decode, str(tmp_path / "run"))
    take = tmp_path / "run/live-session.wav"
    session.recording_path = live.write_wav(str(take), original, 16000)
    session._consume_one((1, original, 0.0, 16000))
    lines = [ev.text for ev in session.drain_events() if ev.kind == "text"]
    journal = Path(session.journal_path)
    logged = journal.read_text(encoding="utf-8") if journal.is_file() else ""
    if lines:
        (tmp_path / "saved.txt").write_text("\n".join(lines), encoding="utf-8")
        session.text_reported()
        session.transcript_saved = True
    session.finish_recording()
    assert "different speaker" not in lines and "different speaker" not in logged
    if lines:
        assert lines == ["original speaker"] and "original speaker" in logged
    else:
        assert not journal.exists() and "failed" in session.incomplete_reason
        assert take.is_file()
        with wave.open(str(take), "rb") as recovered:
            assert recovered.readframes(recovered.getnframes()) == original
