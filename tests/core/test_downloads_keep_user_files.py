"""A desktop download never takes, resumes, converts or deletes a file it did not create (ADR 0019).

The output name is the title only, so the file a job plans to write can already belong to the user
or to another job. These tests run the real ``DownloadService._run_media_process`` against a stand-in
for yt-dlp (``_fake_ytdlp.py``) that writes into a real folder, and check the folder afterwards.
No Tk, no network.
"""
from __future__ import annotations

import queue
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from app.domain.tasks import VideoDownloadTask
from app.services import download_service as ds
from core._proc import kill_download_tree
from core.download_guard import DownloadRefused

FAKE = Path(__file__).with_name("_fake_ytdlp.py")
URL_A = "https://x.test/v/Title%20A"
URL_B = "https://x.test/v/Title%20B"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """(service, folder, log): a service whose yt-dlp is the stand-in; ``log`` lists its runs."""
    monkeypatch.setattr(ds, "yt_dlp_js_args", lambda *_a, **_k: [])
    log = tmp_path / "runs.log"
    monkeypatch.setenv("FAKE_YTDLP_LOG", str(log))
    monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path / "claims.json")
    for var in ("FAKE_YTDLP_PLAN_FAIL", "FAKE_YTDLP_FAIL_CONVERT", "FAKE_YTDLP_SLOW", "FAKE_YTDLP_DIE_PART",
                "FAKE_YTDLP_HANG_CONVERT", "FAKE_YTDLP_FAIL_BEFORE_OUTPUT"):
        monkeypatch.delenv(var, raising=False)
    folder = tmp_path / "dl"
    folder.mkdir()
    app = types.SimpleNamespace(
        download_events=queue.Queue(), app_config={}, entry_file=str(tmp_path / "app.py"),
        yt_dlp_path=lambda: "yt-dlp", bin_path=lambda: "",
    )
    return ds.DownloadService(app), folder, log  # type: ignore[arg-type]


def _task(folder: Path, url: str = URL_A, mode: str = "Audio", output: str = "mp3") -> VideoDownloadTask:
    info = {"mode": mode, "output": output, "audio": {"kind": "best_audio"}, "video": {"kind": "best_video"}}
    return VideoDownloadTask(url=url, folder=str(folder), format_label="x", format_info=info)


def _run(svc: ds.DownloadService, task: VideoDownloadTask):
    command = svc.build_download_command(task)
    command[:1] = [sys.executable, str(FAKE)]
    return svc._run_media_process(task, command)


def _runs(log: Path) -> list[str]:
    return [line.split()[0] for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _events(svc: ds.DownloadService) -> list:
    out = []
    while not svc.app.download_events.empty():     # type: ignore[attr-defined]
        out.append(svc.app.download_events.get_nowait())  # type: ignore[attr-defined]
    return out


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def test_older_video_file_is_never_the_result_the_new_download_gets_a_number(env):
    svc, folder, log = env
    old = folder / "Title A.mp4"
    old.write_bytes(b"the user's older download")
    rc, _e, _l, saved, _f = _run(svc, _task(folder, mode="Audio and video", output="mp4"))
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert old.read_bytes() == b"the user's older download"          # never touched
    assert (folder / "Title A (1).mp4").read_bytes().startswith(b"video:")
    assert any("Title A (1).mp4" in str(e[2]) for e in _events(svc) if e[0] == "log")


def test_older_source_file_is_not_converted_or_deleted_in_audio_mode(env):
    svc, folder, _ = env
    old = folder / "Title A.webm"                 # a video the user kept; audio mode would use it
    old.write_bytes(b"the user's webm")
    rc, _e, _l, saved, _f = _run(svc, _task(folder))
    assert rc == 0 and saved == str(folder / "Title A (1).mp3")
    assert _names(folder) == ["Title A (1).mp3", "Title A.webm"]
    assert old.read_bytes() == b"the user's webm"


def test_another_urls_partial_is_not_resumed(env):
    svc, folder, _ = env
    part = folder / "Title A.mp4.part"
    part.write_bytes(b"bytes of another video")
    rc, _e, _l, saved, _f = _run(svc, _task(folder, mode="Audio and video", output="mp4"))
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert part.read_bytes() == b"bytes of another video"
    assert (folder / "Title A (1).mp4").read_bytes() == b"video:" + URL_A.encode()   # no foreign bytes


def test_the_number_is_the_first_free_one_across_partials_and_sidecars(env):
    svc, folder, _ = env
    for name in ("Title A.mp4", "Title A (1).mp4.part", "Title A (2).fr.srt"):
        (folder / name).write_bytes(b"x")
    rc, _e, _l, saved, _f = _run(svc, _task(folder, mode="Audio and video", output="mp4"))
    assert rc == 0 and saved == str(folder / "Title A (3).mp4")


def test_the_jobs_own_subtitle_files_do_not_make_the_video_name_taken(env):
    svc, folder, _ = env
    for name in ("Title A.fa.vtt", "Title A.fr.srt", "Title A.fi.srt", "Title A.fil.srt"):
        (folder / name).write_bytes(b"x")         # written by the subtitle phase before the video
    rc, _e, _l, saved, _f = _run(svc, _task(folder, mode="Audio and video", output="mp4"))
    assert rc == 0 and saved == str(folder / "Title A.mp4")


def test_two_jobs_with_one_title_never_share_a_name(env, monkeypatch):
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_SLOW", "1.5")
    tasks = [_task(folder, mode="Audio and video", output="mp4") for _ in range(2)]
    results: list = []

    def go(t):
        results.append(_run(svc, t)[3])

    threads = [threading.Thread(target=go, args=(t,)) for t in tasks]
    for th in threads:
        th.start()
    for th in threads:
        th.join(60)
    assert sorted(results) == sorted([str(folder / "Title A.mp4"), str(folder / "Title A (1).mp4")])


def test_after_a_restart_the_same_download_resumes_its_own_partial(env, monkeypatch):
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    first = _task(folder, mode="Audio and video", output="mp4")
    rc, *_ = _run(svc, first)
    assert rc == 1 and (folder / "Title A.mp4.part").read_bytes() == b"first half"
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    # The app was restarted: a new task object for the same link and format.
    again = _task(folder, mode="Audio and video", output="mp4")
    rc, _e, _l, saved, _f = _run(svc, again)
    assert rc == 0 and saved == str(folder / "Title A.mp4")
    assert (folder / "Title A.mp4").read_bytes().startswith(b"first half|video:")


def test_after_a_restart_another_link_with_the_same_title_does_not_take_the_partial(env, monkeypatch):
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    _run(svc, _task(folder, mode="Audio and video", output="mp4"))
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    other = _task(folder, url="https://x.test/other/Title%20A", mode="Audio and video", output="mp4")
    rc, _e, _l, saved, _f = _run(svc, other)
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert (folder / "Title A.mp4.part").read_bytes() == b"first half"


def test_a_finished_run_stays_the_jobs_own_for_a_quick_resume(env):
    svc, folder, _ = env
    task = _task(folder, mode="Audio and video", output="mp4")
    rc, _e, _l, saved, _f = _run(svc, task)       # a pause landed just as yt-dlp exited 0 ...
    assert rc == 0 and saved == str(folder / "Title A.mp4")
    rc, _e, _l, saved, _f = _run(svc, task)       # ... and the quick resume runs the task again
    assert rc == 0 and saved == str(folder / "Title A.mp4")
    assert _names(folder) == ["Title A.mp4"]       # no second copy


def test_audio_command_keeps_the_source_so_yt_dlp_deletes_nothing(env):
    svc, folder, _ = env
    command = svc.build_download_command(_task(folder))
    assert "-k" in command and command.index("-k") < command.index("--")


def test_audio_run_removes_only_its_own_source(env):
    svc, folder, _ = env
    task = _task(folder)
    rc, _err, _last, saved, _final = _run(svc, task)
    assert rc == 0
    assert saved == str(folder / "Title A.mp3")
    assert _names(folder) == ["Title A.mp3"]      # the job's own webm is gone, the audio stays
    assert (folder / "Title A.mp3").read_bytes().startswith(b"audio:")


def test_failed_conversion_never_reuses_unverified_audio_on_retry(env, monkeypatch):
    svc, folder, _ = env
    task = _task(folder)
    monkeypatch.setenv("FAKE_YTDLP_FAIL_CONVERT", "Title A")
    rc, *_ = _run(svc, task)
    assert rc == 1
    unknown = folder / "Title A.mp3"
    assert unknown.read_bytes() == b"trunc"
    assert str(unknown) not in task.created_paths
    monkeypatch.delenv("FAKE_YTDLP_FAIL_CONVERT")
    rc, _e, _l, saved, _f = _run(svc, task)
    assert rc == 0 and saved == str(folder / "Title A (1).mp3")
    assert Path(saved).read_bytes().startswith(b"audio:")
    assert unknown.read_bytes() == b"trunc"


def test_pause_during_conversion_does_not_claim_the_announced_output(env, monkeypatch):
    svc, folder, _ = env
    task = _task(folder)
    monkeypatch.setenv("FAKE_YTDLP_HANG_CONVERT", "Title A")

    def pause_when_converting() -> None:
        deadline = time.monotonic() + 30
        output = folder / "Title A.mp3"
        # The converter opens the file before its buffered write is visible.
        while time.monotonic() < deadline:
            if output.exists() and output.read_bytes() == b"trunc":
                break
            time.sleep(0.05)
        task.paused = True                        # what pause_download does, then it kills yt-dlp
        kill_download_tree(task.process)

    threading.Thread(target=pause_when_converting, daemon=True).start()
    rc, *_ = _run(svc, task)
    assert rc != 0
    assert (folder / "Title A.mp3").read_bytes() == b"trunc"
    assert str(folder / "Title A.mp3") not in task.created_paths
    assert "Title A.webm" in _names(folder)       # the downloaded source stays for the resume


@pytest.mark.parametrize("with_captions", [False, True])
def test_queued_link_that_expands_after_lookup_stops_before_writing(env, monkeypatch, with_captions):
    svc, folder, log = env
    task = _task(folder, url="https://x.test/playlist/One,Two")
    svc.app.download_current = task
    task.status = "running"
    task.subtitles_enabled = with_captions
    task.subtitle_lang = "en"
    command = svc.build_download_command(task)
    command[:1] = [sys.executable, str(FAKE)]
    monkeypatch.setattr(svc, "build_download_command", lambda *_a, **_kw: command)
    monkeypatch.setattr(svc, "_fetch_subtitles", lambda *_a: pytest.fail("captions started"))

    with pytest.raises(DownloadRefused, match="one video"):
        if with_captions:
            svc._subtitle_phase(task)
        else:
            svc._run_media_process(task, command)
    assert _runs(log) == ["plan"]
    assert not list(folder.iterdir())
    assert not task.claimed_stems


def test_worker_plan_still_rejects_multiple_items_after_the_queue_slot_changes(env):
    svc, folder, log = env
    task = _task(folder, url="https://x.test/playlist/One,Two")
    task._run_generation = 4
    svc.app.download_current = _task(folder)
    command = svc.build_download_command(task)
    command[:1] = [sys.executable, str(FAKE)]
    with pytest.raises(DownloadRefused, match="one video"):
        svc._run_media_process(task, command, 4)
    assert _runs(log) == ["plan"] and not _names(folder)


def test_playlist_failure_keeps_the_finished_item_and_disowns_the_failure(env, monkeypatch):
    svc, folder, _ = env
    task = _task(folder, url="https://x.test/playlist/One,Two")
    monkeypatch.setenv("FAKE_YTDLP_FAIL_CONVERT", "Two")
    rc, *_ = _run(svc, task)
    assert rc == 1
    names = _names(folder)
    assert "One.mp3" in names                     # the finished first item survives
    assert (folder / "Two.mp3").read_bytes() == b"trunc"
    assert str(folder / "Two.mp3") not in task.created_paths
    assert "One.webm" not in names                # its own source was removed after conversion


def test_resume_accepts_the_jobs_own_leftovers(env):
    svc, folder, _ = env
    task = _task(folder, mode="Audio and video", output="mp4")
    (folder / "Title A.mp4.part").write_bytes(b"first half")
    task.created_paths = [str(folder / "Title A.mp4")]   # announced by the paused run
    rc, _e, _l, saved, _f = _run(svc, task)
    assert rc == 0 and saved == str(folder / "Title A.mp4")
    assert (folder / "Title A.mp4").read_bytes().startswith(b"first half|video:")


def test_a_stop_during_the_plan_pass_starts_nothing(env):
    svc, folder, log = env
    task = _task(folder)
    plain = svc._plan_pass

    def plan_then_cancel(t, command, generation):
        result = plain(t, command, generation)
        t.cancelled = True                          # Cancel landed while the plan pass ran
        return result

    svc._plan_pass = plan_then_cancel               # type: ignore[method-assign]
    rc, *_ = _run(svc, task)
    assert rc != 0 and "real" not in _runs(log) and _names(folder) == []


def test_work_offline_during_plan_prevents_new_media_process(env, monkeypatch):
    svc, folder, log = env
    task = _task(folder)
    monkeypatch.setattr(ds.offline, "_override", False)
    monkeypatch.setattr(svc, "maybe_update_yt_dlp", lambda _task: None)
    build = svc.build_download_command
    plan = svc._plan_pass

    def fake_command(*args, **kwargs):
        return [sys.executable, str(FAKE), *build(*args, **kwargs)[1:]]

    def switch_during_plan(*args, **kwargs):
        result = plan(*args, **kwargs)
        ds.offline.set_offline(True)
        return result

    monkeypatch.setattr(svc, "build_download_command", fake_command)
    monkeypatch.setattr(svc, "_plan_pass", switch_during_plan)
    svc._run_task(task)
    assert ds.offline.is_offline()
    assert _runs(log) == ["plan"]
    assert _names(folder) == []
    terminal = [e for e in _events(svc) if e[0] in ("error", "done", "done_full")]
    assert len(terminal) == 1 and terminal[0][0] == "error" and "offline" in str(terminal[0][2]).lower()


@pytest.mark.parametrize("stop", ["paused", "cancelled", "superseded"])
def test_stop_during_offline_check_takes_precedence(env, monkeypatch, stop):
    svc, folder, log = env
    task = _task(folder)
    monkeypatch.setattr(ds.offline, "_override", False)
    monkeypatch.setattr(svc, "maybe_update_yt_dlp", lambda _task: None)

    def stop_and_refuse(what):
        if stop == "superseded":
            task._run_generation += 1
        else:
            setattr(task, stop, True)
        raise ds.offline.OfflineModeError(what)

    monkeypatch.setattr(ds.offline, "require_online", stop_and_refuse)
    svc._run_task(task)
    terminal = [(e[0], e[2]) for e in _events(svc) if e[0] in ("error", "done", "done_full")]
    assert terminal == ([("done", stop)] if stop != "superseded" else [])
    assert not _runs(log)


@pytest.mark.parametrize("phase", ["plan", "subtitle"])
def test_offline_at_command_build_prevents_launch(env, monkeypatch, phase):
    svc, folder, log = env
    task = _task(folder)
    monkeypatch.setattr(ds.offline, "_override", False)
    build = svc.build_subtitle_command

    def switch(*args, **kwargs):
        # Caption staging rewrites the real -o template before launch.
        command = build(*args, **kwargs) if phase == "subtitle" else []
        ds.offline.set_offline(True)
        return [sys.executable, str(FAKE), *command[1:]]

    monkeypatch.setattr(ds.download_guard, "plan_command", switch)
    monkeypatch.setattr(svc, "build_subtitle_command", switch)
    with pytest.raises(ds.offline.OfflineModeError):
        if phase == "plan":
            svc._plan_pass(task, ["yt-dlp"], None, _retry_without_cookies=True)
        else:
            svc._run_subtitle_process(task, "en", force_no_cookies=True, run_generation=None)
    assert not _runs(log)
    assert _names(folder) == []


def test_offline_after_subtitle_staging_prevents_launch(env, monkeypatch):
    svc, folder, log = env
    task = _task(folder)
    monkeypatch.setattr(ds.offline, "_override", False)
    command = svc.build_subtitle_command(task, "en")
    command[:1] = [sys.executable, str(FAKE)]
    monkeypatch.setattr(ds.offline, "_override", True)
    with pytest.raises(ds.offline.OfflineModeError):
        svc._collect_subtitles(task, command, None)
    assert not _runs(log) and _names(folder) == []


def test_resume_in_audio_mode_converts_the_jobs_own_source_and_removes_it(env):
    svc, folder, _ = env
    task = _task(folder)
    src = folder / "Title A.webm"
    src.write_bytes(b"video:first run")             # the paused run finished this download
    task.created_paths = [str(src)]
    rc, _e, _l, saved, _f = _run(svc, task)
    assert rc == 0 and saved == str(folder / "Title A.mp3")
    assert _names(folder) == ["Title A.mp3"]


def test_without_a_plan_an_already_downloaded_older_file_stops_the_run(env, monkeypatch):
    svc, folder, log = env
    monkeypatch.setenv("FAKE_YTDLP_PLAN_FAIL", "1")
    monkeypatch.setenv("FAKE_YTDLP_SLOW", "40")
    old = folder / "Title A.mp4"
    old.write_bytes(b"the user's older download")
    started = time.monotonic()
    with pytest.raises(DownloadRefused, match="Title A.mp4"):
        _run(svc, _task(folder, mode="Audio and video", output="mp4"))
    assert time.monotonic() - started < 30         # stopped at the announcement, not after the sleep
    assert old.read_bytes() == b"the user's older download"


def test_without_a_plan_a_foreign_partial_is_not_resumed_and_cancel_keeps_it(env, monkeypatch):
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_PLAN_FAIL", "1")
    monkeypatch.setenv("FAKE_YTDLP_SLOW", "40")
    part = folder / "Title A.mp4.part"
    part.write_bytes(b"bytes of another video")
    task = _task(folder, mode="Audio and video", output="mp4")
    with pytest.raises(DownloadRefused):
        _run(svc, task)
    task.cancelled = True
    task.partial_paths = [str(folder / "Title A.mp4")]   # the name yt-dlp announced for this job
    svc.remove_partial_files(task)                 # what Cancel runs afterwards
    assert part.read_bytes() == b"bytes of another video"


def test_cancel_removes_the_partial_the_job_itself_wrote(env):
    svc, folder, _ = env
    task = _task(folder, mode="Audio and video", output="mp4")
    mine = folder / "Title A.mp4.part"
    task.partial_paths = [str(folder / "Title A.mp4")]
    task.created_paths = [str(folder / "Title A.mp4")]
    mine.write_bytes(b"mine")
    svc.remove_partial_files(task)
    assert not mine.exists()


def test_a_run_waits_until_the_previous_run_has_finished_stopping(env):
    svc, folder, log = env
    task = _task(folder)
    lock = ds._media_lock(task)
    lock.acquire()                                  # the old run, still cleaning up after a pause
    done = threading.Event()
    result: list = []

    def resumed() -> None:
        result.append(_run(svc, task))
        done.set()

    threading.Thread(target=resumed, daemon=True).start()
    time.sleep(0.8)
    assert not done.is_set() and _runs(log) == []   # nothing started while the old run holds the lock
    lock.release()
    assert done.wait(80)
    assert result[0][0] == 0


def test_the_youtube_copy_of_a_site_download_keeps_an_older_file_and_gets_a_number(env):
    svc, folder, _ = env
    from core.integrations import smtv as smtv_mod

    old = folder / "watch.mp3"
    old.write_bytes(b"the user's older audio")
    episode = smtv_mod.SmtvEpisode(vid="1", title="Some Episode", page_url="https://example.test/1.html",
                                   lang_prefix="en", transcript_text="t", youtube_id="AbCdEf01234")
    task = _task(folder, url="https://example.test/1.html")
    task.format_info = {"mode": "Audio", "output": "mp3", "audio": None, "video": None, "episode": episode}
    plain = svc.build_download_command

    def fake_command(t, **kw):
        command = plain(t, **kw)
        command[:1] = [sys.executable, str(FAKE)]
        return command

    svc.build_download_command = fake_command      # type: ignore[method-assign]
    svc.maybe_update_yt_dlp = lambda t: None       # type: ignore[method-assign]
    task._run_generation = 1                       # type: ignore[attr-defined]
    def site_down(t, *, run_generation=None):
        raise RuntimeError("site down")

    svc._run_smtv_task = site_down                 # type: ignore[method-assign]
    svc._run_smtv_with_fallback(task, 1, object())
    assert old.read_bytes() == b"the user's older audio"
    events = _events(svc)
    done = [e for e in events if e[0] == "done_full"]
    assert done and done[0][2]["saved_path"] == str(folder / "watch (1).mp3")
    assert "error" not in [e[0] for e in events]


def test_rerun_of_a_failed_download_continues_its_own_partial(env):
    import sys as _sys
    if "faster_whisper" not in _sys.modules:        # App imports it; the suite stubs it elsewhere too
        _fw = types.ModuleType("faster_whisper")
        _fw.WhisperModel = object  # type: ignore[attr-defined]
        _sys.modules["faster_whisper"] = _fw
    from app.app import App

    svc, folder, _ = env
    failed = _task(folder, mode="Audio and video", output="mp4")
    failed.status = "error"
    failed.created_paths = [str(folder / "Title A.mp4")]
    failed.partial_paths = [str(folder / "Title A.mp4")]
    (folder / "Title A.mp4.part").write_bytes(b"first half")
    app = types.SimpleNamespace(
        download_queue=[], refresh_download_queue=lambda: None,
        download_service=types.SimpleNamespace(process_queue=lambda: None),
    )
    App._rerun_download(app, failed)                # type: ignore[arg-type]
    (copy,) = app.download_queue
    rc, _e, _l, saved, _f = _run(svc, copy)
    assert rc == 0 and saved == str(folder / "Title A.mp4")
    assert (folder / "Title A.mp4").read_bytes().startswith(b"first half|video:")


def test_playlist_item_failure_before_destination_keeps_finished_audio(env, monkeypatch):
    svc, folder, _ = env
    task = _task(folder, url="https://x.test/playlist/One,Missing")
    monkeypatch.setenv("FAKE_YTDLP_MISSING_ITEM", "Missing")
    rc, error, *_ = _run(svc, task)
    assert rc and "404" in error
    assert (folder / "One.mp3").read_bytes() == b"audio:" + task.url.encode()
    assert _names(folder) == ["One.mp3"]
