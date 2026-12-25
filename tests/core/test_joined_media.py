"""Recordings put end to end: what the decoder leaves out is said, and Repair audio keeps it."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import wave

import pytest

from core import media_audio, speech_collect, worker
from core.paths import bundled_binary
from tests.core.test_transcription_endpoint_bounds import endpoint_case  # noqa: F401
from tests.timing import HANG_TIMEOUT

SECONDS = 3
CODECS = {
    "mp4": ("aac",), "m4a": ("aac", "-movflags", "+faststart"), "mkv": ("aac",), "webm": ("libopus",),
    "wma": ("wmav2",), "wav": ("pcm_s16le",), "flac": ("flac",), "ogg": ("libvorbis",),
}


@pytest.fixture(scope="module")
def parts(tmp_path_factory):
    folder = tmp_path_factory.mktemp("parts")

    def make(kind, count):
        joined = folder / f"{count}.{kind}"
        if not joined.exists():
            part = folder / f"part.{kind}"
            try:
                subprocess.run(
                    [bundled_binary("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=duration={SECONDS}",
                     "-c:a", *CODECS[kind], str(part)],
                    check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=HANG_TIMEOUT)
            except FileNotFoundError:
                pytest.skip("ffmpeg is not available")
            joined.write_bytes(part.read_bytes() * count)
        return str(joined)

    return make


def _heard(path, tmp_path):
    target = tmp_path / "heard.wav"
    speech_collect.write_decoded(path, str(target))
    with wave.open(str(target)) as sound:
        return sound.getnframes() / sound.getframerate()


@pytest.mark.parametrize("count", [1, 2, 3])
@pytest.mark.parametrize("kind", CODECS)
def test_the_answer_is_what_the_decoder_does(parts, tmp_path, kind, count):
    path = parts(kind, count)
    lost = _heard(path, tmp_path) < SECONDS * count - 1
    assert media_audio.joined_past_reach(path) is lost
    assert lost is (count > (2 if kind in ("mkv", "webm") else 1) and kind not in ("flac", "ogg"))


@pytest.mark.parametrize("data", [
    b"", b"\0" * 64, b"\0\0\0\x18ftypisom" + b"\0" * 64, b"\0\0\0\x01ftyp" + b"\xff" * 64,
    b"\x1a\x45\xdf\xa3", b"\x1a\x45\xdf\xa3\0" + b"\xff" * 64, b"RIFF\xff\xff\xff\xffWAVE",
    bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c") + b"\0" * 64,
])
def test_a_damaged_file_gives_no_answer(tmp_path, data):
    path = tmp_path / "x"
    path.write_bytes(data)
    assert media_audio.joined_past_reach(str(path)) is False
    assert media_audio.joined_past_reach(str(tmp_path / "gone")) is False


def test_a_fragmented_recording_is_one_recording(tmp_path):
    def atom(kind, size=8):
        return (size + 8).to_bytes(4, "big") + kind + bytes(size)

    path = tmp_path / "x.mp4"
    fragment = atom(b"ftyp") + atom(b"moov") + atom(b"moof") + atom(b"mdat")
    path.write_bytes(fragment * 2)
    assert not media_audio.joined_past_reach(str(path))
    path.write_bytes(fragment.replace(atom(b"moof"), b"") * 2)
    assert media_audio.joined_past_reach(str(path))


def test_a_segment_of_unknown_length_gives_no_answer(tmp_path):
    """A live recording does not say where it ends: what looks like a next one can be its sound."""
    header, segment = b"\x1a\x45\xdf\xa3\x80", b"\x18\x53\x80\x67"
    path = tmp_path / "x.webm"
    path.write_bytes(header + segment + b"\xfe" + bytes(126) + header * 2 + bytes(16))
    assert media_audio.joined_past_reach(str(path))
    path.write_bytes(header + segment + b"\xff" + bytes(127) + header * 2 + bytes(16))
    assert not media_audio.joined_past_reach(str(path))


@pytest.mark.parametrize("count", [1, 2])
def test_the_job_says_that_a_part_is_missing(endpoint_case, parts, monkeypatch, capsys, count):  # noqa: F811
    from app.domain.status_line import problem_line

    monkeypatch.setattr(worker, "transcribe", lambda task, *a, **kw: None)
    monkeypatch.setattr(worker, "load_existing_model", lambda cb: True)
    monkeypatch.setattr(worker, "_SESSION_TOKEN", "token")
    lines = [{"action": "transcribe", "file_path": parts("mp4", count)}, {"action": "shutdown"}]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(
        json.dumps({**line, "_token": "token"}) + "\n" for line in lines)))
    worker.main()
    told = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    said = [problem_line(event["message"]) for event in told if event.get("event") == "log"]
    assert [text for text in said if text and "joined end to end" in text] == (
        ["This file is several recordings joined end to end, and not all of it can be read. "
         "Transcribe the recordings one by one."] if count == 2 else [])
    assert any(event.get("event") == "done" for event in told)


@pytest.mark.parametrize("kind", ["flac", "mkv"])
def test_repair_keeps_every_part_that_can_be_read(parts, tmp_path, kind):
    result = media_audio.repair_audio(parts(kind, 2), None, tmp_path / "copies", lambda: False)
    assert result is not None and result.recovered == pytest.approx(2 * SECONDS, abs=0.3)
    assert result.expected is None  # not "0:06 of 0:03 is playable"


def test_repair_falls_back_to_ffmpeg(parts, tmp_path, monkeypatch):
    from av.error import InvalidDataError

    def refuse(*args, **kwargs):
        raise InvalidDataError(1, "Invalid data")

    monkeypatch.setattr(speech_collect, "write_decoded", refuse)
    result = media_audio.repair_audio(parts("mp4", 1), None, tmp_path / "copies", lambda: False)
    assert result is not None and result.recovered == pytest.approx(SECONDS, abs=0.3)
    assert result.expected == pytest.approx(SECONDS, abs=0.3)


def test_repair_can_be_stopped_while_it_reads(parts, tmp_path):
    asked = []
    folder = tmp_path / "copies"
    with pytest.raises(media_audio.AudioPreparationCancelled):
        media_audio.repair_audio(parts("flac", 1), None, folder, lambda: asked.append(1) or len(asked) > 5)
    assert not list(folder.iterdir())
