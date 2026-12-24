"""The working copy a merge or a rewrite makes ("Title.temp.mp4") never replaces someone's file."""
from __future__ import annotations

import threading
import time

import pytest

from app.services import download_service as ds
from core._proc import kill_download_tree
from core.download_guard import DownloadRefused

from tests.core.test_downloads_keep_user_files import (  # noqa: F401
    URL_A, _names, _run, _task, env,
)


def _video(folder):
    return _task(folder, mode="Audio and video", output="mp4")


@pytest.fixture
def merging(env, monkeypatch):   # noqa: F811
    monkeypatch.setenv("FAKE_YTDLP_MERGE", "1")
    return env


def test_a_merge_does_not_write_over_a_recording_with_its_working_name(merging):
    svc, folder, _ = merging
    kept = folder / "Title A.temp.mp4"
    kept.write_bytes(b"someone's recording")
    rc, _e, _l, saved, _f = _run(svc, _video(folder))
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert kept.read_bytes() == b"someone's recording"
    assert _names(folder) == ["Title A (1).mp4", "Title A.temp.mp4"]


def test_without_a_plan_the_merge_is_stopped_before_it_starts(merging, monkeypatch):
    svc, folder, _ = merging
    monkeypatch.setenv("FAKE_YTDLP_PLAN_FAIL", "1")
    monkeypatch.setenv("FAKE_YTDLP_SLOW", "3")
    kept = folder / "Title A.temp.mp4"
    kept.write_bytes(b"someone's recording")
    with pytest.raises(DownloadRefused, match="Title A.temp.mp4"):
        _run(svc, _video(folder))
    assert kept.read_bytes() == b"someone's recording"


@pytest.mark.parametrize("restarted", [False, True])
def test_a_merge_that_died_continues_under_its_own_name(merging, monkeypatch, restarted):
    svc, folder, log = merging
    monkeypatch.setenv("FAKE_YTDLP_MERGE", "crash")
    if restarted:                     # the whole app died: nothing was recorded after the merge began
        monkeypatch.setattr(ds, "_note_claim_files", lambda *_a: None)
    first = _video(folder)
    assert _run(svc, first)[0] == 1
    assert "Title A.temp.mp4" in _names(folder)
    if restarted:
        monkeypatch.setattr(ds, "_SESSION", "next run of the app")
    monkeypatch.setenv("FAKE_YTDLP_MERGE", "1")
    rc, _e, _l, saved, _f = _run(svc, _video(folder) if restarted else first)
    assert rc == 0 and saved == str(folder / "Title A.mp4")
    assert _names(folder) == ["Title A.mp4"]


def test_a_merge_quicker_than_its_log_lines_is_no_refusal(merging, monkeypatch):
    svc, folder, _ = merging
    monkeypatch.setenv("FAKE_YTDLP_MERGE", "crash")
    first = _video(folder)
    assert _run(svc, first)[0] == 1
    monkeypatch.setenv("FAKE_YTDLP_MERGE", "1")
    real = ds._media_stamp

    def late(path):  # the "already downloaded" line of a piece is read once the merge is over
        deadline = time.monotonic() + 20
        while started and not (folder / "Title A.mp4").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        return real(path)

    started: list[bool] = []
    monkeypatch.setattr(ds, "_media_stamp", late)
    popen = ds.subprocess.Popen

    def start(*args, **kwargs):
        proc = popen(*args, **kwargs)
        if not any(ds.download_guard.PLAN_PREFIX in str(part) for part in args[0]):  # the download, not its plan
            started.append(True)
        return proc

    monkeypatch.setattr(ds.subprocess, "Popen", start)
    rc, _e, _l, saved, _f = _run(svc, first)
    assert started and rc == 0 and saved == str(folder / "Title A.mp4")
    assert _names(folder) == ["Title A.mp4"]


@pytest.mark.parametrize("held", ["write", "read"])
def test_a_scanner_holding_the_record_does_not_lose_the_jobs_files(merging, monkeypatch, held):
    svc, folder, _ = merging
    monkeypatch.setenv("FAKE_YTDLP_MERGE", "crash")
    first = _video(folder)
    calls = []

    def once(real, name):
        def run(*args, **kwargs):
            if name in str(args[-1 if held == "write" else 0]):
                calls.append(name)
                if len(calls) % 3 == 1:
                    raise PermissionError(13, "held by a scanner")
            return real(*args, **kwargs)
        return run

    if held == "write":
        monkeypatch.setattr(ds.os, "replace", once(ds.os.replace, "claims.json"))
    else:
        monkeypatch.setattr(ds, "open", once(open, "claims.json"), raising=False)
    assert _run(svc, first)[0] == 1
    monkeypatch.setenv("FAKE_YTDLP_MERGE", "1")
    rc, _e, _l, saved, _f = _run(svc, first)
    assert calls and rc == 0 and saved == str(folder / "Title A.mp4")


def test_a_working_copy_replaced_while_paused_is_kept(merging, monkeypatch):
    svc, folder, _ = merging
    monkeypatch.setenv("FAKE_YTDLP_MERGE", "crash")
    task = _video(folder)
    assert _run(svc, task)[0] == 1
    kept = folder / "Title A.temp.mp4"
    kept.unlink()
    kept.write_bytes(b"someone's recording")
    monkeypatch.setenv("FAKE_YTDLP_MERGE", "1")
    rc, _e, _l, saved, _f = _run(svc, task)
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert kept.read_bytes() == b"someone's recording"


def test_cancel_in_the_merge_removes_only_the_jobs_own_files(merging, monkeypatch):
    svc, folder, _ = merging
    monkeypatch.setenv("FAKE_YTDLP_MERGE", "hang")
    (folder / "Title B.temp.mp4").write_bytes(b"someone's recording")
    task = _video(folder)
    worker = threading.Thread(target=_run, args=(svc, task))
    worker.start()
    deadline = time.monotonic() + 30
    while not (folder / "Title A.temp.mp4").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    task.cancelled = True
    kill_download_tree(task.process)
    worker.join(30)
    assert not worker.is_alive()
    svc.remove_partial_files(task)
    assert _names(folder) == ["Title B.temp.mp4"]


@pytest.mark.parametrize("line", [
    '[FixupM3u8] Fixing MPEG-TS in MP4 container of "/d/Talk.mp4"',
    '[FixupM4a] Correcting container of "/d/Talk.mp4"',
    "[ModifyChapters] Removing chapters from /d/Talk.mp4",
])
def test_rewrites_name_the_file_they_replace(line):
    m = ds._REWRITE_RE.match(line)
    assert m and (m[1] or m[2]) == "/d/Talk.mp4"
