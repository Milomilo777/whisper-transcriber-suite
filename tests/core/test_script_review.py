"""The writing-system warning never edits or quotes the transcript."""
import pytest

from core.script_review import unexpected_script
from core import transcriber as tr
from core.task import TranscriptionTask
from tests.core.test_loop_guard_transcriber import Engine, _wire, _write_prior_checkpoint, t


def cue(text, start=0, **extra):
    return dict(start=start, end=start + 2, text=text, **extra)


def test_blocks():
    assert unexpected_script("fa", [cue("a" * 299 + "۱!\u200cَ" * 100)]) is None
    assert unexpected_script("fa", [cue("a" * 270 + "ب" * 30)]) is None
    assert unexpected_script("fa", [cue("a" * 271 + "ب" * 29)]) == 0
    rows = [cue("ب" * 301), cue("漢" * 99, 5), cue("abc", 9), cue("b" * 300, 12)]
    assert unexpected_script("fa-IR", rows) == 5


@pytest.mark.parametrize("lang,text", [
    ("ar", "می‌روم ۱۲۳"), ("fa", "العربية"), ("ur", "اردو"), ("hi", "भारत"),
    ("ja", "張三"), ("ja", "かなカナ"), ("zh", "漢"), ("yue", "神"), ("ko", "한글"),
    ("vi", "Tiếng Việt"), ("th", "สวัสดี Google"), ("en", "quote «عربي»"),
])
def test_controls(lang, text):
    assert unexpected_script(lang, [cue(text * 300)]) is None
    assert unexpected_script(lang, [cue("Ж" * 300)]) == 0


@pytest.mark.parametrize("lang", [None, "auto", "xx", "en,fa", "en fa", "fa-Latn", "sr", "uz", "pa", "az"])
def test_uncertain(lang):
    assert unexpected_script(lang, [cue("Ж" * 300)]) is None


@pytest.mark.parametrize("extra", [{"language": "ar"}, {"translation": "x"}, {"language": "xx"}])
def test_mixed(extra):
    assert unexpected_script("en", [cue("Ж" * 300), cue("x", 3, **extra)]) is None


@pytest.mark.parametrize("option", ["auto", "languages", "translate", "cancel", "cloud", "unknown", "normal"])
def test_file_review(option):
    task = TranscriptionTask("talk.wav")
    task.language = None if option == "auto" else "fa-IR"
    task.languages = ("fa", "en") if option == "languages" else None
    task.whisper_task = "translate" if option == "translate" else "transcribe"
    task.cancelled = option == "cancel"
    rows = [cue("می‌روم" * 80), cue("private" * 50, 65), cue("private" * 50, 80)]
    logs = []
    backend = {"cloud": "cloud_stt", "unknown": "other"}.get(option, "faster_whisper")
    tr._review_script(task, rows, logs.append, backend)
    assert logs == (["WARN: Check the language near [01:05]. The writing system differs."]
                    if option == "normal" else [])
    assert rows[1]["text"] == "private" * 50


@pytest.mark.parametrize("mode", ["single", "mixed", "legacy", "auto"])
def test_complete_resume(t, tmp_path, monkeypatch, mode):
    import json
    from core import _checkpoint

    audio = tmp_path / "talk.wav"
    audio.write_bytes(bytes(16))
    rows = [cue("private" * 50, 65)]
    task = _write_prior_checkpoint(t, audio, rows, 67.0)
    task.language = "zh"
    data = _checkpoint.load_checkpoint(str(audio))
    data["transcription_completed"] = True
    if mode != "legacy":
        data["requested_language"] = "" if mode == "auto" else "zh"
    if mode == "mixed":
        data["languages"] = ["zh", "en"]
    _checkpoint.checkpoint_path(str(audio)).write_text(json.dumps(data), encoding="utf8")
    _, written = _wire(t, monkeypatch, tmp_path, Engine())
    logs = []
    assert t.resume_transcription(task, lambda p: None, logs.append)
    assert sum("writing system" in line and "[01:05]" in line for line in logs) == (mode == "single")
    assert written["segs"][0]["text"] == rows[0]["text"]


def test_tiny_resume_without_provenance(t, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from core.backends.base import LanguageInfo

    audio = tmp_path / "talk.wav"
    audio.write_bytes(bytes(16))
    task = TranscriptionTask(str(audio))
    task.language = "fa"
    logs = []
    rows = [cue("private" * 50)]
    engine = SimpleNamespace(device="cpu", transcribe_to_segments=lambda *a, **kw: (rows, LanguageInfo("fa", 1.0)))
    monkeypatch.setattr(t, "_write_periodic_checkpoint", lambda *a, **kw: None)
    monkeypatch.setattr(t, "_write_outputs", lambda *a, **kw: [])
    t._transcribe_via_alt_backend("tinyasr", task, None, logs.append, None, backend=engine, prior=rows)
    assert not any("writing system" in line for line in logs)


def test_server_is_silent(caplog):
    task = TranscriptionTask("upload.wav")
    task.language = "fa"
    task.is_server = True
    del task.whisper_task
    logs = []
    tr._review_script(task, [cue("a" * 300)], logs.append, "faster_whisper")
    assert not logs and not caplog.records


def test_download_hint_stays_implicit():
    from types import SimpleNamespace
    from app.services.transcription_service import transcribe_command

    task = TranscriptionTask("talk.wav")
    task.language = "en"
    task.source_download = SimpleNamespace(transcribe_language=None)
    assert transcribe_command(task)["implicit_language"]
    task.source_download.transcribe_language = "en"
    assert not transcribe_command(task).get("implicit_language")
    task.source_download = None
    task.download_id = 42
    assert transcribe_command(task)["implicit_language"]
    task.implicit_language = True
    logs = []
    tr._review_script(task, [cue("漢" * 100)], logs.append, "faster_whisper")
    assert not logs


def test_implicit_language_survives_restart():
    from core.task import apply_run_options, task_run_options
    from app.services.transcription_service import transcribe_command

    task = TranscriptionTask("talk.wav")
    task.implicit_language = True
    restored = TranscriptionTask(task.file_path)
    apply_run_options(restored, task_run_options(task, dispatched=True))
    assert restored.implicit_language
    assert transcribe_command(restored)["implicit_language"]
