"""A stream with pieces the site no longer has is kept, and everything made of it says so."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.services import download_service as ds
from core import download_guard, server
from core.server.jobs import DownloadLimits
from core.task import TranscriptionTask, apply_run_options, task_run_options

from tests.core.test_downloads_keep_user_files import _events, _run, _task, env  # noqa: F401


def _video(folder):
    return _task(folder, mode="Audio and video", output="mp4")


@pytest.mark.parametrize("line, part", [
    ("[download] fragment not found; Skipping fragment 4 ...", "4"),
    ("[download] Skipping fragment 12 ...", "12"),
    ("[in#0/hls @ 0000021043613640] Segment 3 of playlist 0 failed too many times, skipping", "3 of playlist 0"),
    ("[hls @ 0x55d0c8] Segment 7 of playlist 1 failed too many times, skipping", "7 of playlist 1"),
    ("[download] Got error: HTTP Error 404: Not Found. Retrying fragment 4 (1/10)...", ""),
    ("[in#0/hls @ 0000021043613640] Failed to open segment 3 of playlist 0", ""),
    ("[download] Destination: Skipping fragment 4 ....mp4", ""),
])
def test_only_a_piece_that_was_given_up_counts(line, part):
    assert download_guard.missing_part(line) == part


def test_pieces_are_counted_per_file():
    out = "\n".join([
        "[download] Destination: T.f1.mp4", "[download] Skipping fragment 2 ...", "[download] Skipping fragment 2 ...",
        "[download] Destination: T.f2.m4a", "[download] Skipping fragment 2 ...",
    ])
    assert download_guard.count_missing_parts(out) == 2


def test_the_file_is_kept_and_the_gaps_are_reported(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_GAPS", "2,5")
    task = _video(folder)
    rc, _e, _l, saved, _f = _run(svc, task)
    assert rc == 0 and (folder / "Title A.mp4").exists() and saved == str(folder / "Title A.mp4")
    assert task.missing_parts == 2
    assert any("2 part(s)" in str(e[2]) for e in _events(svc))
    info = json.loads(json.dumps(ds._media_info(task, saved)))
    record = dict(id=1, url=task.url, folder=task.folder, format_label="x", title="Title A", status="finished",
                  output_paths=[saved], media_info=info)
    assert ds.DownloadService._saved_row(record).missing_parts == 2      # still known after a restart


@pytest.mark.parametrize("restarted", [False, True])
def test_gaps_before_a_pause_count_after_the_resume(env, monkeypatch, restarted):   # noqa: F811
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_GAPS", "2")
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    task = _video(folder)
    assert _run(svc, task)[0] == 1
    assert task.missing_parts == 0
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    monkeypatch.setenv("FAKE_YTDLP_GAPS", "7")
    if restarted:
        monkeypatch.setattr(ds, "_SESSION", "next run of the app")
        task = _video(folder)
    assert _run(svc, task)[0] == 0
    assert (folder / "Title A.mp4").read_bytes().startswith(b"first half")
    assert task.missing_parts == 2


def test_a_download_that_starts_over_forgets_the_old_gaps(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_GAPS", "2")
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    task = _video(folder)
    assert _run(svc, task)[0] == 1
    (folder / "Title A.mp4.part").unlink()
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    monkeypatch.delenv("FAKE_YTDLP_GAPS")
    assert _run(svc, task)[0] == 0
    assert task.missing_parts == 0


def test_the_transcription_result_carries_the_hint():
    from app.services.transcription_service import _finished_note
    from app.widgets import tabs

    task = TranscriptionTask("talk.mp4")
    task.missing_parts = 3
    task.status = "finished"
    assert tabs.task_status_label(task) == "⚠ finished"
    assert tabs.queue_failure_line([task]) == "⚠ 3 parts missing"
    assert "lacks 3 part(s)" in _finished_note(task)
    task.no_speech = True
    assert "lacks 3 part(s)" in _finished_note(task)
    restored = TranscriptionTask("talk.mp4")
    apply_run_options(restored, json.loads(json.dumps(task_run_options(task, dispatched=True))))
    assert restored.missing_parts == 3
    for bad in ("3", -1, True, None):
        plain = TranscriptionTask("talk.mp4")
        apply_run_options(plain, {"checkpoint_dispatch": {"missing_parts": bad}})
        assert plain.missing_parts == 0


@pytest.mark.parametrize("reason, shown", [("", "2 parts missing"), ("duplicate", "Already queued · 2 parts missing")])
def test_the_download_row_says_so(reason, shown):
    from app.app import App
    from app.domain.tasks import VideoDownloadTask

    task = VideoDownloadTask("https://x.test/v", "/d", "mp4", {}, "Talk")
    task.status, task.progress, task.missing_parts, task.transcript_error = "finished", 100, 2, reason
    tree = SimpleNamespace(
        rows=[], delete=lambda *_a: None, get_children=lambda: (),
        insert=lambda *_a, **kw: tree.rows.append(kw["values"]) or "i1",
        cget=lambda *_a: "", tag_configure=lambda *_a, **_k: None, tk=None,
    )
    none = lambda *_a, **_k: None  # noqa: E731
    app = SimpleNamespace(
        download_tree=tree, download_queue=[task], _selected_downloads=lambda: [], fmt_time=lambda _t: "",
        _download_row_progress=lambda t: t.progress, _row_progress_text=lambda _s, p: f"{p}%",
        _auto_select_running_download=none, _refresh_window_title=none, _ensure_animation=none,
        _update_download_action_bar=none,
    )
    App.refresh_download_queue(app)  # type: ignore[arg-type]
    row = tree.rows[0]
    assert row[4] == shown
    assert row[3] == ("Video saved · No transcript" if reason else "⚠ finished")


def test_a_server_job_reports_the_gaps(tmp_path, monkeypatch):
    class Popen:
        returncode = 0
        pid = 1

        def __init__(self, *_a, **_k):
            (tmp_path / "Talk.mp4").write_bytes(b"media")

        def communicate(self, timeout=None):
            return ("[download] Destination: Talk.mp4\n[download] fragment not found; Skipping fragment 4 ...\n", "")

        def poll(self):
            return 0

    monkeypatch.setattr(server.subprocess, "Popen", Popen)
    monkeypatch.setattr("core.js_runtime.yt_dlp_js_args", lambda _p=None: [])
    notes: list[str] = []
    path = server._download_url("https://example.com/v", str(tmp_path),
                                DownloadLimits(cancelled=lambda: False, warn=notes.append))
    assert path == str(tmp_path / "Talk.mp4")
    assert len(notes) == 1 and "1 part(s)" in notes[0]


def test_the_result_card_shows_the_gap(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from tkinter import ttk
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from app import app as appmod
    from core.task import TranscriptionTask

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no Tk display: {exc}")
    root.withdraw()
    try:
        out = tmp_path / "talk.srt"
        out.write_text("1\n", encoding="utf-8")
        task = TranscriptionTask(str(tmp_path / "talk.mp4"))
        task.output_paths = [str(out)]
        task.missing_parts = 2
        monkeypatch.setattr(appmod.desktop_alert, "job_done", MagicMock())
        fake = SimpleNamespace(
            last_result_frame=ttk.Frame(root), last_result_empty_label=MagicMock(),
            last_result_body=ttk.Frame(root), tray=MagicMock(), log=MagicMock(), nb=MagicMock(),
            t1=object(), app_config={}, chime_on_complete_var=None, _open_file=MagicMock(),
            _open_folder=MagicMock(), open_transcript_viewer_for=MagicMock(),
            _save_shareable_page_for=MagicMock())
        appmod.App.show_last_result(fake, task)  # type: ignore[arg-type]
        texts = [str(w.cget("text")) for w in fake.last_result_body.winfo_children() if isinstance(w, ttk.Label)]
        assert any("2 parts missing" in text for text in texts), texts
    finally:
        root.destroy()
