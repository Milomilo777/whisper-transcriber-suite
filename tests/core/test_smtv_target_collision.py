"""A direct site download never replaces a file that already has its name.

The yt-dlp path saves a clashing name as ``Title (1).ext``; the direct-download path used to
finish with ``os.replace`` and silently destroyed an older download (or any file the user kept
under that name). The final publication is now exclusive: a name that is taken, even one taken
between the free-name check and the rename, makes the download use the next free number.

Hermetic: SimpleNamespace apps, no Tk root, no network, no ffmpeg.
"""
from __future__ import annotations

import errno
import os
import queue
import types

import pytest

from app.services import download_service as ds
from app.services.download_service import DownloadService
from core import convert
from core.integrations import smtv as smtv_mod

PAGE = "https://suprememastertv.com/en1/v/123.html"
VIDEO = "Show-p1-2m.mp4"


def _episode(transcript: str = "") -> smtv_mod.SmtvEpisode:
    files = [smtv_mod.SmtvFile("720p", f"2021/0520/{VIDEO}", f"https://cdn.example/dl?file=2021/0520/{VIDEO}")]
    return smtv_mod.SmtvEpisode(
        vid="123", title="Show", page_url=PAGE, lang_prefix="en", files=files, transcript_text=transcript,
    )


def _task(folder, *, audio: bool = False, transcript: str = "") -> types.SimpleNamespace:
    episode = _episode(transcript)
    chosen = {
        "kind": "smtv", "quality": "720p", "url": episode.files[0].download_url,
        "mode": smtv_mod.AUDIO_FROM_VIDEO if audio else "video-720p",
    }
    return types.SimpleNamespace(
        folder=str(folder), url=PAGE, cancelled=False,
        format_info={
            "mode": "Audio" if audio else "Video",
            "audio": chosen if audio else None, "video": None if audio else chosen,
            "output": "mp3", "episode": episode,
        },
    )


def _service(payload: bytes = b"new video bytes") -> tuple[DownloadService, queue.Queue]:
    events: queue.Queue = queue.Queue()
    svc = DownloadService(types.SimpleNamespace(download_events=events))  # type: ignore[arg-type]

    def stream(self, task, url, dest_path, **_kw):  # noqa: ANN001
        with open(dest_path, "wb") as f:
            f.write(payload)

    svc._stream_smtv_file = types.MethodType(stream, svc)  # type: ignore[assignment]
    return svc, events


def _saved(events: queue.Queue) -> str:
    done = []
    while not events.empty():
        ev = events.get_nowait()
        if isinstance(ev, ds._RunEvent) and ev[0] == "done_full":
            done.append(ev[2]["saved_path"])
    assert len(done) == 1
    return done[0]


@pytest.fixture(autouse=True)
def _ffmpeg_present(monkeypatch):
    monkeypatch.setattr(ds, "_smtv_ffmpeg_available", lambda: True)


@pytest.fixture
def fake_extract(monkeypatch):
    def extract(self, task, source, dest, codec_args, superseded):  # noqa: ANN001
        with open(dest, "wb") as f:
            f.write(b"new audio bytes")

    monkeypatch.setattr(DownloadService, "_extract_smtv_audio", extract)


@pytest.mark.parametrize("switch_at", ["before lookup", "during lookup"])
def test_direct_download_offline_before_next_request(tmp_path, monkeypatch, switch_at):
    events = queue.Queue()
    svc = DownloadService(types.SimpleNamespace(download_events=events))
    task = _task(tmp_path)
    task.format_info.pop("episode")
    calls = []
    monkeypatch.setattr(ds.offline, "_override", switch_at == "before lookup")

    def lookup(*args, **kwargs):
        calls.append("lookup")
        ds.offline.set_offline(True)
        return _episode()

    def unexpected(*args, **kwargs):
        pytest.fail("a new transfer started while offline")

    monkeypatch.setattr(smtv_mod, "fetch_episode", lookup)
    monkeypatch.setattr(ds.urllib.request, "urlopen", unexpected)
    svc._run_smtv_with_fallback(task, 1, object())
    assert calls == ([] if switch_at == "before lookup" else ["lookup"])
    terminal = [event for event in events.queue if event[0] in ("done", "error", "done_full")]
    assert len(terminal) == 1 and terminal[0][0] == "error" and "offline" in str(terminal[0][2]).lower()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("timeout", [False, True])
def test_direct_download_preserves_another_jobs_partial(tmp_path, monkeypatch, timeout):
    """Two different transfers have the same basename, both on their first run."""
    import io
    from pathlib import Path

    first, second = _task(tmp_path), _task(tmp_path)
    second.format_info["video"]["url"] = f"https://cdn.example/dl?file=another/{VIDEO}"
    events, other_events = queue.Queue(), queue.Queue()
    svc = DownloadService(types.SimpleNamespace(download_events=events))
    other = DownloadService(types.SimpleNamespace(download_events=other_events))
    stream = svc._stream_smtv_file

    def open_response(request, **kwargs):
        later = request.full_url == second.format_info["video"]["url"]
        if later and timeout:
            raise TimeoutError("no response headers")
        payload = b"second video" if later else b"first video"
        response = io.BytesIO(payload)
        response.headers = {"Content-Length": str(len(payload))}
        return response

    def finish_other_before_publish(task, url, path, **kwargs):
        stream(task, url, path, **kwargs)
        assert Path(path).read_bytes() == b"first video"
        if timeout:
            with pytest.raises(RuntimeError, match="timeout"):
                other._run_smtv_task(second, run_generation=1)
        else:
            other._run_smtv_task(second, run_generation=1)
            assert Path(_saved(other_events)).read_bytes() == b"second video"
        assert Path(path).exists(), "the first transfer's staged video disappeared"
        assert Path(path).read_bytes() == b"first video"

    monkeypatch.setattr(ds.urllib.request, "urlopen", open_response)
    monkeypatch.setattr(svc, "_stream_smtv_file", finish_other_before_publish)
    svc._run_smtv_task(first, run_generation=1)
    assert Path(_saved(events)).read_bytes() == b"first video"


def test_overlapping_audio_extractions_keep_both_parts(tmp_path, monkeypatch):
    from pathlib import Path

    one, events = _service(b"first video")
    two, other_events = _service(b"second video")

    def extract(task, src, dest, *args):
        Path(dest).write_bytes(Path(src).read_bytes() + b" audio")

    def overlap(task, src, dest, *args):
        extract(task, src, dest)
        two._run_smtv_task(_task(tmp_path, audio=True), run_generation=1)
        assert Path(src).read_bytes() == b"first video"
        assert Path(dest).read_bytes() == b"first video audio"

    monkeypatch.setattr(one, "_extract_smtv_audio", overlap)
    monkeypatch.setattr(two, "_extract_smtv_audio", extract)
    one._run_smtv_task(_task(tmp_path, audio=True), run_generation=1)
    assert Path(_saved(events)).read_bytes() == b"first video audio"
    assert Path(_saved(other_events)).read_bytes() == b"second video audio"
    assert len(list(tmp_path.iterdir())) == 2


def test_a_video_download_never_replaces_an_existing_file(tmp_path):
    older = tmp_path / VIDEO
    older.write_bytes(b"the older download")
    svc, events = _service()
    svc._run_smtv_task(_task(tmp_path))  # type: ignore[arg-type]

    assert older.read_bytes() == b"the older download"
    fresh = tmp_path / "Show-p1-2m (1).mp4"
    assert fresh.read_bytes() == b"new video bytes"
    assert _saved(events) == str(fresh)
    assert sorted(os.listdir(tmp_path)) == sorted([VIDEO, fresh.name])  # no .part left behind


def test_an_audio_extraction_never_replaces_an_existing_file(tmp_path, fake_extract):
    older = tmp_path / "Show-p1.mp3"
    older.write_bytes(b"the older audio")
    svc, events = _service()
    svc._run_smtv_task(_task(tmp_path, audio=True))  # type: ignore[arg-type]

    assert older.read_bytes() == b"the older audio"
    fresh = tmp_path / "Show-p1 (1).mp3"
    assert fresh.read_bytes() == b"new audio bytes"
    assert _saved(events) == str(fresh)
    assert sorted(os.listdir(tmp_path)) == sorted([older.name, fresh.name])


def test_the_numbers_already_taken_are_skipped(tmp_path):
    (tmp_path / VIDEO).write_bytes(b"0")
    (tmp_path / "Show-p1-2m (1).mp4").write_bytes(b"1")
    svc, events = _service()
    svc._run_smtv_task(_task(tmp_path))  # type: ignore[arg-type]
    assert _saved(events) == str(tmp_path / "Show-p1-2m (2).mp4")
    assert (tmp_path / VIDEO).read_bytes() == b"0"
    assert (tmp_path / "Show-p1-2m (1).mp4").read_bytes() == b"1"


def test_a_free_name_is_still_used_as_it_is(tmp_path):
    svc, events = _service()
    svc._run_smtv_task(_task(tmp_path))  # type: ignore[arg-type]
    assert _saved(events) == str(tmp_path / VIDEO)
    assert os.listdir(tmp_path) == [VIDEO]


def _hook_publication(monkeypatch, folder, callback):
    """Run *callback* just before the finished file is moved onto a public name."""
    for name in ("replace", "rename", "link"):
        original = getattr(os, name)

        def hook(source, destination, *args, _original=original, **kwargs):
            if os.path.dirname(os.path.abspath(str(destination))) == str(folder) and not str(
                    destination).endswith(".part"):
                callback(destination)
            return _original(source, destination, *args, **kwargs)

        monkeypatch.setattr(os, name, hook)


def test_a_file_created_during_publication_is_kept(tmp_path, monkeypatch):
    """A competing writer takes the free name after it was checked and before the move."""
    taken: list[str] = []

    def competing_writer(destination):
        if not taken:
            taken.append(str(destination))
            with open(destination, "xb") as f:
                f.write(b"a completed file from another writer")

    _hook_publication(monkeypatch, tmp_path, competing_writer)
    svc, events = _service()
    svc._run_smtv_task(_task(tmp_path))  # type: ignore[arg-type]

    assert taken == [str(tmp_path / VIDEO)]
    assert (tmp_path / VIDEO).read_bytes() == b"a completed file from another writer"
    assert (tmp_path / "Show-p1-2m (1).mp4").read_bytes() == b"new video bytes"
    assert _saved(events) == str(tmp_path / "Show-p1-2m (1).mp4")
    assert not [n for n in os.listdir(tmp_path) if n.endswith(".part")]


@pytest.mark.parametrize("links_available", [True, False])
def test_publication_without_a_windows_rename_never_replaces(tmp_path, monkeypatch, links_available):
    """The POSIX routes: a hard link, or (no link support) a copy that creates only a new file."""
    monkeypatch.setattr(convert, "_IS_WINDOWS", False)
    if not links_available:
        def no_links(*args, **kwargs):
            raise OSError(errno.EOPNOTSUPP, "synthetic unsupported hard links")

        monkeypatch.setattr(os, "link", no_links)
    older = tmp_path / VIDEO
    older.write_bytes(b"the older download")
    svc, events = _service()
    svc._run_smtv_task(_task(tmp_path))  # type: ignore[arg-type]

    assert older.read_bytes() == b"the older download"
    assert (tmp_path / "Show-p1-2m (1).mp4").read_bytes() == b"new video bytes"
    assert not [n for n in os.listdir(tmp_path) if n.endswith(".part")]


def test_the_page_text_follows_the_name_the_media_was_saved_under(tmp_path):
    (tmp_path / VIDEO).write_bytes(b"the older download")
    svc, events = _service()
    svc._run_smtv_task(_task(tmp_path, transcript="Page text."))  # type: ignore[arg-type]
    assert (tmp_path / "Show-p1-2m (1).description.txt").read_text(encoding="utf-8") == "Page text.\n"


def test_a_refused_publication_cleans_up_and_reports(tmp_path, monkeypatch):
    """A name that cannot be written (here: every number is refused) leaves no .part behind."""
    def refuse(staged, target, *, ownership=None):
        raise PermissionError("synthetic permission failure")

    monkeypatch.setattr(convert, "_install_new_output", refuse)
    svc, events = _service()
    with pytest.raises(RuntimeError, match="could not finalise download"):
        svc._run_smtv_task(_task(tmp_path))  # type: ignore[arg-type]
    assert os.listdir(tmp_path) == []


def test_a_very_long_server_name_keeps_its_ending(tmp_path):
    svc, events = _service()
    task = _task(tmp_path)
    task.format_info["video"]["url"] = f"https://cdn.example/dl?file=2021/0520/{'a' * 227}.mp4"
    svc._run_smtv_with_fallback(task, 1, object())
    assert _saved(events).endswith("a.mp4")
