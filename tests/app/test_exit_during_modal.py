"""Closing the app while a blocking dialog is up must not run its continuation.

The model-download window, the Advanced dialog, the transcript-format picker
and the "Word-timestamp alignment" install window all block in
``wait_window`` — a nested event loop. The exit path (X button, File → Exit)
runs inside that loop: no task is queued yet, so it tears the app down and
destroys the root while the dialog still holds ``wait_window``. When the
blocking call then returns, its continuation used to run on the destroyed
root: widget calls raised ``TclError: bad window path name`` (tracebacks in
the log on every such exit) and, worst, ``_ensure_transcribe_ready`` went on
to spawn a brand-new Whisper worker subprocess after ``stop_all`` had already
torn the workers down — the invariant "no new work once ``_closing``" the
rest of the file obeys.
"""
from __future__ import annotations

import tkinter as tk
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app import app as app_module
from app.app import App
from core.config import DEFAULT_CONFIG


def test_ensure_transcribe_ready_starts_nothing_once_closing() -> None:
    """The one-time transcribe gate must not spawn a worker after teardown."""
    spawned: list[str] = []
    fake = SimpleNamespace(
        _closing=True,
        app_config={},
        log=lambda *_a, **_k: None,
        transcription_service=SimpleNamespace(
            ensure_worker_ready=lambda _app: spawned.append("spawn") or True
        ),
    )
    fake._model_bytes_present = lambda: True  # instance attr shadows the method

    ok = App._ensure_transcribe_ready(fake)  # type: ignore[arg-type]

    assert ok is False
    assert spawned == [], "no worker may be started once the app is closing"


def test_open_advanced_dialog_skips_the_resync_after_teardown(monkeypatch) -> None:
    """The post-dialog picker/status resync must not touch a destroyed root."""
    calls: list[str] = []
    monkeypatch.setattr(app_module, "AdvancedDialog", lambda parent: SimpleNamespace())
    fake = SimpleNamespace(
        _closing=True,
        app_config={},
        wait_window=lambda _dlg: None,
        _refresh_engine_selector=lambda: calls.append("engine"),
        _refresh_model_selector=lambda: calls.append("model"),
        _sync_telemetry_menu=lambda: calls.append("telemetry"),
        _sync_offline_menu=lambda: calls.append("offline"),
        _apply_update_setting=lambda: calls.append("update"),
    )

    App.open_advanced_dialog(fake)  # type: ignore[arg-type]

    assert calls == []


def test_convert_transcript_stops_after_the_picker_when_closing(
    monkeypatch, tmp_path
) -> None:
    """A picked source must not be re-emitted onto a root that went away."""
    from core import convert as core_convert

    src = tmp_path / "a.srt"
    src.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
    wrote: list[tuple[str, str]] = []
    logs: list[str] = []
    monkeypatch.setattr(
        "tkinter.filedialog.askopenfilename", lambda **_kw: str(src))
    monkeypatch.setattr(
        core_convert, "convert_file",
        lambda path, fmt: wrote.append((path, fmt)) or str(tmp_path / "a.vtt"))
    fake = SimpleNamespace(
        _closing=True,
        _ask_convert_format=lambda _path: "srt",
        log=logs.append,
    )

    App.convert_transcript(fake)  # type: ignore[arg-type]

    assert wrote == []
    assert logs == []


def test_model_download_modal_reports_nothing_after_teardown(monkeypatch, tmp_path):
    """Exit while the model-download window is up: no post-wait continuation."""
    try:
        probe = tk.Tk()
        probe.destroy()
    except tk.TclError:
        pytest.skip("No display available for Tkinter tests")
    (tmp_path / "c").mkdir()
    (tmp_path / "d").mkdir()
    (tmp_path / "k").mkdir()
    with patch("core.config.user_config_dir", return_value=tmp_path / "c"), \
         patch("core.config.user_data_dir", return_value=tmp_path / "d"), \
         patch("core.config.user_cache_dir", return_value=tmp_path / "k"), \
         patch("core.stats.post_stats_async", return_value=False), \
         patch("app.app.load_config", return_value=dict(DEFAULT_CONFIG)), \
         patch("app.app.save_config"):
        app = App()
    logs: list[str] = []

    class _InstantDialog(tk.Toplevel):
        success = True

        def __init__(self, master: tk.Misc) -> None:
            super().__init__(master)
            self.withdraw()

    try:
        monkeypatch.setattr(app_module, "ModelDownloadDialog", _InstantDialog)
        app.log = logs.append  # type: ignore[method-assign]
        app._closing = True  # the exit ran inside wait_window and tore down
        # The exit's destroy() runs while the dialog still holds wait_window:
        # tear the app down 50 ms into the blocking call, as the real exit does.
        app.after(50, app.destroy)
        ok = app._open_model_download_modal()
        assert ok is False
        assert logs == [], (
            "a modal that ended with the app teardown must not report success"
        )
    finally:
        app._closing = False
        try:
            app.destroy()
        except Exception:
            pass
