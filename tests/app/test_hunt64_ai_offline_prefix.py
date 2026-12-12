"""Going offline between requests must preserve already translated cues."""
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

from app.dialogs import transcript_viewer as tv
from core import _threads, config, llm
from tests.app.test_ai_worker_startup import viewer


def test_offline_after_translation_marks_remaining_nonempty_cues(monkeypatch):
    replies = iter(["First", "unexpected"])
    runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig("https://example.invalid/v1", "test"))
    checks = iter([False, True])
    monkeypatch.setattr(llm.offline, "is_offline", lambda: next(checks))
    monkeypatch.setattr(runner, "_post_once", lambda *args: json.dumps(
        {"choices": [{"message": {"content": next(replies)}}]}).encode())
    failed = []
    result = llm.translate_segments(
        runner, [{"text": text} for text in ("One", "Two", "", "Four")], failed=failed,
    )
    assert result == ["First", "", "", ""]
    assert failed == [1, 3]
    assert result.offline_count == 2
    assert next(replies) == "unexpected"


def test_going_offline_preserves_completed_bilingual_prefix(tmp_path, monkeypatch):
    state = viewer()
    state.segments.append({"start": 2.0, "end": 3.0, "text": "Second cue"})
    state.json_path = str(tmp_path / "talk.json")
    Path(state.json_path).write_text(json.dumps(state.segments), encoding="utf-8")
    state.media_path = ""
    state._ai_target_lang_var = SimpleNamespace(get=lambda: "English")
    state._ai_cancel_btn = SimpleNamespace(pack=lambda **kw: None, pack_forget=lambda: None)
    state._ai_progress_var = SimpleNamespace(set=lambda text: None)
    state._finish_bilingual_translate = tv.TranscriptViewer._finish_bilingual_translate.__get__(state)
    runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig("https://example.invalid/v1", "test"))
    state._get_llm_runner = lambda: (runner, "")
    calls = []
    reply = "Translated first cue"

    def respond(url, request):
        calls.append(request.data)
        return json.dumps({"choices": [{"message": {"content": reply}}]}).encode()

    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(runner, "_post_once", respond)
    monkeypatch.setattr(llm.offline, "is_offline", lambda *args: bool(calls))
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kw: target())
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *args, **kw: True)
    warnings = []
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *args, **kw: None)
    monkeypatch.setattr(tv.messagebox, "showwarning", lambda title, text, **kw: warnings.append(text))
    monkeypatch.setattr(tv, "show_error", lambda *args, **kw: None)

    tv.TranscriptViewer._run_bilingual_translate(state)

    assert len(calls) == 1
    assert len(warnings) == 1 and "Offline mode is on" in warnings[0]
    assert "kept refusing" not in warnings[0]
    copies = [p.read_text(encoding="utf-8") for p in tmp_path.glob("*.srt")]
    for archive in (tmp_path / "translation-recovery").glob("*.zip"):
        with zipfile.ZipFile(archive) as saved:
            copies.append(saved.read("translation.srt").decode("utf-8"))
    pending = getattr(state, "_pending_bilingual_save", None)
    assert any(reply in body for body in copies) or reply in getattr(pending, "body", "")
