"""Frozen Mac exports, queue holds and recovery when a running bundle moves."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zlib
from types import SimpleNamespace

import pytest


def _cold_worker():
    from contextlib import nullcontext
    from core import transcriber as tr
    from core.task import TranscriptionTask

    missing = []

    class MissingArchive:
        def find_spec(self, fullname, *args):
            # ReportLab probes unregistered codecs which have no archive entry.
            if fullname in ("encodings.winansiencoding", "encodings.pdfdoc", "encodings.extpdfdoc"):
                return None
            missing.append(fullname)
            raise SystemExit("archive unavailable: " + fullname)

    class Model:
        def transcribe(self, *args, **kwargs):
            def moved(event, args):
                if event == "open" and str(args[0]).endswith(("default.docx", "smtv_template.docx")):
                    raise FileNotFoundError(args[0])

            sys.addaudithook(moved)
            sys.meta_path.insert(0, MissingArchive())
            cue = SimpleNamespace(start=0.0, end=0.9, text="می‌روم 中文", words=[])
            return iter([cue]), SimpleNamespace(language="fa", language_probability=0.9,
                                               duration=1.0, duration_after_vad=1.0)

    task = TranscriptionTask(sys.argv[1])
    task.output_formats = ["txt", "srt", "json", "vtt"]
    if sys.argv[2] == "word":
        task.output_formats.extend(["docx", "smtv_docx"])
    if sys.argv[2] == "pdf":
        task.output_formats.append("pdf")
    tr.MODEL, tr.MODEL_READY, tr.PIPELINE = Model(), True, None
    tr.config.update(transcribe_backend="faster_whisper", batch_size=1, word_timestamps=False,
                     output_filename_template="{base}.{ext}", denoise_enabled=False)
    tr._runtime_overrides_scope = lambda task: nullcontext(tr.config)
    tr.get_duration = lambda path: 1.0
    tr.require_audio_stream = lambda path: None
    tr._apply_language_prior = lambda *a, **kw: None
    if sys.argv[2] == "resume":
        tr._write_periodic_checkpoint(task, [{"start": 0, "end": 0.1, "text": "prior"}], 0.1, "fa", 0.9, None)
        tr._resume_seam.overlap = lambda saved, cursor: (cursor, "")
        tail = Path(task.file_path).with_name("tail.wav")
        shutil.copyfile(task.file_path, tail)
        tr._slice_audio_from = lambda *a, **kw: str(tail)
    tr.sys = SimpleNamespace(platform="darwin", frozen=True)
    if sys.argv[2] == "resume":
        assert tr.resume_transcription(task)
    else:
        tr.transcribe(task)
    files = [Path(p) for p in task.output_paths if not p.endswith(".chapters.json")]
    if sys.argv[2] == "word":
        assert len([p for p in files if p.suffix == ".docx" and p.stat().st_size]) == 2
        files = [p for p in files if p.suffix != ".docx"]
    if sys.argv[2] == "pdf":
        assert any(p.suffix == ".pdf" and p.read_bytes().startswith(b"%PDF") for p in files)
        files = [p for p in files if p.suffix != ".pdf"]
    assert not missing and {p.suffix for p in files} == {".txt", ".json", ".srt", ".vtt"}
    assert all("می‌روم" in p.read_text(encoding="utf-8") for p in files)


@pytest.mark.parametrize("mode", ["new", "resume", "word", "pdf"])
def test_cold_worker_exports_without_archive(tmp_path, mode):
    if mode == "word":
        pytest.importorskip("docx")
    if mode == "pdf":
        pytest.importorskip("reportlab")
    audio = tmp_path / "音.wav"
    shutil.copyfile("tests/fixtures/sample.wav", audio)
    subprocess.run([sys.executable, "-c", "from tests.core.test_moved_app import _cold_worker; _cold_worker()",
                    str(audio), mode], check=True, timeout=45, env=dict(os.environ, WTS_PROFILE_DIR=str(tmp_path)),
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


@pytest.mark.parametrize("change", ["rename", "replace", "unchanged", "source"])
def test_changed_app_holds_waiting_queue(tmp_path, monkeypatch, change):
    from core.task import TranscriptionTask
    from tests.core.test_task_settings import _service_with

    exe = tmp_path / "Suite"
    exe.write_bytes(b"old")
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "frozen", change != "source", raising=False)
    jobs = [TranscriptionTask(name) for name in ("a.wav", "صوت.wav")]
    service, _, sent = _service_with({}, jobs, monkeypatch)
    messages = []
    service.app.log = messages.append
    if change != "unchanged":
        exe.rename(tmp_path / "moved")
    if change == "replace":
        exe.write_bytes(b"new")
    service.dispatch_waiting()
    if change in ("source", "unchanged"):
        assert sent
        return
    service.dispatch_waiting()
    assert not sent and [t.status for t in jobs] == ["waiting", "waiting"]
    assert [m.person for m in messages] == ["The app was moved or updated. Reopen it to continue."]


@pytest.mark.parametrize("failure", [ImportError(), zlib.error(), SystemExit("archive")])
def test_mac_read_failure(monkeypatch, failure):
    from core import collapse_rescue, transcriber as tr
    from core.task import TranscriptionTask
    import builtins

    real = builtins.__import__

    def broken(name, *args, **kwargs):
        if name == "faster_whisper.vad":
            raise failure
        return real(name, *args, **kwargs)

    monkeypatch.setattr(collapse_rescue, "find_suspect_spans", lambda *a: [object()])
    monkeypatch.setattr(tr, "MODEL", object())
    monkeypatch.setattr(tr, "sys", SimpleNamespace(platform="darwin", frozen=True))
    task = TranscriptionTask("می‌روم.wav")
    cues = [{"start": 0., "end": 1., "text": "中文"}]
    monkeypatch.setattr(builtins, "__import__", broken)
    with pytest.raises(RuntimeError, match="Reopen"):
        tr._rescue_collapsed(task, cues, task.file_path, {}, False, "en", 90., None)


@pytest.mark.parametrize("platform,frozen,error,stop", [
    ("win32", True, ImportError(), False), ("darwin", False, ImportError(), False),
    ("darwin", True, ValueError(), False), ("darwin", True, ImportError(), True),
])
def test_optional_import(monkeypatch, platform, frozen, error, stop):
    from core import transcriber as tr

    def fail(*args):
        raise error

    monkeypatch.setattr(tr, "sys", SimpleNamespace(platform=platform, frozen=frozen))
    monkeypatch.setattr(tr._corrections, "parse", fail)
    if stop:
        with pytest.raises(RuntimeError, match="Reopen"):
            tr._apply_corrections([], None)
    else:
        assert tr._apply_corrections([], None) == []


def test_missing_optional_part_of_an_unmoved_app_is_no_move(monkeypatch):
    from core import transcriber as tr

    def fail(*args):
        raise ImportError("not installed")

    monkeypatch.setattr(tr._corrections, "parse", fail)
    for moved in (False, True):
        monkeypatch.setattr(tr, "sys", SimpleNamespace(
            platform="darwin", frozen=True, _wts_bundle_changed=lambda: moved))
        if moved:
            with pytest.raises(RuntimeError, match="Reopen"):
                tr._apply_corrections([], None)
        else:
            assert tr._apply_corrections([], None) == []


def test_damaged_pyz_blocks_publication(monkeypatch):
    from core import transcriber as tr
    monkeypatch.setattr(tr, "sys", SimpleNamespace(platform="darwin", frozen=True, _wts_archive_failed=True))
    with pytest.raises(RuntimeError, match="Reopen"):
        tr._publish_task_outputs(SimpleNamespace(), "x", [], "x.wav")


def test_moved_app_blocks_direct_restart(monkeypatch):
    from tests.core.test_task_settings import _service_with
    service, _, _ = _service_with({}, [], monkeypatch)
    service._mac_executable = (-1,) * 4
    messages = []
    service.app.log = messages.append
    service.start_worker({})
    assert "Reopen" in messages[0].person


def test_no_second_reading_with_replaced_ffmpeg(monkeypatch):
    from core import collapse_rescue, transcriber as tr
    from core.task import TranscriptionTask

    monkeypatch.setattr(tr, "sys", SimpleNamespace(platform="darwin", frozen=True, _wts_bundle_changed=lambda: True))
    monkeypatch.setattr(tr, "MODEL", object())
    task = TranscriptionTask("測試.wav")
    cues = [{"start": 0., "end": 1., "text": "می‌روم"}]
    monkeypatch.setattr(collapse_rescue, "find_suspect_spans", lambda *a: [])
    assert tr._rescue_collapsed(task, cues, task.file_path, {}, False, "en", 90., None) is cues
    monkeypatch.setattr(collapse_rescue, "find_suspect_spans", lambda *a: [object()])
    with pytest.raises(RuntimeError, match="Reopen"):
        tr._rescue_collapsed(task, cues, task.file_path, {}, False, "en", 90., None)


def test_unknown_pyz_is_untouched(monkeypatch, caplog):
    import runpy

    reader = SimpleNamespace(extract=object())
    original = reader.extract
    monkeypatch.setitem(sys.modules, "pyimod01_archive", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "pyimod02_importers", SimpleNamespace(pyz_archive=reader))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    runpy.run_path("platform/rthook_pyz.py")
    assert reader.extract is original and "Cannot pin PyInstaller archive" in caplog.text


@pytest.mark.parametrize("setting,value", [("diarization_enabled", True), ("alignment", "stable_ts"),
                                           ("ai_enabled", True)])
def test_moved_native_post_step(monkeypatch, setting, value):
    from core import transcriber as tr
    from core.task import TranscriptionTask

    monkeypatch.setattr(tr, "sys", SimpleNamespace(platform="darwin", frozen=True, _wts_bundle_changed=lambda: True))
    monkeypatch.setattr(tr, "config", {"auto_chapters_enabled": True, setting: value})
    task = TranscriptionTask("語.wav")
    task._check_post_audio = lambda: None
    monkeypatch.setattr("core.diarization.is_available", lambda: False)
    monkeypatch.setattr("core.alignment.is_available", lambda: False)
    monkeypatch.setattr(tr, "_maybe_get_llm_runner", lambda: None)
    with pytest.raises(RuntimeError, match="Reopen"):
        tr._run_post_pipeline(task, [], "fa", None)
