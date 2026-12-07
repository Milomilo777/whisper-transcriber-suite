"""A failed download from the video site's own server falls back to the same video on YouTube.

The site's server stays first (its page text is saved beside the file, some episodes have an
audio-only file, and the original quality is there); when it fails and the page names a
YouTube copy, the same task downloads that copy with yt-dlp, in the same mode, and still
saves the page text. No Tk, no network: the stream and the yt-dlp run are stubbed.
"""
from __future__ import annotations

import queue
import types

import pytest

from app.services import download_service as ds
from app.services.download_service import DownloadService
from core.integrations import smtv as smtv_mod

PAGE = "https://suprememastertv.com/en1/v/123.html"


def _episode(youtube_id: str | None = "AbCdEf01234", text: str = "The page text.") -> smtv_mod.SmtvEpisode:
    return smtv_mod.SmtvEpisode(vid="123", title="Some Episode", page_url=PAGE, lang_prefix="en",
                                transcript_text=text, youtube_id=youtube_id)


def _task(tmp_path, mode: str = "Audio", episode=None) -> types.SimpleNamespace:
    chosen = {"kind": "smtv", "mode": "audio" if mode == "Audio" else "video-best",
              "url": "https://cdn.example/x.mp3"}
    return types.SimpleNamespace(
        folder=str(tmp_path), url=PAGE, cancelled=False, paused=False, _run_generation=1,
        format_info={"mode": mode, "audio": chosen if mode == "Audio" else None,
                     "video": None if mode == "Audio" else chosen, "output": "mp4",
                     "episode": episode if episode is not None else _episode()},
    )


def _svc(tmp_path, *, rc: int = 0, fail_official: bool = True):
    events: queue.Queue = queue.Queue()
    app = types.SimpleNamespace(download_events=events, app_config={},
                                yt_dlp_path=lambda: "yt-dlp", bin_path=lambda: "")
    svc = DownloadService(app)  # type: ignore[arg-type]
    commands: list[list[str]] = []
    saved = tmp_path / "Some Episode.mp3"

    def official(task, *, run_generation=None):
        if fail_official:
            raise RuntimeError("SMTV CDN download truncated: received 10 of 99 bytes")
        events.put(("done_full", task, {"status": "finished", "saved_path": "cdn"}))

    def media(task, command, _generation):
        commands.append(command)
        if rc == 0:
            saved.write_bytes(b"audio")
            return 0, "", "", str(saved), True
        return rc, "ERROR: [youtube] AbCdEf01234: Video unavailable", "", None, False

    svc._run_smtv_task = official  # type: ignore[method-assign]
    svc._run_media_process = media  # type: ignore[method-assign]
    svc.maybe_update_yt_dlp = lambda task: None  # type: ignore[method-assign]
    return svc, events, commands, saved


def _drain(events: queue.Queue) -> list[tuple]:
    out = []
    while not events.empty():
        out.append(events.get_nowait())
    return out


def test_the_watch_url_comes_from_a_valid_id_only() -> None:
    assert smtv_mod.youtube_watch_url(_episode()) == "https://www.youtube.com/watch?v=AbCdEf01234"
    assert smtv_mod.youtube_watch_url(_episode(None)) is None
    assert smtv_mod.youtube_watch_url(_episode("--exec rm")) is None  # never a flag or junk
    assert smtv_mod.youtube_watch_url(None) is None


def test_a_failed_site_download_takes_the_youtube_copy(tmp_path) -> None:
    svc, events, commands, saved = _svc(tmp_path)
    task = _task(tmp_path, mode="Audio")
    svc._run_smtv_with_fallback(task, 1, object())  # type: ignore[arg-type]
    (command,) = commands
    assert command[-1] == "https://www.youtube.com/watch?v=AbCdEf01234" and command[-2] == "--"
    assert "-x" in command  # audio mode stays audio
    got = _drain(events)
    assert got[-1][0] == "done_full" and got[-1][2]["saved_path"] == str(saved)
    assert any(kind == "log" and "YouTube" in str(msg) for kind, _t, msg in got)
    assert (tmp_path / "Some Episode.description.txt").read_text(encoding="utf-8") == "The page text.\n"
    assert not (tmp_path / "Some Episode.txt").exists()  # that name is the transcription's


def test_video_mode_stays_video(tmp_path) -> None:
    svc, _events, commands, _saved = _svc(tmp_path)
    svc._run_smtv_with_fallback(_task(tmp_path, mode="Audio and video"), 1, object())  # type: ignore[arg-type]
    assert "-x" not in commands[0] and "--merge-output-format" in commands[0]


def test_no_youtube_copy_posts_one_error(tmp_path) -> None:
    svc, events, commands, _saved = _svc(tmp_path)
    task = _task(tmp_path, episode=_episode(None))
    svc._run_smtv_with_fallback(task, 1, object())  # type: ignore[arg-type]
    got = _drain(events)
    assert commands == [] and [g[0] for g in got] == ["error"] and "truncated" in got[0][2]


def test_both_failing_says_so(tmp_path) -> None:
    svc, events, _commands, _saved = _svc(tmp_path, rc=1)
    svc._run_smtv_with_fallback(_task(tmp_path), 1, object())  # type: ignore[arg-type]
    errors = [g for g in _drain(events) if g[0] == "error"]
    assert len(errors) == 1 and "truncated" in errors[0][2] and "YouTube" in errors[0][2]


def test_a_cancelled_task_does_not_fall_back(tmp_path) -> None:
    svc, events, commands, _saved = _svc(tmp_path)
    task = _task(tmp_path)
    task.cancelled = True
    svc._run_smtv_with_fallback(task, 1, object())  # type: ignore[arg-type]
    assert commands == []


def test_cancelled_fallback_cleans_its_partial_and_preserves_other_files(tmp_path, monkeypatch):
    svc, events, _commands, saved = _svc(tmp_path)
    task = _task(tmp_path)
    partial = saved.with_suffix(".mp3.part")
    other = tmp_path / "Other.mp3.part"
    other.write_bytes(b"keep")
    monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path / "claims.json")

    def media(task, command, *args, **kwargs):
        partial.write_bytes(b"incomplete")
        task.partial_paths = [str(saved)]
        task.created_paths = [str(partial)]
        task.cancelled = True
        return 1, "", "", None, False

    svc._run_media_process = media
    svc._run_smtv_with_fallback(task, 1, object())
    assert not partial.exists()
    assert other.read_bytes() == b"keep"
    assert [kind for kind, _, _ in _drain(events) if kind != "log"] == ["done"]


def test_fallback_retries_once_without_unreadable_cookies(tmp_path):
    svc, events, _commands, saved = _svc(tmp_path)
    svc.app.app_config["cookies_from_browser"] = "chrome"
    commands = []

    def media(task, command, *args, **kwargs):
        commands.append(command)
        if len(commands) == 1:
            return 1, "ERROR: Could not copy Chrome cookie database", "", None, False
        saved.write_bytes(b"audio")
        return 0, "", "", str(saved), True

    svc._run_media_process = media
    svc._run_smtv_with_fallback(_task(tmp_path), 1, object())
    assert len(commands) == 2
    assert "--cookies-from-browser" in commands[0] and "--cookies-from-browser" not in commands[1]
    assert _drain(events)[-1][0] == "done_full"


@pytest.mark.parametrize("stop", ["cancel", "supersede"])
def test_fallback_cookie_error_does_not_retry_a_stopped_run(tmp_path, monkeypatch, stop):
    svc, events, _commands, _saved = _svc(tmp_path)
    svc.app.app_config["cookies_from_browser"] = "chrome"
    task = _task(tmp_path)
    if stop == "cancel":
        monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path / "claims.json")
    calls = []

    def media(task, command, generation):
        calls.append(generation)
        if stop == "cancel":
            task.cancelled = True
        else:
            task._run_generation += 1
        return 1, "ERROR: Could not copy Chrome cookie database", "", None, False

    svc._run_media_process = media
    svc._run_smtv_with_fallback(task, 1, object())
    assert calls == [1]
    terminal = [kind for kind, _, _ in _drain(events) if kind != "log"]
    assert terminal == (["done"] if stop == "cancel" else [])


def test_a_working_site_download_never_touches_youtube(tmp_path) -> None:
    svc, events, commands, _saved = _svc(tmp_path, fail_official=False)
    svc._run_smtv_with_fallback(_task(tmp_path), 1, object())  # type: ignore[arg-type]
    assert commands == [] and _drain(events)[-1][0] == "done_full"


def test_the_site_download_names_the_page_text_apart_from_the_transcript(tmp_path) -> None:
    """The page holds a short description (for long programmes a summary, not the speech).
    Saved as "<name>.txt" it took the name the transcription's own .txt needs, so every
    transcript of such a download moved to "<name> (1).txt" (2026-10-21)."""
    events: queue.Queue = queue.Queue()
    svc = DownloadService(types.SimpleNamespace(download_events=events))  # type: ignore[arg-type]

    def fake_stream(task, url, dest_path, **_kw):
        with open(dest_path, "wb") as f:
            f.write(b"data")

    svc._stream_smtv_file = fake_stream  # type: ignore[method-assign]
    task = _task(tmp_path)
    task.format_info["audio"]["url"] = "https://cdn.example/download-mp4.php?file=Clip.mp3"
    svc._run_smtv_task(task)  # type: ignore[arg-type]
    names = sorted(p.name for p in tmp_path.iterdir())
    assert "Clip.description.txt" in names and "Clip.txt" not in names
