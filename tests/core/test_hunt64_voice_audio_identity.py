"""A complete WAV of the expected duration may still be someone else's audio."""
import json
import threading
import wave

import pytest

from core import synthetic_audio, tts_job
from tests.core.test_tts_job import FakeEngine, _open


def _replace_audio(path, extra_frames=0):
    with wave.open(str(path), "rb") as source:
        params = source.getparams()
    replacement = b"\x34\x12" * (params.nframes + extra_frames)
    with wave.open(str(path), "wb") as target:
        target.setparams(params)
        target.writeframes(replacement)
    synthetic_audio.tag_wav(path)
    return replacement


def test_resume_does_not_splice_an_unrelated_take(tmp_path, monkeypatch):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    job = _open(tmp_path)
    cancel = threading.Event()
    with pytest.raises(tts_job.Cancelled):
        tts_job.run(job, FakeEngine(1, cancel), cancel_event=cancel)
    wrong = _replace_audio(job.piece_path(0))

    result = tts_job.run(_open(tmp_path), FakeEngine())
    with wave.open(result.output_path, "rb") as joined:
        assert joined.readframes(len(wrong) // 2) != wrong


def test_join_cannot_use_a_substituted_piece_after_preflight(tmp_path, monkeypatch):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    job = _open(tmp_path)
    engine = FakeEngine()
    for index in job.pending():
        job.record(index, engine(job.pieces[index], str(job.piece_path(index)), lambda f: None))
    last = job.spoken()[-1]
    assert last > 0
    job.output_path.write_bytes(b"earlier recording")
    write = wave.Wave_write.writeframes
    swapped = []

    def swap_during_first_piece(writer, frames):
        if not swapped:
            swapped.append(True)
            _replace_audio(job.piece_path(last))
        return write(writer, frames)

    monkeypatch.setattr(wave.Wave_write, "writeframes", swap_during_first_piece)
    with pytest.raises(RuntimeError, match=f"piece {last + 1}"):
        job.join()
    assert swapped and job.pending() == [last]
    assert _open(tmp_path).pending() == [last]
    assert job.piece_path(0).is_file() and not job.finished_path.exists()
    assert job.output_path.read_bytes() == b"earlier recording"


@pytest.mark.parametrize("extra_frames", [0, -1, 1])
def test_finished_offer_rejects_an_unrelated_take(tmp_path, monkeypatch, extra_frames):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    job = _open(tmp_path)
    tts_job.run(job, FakeEngine())
    assert _open(tmp_path).finished
    _replace_audio(job.output_path, extra_frames)
    changed = _open(tmp_path)
    assert not changed.finished
    previous = job.output_path.read_bytes()
    with pytest.raises(tts_job.JobChanged):
        tts_job.run(changed, FakeEngine())
    assert job.output_path.read_bytes() == previous
    changed.discard()
    tts_job.run(changed, FakeEngine())
    assert _open(tmp_path).finished


def test_legacy_progress_without_audio_digest_still_resumes(tmp_path, monkeypatch):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    job = _open(tmp_path)
    cancel = threading.Event()
    with pytest.raises(tts_job.Cancelled):
        tts_job.run(job, FakeEngine(1, cancel), cancel_event=cancel)
    data = json.loads(job.progress_path.read_text(encoding="utf-8"))
    del data["done"]["0"]["sha256"]
    data.pop("revision", None)
    job.progress_path.write_text(json.dumps(data), encoding="utf-8")
    assert set(_open(tmp_path).done) == {0}
    tts_job.run(_open(tmp_path), FakeEngine())
    marker = json.loads(job.finished_path.read_text(encoding="utf-8"))
    del marker["sha256"]
    marker.pop("revision", None)
    job.finished_path.write_text(json.dumps(marker), encoding="utf-8")
    assert _open(tmp_path).finished


def test_join_does_not_mark_a_changed_take_finished(tmp_path, monkeypatch):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    job = _open(tmp_path)
    with pytest.raises(tts_job.JobChanged):
        tts_job.run(job, FakeEngine(), on_joined=_replace_audio)
    assert not job.finished_path.exists()
    assert _open(tmp_path).pending() == [] and job.piece_path(0).is_file()
