"""Resuming an existing voice job must keep the reference used for its first piece."""
import threading
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.widgets import voice_clone_tab as tab
from core import synthetic_audio, tts_job, tts_plan, voice_clone


def _write_wav(path, sample):
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(sample.to_bytes(2, "little") * 48000)


@pytest.mark.parametrize("missing", [False, True])
def test_resume_does_not_switch_voices_if_the_reference_changes_after_planning(tmp_path, monkeypatch, missing):
    monkeypatch.setattr(tts_plan, "output_root", lambda: tmp_path)
    monkeypatch.setattr(voice_clone, "is_available", lambda: False)
    monkeypatch.setattr(synthetic_audio, "consent_log_path", lambda: tmp_path / "consent.jsonl")
    source = tmp_path / "sample.wav"
    _write_wav(source, 10)
    original = source.read_bytes()
    text = "A sentence that will be read out loud. " * 24
    samples = [str(source)]
    voice = {"mode": "clone", "language": "en", "references": samples}
    first = tab._make_plan("omnivoice", text, 1.0, voice).job
    with first.claimed():
        [kept] = first.keep_references(samples)
        first.parts_dir.mkdir(exist_ok=True)
        _write_wav(first.piece_path(0), 10)
        first.record(0, 1.0)

    plan = tab._make_plan("omnivoice", text, 1.0, voice)
    assert plan.resume_done == 1 and plan.job.pending()
    # While the confirmation panel is open, the original filename is reused.
    if missing:
        source.unlink()
    else:
        _write_wav(source, 20)
    used = []

    def generate(piece, references, output, **kwargs):
        assert kwargs["reference_hashes"] == first.reference_hashes
        used.append(Path(references[0]).read_bytes() == original)
        _write_wav(output, 30)
        return {"elapsed_seconds": 1.0}

    app = SimpleNamespace(vc_worker=SimpleNamespace(generate=generate), post_to_main=lambda fn: None)
    try:
        tab._run_omnivoice_job(
            app, plan, samples, True, "cpu", lambda: None, "", "en", 1.0, threading.Event(),
        )
    except (ValueError, RuntimeError) as exc:
        assert not missing, "the job still has the original reference"
        # Only a refusal of the changed reference is a safe alternative.
        message = str(exc).lower()
        if not ("reference" in message or "clip" in message) or not any(
            word in message for word in ("changed", "different", "mismatch", "replaced")
        ):
            pytest.fail(f"Unexpected resume failure: {exc}")
        assert not used
        assert first.piece_path(0).is_file()
    else:
        assert used
    assert all(used), "a resumed piece used the replacement reference"
    assert Path(kept).read_bytes() == original


def test_each_piece_requires_the_planned_order_of_references(tmp_path, monkeypatch):
    from core import config

    monkeypatch.setattr(config, "user_cache_dir", lambda: tmp_path)
    first, second = tmp_path / "one.wav", tmp_path / "two.wav"
    _write_wav(first, 1)
    _write_wav(second, 2)
    original = (synthetic_audio.sha256_file(first), synthetic_audio.sha256_file(second))
    monkeypatch.setattr(voice_clone, "_concat_references",
                        lambda *a, **kw: pytest.fail("changed reference reached preparation"))
    for paths in ([str(second), str(first)], [str(first), str(second)]):
        if paths[0] == str(first):
            _write_wav(second, 3)
        with pytest.raises(tts_job.ReferenceChanged):
            with voice_clone.prepare_reference(paths, consent_accepted=True, expected_hashes=original):
                pytest.fail("changed reference reached synthesis")


def test_changed_second_clip_never_publishes_the_first(tmp_path, monkeypatch):
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    _write_wav(a, 10)
    _write_wav(b, 11)
    paths = [str(a), str(b)]
    expected = tuple(map(synthetic_audio.sha256_file, paths))
    copy = tts_job.shutil.copyfile

    def change_during_copy(src, dst):
        copy(src, dst)
        if src == str(b):
            _write_wav(dst, 99)

    monkeypatch.setattr(tts_job.shutil, "copyfile", change_during_copy)
    dest = tmp_path / "clips"
    with pytest.raises(tts_job.ReferenceChanged):
        tts_job.stage_references(dest, paths, expected)
    assert not list(dest.iterdir())


@pytest.mark.parametrize("failure", ["replaced", "cancelled", "newer", "conflict"])
def test_restart_checks_references_before_discarding_any_progress(tmp_path, failure):
    clip = tmp_path / "voice.wav"
    _write_wav(clip, 10)
    paths = [str(clip)]
    voice = {"references": [synthetic_audio.sha256_file(clip)]}
    text = "Long speech. " * 100
    job = tts_job.open_job("omnivoice", text, voice, 1.0, root=tmp_path)
    [kept] = job.keep_references(paths)
    job.parts_dir.mkdir(exist_ok=True)
    _write_wav(job.piece_path(0), 10)
    job.record(0, 1.0)
    cancel = threading.Event()
    error = tts_job.ReferenceChanged
    if failure == "replaced":
        Path(kept).unlink()
        _write_wav(clip, 11)
    elif failure == "cancelled":
        cancel.set()
        error = tts_job.Cancelled
    elif failure == "newer":
        later = tts_job.open_job("omnivoice", text, voice, 1.0, root=tmp_path)
        later.record(0, 2.0)
        error = tts_job.JobChanged
    else:
        _write_wav(kept, 12)
    previous = job.progress_path.read_bytes()
    with pytest.raises(error):
        with job.clone_session(paths, failure != "conflict", cancel):
            pytest.fail("unverified voice reached synthesis")
    assert job.progress_path.read_bytes() == previous
    assert job.piece_path(0).is_file()
    if failure == "conflict":
        assert Path(kept).read_bytes() != clip.read_bytes()


def test_busy_job_keeps_its_reference_until_the_lock_is_free(tmp_path, monkeypatch):
    monkeypatch.setattr(tts_plan, "output_root", lambda: tmp_path)
    monkeypatch.setattr(voice_clone, "is_available", lambda: False)
    source = tmp_path / "sample.wav"
    _write_wav(source, 42)
    paths = [str(source)]
    voice = {"mode": "clone", "language": "en", "references": paths}
    text = "Long speech. " * 100
    first = tab._make_plan("omnivoice", text, 1.0, voice).job
    other = tab._make_plan("omnivoice", text, 1.0, voice).job
    with first.claimed(), pytest.raises(tts_job.JobBusy):
        other.keep_references(paths)
    assert not (first.folder / tts_job.REFERENCES_DIR).exists()
    moved = source.rename(tmp_path / "renamed.wav")
    [kept] = other.keep_references([str(moved)])
    assert Path(kept).read_bytes() == moved.read_bytes()


def test_one_pass_rechecks_the_planned_reference_before_speaking(tmp_path, monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setattr(voice_clone, "is_available", lambda: True)
    monkeypatch.setattr(voice_clone, "default_device", lambda: "cpu")
    monkeypatch.setattr(voice_clone, "session_work_dir", lambda: str(tmp_path))
    monkeypatch.setattr(tab, "_ensure_worker", lambda app: None)
    monkeypatch.setattr(tab, "_set_busy", lambda *args: None)
    monkeypatch.setattr("core._threads.safe_thread", lambda fn, **kw: fn())
    failed = Mock()
    monkeypatch.setattr(tab, "_generate_failed", failed)
    source = tmp_path / "sample.wav"
    _write_wav(source, 42)
    samples = [str(source)]
    settings = dict(mode=tab._MODE_CLONE, samples=samples, consent=True, instruct="", language="en")
    plan = tab._make_plan("omnivoice", "Short.", 1.0, tab._job_voice("omnivoice", settings))
    assert plan.job is None
    plan.settings = settings
    _write_wav(source, 99)
    app = SimpleNamespace(vc_plan=plan, vc_worker=Mock(), vc_progress=Mock(), vc_status_var=Mock(),
                          post_to_main=lambda fn: fn())
    tab._generate_omnivoice(app, plan.text)
    app.vc_worker.generate.assert_not_called()
    failed.assert_called_once()
    assert failed.call_args.args[1] == tab._("The selected file changed. Choose it again.")
