"""A frozen Mac worker cannot import more modules once its executable is gone."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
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
