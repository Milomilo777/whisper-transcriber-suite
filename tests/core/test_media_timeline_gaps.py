"""Every step counts from the start of the media, also after a gap in its audio."""
from __future__ import annotations

from contextlib import ExitStack
import os
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("av")
pytest.importorskip("faster_whisper")

from core import _checkpoint as cp, denoise, diarization, media_audio, speech_collect, transcriber as tr  # noqa: E402
from core.task import TranscriptionTask  # noqa: E402
from tests.core.test_damaged_audio import encode, tones  # noqa: E402
from tests.core.test_delayed_audio_timeline import _samples, needs_ffmpeg  # noqa: E402
from tests.core.test_transcription_endpoint_bounds import (  # noqa: E402, F401
    Segment, endpoint_case, install_model, output_task,
)


_CUT = tr._slice_audio_from  # the fixture replaces it


def _gapped(folder: Path, suffix: str = ".mkv") -> str:
    """Twenty seconds of sound; five seconds are missing after the tenth. Tones at 2 s and 17 s."""
    return encode(folder / f"gap{suffix}", 20, [2, 12], gap=(10.0, 5.0))


@needs_ffmpeg
@pytest.mark.parametrize("start", [0.0, 5.0, 12.0])
def test_every_reader_keeps_the_gap(tmp_path, start):
    from core.backends import cloud_stt, google_cloud_stt, nvidia_asr

    source = _gapped(tmp_path)
    want = [pytest.approx(tone - start, abs=0.1) for tone in (2, 17) if tone >= start]
    assert tones(_samples(tr._slice_audio_from(source, start, tmp_path))) == want
    assert tones(nvidia_asr._decode_window(source, start, 22.0)) == want
    assert tones(diarization._prepare_audio_16k_mono(source, clip=(start, None))[0]) == want
    for module in (cloud_stt, google_cloud_stt):
        piece = module._encode_chunk_flac(source, start, 22.0)
        try:
            assert tones(speech_collect.decode_audio(piece)) == want
        finally:
            os.unlink(piece)


@needs_ffmpeg
def test_a_whole_file_without_a_range_and_a_cleaned_copy_keep_the_gap(tmp_path):
    source = _gapped(tmp_path)
    assert tones(diarization._prepare_audio_16k_mono(source)[0]) == pytest.approx([2, 17], abs=0.1)
    clean = str(tmp_path / "clean.wav")
    assert denoise._apply_chain(source, clean, "highpass=f=80", duration_s=25.0)
    assert tones(_samples(clean)) == pytest.approx([2, 17], abs=0.1)


def test_gaps_are_found_without_decoding(tmp_path):
    for suffix in (".mkv", ".m4a", ".ts"):
        assert speech_collect.has_gaps(_gapped(tmp_path, suffix))
        assert not speech_collect.has_gaps(encode(tmp_path / f"plain{suffix}", 5, [1]))
    for suffix in (".mp3", ".aac", ".ac3", ".mp2"):
        assert not speech_collect.has_gaps(encode(tmp_path / f"plain{suffix}", 5, [1]))
    broken = tmp_path / "broken.mkv"
    broken.write_bytes(b"no media")
    assert not speech_collect.has_gaps(str(broken))


def _joined(folder: Path) -> str:
    part = Path(encode(folder / "a.ts", 20, [2])).read_bytes()
    (folder / "joined.ts").write_bytes(part * 2)
    return str(folder / "joined.ts")


@needs_ffmpeg
def test_a_joined_recording_is_cut_on_the_clock_of_the_decoder(tmp_path, monkeypatch):
    """Its clock starts again in the middle: FFmpeg cannot seek there."""
    monkeypatch.setattr(cp, "scratch_dir", lambda: tmp_path / "scratch")
    source = _joined(tmp_path)
    task = TranscriptionTask(source)
    with ExitStack() as media:
        assert tr._prepare_task_input(task, media)
        speech_collect.decode_audio(source)
        assert tones(_samples(tr._slice_audio_from(source, 15.0, tmp_path))) == pytest.approx([7], abs=0.15)
        assert tones(diarization._prepare_audio_16k_mono(source)[0]) == pytest.approx([2, 22], abs=0.15)
        assert len(list((tmp_path / "scratch").iterdir())) == 1
    assert not list((tmp_path / "scratch").iterdir())


def _saved(endpoint_case, source: str, timeline: str | None):
    task = output_task(endpoint_case)
    task.file_path = source
    tr._write_periodic_checkpoint(task, [{"start": 2.0, "end": 3.0, "text": "saved words"}], 3.0, "en", 0.9, None,
                                  transcription_completed=True)
    path = cp.checkpoint_path(source)
    data = cp.load_checkpoint(source)
    assert data["timeline"] == "media"
    if timeline is None:
        import json

        del data["timeline"]
        path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize("gapped, timeline, resumed", [
    (True, None, False), (True, "media", True), (False, None, True),
])
def test_older_progress_of_a_file_with_gaps_is_kept_but_not_continued(
        endpoint_case, tmp_path, gapped, timeline, resumed):
    source = _gapped(tmp_path) if gapped else encode(tmp_path / "plain.mkv", 5, [1])
    path = _saved(endpoint_case, source, timeline)
    task, log = output_task(endpoint_case), []
    task.file_path = source
    assert tr.resume_transcription(task, log_cb=log.append) is resumed
    kept = [p for p in path.parent.iterdir() if p != path and "saved words" in p.read_text(encoding="utf-8")]
    assert bool(kept) is not resumed, kept
    assert any("leave out gaps" in line for line in log) is not resumed


@needs_ffmpeg
def test_a_resume_of_a_joined_recording_uses_the_same_clock(endpoint_case, tmp_path, monkeypatch):
    source = _joined(tmp_path)
    task = output_task(endpoint_case)
    task.file_path = source
    speech_collect.decode_audio(source)
    tr._write_periodic_checkpoint(task, [{"start": 2.0, "end": 3.0, "text": "x"}], 15.0, "en", 0.9, None)
    assert cp.load_checkpoint(source)["timeline"] == "decoder"
    speech_collect.forget()  # another process
    heard = []

    def cut(path, start, folder, end_seconds=None):
        heard.append(tones(_samples(_CUT(path, start, tmp_path, end_seconds))))
        raise RuntimeError("enough")

    monkeypatch.setattr(tr, "_slice_audio_from", cut)
    install_model(monkeypatch, [Segment(0.0, 1.0)])
    again = output_task(endpoint_case)
    again.file_path = source
    assert not tr.resume_transcription(again)
    assert heard == [pytest.approx([7], abs=0.15)]


@needs_ffmpeg
def test_a_range_in_the_second_part_of_a_joined_recording_is_found(tmp_path):
    source = _joined(tmp_path)
    total = len(speech_collect.decode_audio(source)) / 16000
    speech_collect.forget()  # nothing is known about the file before its range is cut
    try:
        cut = tr._cut_time_range(source, 20.5, tmp_path, None)
        assert tones(_samples(cut)) == pytest.approx([1.5], abs=0.15)
        assert tr._pcm_duration(tr._cut_time_range(source, total + 5, tmp_path, None), include_empty=True) == 0
    finally:
        media_audio.drop_decoded_copies()
