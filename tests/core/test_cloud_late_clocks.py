"""Gemini writes its own clocks. Lines it dates past the end of the audio were spoken and must stay."""
from __future__ import annotations

import json
import shutil
import wave

import pytest

from core import transcriber as tr
from core.backends import cloud_stt
from core.task import TranscriptionTask


def _rows(*starts):
    return [{"start": float(s), "end": float(s) + 2.0, "text": f"line {n}"} for n, s in enumerate(starts, 1)]


def _assert_valid(rows, end, start=0.0):
    previous = start
    for row in rows:
        assert previous <= row["start"] <= row["end"] <= end, rows
        previous = row["start"]


def test_late_lines_get_short_slots_before_the_end():
    rows = cloud_stt.fit_to_audio(_rows(0, 10, 20, 30, 40, 50, 60, 75), 60.0)
    assert [r["text"] for r in rows] == [f"line {n}" for n in range(1, 9)]
    _assert_valid(rows, 60.0)
    assert [(r["start"], r["end"]) for r in rows[-3:]] == [(50.0, 52.0), (58.0, 59.0), (59.0, 60.0)]


def test_lines_before_them_move_up_when_there_is_no_room():
    rows = cloud_stt.fit_to_audio(_rows(0, 5, 9.9, 11, 12, 13), 10.0)
    _assert_valid(rows, 10.0)
    assert rows[0] == {"start": 0.0, "end": 2.0, "text": "line 1"}
    assert min(r["end"] - r["start"] for r in rows) >= cloud_stt._LATE_SLOT_MIN_SECONDS - 1e-6


def test_one_wild_clock_keeps_its_place_in_the_text():
    rows = cloud_stt.fit_to_audio(_rows(0, 5, 3900, 15, 20), 30.0)
    assert [r["text"] for r in rows] == ["line 1", "line 2", "line 3", "line 4", "line 5"]
    _assert_valid(rows, 30.0)
    assert rows[2]["end"] == rows[3]["start"] == 15.0


@pytest.mark.parametrize("starts, end, start", [
    ((70, 80, 90), 60.0, 0.0), ((70, 80, 90), 60.0, 50.0), (tuple(range(5, 45)), 0.5, 0.0), ((), 10.0, 0.0),
    ((9, 3, 30, 1, 40), 10.0, 0.0),
])
def test_every_line_survives_with_valid_clocks(starts, end, start):
    source = _rows(*starts)
    rows = cloud_stt.fit_to_audio(source, end, start=start)
    assert [r["text"] for r in rows] == [r["text"] for r in source]
    assert all(start <= r["start"] <= r["end"] <= end for r in rows)
    assert source == _rows(*starts), "the engine's rows are not edited in place"


def _cloud_run(tmp_path, monkeypatch, reply_lines, *, chunk_seconds=None, **task_options):
    media = tmp_path / "meeting.wav"
    with wave.open(str(media), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\0\0" * 8000 * 60)
    backend = cloud_stt.CloudSttBackend.__new__(cloud_stt.CloudSttBackend)
    backend.completed_seconds = 0.0
    calls = []

    def segments(_path, *, duration, **_kwargs):
        calls.append(duration)
        return cloud_stt.parse_transcript_to_segments("\n".join(reply_lines)), cloud_stt.LanguageInfo("en", 1.0)

    monkeypatch.setattr(backend, "transcribe_to_segments", segments, raising=False)
    monkeypatch.setitem(tr.config, "output_filename_template", "{base}.{ext}")
    task = TranscriptionTask(str(media))
    task.output_formats = ["srt", "json", "txt", "ass"]
    for name, value in task_options.items():
        setattr(task, name, value)
    monkeypatch.setattr(tr, "get_duration", lambda _path: 60.0)
    tr._transcribe_via_alt_backend("cloud_stt", task, None, None, None, backend=backend)
    return tmp_path


REPLY = [f"[00:{s // 60:02d}:{s % 60:02d}.000 --> 00:{(s + 5) // 60:02d}:{(s + 5) % 60:02d}.000] Sentence {n}."
         for n, s in enumerate(range(0, 72, 6), 1)]


@pytest.mark.parametrize("options", [{}, {"clip_start": 0.0, "clip_end": 59.0}])
def test_no_line_is_missing_from_the_saved_files(tmp_path, monkeypatch, options):
    if options:
        part = tmp_path / "clip.wav"
        monkeypatch.setattr(tr, "_slice_audio_from", lambda source, *a, **k: str(shutil.copy(source, part)))
    folder = _cloud_run(tmp_path, monkeypatch, REPLY, **options)
    for suffix in ("txt", "srt", "ass"):
        text = (folder / f"meeting.{suffix}").read_text(encoding="utf-8")
        assert text.count("Sentence") == 12, suffix
    _assert_valid(json.loads((folder / "meeting.json").read_text(encoding="utf-8")), 60.0)


def test_late_lines_of_one_chunk_stay_before_the_next(tmp_path, monkeypatch):
    backend = cloud_stt.CloudSttBackend(config={"cloud_stt_api_key": "fake", "cloud_stt_model": "m"})
    backend.load()
    backend._chunk_seconds = 30.0
    clip = tmp_path / "chunk.flac"

    def encode(*_args):
        clip.write_bytes(b"\0" * 200_000)
        return str(clip)

    monkeypatch.setattr(cloud_stt, "_encode_chunk_flac", encode)
    monkeypatch.setattr(cloud_stt.CloudSttBackend, "_transcribe_one_chunk", lambda *a, **k: (
        "[00:00:01.000 --> 00:00:04.000] a\n[00:00:20.000 --> 00:00:31.000] b\n[00:00:44.000 --> 00:00:49.000] c"))
    rows, _info = backend.transcribe_to_segments("/no/such.mp3", duration=60.0)
    assert [r["text"] for r in rows] == ["a", "b", "c"] * 2
    _assert_valid(rows, 60.0)
    assert rows[2]["end"] <= 30.0 <= rows[3]["start"]


def test_an_engine_with_real_clocks_still_loses_its_padding():
    assert tr._bounded_segments(_rows(10, 61), 60.0)[1] == 1
