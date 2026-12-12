"""Keeping an identical clip under a new extension must preserve discovery."""
import threading

import pytest

from core import synthetic_audio, tts_job
from tests.core.test_tts_job import FakeEngine, _write_wav


def test_renaming_unchanged_reference_preserves_restart_lookup(tmp_path):
    text = ("Long spoken passage. " * 90).strip()
    settings = {"mode": "clone", "language": ""}
    clip = tmp_path / "take.wav"
    _write_wav(str(clip), 4)
    digest = synthetic_audio.sha256_file(clip)

    def lookup():
        return tts_job.find_kept_references("omnivoice", text, settings, 1.0, root=tmp_path)

    for index in (0, 1):
        if index:
            clip = clip.rename(tmp_path / "take.wave")
        voice = dict(settings, references=[synthetic_audio.sha256_file(clip)])
        job = tts_job.open_job("omnivoice", text, voice, 1.0, root=tmp_path)
        assert len(job.done) == index
        job.keep_references([str(clip)])
        cancel = threading.Event()
        with pytest.raises(tts_job.Cancelled):
            tts_job.run(job, FakeEngine(1, cancel), cancel_event=cancel)
        if index == 0:
            assert lookup() is not None

    clip.unlink()
    # Earlier versions could already have kept the same slot twice.
    refs = job.folder / tts_job.REFERENCES_DIR
    assert len(list(refs.glob("ref-1.*"))) == 1
    (refs / "ref-1.wave").write_bytes((refs / "ref-1.wav").read_bytes())
    found = lookup()
    assert found is not None
    copies, finished = found
    assert not finished and [synthetic_audio.sha256_file(p) for p in copies] == [digest]
