"""Caption phase vs a stop or a newer run of the same task (pause + resume bumps ``_run_generation``).

A cancelled, paused or replaced run must start no yt-dlp process, never take the newer run's process
slot and never delete a caption file the newer run wrote. Acceptance tests written by an outside QA
pass, kept as regression tests. No network, no Tk.
"""
import os
import subprocess
import types
from queue import Queue

import pytest

from app.domain.tasks import VideoDownloadTask
from app.services.download_service import DownloadService
from app.services.format_service import FormatService

def build_app(tmp_path):
    import builtins
    if not hasattr(builtins, "_"):
        builtins._ = lambda x: x
    if not hasattr(builtins, "pgettext"):
        builtins.pgettext = lambda ctx, x: x
    if not hasattr(builtins, "ngettext"):
        builtins.ngettext = lambda s, p, n: p if n != 1 else s

    app = types.SimpleNamespace(
        app_config={"cookies_from_browser": "chrome"},
        entry_file=__file__,
        download_events=Queue(),
        format_events=Queue(),
        history=None,
        download_current=None,
        log=lambda *a, **k: None,
        yt_dlp_path=lambda: "fake-yt-dlp",
        bin_path=lambda: "",
        after_cancel=lambda *a: None,
        after=lambda *a: None,
        format_lookup_after=None,
        download_url_var=types.SimpleNamespace(get=lambda: "http://example.com/video"),
        audio_format_combo={"values": []},
        video_format_combo={"values": []},
        audio_format_var=types.SimpleNamespace(set=lambda x: None),
        video_format_var=types.SimpleNamespace(set=lambda x: None),
        format_status_var=types.SimpleNamespace(set=lambda x: None),
        update_caption_shortcut_state=lambda: None,
        current_video_title="",
        current_video_language="",
        current_video_caption_langs={},
        format_lookup_error="",
    )
    return app


def test_previous_link_cannot_report_its_subtitles_under_a_new_link(tmp_path):
    app = build_app(tmp_path)
    shown = []
    app.subtitle_status_var = types.SimpleNamespace(set=shown.append)
    app.after = lambda *_: "pending"
    old = VideoDownloadTask("http://example.com/old", str(tmp_path), "x", {})
    current = VideoDownloadTask(app.download_url_var.get(), str(tmp_path), "x", {})
    app.download_current = old
    service = DownloadService(app)

    FormatService(app).schedule_lookup()
    assert shown == [""]
    service._dispatch_event(app, "subtitle_status", old, "saved French subtitles")
    assert shown == [""]
    app.download_current = current
    service._dispatch_event(app, "subtitle_status", current, "fetching English subtitles")
    service._dispatch_event(app, "subtitle_status", old, "paused")
    assert shown == ["", "fetching English subtitles"]


def test_resumed_row_ignores_old_subtitle_and_transfer_progress(tmp_path, monkeypatch):
    from app.services import download_service as ds

    app = build_app(tmp_path)
    shown = []
    app.subtitle_status_var = types.SimpleNamespace(set=shown.append)
    app.refresh_download_queue = lambda: None
    task = VideoDownloadTask(app.download_url_var.get(), str(tmp_path), "x", {}, subtitle_lang="en")
    app.download_current = task
    service = DownloadService(app)
    task._run_generation = 1
    monkeypatch.setattr(service, "_reserve_name", lambda *_: None)
    monkeypatch.setattr(service, "_fetch_subtitles", lambda *_: ([], True, 0))
    service._subtitle_phase(task, run_generation=1)
    app.download_events.put(ds._RunEvent("progress", task, 92.0, 1))
    task._run_generation = 2
    task.progress = 3
    service.poll()
    assert shown == [] and task.progress == 3
    service._subtitle_phase(task, run_generation=2)
    service.poll()
    assert len(shown) == 2


def test_paused_row_cannot_replace_the_status_of_another_row_for_the_same_url(tmp_path):
    app = build_app(tmp_path)
    shown = []
    app.subtitle_status_var = types.SimpleNamespace(set=shown.append)
    old = VideoDownloadTask(app.download_url_var.get(), str(tmp_path), "x", {})
    old.status, old.paused = "paused", True
    app.download_current = VideoDownloadTask(old.url, str(tmp_path), "y", {})
    service = DownloadService(app)
    service._dispatch_event(app, "subtitle_status", app.download_current, "fetching")
    service._dispatch_event(app, "subtitle_status", old, "paused")
    assert shown == ["fetching"]


def test_late_pause_cannot_replace_a_finished_rows_caption_status(monkeypatch, tmp_path):
    app = build_app(tmp_path)
    shown = []
    app.subtitle_status_var = types.SimpleNamespace(set=shown.append)
    app.refresh_download_queue = lambda: None
    old = VideoDownloadTask(app.download_url_var.get(), str(tmp_path), "x", {})
    old.status, old.paused = "paused", True
    latest = VideoDownloadTask(old.url, str(tmp_path), "y", {})
    app.download_queue = [old, latest]
    monkeypatch.setattr("core._threads.safe_thread", lambda *_a, **_kw: None)
    service = DownloadService(app)
    service.process_queue()
    assert app.download_current is latest
    service._dispatch_event(app, "subtitle_status", latest, "saved")
    latest.status = "finished"
    app.download_current = None
    service._dispatch_event(app, "subtitle_status", old, "paused")
    assert shown == ["saved"]


def test_r1_stale_run_never_starts_download(monkeypatch, tmp_path):
    app = build_app(tmp_path)
    svc = DownloadService.__new__(DownloadService)
    svc.app = app

    started = []
    class FakeProc:
        def __init__(self, cmd, **kwargs):
            started.append(cmd)
            self.stdout = iter([])
            self.returncode = 0
        def wait(self): return 0

    monkeypatch.setattr("app.services.download_service.subprocess.Popen", FakeProc)

    task = VideoDownloadTask("url", str(tmp_path), "format", {}, subtitle_lang="en")
    task._run_generation = 2

    svc._subtitle_phase(task, run_generation=1)
    assert not started, "Stale run started a caption download"


@pytest.mark.parametrize("ids", [["chosen", "other"], ["other"], [], ["chosen"]])
def test_caption_only_validates_video_before_publishing_tracks(tmp_path, monkeypatch, ids):
    from pathlib import Path
    from app.services import download_service as ds

    service = DownloadService(build_app(tmp_path))
    task = VideoDownloadTask("url", str(tmp_path), "Captions", {"caption_video_id": "chosen"},
                             subtitle_lang="en", caption_only=True)
    monkeypatch.setattr(ds, "yt_dlp_js_args", lambda *_: [])

    def fetch(command, **kwargs):
        assert "--print=video:wts-caption-id:%(id)j" in command
        stage = Path(command[command.index("-o") + 1]).parent
        lines = [f'wts-caption-id:"{video}"' for video in ids]
        for name in ("Talk.en.vtt", "Talk.en-US.vtt"):
            path = stage / name
            path.write_bytes(b"caption")
            lines.append(f"Writing video subtitles to: {path}")
        return types.SimpleNamespace(stdout=iter(lines), wait=lambda: 0)

    monkeypatch.setattr(ds.subprocess, "Popen", fetch)
    if ids == ["chosen"]:
        paths, *_ = service._run_subtitle_process(task, "en")
        assert len(paths) == 2
    else:
        with pytest.raises(ds.DownloadRefused):
            service._run_subtitle_process(task, "en")
        assert not list(tmp_path.iterdir()) and not task.subtitle_files


def test_r1_cancelled_run_never_starts_download(monkeypatch, tmp_path):
    app = build_app(tmp_path)
    svc = DownloadService.__new__(DownloadService)
    svc.app = app

    started = []
    class FakeProc:
        def __init__(self, cmd, **kwargs):
            started.append(cmd)
            self.stdout = iter([])
            self.returncode = 0
        def wait(self): return 0

    monkeypatch.setattr("app.services.download_service.subprocess.Popen", FakeProc)

    task = VideoDownloadTask("url", str(tmp_path), "format", {}, subtitle_lang="en")
    task._run_generation = 2
    task.cancelled = True

    svc._subtitle_phase(task, run_generation=2)
    assert not started, "Cancelled run started a caption download"


def test_pause_during_caption_fetch_reports_pause_and_keeps_files(monkeypatch, tmp_path):
    app = build_app(tmp_path)
    svc = DownloadService(app)
    task = VideoDownloadTask("url", str(tmp_path), "format", {}, subtitle_lang="en")
    partial = tmp_path / "captions.vtt.part"
    monkeypatch.setattr(svc, "_reserve_name", lambda *_: None)

    def fetch(*_):
        task.paused = True
        partial.write_bytes(b"partial captions")
        return [], False, 1

    monkeypatch.setattr(svc, "_fetch_subtitles", fetch)
    assert svc._subtitle_phase(task) is False
    events = list(app.download_events.queue)
    assert [payload for kind, _, payload in events if kind == "subtitle_status"][-1] == "paused"
    assert not any("continuing with media" in str(event[2]) for event in events)
    assert partial.read_bytes() == b"partial captions"


def test_r1_never_deletes_newer_file(monkeypatch, tmp_path):
    app = build_app(tmp_path)
    svc = DownloadService.__new__(DownloadService)
    svc.app = app

    fpath = str(tmp_path / "newer_run_sub.vtt")
    with open(fpath, "w") as f:
        f.write("newer content")

    class FakeProc:
        def __init__(self, cmd, **kwargs):
            self.stdout = iter([f"Writing video subtitles to: {fpath}\n"])
            self.returncode = 0
        def wait(self): return 0

    monkeypatch.setattr("app.services.download_service.subprocess.Popen", FakeProc)

    task = VideoDownloadTask("url", str(tmp_path), "format", {}, subtitle_lang="en")
    task._run_generation = 2

    task.cancelled = True
    svc._subtitle_phase(task, run_generation=1)

    assert os.path.exists(fpath), "Stale/cancelled run deleted a caption file"


def test_r2_stale_run_never_overwrites_process(monkeypatch, tmp_path):
    app = build_app(tmp_path)
    svc = DownloadService.__new__(DownloadService)
    svc.app = app

    class FakeProc:
        def __init__(self, cmd, **kwargs):
            self.stdout = iter([])
            self.returncode = 0
        def wait(self): return 0

    monkeypatch.setattr("app.services.download_service.subprocess.Popen", FakeProc)

    task = VideoDownloadTask("url", str(tmp_path), "format", {}, subtitle_lang="en")
    task._run_generation = 2

    new_proc = FakeProc(["new"])
    task.process = new_proc

    svc._subtitle_phase(task, run_generation=1)

    assert task.process is new_proc, "Stale run overwrote task.process"


def test_r3_real_error_not_reported_as_no_captions(monkeypatch, tmp_path):
    app = build_app(tmp_path)
    svc = DownloadService.__new__(DownloadService)
    svc.app = app

    class FakeProc:
        def __init__(self, cmd, **kwargs):
            self.stdout = iter([
                "ERROR: Unable to download webpage: HTTP Error 403: Forbidden\n"
            ])
            self.returncode = 1
        def wait(self): return 1

    monkeypatch.setattr("app.services.download_service.subprocess.Popen", FakeProc)

    task = VideoDownloadTask("url", str(tmp_path), "format", {}, subtitle_lang="en")

    svc._subtitle_phase(task, run_generation=1)

    statuses = []
    while not app.download_events.empty():
        evt = app.download_events.get()
        if evt[0] == "subtitle_status":
            statuses.append(evt[2])

    assert "no captions available for this language" not in statuses, "Real error reported as no captions available"


def test_r4_missing_or_empty_file_not_counted(monkeypatch, tmp_path):
    app = build_app(tmp_path)
    svc = DownloadService.__new__(DownloadService)
    svc.app = app

    announced_file = str(tmp_path / "fake.vtt")

    class FakeProc:
        def __init__(self, cmd, **kwargs):
            self.stdout = iter([
                f"Writing video subtitles to: {announced_file}\n"
            ])
            self.returncode = 0
        def wait(self): return 0

    monkeypatch.setattr("app.services.download_service.subprocess.Popen", FakeProc)

    task = VideoDownloadTask("url", str(tmp_path), "format", {}, subtitle_lang="en")

    svc._subtitle_phase(task, run_generation=1)

    statuses = []
    while not app.download_events.empty():
        evt = app.download_events.get()
        if evt[0] == "subtitle_status":
            statuses.append(evt[2])

    assert not any("saved" in s for s in statuses), "Missing/empty file was counted as downloaded"


def test_r5_format_lookup_retries_without_cookies(monkeypatch, tmp_path):
    app = build_app(tmp_path)
    svc = FormatService(app)

    probe_calls = []
    def mock_run(cmd, **kwargs):
        probe_calls.append(cmd)
        has_cookies = any("--cookies-from-browser" in arg for arg in cmd)
        if has_cookies:
            return subprocess.CompletedProcess(
                cmd, returncode=1, stdout="", stderr="ERROR: Could not extract Chrome cookies: DPAPI failed"
            )
        else:
            return subprocess.CompletedProcess(
                cmd, returncode=0, stdout='{"title": "test", "formats": []}', stderr=""
            )

    monkeypatch.setattr("app.services.format_service.yt_dlp_update.run_killing_tree", mock_run)
    try:
        monkeypatch.setattr("app.services.format_service.yt_dlp_update.wait_while_updating", lambda: None)
    except AttributeError:
        pass

    def mock_safe_thread(target, **kwargs):
        target()
    monkeypatch.setattr("core._threads.safe_thread", mock_safe_thread)

    svc.lookup_formats()

    assert len(probe_calls) == 2, "Format lookup did not retry"
    assert any("--cookies-from-browser" in arg for arg in probe_calls[0])
    assert not any("--cookies-from-browser" in arg for arg in probe_calls[1]), "Did not retry without cookies"


def test_r5_plan_pass_retries_without_cookies(monkeypatch, tmp_path):
    app = build_app(tmp_path)
    svc = DownloadService.__new__(DownloadService)
    svc.app = app

    probe_calls = []
    class FakeProc:
        def __init__(self, cmd, **kwargs):
            probe_calls.append(cmd)
            self.returncode = 1

        def communicate(self, timeout=None):
            has_cookies = any("--cookies-from-browser" in arg for arg in probe_calls[-1])
            if has_cookies:
                return ("", "ERROR: Could not extract Chrome cookies: DPAPI failed\n")
            else:
                self.returncode = 0
                return ('{"title": "test"}', "")

    monkeypatch.setattr("app.services.download_service.subprocess.Popen", FakeProc)

    task = VideoDownloadTask("url", str(tmp_path), "format", {})
    cmd = ["yt-dlp", "--cookies-from-browser", "chrome"]

    svc._plan_pass(task, cmd)

    assert len(probe_calls) >= 2, "plan pass did not retry without cookies"
    assert not any("--cookies-from-browser" in arg for arg in probe_calls[-1]), "plan pass did not drop cookies on retry"


def test_a_newer_run_arriving_while_the_process_starts_keeps_its_slot(monkeypatch, tmp_path):
    import app.services.download_service as ds

    app = build_app(tmp_path)
    svc = DownloadService.__new__(DownloadService)
    svc.app = app
    task = VideoDownloadTask("url", str(tmp_path), "format", {}, subtitle_lang="en")
    task._run_generation = 1
    newer = object()
    killed = []

    class FakeProc:
        def __init__(self, cmd, **kwargs):
            task._run_generation = 2  # the resume lands during Popen
            task.process = newer
            self.stdout = iter([])
            self.returncode = 0

        def wait(self):
            return 0

    monkeypatch.setattr(ds.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(ds, "kill_download_tree", lambda proc, **k: killed.append(proc))
    assert svc._run_subtitle_process(task, "en", run_generation=1) == ([], False, 0, "")
    assert task.process is newer
    assert len(killed) == 1 and isinstance(killed[0], FakeProc)
