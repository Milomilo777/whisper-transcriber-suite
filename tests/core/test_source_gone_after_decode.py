"""A finished transcript is saved next to a recording that moved or changed meanwhile.

These runs go through ``worker.main`` with a stub engine, so every step after
decoding (speakers, chapters, writers, checkpoint, the done event) meets the
missing or changed file.
"""
from __future__ import annotations

import io
import json
import os
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import _checkpoint as cp, collapse_rescue, diarization, transcriber as tr, worker
from tests.core.test_transcription_endpoint_bounds import Segment, endpoint_case  # noqa: F401

_POST_PIPELINE = tr._run_post_pipeline
_RESCUE = tr._rescue_collapsed


def _change(audio: Path, kind: str) -> None:
    if kind == "deleted":
        audio.unlink()
    elif kind == "moved":
        (audio.parent / "sorted").mkdir()
        audio.rename(audio.parent / "sorted" / audio.name)
    elif kind == "renamed":
        audio.rename(audio.with_name("renamed.wav"))
    elif kind == "touched":
        os.utime(audio, ns=(1, 1))
    elif kind == "edited":
        data = audio.read_bytes()
        audio.write_bytes(data[:-100] + bytes(byte ^ 1 for byte in data[-100:]))
        os.utime(audio, ns=(1, 1))
    elif kind == "tagged":
        audio.write_bytes(audio.read_bytes() + b"ID3 tag")
    elif kind == "replaced":
        audio.unlink()
        # Shorter than the decoded recording: it must not cut the text.
        with wave.open(str(audio), "wb") as other:
            other.setparams((1, 2, 16000, 0, "NONE", ""))
            other.writeframes(b"\0\0" * 1600)


@pytest.fixture
def run(endpoint_case, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(tr, "_run_post_pipeline", _POST_PIPELINE)
    monkeypatch.setattr(tr, "_rescue_collapsed", _RESCUE)
    monkeypatch.setattr(collapse_rescue, "find_suspect_spans", lambda *a, **k: [(0.0, 1.0)])
    monkeypatch.setattr(worker, "load_existing_model", lambda cb: True)
    monkeypatch.setattr(worker, "_worker_config", lambda: tr.config)
    tr.config.update(auto_chapters_enabled=True, chapter_min_seconds=0.1, diarization_enabled=True,
                     output_formats=["srt", "json"])
    monkeypatch.setattr(diarization, "is_available", lambda: True)

    def diarize(path, **kwargs):
        Path(path).read_bytes()
        return [diarization.DiarSegment(0.0, 2.488, "Speaker 1")]

    monkeypatch.setattr(diarization, "diarize", diarize)

    def go(kind, *, when="end", **command):
        def decoded():
            yield Segment(0.5, 1.0, "first words")
            yield Segment(1.2, 2.0, "last words")
            if when == "end":
                _change(endpoint_case.audio, kind)

        class Model:
            def transcribe(self, audio, **kwargs):
                if when == "start":
                    _change(endpoint_case.audio, kind)
                return decoded(), SimpleNamespace(
                    language="en", language_probability=0.9, duration=2.488, duration_after_vad=2.0)

        monkeypatch.setattr(tr, "MODEL", Model())
        lines = [{"action": "transcribe", "file_path": str(endpoint_case.audio), **command},
                 {"action": "shutdown"}]
        monkeypatch.setattr(sys, "stdin", io.StringIO("".join(json.dumps(x) + "\n" for x in lines)))
        worker.main()
        return [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]

    return SimpleNamespace(go=go, audio=endpoint_case.audio)


def _assert_saved(run, events, notice):
    assert not [e for e in events if e["event"] == "error"]
    done, = (e for e in events if e["event"] == "done")
    srt = run.audio.with_suffix(".srt")
    assert str(srt) in done["outputs"] and str(run.audio.with_suffix(".json")) in done["outputs"]
    assert "first words" in srt.read_text(encoding="utf-8")
    assert "last words" in srt.read_text(encoding="utf-8")
    assert done["word_count"] == 4
    assert done["source_change"] == ("content" if "was changed" in notice else "missing")
    assert not cp.has_checkpoint(str(run.audio))
    logs = [e["message"] for e in events if e["event"] == "log"]
    assert sum("during the transcription" in line for line in logs) == 1
    assert any(notice in line for line in logs)
    recovery = cp.user_data_dir() / "transcript-recovery"
    assert not recovery.exists() or not list(recovery.iterdir())


@pytest.mark.parametrize("when", ["start", "end"])
@pytest.mark.parametrize("kind,notice", [
    ("deleted", "moved, renamed or deleted"), ("moved", "moved, renamed or deleted"),
    ("renamed", "moved, renamed or deleted"), ("edited", "was changed"),
    ("tagged", "was changed"), ("replaced", "was changed"),
])
def test_text_is_saved_in_its_normal_place(run, kind, notice, when):
    _assert_saved(run, run.go(kind, when=when), notice)


@pytest.mark.parametrize("complete", [False, True])
def test_a_resumed_run_keeps_its_finished_text_too(run, monkeypatch, complete):
    task = tr.TranscriptionTask(str(run.audio))
    rows = [{"start": 0.0, "end": 0.4, "text": "first words"}]
    if complete:
        rows.append({"start": 1.2, "end": 2.0, "text": "last words"})
        # Nothing is decoded again: the recording goes during the speaker step.
        monkeypatch.setattr(diarization, "diarize", lambda path, **kw: _change(run.audio, "deleted") or [])
    tr._write_periodic_checkpoint(task, rows, 0.4, "en", 0.9, None, transcription_completed=complete)
    if not complete:
        monkeypatch.setattr(tr._loop_guard, "guard_repeats", lambda segments, **kw: (
            s for s in segments if s.text == "last words"))
    events = run.go("deleted", resume=True, resume_from_checkpoint=task.resume_checkpoint_id)
    _assert_saved(run, events, "moved, renamed or deleted")


@pytest.mark.parametrize("when", ["start", "end"])
@pytest.mark.parametrize("kind", ["nothing", "touched"])
def test_an_unchanged_recording_gets_no_notice(run, kind, when):
    events = run.go(kind, when=when)
    done, = (e for e in events if e["event"] == "done")
    assert not done.get("source_change")
    assert done["outputs"] and not any("during the transcription" in e.get("message", "") for e in events)


def test_a_mount_root_on_posix_does_not_prove_the_disk(tmp_path, monkeypatch):
    """The next stick mounted there can have the same device and root inode."""
    media = tmp_path / "talk.wav"
    media.write_bytes(b"original")
    stamp = tr._publication_stamp(str(media))
    monkeypatch.setattr(tr, "_folder_identifies_disk", lambda path: False)
    tr._check_publication(str(media), stamp)
    media.unlink()
    with pytest.raises(tr._PublicationChanged):
        tr._check_publication(str(media), stamp)
