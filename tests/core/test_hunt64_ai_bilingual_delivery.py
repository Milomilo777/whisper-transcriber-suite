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


def test_sync_during_delivery_read_keeps_last_translation(job, monkeypatch, tmp_path):
    import builtins
    from contextlib import contextmanager
    from core import convert

    state, source, callbacks, shown, errors = job
    blocked = tmp_path / "blocked"
    blocked.touch()
    monkeypatch.setattr(config, "user_data_dir", lambda: blocked)
    run(state)
    target = assert_output(source)
    replacement = tmp_path / "sync.srt"
    replacement.write_bytes(b"Other subtitles")

    def replace_after_read(opener):
        @contextmanager
        def read_and_replace(*args, **kwargs):
            with opener(*args, **kwargs) as stream:
                yield stream
            if replacement.exists():
                replacement.replace(target)
        return read_and_replace

    with monkeypatch.context() as during_read:
        during_read.setattr("core.writers.bilingual_srt.open", replace_after_read(builtins.open), raising=False)
        during_read.setattr(convert.os, "fdopen", replace_after_read(convert.os.fdopen))
        for callback in callbacks:
            callback()
    assert target.read_bytes() == b"Other subtitles"
    assert errors and not shown
    assert TRANSLATED in state._pending_bilingual_save.body


def test_directory_cannot_prove_a_bilingual_result_was_saved(job, monkeypatch, tmp_path):
    from core.writers import bilingual_srt

    state, source, callbacks, shown, errors = job
    run(state)
    target = assert_output(source)
    target.rename(tmp_path / "moved.srt")
    target.mkdir()

    def raise_if_opened(*args, **kwargs):
        raise AssertionError("never open a non-file during Tk delivery")

    monkeypatch.setattr(bilingual_srt, "open", raise_if_opened, raising=False)
    for callback in callbacks:
        callback()
    assert errors and not shown
    assert TRANSLATED in state._pending_bilingual_save.body


def test_verification_stops_at_one_extra_byte_if_the_file_grows(job, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from core import convert

    state, source, callbacks, shown, errors = job
    run(state)
    original = assert_output(source).read_bytes()
    reads = []
    open_fd = convert.os.fdopen

    @contextmanager
    def growing(*args, **kwargs):
        with open_fd(*args, **kwargs) as stream:
            def read(n):
                reads.append(n)
                if len(reads) == 1:
                    return stream.read(n)
                return b"x" * n if len(reads) == 2 else b""

            yield SimpleNamespace(fileno=stream.fileno, read=read)

    with monkeypatch.context() as during_read:
        during_read.setattr(convert.os, "fdopen", growing)
        for callback in callbacks:
            callback()
    assert reads == [len(original), 1]
    assert errors and not shown
    assert TRANSLATED in state._pending_bilingual_save.body
