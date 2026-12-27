"""Who owns an unfinished download's name and partial file (ADR 0019).

A name claim belongs to one task. Another task for the same link and format never takes over the
partial of a task that is paused or still running, a cancel never deletes a partial that another
task owns, and a claim that outlived its partial or its age limit no longer counts. Same
stand-in for yt-dlp as ``test_downloads_keep_user_files``. No Tk, no network.
"""
from __future__ import annotations

import json

import pytest

from app.services import download_service as ds
from tests.core.test_downloads_keep_user_files import _run, _task, env  # noqa: F401  (env is a fixture)


def _video(folder, **kw):
    return _task(folder, mode="Audio and video", output="mp4", **kw)


@pytest.mark.parametrize("started", [False, True])
def test_another_window_cannot_share_a_live_destination(env, monkeypatch, started):
    svc, folder, _ = env
    original = _video(folder)
    path = str(folder / "Title A.mp4")
    plan = [ds.download_guard.PlannedItem(path, path)]
    command = svc.build_download_command(original)
    svc._claim_names(original, command, plan, [])
    try:
        partial = folder / "Title A.mp4.part"
        if started:
            partial.write_bytes(b"first window")
        # A separate app shares the profile but none of the Python globals.
        with monkeypatch.context() as window:
            window.setattr(ds, "_SESSION", "other-window")
            window.setattr(ds, "_RUN_CLAIMS", {})
            window.setattr(ds, "_RUN_HANDLES", {})
            rc, _, _, saved, _ = _run(svc, _video(folder))
            assert rc == 0 and saved == str(folder / "Title A (1).mp4")
            assert not ds._RUN_HANDLES
            if started:
                assert partial.read_bytes() == b"first window"
        assert not (folder / "Title A.mp4").exists()
    finally:
        ds._release_run_claims(original)
    assert _run(svc, original)[3] == path


def test_a_second_task_does_not_take_a_paused_tasks_partial(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    first = _video(folder)
    assert _run(svc, first)[0] == 1
    first.status, first.paused = "paused", True              # the user paused it; the partial stays
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    second = _video(folder)                                   # same link and format, added again
    rc, _e, _l, saved, _f = _run(svc, second)
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert (folder / "Title A.mp4.part").read_bytes() == b"first half"
    first.status, first.paused = "waiting", False             # the pause is over: it continues its own file
    rc, _e, _l, saved, _f = _run(svc, first)
    assert rc == 0 and saved == str(folder / "Title A.mp4")
    assert (folder / "Title A.mp4").read_bytes().startswith(b"first half|video:")
    assert (folder / "Title A (1).mp4").exists()


def test_cancel_never_deletes_a_partial_another_task_owns(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    failed = _video(folder)
    _run(svc, failed)
    failed.status = "error"
    adopter = _video(folder)                                  # takes the leftover of the failed task
    _run(svc, adopter)
    adopter.status, adopter.paused = "paused", True
    part = folder / "Title A.mp4.part"
    assert part.exists()
    svc.remove_partial_files(failed)                          # Cancel on the old failed row
    assert part.read_bytes() == b"first half"                 # the paused task's partial survives
    claims = json.loads((ds._claims_path()).read_text(encoding="utf-8"))
    assert any(rec["task"] == ds._task_token(adopter) for rec in claims.values())
    svc.remove_partial_files(adopter)                         # its own cancel does clean up
    assert not part.exists()


def test_a_claim_without_its_partial_does_not_make_a_later_file_the_jobs_own(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    failed = _video(folder)
    _run(svc, failed)
    failed.status = "error"
    (folder / "Title A.mp4.part").unlink()                    # the partial is gone ...
    mine = folder / "Title A.mp4"
    mine.write_bytes(b"the user's own copy")                  # ... and the user saved a file of that name
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    rc, _e, _l, saved, _f = _run(svc, _video(folder))
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert mine.read_bytes() == b"the user's own copy"


def test_a_claim_older_than_two_weeks_is_not_honoured(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    _run(svc, _video(folder))
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    path = ds._claims_path()
    claims = json.loads(path.read_text(encoding="utf-8"))
    for rec in claims.values():
        rec["created"] = rec.get("created", 0) - 15 * 86400 if rec.get("created") else 1.0
        rec["session"] = "an-earlier-run"                     # an earlier run of the app wrote it
    path.write_text(json.dumps(claims), encoding="utf-8")
    rc, _e, _l, saved, _f = _run(svc, _video(folder))
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert (folder / "Title A.mp4.part").read_bytes() == b"first half"


def test_a_fresh_claim_of_an_earlier_app_run_still_resumes(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    _run(svc, _video(folder))
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    path = ds._claims_path()
    claims = json.loads(path.read_text(encoding="utf-8"))
    for rec in claims.values():
        rec["session"] = "an-earlier-run"
    path.write_text(json.dumps(claims), encoding="utf-8")
    rc, _e, _l, saved, _f = _run(svc, _video(folder))
    assert rc == 0 and saved == str(folder / "Title A.mp4")
    assert (folder / "Title A.mp4").read_bytes().startswith(b"first half|video:")


@pytest.mark.parametrize("gap", ["plain", "numbered"])
def test_restart_prefers_the_claimed_partial_over_a_new_gap(env, monkeypatch, gap):  # noqa: F811
    svc, folder, _ = env
    plain = folder / "Title A.mp4"
    first = folder / "Title A (1).mp4"
    plain.write_bytes(b"older copy")
    first.write_bytes(b"another copy")
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    assert _run(svc, _video(folder))[0] == 1
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    part = folder / "Title A (2).mp4.part"
    assert part.read_bytes() == b"first half"
    (plain if gap == "plain" else first).rename(folder / "Moved.mp4")
    monkeypatch.setattr(ds, "_SESSION", "next-launch")

    rc, _, _, saved, _ = _run(svc, _video(folder))
    resumed = folder / "Title A (2).mp4"
    assert rc == 0 and saved == str(resumed)
    assert resumed.read_bytes().startswith(b"first half|video:")
    assert not part.exists()


@pytest.mark.parametrize("plain_taken", [False, True])
def test_never_reuse_a_numbered_final_beside_a_part(env, monkeypatch, plain_taken):  # noqa: F811
    svc, folder, _ = env
    plain = folder / "Title A.mp4"
    plain.write_bytes(b"old")
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    assert _run(svc, _video(folder))[0] == 1
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    (folder / "Title A (1).mp4").write_bytes(b"old")
    if not plain_taken:
        plain.rename(folder / "Moved.mp4")
    monkeypatch.setattr(ds, "_SESSION", "next-launch")

    rc, _, _, saved, _ = _run(svc, _video(folder))
    expected = folder / "Title A (2).mp4" if plain_taken else plain
    assert rc == 0 and saved == str(expected)
    assert expected.read_bytes().startswith(b"video:")
    if plain_taken:
        assert plain.read_bytes() == b"old"
    assert (folder / "Title A (1).mp4").read_bytes() == b"old"
    assert (folder / "Title A (1).mp4.part").read_bytes() == b"first half"


@pytest.mark.parametrize("retry", [False, True])
def test_resume_keeps_its_number_when_an_earlier_row_fails(env, monkeypatch, retry):  # noqa: F811
    svc, folder, _ = env
    (folder / "Title A.mp4").write_bytes(b"old")
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    first, second = _video(folder), _video(folder)
    assert _run(svc, first)[0] == 1
    first.paused, first.status = True, "paused"
    assert _run(svc, second)[0] == 1
    first.paused, first.status = False, "error"
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    if retry:
        second.status = "error"
        second = _retry_copy(second)

    rc, _, _, saved, _ = _run(svc, second)
    assert rc == 0 and saved == str(folder / "Title A (2).mp4")
    assert (folder / "Title A (1).mp4.part").read_bytes() == b"first half"


def test_a_claim_that_was_just_updated_survives_the_trim(env, monkeypatch):   # noqa: F811
    import time

    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    task = _video(folder)
    _run(svc, task)
    path = ds._claims_path()
    claims = json.loads(path.read_text(encoding="utf-8"))
    (stem,) = claims
    filler = {"key": "other", "task": "t", "session": "s", "created": time.time(), "files": []}
    claims.update({f"filler-{i}": dict(filler) for i in range(200)})   # the real entry is the oldest
    path.write_text(json.dumps(claims), encoding="utf-8")
    _run(svc, task)                                                    # the paused task is resumed (and dies again)
    kept = json.loads(path.read_text(encoding="utf-8"))
    assert stem in kept and len(kept) == 200
    assert "filler-0" not in kept                                      # the oldest unrelated entry went instead


def _fake_yt_dlp_for_every_phase(monkeypatch):
    """The caption and plan phases start ``yt-dlp`` by name: run the stand-in instead."""
    import subprocess
    import sys

    from tests.core.test_downloads_keep_user_files import FAKE

    real = subprocess.Popen

    def popen(cmd, *args, **kwargs):
        if cmd and cmd[0] == "yt-dlp":
            cmd = [sys.executable, str(FAKE), *cmd[1:]]
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen)


def test_captions_of_a_numbered_video_carry_its_number(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    _fake_yt_dlp_for_every_phase(monkeypatch)
    (folder / "Title A.mp4").write_bytes(b"an older download")
    (folder / "Title A.fr.vtt").write_bytes(b"the older download's captions")
    task = _video(folder)
    task.subtitles_enabled, task.subtitle_lang = True, "fr"
    assert svc._subtitle_phase(task) is False
    rc, _e, _l, saved, _f = _run(svc, task)
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert (folder / "Title A (1).fr.vtt").read_text(encoding="utf-8").startswith("WEBVTT")
    assert (folder / "Title A.fr.vtt").read_bytes() == b"the older download's captions"   # not reused


def test_the_caption_number_skips_names_an_older_caption_file_uses(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    _fake_yt_dlp_for_every_phase(monkeypatch)
    (folder / "Title A.mp4").write_bytes(b"an older download")
    (folder / "Title A (1).fr.vtt").write_bytes(b"captions of a deleted video")
    task = _video(folder)
    task.subtitles_enabled, task.subtitle_lang = True, "fr"
    svc._subtitle_phase(task)
    rc, _e, _l, saved, _f = _run(svc, task)
    assert rc == 0 and saved == str(folder / "Title A (2).mp4")
    assert (folder / "Title A (2).fr.vtt").exists()
    assert (folder / "Title A (1).fr.vtt").read_bytes() == b"captions of a deleted video"


def test_captions_of_a_free_name_stay_plain(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    _fake_yt_dlp_for_every_phase(monkeypatch)
    task = _video(folder)
    task.subtitles_enabled, task.subtitle_lang = True, "fr"
    svc._subtitle_phase(task)
    rc, _e, _l, saved, _f = _run(svc, task)
    assert rc == 0 and saved == str(folder / "Title A.mp4")
    assert (folder / "Title A.fr.vtt").exists()


def test_a_failed_write_of_the_claims_file_leaves_no_temp_file(env, monkeypatch):   # noqa: F811
    import os

    _svc, folder, _ = env
    path = ds._claims_path()

    def refuse(*_a, **_k):
        raise OSError("replace refused")

    monkeypatch.setattr(os, "replace", refuse)
    ds._save_claims({"x": {"key": "k", "task": "t", "session": "s", "created": 1e12, "files": []}})
    assert not path.exists()
    assert [p.name for p in path.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_a_repeated_caption_phase_keeps_one_consistent_number(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    _fake_yt_dlp_for_every_phase(monkeypatch)
    (folder / "Title A.mp4").write_bytes(b"an older download")
    task = _video(folder)
    task.subtitles_enabled, task.subtitle_lang = True, "fr"
    svc._subtitle_phase(task)                  # reserves "Title A (1)" and writes its captions
    svc._subtitle_phase(task)                  # a pause and resume (or a retry) before any .part exists
    assert task.name_number == 1
    rc, _e, _l, saved, _f = _run(svc, task)
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    names = sorted(p.name for p in folder.iterdir() if p.suffix in (".mp4", ".vtt"))
    assert names == ["Title A (1).fr.vtt", "Title A (1).mp4", "Title A.mp4"]


def test_a_claim_dated_in_the_future_does_not_live_longer(env):   # noqa: F811
    import time

    ds._claims_path().write_text(json.dumps({"x": {
        "key": "k", "task": "t", "session": "s", "created": time.time() + 10 * 365 * 86400, "files": []}}),
        encoding="utf-8")
    assert ds._load_claims()["x"]["created"] <= time.time()


def test_cancel_removes_a_partial_whose_claim_owner_is_no_longer_active(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    failed = _video(folder)
    _run(svc, failed)
    failed.status = "error"                                   # nobody continues it
    copy = _video(folder)                                     # a retry row that carries the same files
    copy.partial_paths = list(failed.partial_paths)
    copy.created_paths = list(failed.created_paths)
    part = folder / "Title A.mp4.part"
    assert part.exists()
    svc.remove_partial_files(copy)                            # Cancel on the retry row
    assert not part.exists()                                  # the dead claim does not keep it forever


def _retry_copy(failed):
    import sys
    import types

    if "faster_whisper" not in sys.modules:
        _fw = types.ModuleType("faster_whisper")
        _fw.WhisperModel = object  # type: ignore[attr-defined]
        sys.modules["faster_whisper"] = _fw
    from app.app import App

    app = types.SimpleNamespace(
        download_queue=[failed], refresh_download_queue=lambda: None,
        download_service=types.SimpleNamespace(process_queue=lambda: None),
    )
    App._rerun_download(app, failed)                          # type: ignore[arg-type]
    return app.download_queue[-1]


def test_a_rerun_hands_the_failed_rows_files_over_to_the_new_row(env, monkeypatch):   # noqa: F811
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    failed = _video(folder)
    _run(svc, failed)
    failed.status = "error"
    copy = _retry_copy(failed)
    assert copy is not failed and copy.partial_paths
    part = folder / "Title A.mp4.part"
    svc.remove_partial_files(failed)                          # Cancel on the old row
    assert part.exists()                                      # the retry row still has its partial
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    rc, _e, _l, saved, _f = _run(svc, copy)
    assert rc == 0 and saved == str(folder / "Title A.mp4")
    assert (folder / "Title A.mp4").read_bytes().startswith(b"first half|video:")


def test_intervening_video_moves_only_unchanged_companions(env, monkeypatch):
    svc, folder, _ = env
    _fake_yt_dlp_for_every_phase(monkeypatch)
    task = _video(folder)
    task.subtitles_enabled, task.subtitle_lang = True, "fr"
    svc._subtitle_phase(task)
    (folder / "Title A.mp4").write_bytes(b"other")
    edited = folder / "Title A.fr.txt"
    edited.write_bytes(b"owner corrections")
    rc, _, _, saved, _ = _run(svc, task)
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert (folder / "Title A (1).fr.vtt").is_file()
    assert not (folder / "Title A.fr.vtt").exists()
    assert edited.read_bytes() == b"owner corrections"
    assert (folder / "Title A.mp4").read_bytes() == b"other"


def test_caption_reservation_never_takes_an_intervening_partial(env, monkeypatch):
    svc, folder, _ = env
    _fake_yt_dlp_for_every_phase(monkeypatch)
    task = _video(folder)
    task.subtitles_enabled, task.subtitle_lang = True, "fr"
    svc._subtitle_phase(task)
    partial = folder / "Title A.mp4.part"
    partial.write_bytes(b"other")
    rc, _, _, saved, _ = _run(svc, task)
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert partial.read_bytes() == b"other"


def test_a_resumable_partial_does_not_own_a_restored_movie(env, monkeypatch):
    svc, folder, _ = env
    task = _video(folder)
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    assert _run(svc, task)[0] == 1
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    (folder / "Title A.mp4").write_bytes(b"restored")
    rc, _, _, saved, _ = _run(svc, task)
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert (folder / "Title A.mp4").read_bytes() == b"restored"
    assert (folder / "Title A.mp4.part").read_bytes() == b"first half"


def test_replaced_partial_is_not_adopted_on_restart(env, monkeypatch):
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    assert _run(svc, _video(folder))[0] == 1
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    (folder / "Title A.mp4.part").write_bytes(b"foreign fragment")
    rc, _, _, saved, _ = _run(svc, _video(folder))
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert (folder / "Title A.mp4.part").read_bytes() == b"foreign fragment"


def test_quick_resume_rechecks_finished_file_identity(env):
    svc, folder, _ = env
    task = _video(folder)
    assert _run(svc, task)[0] == 0
    (folder / "Title A.mp4").write_bytes(b"restored movie")
    rc, _, _, saved, _ = _run(svc, task)
    assert rc == 0 and saved == str(folder / "Title A (1).mp4")
    assert (folder / "Title A.mp4").read_bytes() == b"restored movie"


def test_cancel_keeps_a_partial_replaced_after_the_download_stopped(env, monkeypatch):
    svc, folder, _ = env
    task = _video(folder)
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    assert _run(svc, task)[0] == 1
    partial = folder / "Title A.mp4.part"
    partial.write_bytes(b"replacement")
    svc.remove_partial_files(task)
    assert partial.read_bytes() == b"replacement"


def test_restarted_audio_extraction_keeps_ownership_across_another_failure(env, monkeypatch):
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_FAIL_BEFORE_OUTPUT", "Title A")
    assert _run(svc, _task(folder))[0] == 1
    assert _run(svc, _task(folder))[0] == 1
    monkeypatch.delenv("FAKE_YTDLP_FAIL_BEFORE_OUTPUT")
    assert _run(svc, _task(folder))[0] == 0
    assert [p.name for p in folder.iterdir()] == ["Title A.mp3"]


@pytest.mark.parametrize("retry", [False, True])
def test_numbered_audio_source_survives_an_offline_launch_and_a_new_gap(env, monkeypatch, retry):
    svc, folder, _ = env
    old = folder / "Title A.mp3"
    old.write_bytes(b"older audio")
    monkeypatch.setenv("FAKE_YTDLP_FAIL_BEFORE_OUTPUT", "Title A")
    failed = _task(folder)
    assert _run(svc, failed)[0] == 1
    failed.status = "error"
    monkeypatch.delenv("FAKE_YTDLP_FAIL_BEFORE_OUTPUT")
    source = folder / "Title A (1).webm"
    assert source.is_file()
    old.rename(folder / "Archived.mp3")
    pending = _retry_copy(failed) if retry else _task(folder)

    # The network switch changes after planning, before real transfer.
    skip = ds._skip_network_launch
    with monkeypatch.context() as guard:
        def stop_after_plan(task, generation):
            if task.claimed_stems:
                raise ds.offline.OfflineModeError("download")
            return skip(task, generation)

        guard.setattr(ds, "_skip_network_launch", stop_after_plan)
        with pytest.raises(ds.offline.OfflineModeError):
            _run(svc, pending)
    record = ds._load_claims()[ds.download_guard.path_stem(str(source))]
    assert record["identities"][ds.download_guard.norm(str(source))] == ds._media_stamp(str(source))
    rc, _, _, saved, _ = _run(svc, _task(folder))
    assert rc == 0 and saved == str(folder / "Title A (1).mp3")
    assert not source.exists() and not old.exists()
    assert (folder / "Archived.mp3").read_bytes() == b"older audio"


def test_replaced_numbered_audio_source_does_not_win_over_a_free_name(env, monkeypatch):
    svc, folder, _ = env
    old = folder / "Title A.mp3"
    old.write_bytes(b"older audio")
    monkeypatch.setenv("FAKE_YTDLP_FAIL_BEFORE_OUTPUT", "Title A")
    assert _run(svc, _task(folder))[0] == 1
    monkeypatch.delenv("FAKE_YTDLP_FAIL_BEFORE_OUTPUT")
    source = folder / "Title A (1).webm"
    source.write_bytes(b"unrelated recording")
    old.rename(folder / "Archived.mp3")
    rc, _, _, saved, _ = _run(svc, _task(folder))
    assert rc == 0 and saved == str(old)
    assert source.read_bytes() == b"unrelated recording"


@pytest.mark.parametrize("partial", [False, True])
def test_unstamped_claim_only_proves_an_interrupted_transfer(env, monkeypatch, partial):
    svc, folder, _ = env
    task = _video(folder) if partial else _task(folder)
    failure = "FAKE_YTDLP_DIE_PART" if partial else "FAKE_YTDLP_FAIL_BEFORE_OUTPUT"
    monkeypatch.setenv(failure, "1" if partial else "Title A")
    assert _run(svc, task)[0] == 1
    monkeypatch.delenv(failure)
    claims = ds._load_claims()
    record, = claims.values()
    record.pop("identities")
    record["session"] = "previous-session"
    ds._save_claims(claims)
    restored = folder / "Title A.webm"
    if not partial:
        restored.write_bytes(b"another recording")
    rc, _, _, saved, _ = _run(svc, _video(folder) if partial else _task(folder))
    assert rc == 0
    if partial:
        assert saved == str(folder / "Title A.mp4")
        assert (folder / "Title A.mp4").read_bytes().startswith(b"first half|video:")
    else:
        assert saved == str(folder / "Title A (1).mp3")
        assert restored.read_bytes() == b"another recording"


def test_cancel_keeps_a_replaced_source_after_failed_audio_extraction(env, monkeypatch):
    svc, folder, _ = env
    task = _task(folder)
    monkeypatch.setenv("FAKE_YTDLP_FAIL_CONVERT", "Title A")
    assert _run(svc, task)[0] == 1
    source = folder / "Title A.webm"
    source.write_bytes(b"replacement")
    svc.remove_partial_files(task)
    assert source.read_bytes() == b"replacement"


def test_numbered_stream_suffix_in_real_title_keeps_source_identity(env, monkeypatch):
    svc, folder, _ = env
    task = _task(folder, url="https://x.test/v/Talk.f1")
    monkeypatch.setenv("FAKE_YTDLP_FAIL_BEFORE_OUTPUT", "Talk.f1")
    assert _run(svc, task)[0] == 1
    source = folder / "Talk.f1.webm"
    record = ds._load_claims()[ds.download_guard.norm(str(folder / "Talk.f1"))]
    assert record["identities"][ds.download_guard.norm(str(source))] == ds._media_stamp(str(source))
    source.write_bytes(b"restored")
    svc.remove_partial_files(task)
    assert source.read_bytes() == b"restored"


def test_finished_title_does_not_pass_deletion_paths_to_waiting_retry(env):
    svc, folder, _ = env
    task = _video(folder, url="https://x.test/v/Talk.temp")
    assert _run(svc, task)[0] == 0
    task.status = "finished"
    retry = _retry_copy(task)
    assert retry.partial_paths == [] and not retry.merge_temps
    svc.remove_partial_files(retry)
    assert (folder / "Talk.temp.mp4").read_bytes().startswith(b"video:")


def test_failed_extraction_does_not_remove_a_restored_audio_output(env, monkeypatch):
    from types import SimpleNamespace

    svc, folder, _ = env
    source = folder / "Title A.webm"
    audio = folder / "Title A.mp3"
    task = _task(folder)

    def lines():
        yield f"[download] Destination: {source}"
        source.write_bytes(b"download")
        yield f"[ExtractAudio] Destination: {audio}"
        audio.write_bytes(b"truncated")

    def wait():
        restored = folder / "restored.mp3"
        restored.write_bytes(b"only copy")
        restored.replace(audio)
        return 1

    with monkeypatch.context() as patch:
        patch.setattr(svc, "_plan_pass", lambda *_: [ds.download_guard.PlannedItem(str(source), str(audio))])
        patch.setattr(ds.subprocess, "Popen", lambda *a, **kw: SimpleNamespace(stdout=lines(), wait=wait))
        assert _run(svc, task)[0] == 1
    assert audio.read_bytes() == b"only copy"
    assert _run(svc, task)[3] == str(folder / "Title A (1).mp3")
    svc.remove_partial_files(task)
    assert audio.read_bytes() == b"only copy"


@pytest.mark.parametrize("exit_code", [0, 1])
def test_source_replaced_during_extraction_is_never_retired_or_reclaimed(env, monkeypatch, exit_code):
    from types import SimpleNamespace

    svc, folder, _ = env
    task = _task(folder)
    source = folder / "Title A.webm"
    output = folder / "Title A.mp3"

    def lines():
        yield f"[download] Destination: {source}"
        source.write_bytes(b"download")
        yield f"[ExtractAudio] Destination: {output}"
        restored = folder / "restored.webm"
        restored.write_bytes(b"other recording")
        restored.replace(source)
        output.write_bytes(b"audio")
        if not exit_code:
            yield f"wts-audio-done:{output}"

    monkeypatch.setattr(svc, "_plan_pass", lambda *_: [ds.download_guard.PlannedItem(str(source), str(output))])
    monkeypatch.setattr(ds.subprocess, "Popen",
                        lambda *a, **kw: SimpleNamespace(stdout=lines(), wait=lambda: exit_code))
    assert _run(svc, task)[0] == exit_code
    assert ds.download_guard.norm(str(source)) not in task.completed_media
    assert str(source) not in task.pending_sources
    svc.remove_partial_files(task)
    assert source.read_bytes() == b"other recording"
    if not exit_code:
        assert output.read_bytes() == b"audio"

@pytest.mark.parametrize("kind", ["claims", "otr", "partial"])
@pytest.mark.parametrize("replace", [False, True])
def test_cleanup_keeps_replacement(env, monkeypatch, kind, replace):
    import os
    from pathlib import Path
    from core.integrations import otranscribe

    svc, folder, _ = env
    seen = []
    payload = "درس‌ها 中文".encode()

    def swap(path):
        path = Path(path)
        seen.append(path)
        if replace:
            new = path.with_name("新.tmp")
            new.write_bytes(payload)
            new.replace(path)

    if kind == "claims":
        def refuse(src, *args, **kwargs):
            swap(src)
            raise OSError("refused")
        monkeypatch.setattr(ds, "replace_with_retry", refuse)
        ds._save_claims({})
    elif kind == "otr":
        src = folder / "درس‌ها.vtt"
        src.write_text("WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nHello\n", encoding="utf-8")
        render = otranscribe.whisper_json_to_otr

        def rendered(path, **kwargs):
            result = render(path, **kwargs)
            swap(path)
            return result

        monkeypatch.setattr(otranscribe, "whisper_json_to_otr", rendered)
        assert str(src.with_suffix(".otr")) in ds.write_subtitle_extra_formats(str(src))
    else:
        task = _video(folder)
        dest = folder / "درس‌ها.mp4"
        part = dest.with_suffix(".mp4.part")
        task.partial_paths = [str(dest)]
        part.write_bytes(b"mine")
        # Swap at the last public-name operation, after the ownership check.
        def intercept(fn):
            def call(path, *args, **kwargs):
                if Path(path) == part and not seen:
                    swap(path)
                return fn(path, *args, **kwargs)
            return call
        monkeypatch.setattr(os, "rename", intercept(os.rename))
        monkeypatch.setattr(os, "unlink", intercept(os.unlink))
        assert svc.remove_partial_files(task) == ([] if replace else [str(part)])
    assert len(seen) == 1
    if replace:
        assert seen[0].read_bytes() == payload
        seen[0].unlink()
    else:
        assert not seen[0].exists()


@pytest.mark.parametrize("replace", [False, True])
def test_cancel_with_missing_claim_keeps_replacement(env, monkeypatch, replace):
    svc, folder, _ = env
    task = _video(folder)
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    assert _run(svc, task)[0] == 1
    part = folder / "Title A.mp4.part"
    assert part.is_file()
    ds._save_claims({})
    if not replace:
        assert svc.remove_partial_files(task) == [str(part)]
        assert not part.exists()
        return
    part.write_bytes(b"restored by user")
    assert svc.remove_partial_files(task) == []
    assert part.read_bytes() == b"restored by user"


@pytest.mark.parametrize("field", ["ETag", "Last-Modified", "Content-Length", None, "unchanged"])
def test_remote_change(env, monkeypatch, field):
    svc, folder, _ = env
    headers = {} if field is None else {"ETag": '"a"', "Last-Modified": "yesterday", "Content-Length": "100"}
    from email.message import Message
    from unittest.mock import MagicMock

    def probe(request, timeout):
        response = MagicMock(status=200, headers=Message())
        response.headers["Content-Type"] = "audio/wav"
        for name, value in headers.items():
            response.headers[name] = value
        response.__enter__.return_value = response
        return response

    monkeypatch.setenv("FAKE_YTDLP_DIRECT", "1")
    monkeypatch.setattr(ds.urllib.request, "urlopen", probe)
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    assert _run(svc, _video(folder))[0] == 1
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    changed = field in headers
    if changed:
        headers[field] = "101"
    saved = _run(svc, _video(folder))[3]
    assert saved == str(folder / ("Title A (1).mp4" if changed else "Title A.mp4"))
    if changed:
        assert (folder / "Title A.mp4.part").read_bytes() == b"first half"


def test_retire_changed_partial(env, monkeypatch):
    svc, folder, _ = env
    versions = iter([{"ETag": "old"}, {"ETag": "new"}, {}])
    monkeypatch.setattr(ds, "_remote_version", lambda *args: next(versions))
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    assert _run(svc, _video(folder))[0] == 1
    assert _run(svc, _video(folder))[0] == 1
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    assert _run(svc, _video(folder))[3] == str(folder / "Title A (1).mp4")
    assert (folder / "Title A.mp4.part").read_bytes() == b"first half"


def test_literal_caption_stage(env, monkeypatch):
    service, folder, _ = env
    folder = folder / "درس‌اول %(id)s"
    folder.mkdir()

    def collect(task, command, generation):
        from pathlib import Path
        template = Path(command[command.index("-o") + 1])
        assert template.parent.parent == Path(str(folder).replace("%", "%%"))
        return [], False, 0, ""

    monkeypatch.setattr(service, "_collect_subtitles", collect)
    service._run_subtitle_process(_video(folder), "fa")


def test_missing_caption_history(env):
    from core.history import HistoryDB
    service, folder, _ = env
    task = _video(folder)
    task.caption_only = True
    task.missing_parts = 2
    with HistoryDB(folder / "history.db") as db:
        service.app.history = db
        task.history_id = db.insert_download(task.url)
        assert service._finish_history(task, "finished", [str(folder / "中文.srt")])
        assert db.playlist_history()[0]["media_info"]["missing_parts"] == 2


def test_version_probe(monkeypatch):
    from email.message import Message
    from unittest.mock import MagicMock

    response = MagicMock(status=200, headers=Message())
    response.headers["ETag"] = '"a"'
    response.__enter__.return_value = response
    probe = MagicMock(return_value=response)
    monkeypatch.setattr(ds.urllib.request, "urlopen", probe)
    url = "https://example.org/درس‌اول%20中文.wav"
    assert not ds._remote_version(url, False)
    probe.assert_not_called()
    assert "ETag" in ds._remote_version(url, True)
    request = probe.call_args.args[0]
    assert request.full_url.isascii() and "%20" in request.full_url
    monkeypatch.setattr(ds.offline, "is_offline", lambda: True)
    with pytest.raises(ds.offline.OfflineModeError):
        ds._remote_version(url, True)
    assert probe.call_count == 1


def test_rerun_superseded_partial(env, monkeypatch):
    svc, folder, _ = env
    versions = iter([{"ETag": "old"}, {"ETag": "new"}, {"ETag": "new"}])
    monkeypatch.setattr(ds, "_remote_version", lambda *args: next(versions))
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    original = _video(folder)
    assert _run(svc, original)[0] == 1
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    assert _run(svc, _video(folder))[3] == str(folder / "Title A (1).mp4")
    retry = _video(folder)
    retry.created_paths = list(original.created_paths)
    assert _run(svc, retry)[3] == str(folder / "Title A (2).mp4")


def test_original_response_before_resume(env, monkeypatch):
    svc, folder, _ = env
    monkeypatch.setenv("FAKE_YTDLP_DIRECT", "1")
    monkeypatch.setenv("FAKE_RESPONSE", '{"ETag":"' + "a" * 64 + '"}')
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    calls = []
    monkeypatch.setattr(ds, "_remote_version", lambda *args: calls.append(args) or {"ETag": "b" * 64})
    assert _run(svc, _video(folder))[0] == 1
    assert not calls
    assert next(iter(ds._load_claims().values()))["version"] == {"ETag": "a" * 64}
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    assert _run(svc, _video(folder))[3] == str(folder / "Title A (1).mp4")
    assert len(calls) == 1
    assert (folder / "Title A.mp4.part").read_bytes() == b"first half"


@pytest.mark.parametrize("tag", ["A", "B"])
def test_response_hook_checks_range_before_append(monkeypatch, tag):
    import sys
    from types import SimpleNamespace

    class HTTP:
        def real_download(self, filename, info):
            return self.ydl.urlopen(None)

    monkeypatch.setitem(sys.modules, "yt_dlp.downloader.http", SimpleNamespace(HttpFD=HTTP))
    monkeypatch.setenv("WTS_CAPTURE_RESPONSE", json.dumps({"ETag": ds.hashlib.sha256(b"A").hexdigest()}))
    exec(ds._RESPONSE_HOOK, {})
    fd = HTTP()
    response = SimpleNamespace(status=206, headers={"ETag": tag}, close=lambda: None)
    fd.ydl = SimpleNamespace(urlopen=lambda request: response)
    if tag == "A":
        assert fd.real_download("movie", {"direct": True}) is response
    else:
        with pytest.raises(OSError):
            fd.real_download("movie", {"direct": True})
