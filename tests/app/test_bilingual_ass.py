from types import MethodType, SimpleNamespace

import pytest

from app.dialogs import transcript_viewer as tv
from core import _threads, convert, llm


@pytest.mark.parametrize("target,accept,offers", [("中文", True, 1), ("中文", False, 1), (" ", True, 0)])
def test_optional_copy(tmp_path, monkeypatch, target, accept, offers):
    questions, callbacks = [], []
    viewer = SimpleNamespace(
        _closing=False, _ai_busy=False, json_path=str(tmp_path / "درس.json"), media_path="",
        _bilingual_cancel=None, _set_ai_buttons_busy=lambda busy: None,
        _ai_cancel_btn=SimpleNamespace(pack_forget=lambda: None),
        _ai_progress_var=SimpleNamespace(set=lambda value: None), _post_to_main=callbacks.append,
    )
    for name in ("_finish_bilingual_translate", "_offer_bilingual_ass", "_run_bilingual_translate"):
        setattr(viewer, name, MethodType(getattr(tv.TranscriptViewer, name), viewer))
    monkeypatch.setattr(llm, "translate_segments", lambda *a, **kw: pytest.fail("translated twice"))
    monkeypatch.setattr(_threads, "safe_thread", lambda function, **kwargs: function())
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **kw: None)
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: questions.append(kw) or accept)
    failures = []
    publish = convert._publish_new_output

    def fail_once(path, body):
        if path.endswith(".ass") and not failures:
            raise OSError(28, "disk full")
        return publish(path, body)

    monkeypatch.setattr(convert, "_publish_new_output", fail_once)
    monkeypatch.setattr(tv, "show_error", lambda *a, **kw: failures.append(kw))
    existing = tmp_path / "درس.bilingual.zh.srt"
    existing.write_bytes(b"keep")
    viewer._finish_bilingual_translate([dict(start=0, end=2, text="می‌روم")], [target], "zh", None)
    for callback in callbacks:
        callback()
    if accept and offers:
        assert len(failures) == 1 and viewer._pending_bilingual_save.format == "ass"
        viewer._run_bilingual_translate()
        callbacks[-1]()
        output = next(tmp_path.glob("*.ass"))
        assert output.with_suffix(".srt").exists() and output.with_suffix(".srt") != existing
    assert existing.read_bytes() == b"keep"
    assert len(questions) == offers and all(q["default"] == "no" for q in questions)
    assert len(list(tmp_path.glob("*.srt"))) == 2
    assert len(list(tmp_path.glob("*.ass"))) == int(accept and offers)
    assert viewer._pending_bilingual_save is None
