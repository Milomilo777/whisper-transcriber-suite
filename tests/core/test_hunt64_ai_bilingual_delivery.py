"""A previously verified path might no longer contain the finished translation."""
from app.dialogs import transcript_viewer as tv
from core import config
from tests.core.test_bilingual_completion_durability import (
    TRANSLATED, assert_output, job, run,  # noqa: F401
)


def test_changed_only_copy_before_callback_keeps_translation(job, monkeypatch, tmp_path):
    state, source, callbacks, shown, errors = job
    unavailable = tmp_path / "unavailable"
    unavailable.write_bytes(b"not a directory")
    monkeypatch.setattr(config, "user_data_dir", lambda: unavailable)
    run(state)
    target = assert_output(source)
    assert callbacks and not shown and not errors
    replacement = tmp_path / "synced.srt"
    replacement.write_bytes(b"Another translation")
    replacement.replace(target)
    for callback in callbacks:
        callback()

    assert target.read_bytes() == b"Another translation"
    if any(TRANSLATED in path.read_text(encoding="utf-8") for path in tmp_path.glob("*.srt")):
        return
    pending = getattr(state, "_pending_bilingual_save", None)
    held = pending is not None and TRANSLATED in pending.body
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *args, **kwargs: False)
    can_close = tv._confirm_completed_results(lambda: [state], {})
    assert (bool(shown), held, can_close) == (False, True, False)


def test_missing_output_before_delivery_blocks_close_and_can_retry(job, monkeypatch, tmp_path):
    state, source, callbacks, shown, errors = job
    unavailable = tmp_path / "blocked"
    unavailable.touch()
    monkeypatch.setattr(config, "user_data_dir", lambda: unavailable)
    run(state)
    assert_output(source).unlink()
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *args, **kwargs: False)
    assert not tv._confirm_completed_results(lambda: [state], {})
    for callback in callbacks:
        callback()
    callbacks.clear()
    assert errors and not shown
    state._get_llm_runner = lambda: (_ for _ in ()).throw(AssertionError("new translation"))
    run(state)
    for callback in callbacks:
        callback()
    assert_output(source)
    assert shown and state._pending_bilingual_save is None
