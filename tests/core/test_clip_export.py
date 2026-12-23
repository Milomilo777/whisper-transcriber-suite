"""One part of a recording as a new MP3 or MP4: right place, right track, nothing left behind."""
from __future__ import annotations

import array
import subprocess
import threading
import time
from pathlib import Path

import pytest

from core import burn_subs, clip_export
from core._proc import new_session_kwargs
from core.paths import bundled_binary

FFMPEG = bundled_binary("ffmpeg")


def _ffmpeg(*args) -> bytes:
    return subprocess.run([FFMPEG, "-v", "error", "-y", *args], check=True, stdin=subprocess.DEVNULL,
                          capture_output=True, **new_session_kwargs()).stdout


try:
    _ffmpeg("-version")
except (OSError, subprocess.SubprocessError):  # pragma: no cover - a source checkout without ffmpeg
    pytest.skip("ffmpeg is not available", allow_module_level=True)


def _beep(start: float, end: float, length: int = 60) -> tuple[str, ...]:
    return ("-f", "lavfi", "-i",
            f"aevalsrc='if(between(t,{start},{end}),0.5*sin(2*PI*880*t),0.001*random(0))':s=16000:d={length}")


@pytest.fixture(scope="module")
def media(tmp_path_factory) -> Path:
    """Beep at 41.3-43.0 s; the video's second audio track beeps at 20-21 s instead."""
    folder = tmp_path_factory.mktemp("گفتگو [1] 100%d")
    _ffmpeg(*_beep(41.3, 43.0), "-q:a", "9", str(folder / "vbr.mp3"))
    _ffmpeg("-f", "lavfi", "-i", "testsrc=s=161x91:r=10:d=60", *_beep(41.3, 43.0), *_beep(20, 21),
            "-map", "0", "-map", "1", "-map", "2", "-c:v", "libvpx", "-g", "300", "-c:a", "libopus",
            str(folder / "فیلم.webm"))
    return folder


def _heard(path: str) -> tuple[float, float, float]:
    """(first loud second, last loud second, length) of a file."""
    pcm = array.array("h", _ffmpeg("-i", path, "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"))
    loud = [i for i, value in enumerate(pcm) if abs(value) > 3000]
    return (loud[0] / 8000, loud[-1] / 8000, len(pcm) / 8000) if loud else (-1, -1, len(pcm) / 8000)


def _files(folder: Path) -> set[str]:
    return {p.name for p in folder.iterdir()}


@pytest.mark.parametrize("source, name, track, part", [
    ("vbr.mp3", "clip.mp3", None, (41.3, 43.0)),
    ("فیلم.webm", "برش.mp4", None, (41.3, 43.0)),
    ("فیلم.webm", "second.mp4", 1, (20.0, 21.0)),
    ("فیلم.webm", "second.mp3", 1, (20.0, 21.0)),
])
def test_the_clip_holds_the_lines(media, tmp_path, source, name, track, part):
    seen: list[float] = []
    out = clip_export.export_clip(str(media / source), str(tmp_path / name), *part,
                                  audio_track=track, progress_cb=seen.append)
    assert out == str(tmp_path / name) and _files(tmp_path) == {name}
    first, last, length = _heard(out)
    wanted = part[1] - part[0]
    # No more than 0.2 s before or after the lines, and none of the speech is missing.
    assert 0 <= first <= 0.2 and abs(last - first - wanted) < 0.05
    assert wanted <= length <= wanted + 0.4
    assert seen[-1] == 100 and burn_subs.probe_media(out).has_video == name.endswith(".mp4")
    assert burn_subs.is_own_output(out)  # the watched folder leaves it alone


def test_the_start_of_the_recording_has_no_margin_before_it(media, tmp_path):
    out = clip_export.export_clip(str(media / "vbr.mp3"), str(tmp_path / "a.mp3"), 0.0, 1.0)
    assert 1.0 <= _heard(out)[2] <= 1.2


def test_a_file_is_never_replaced(media, tmp_path):
    (tmp_path / "clip.mp3").write_bytes(b"mine")
    first = clip_export.export_clip(str(media / "vbr.mp3"), str(tmp_path / "clip.mp3"), 1, 2)
    second = clip_export.export_clip(str(media / "vbr.mp3"), str(tmp_path / "clip.mp3"), 1, 2)
    assert [Path(p).name for p in (first, second)] == ["clip (2).mp3", "clip (3).mp3"]
    assert (tmp_path / "clip.mp3").read_bytes() == b"mine" and len(_files(tmp_path)) == 3


def test_the_source_name_gives_a_new_file(media):
    source = media / "vbr.mp3"
    before = source.read_bytes()
    out = Path(clip_export.export_clip(str(source), str(source), 1, 2))
    assert out.name == "vbr (2).mp3" and source.read_bytes() == before
    out.unlink()


@pytest.mark.parametrize("start, end, track, error", [
    (500.0, 501.0, None, RuntimeError),  # after the end
    (1.0, 2.0, 7, RuntimeError),  # no such track
    (2.0, 2.0, None, ValueError),
    (float("nan"), 2.0, None, ValueError),
])
def test_a_failure_leaves_nothing(media, tmp_path, start, end, track, error):
    with pytest.raises(error):
        clip_export.export_clip(str(media / "vbr.mp3"), str(tmp_path / "c.mp3"), start, end, audio_track=track)
    assert _files(tmp_path) == set() and not burn_subs.has_active_burns()


def test_a_missing_source_or_another_format_is_refused(media, tmp_path):
    with pytest.raises(FileNotFoundError):
        clip_export.export_clip(str(tmp_path / "gone.mp3"), str(tmp_path / "c.mp3"), 1, 2)
    with pytest.raises(ValueError):
        clip_export.export_clip(str(media / "vbr.mp3"), str(tmp_path / "c.wav"), 1, 2)


@pytest.mark.parametrize("how", ["before", "flag", "app exit"])
def test_a_cancel_leaves_nothing(media, tmp_path, monkeypatch, how):
    # -re reads at normal speed, so the job is still running when the cancel comes.
    real = clip_export.clip_command
    monkeypatch.setattr(clip_export, "clip_command",
                        lambda *a: [real(*a)[0], "-re", *real(*a)[1:]])
    cancel = threading.Event()
    if how == "before":
        cancel.set()
    result: list[BaseException | str] = []

    def run():
        try:
            result.append(clip_export.export_clip(
                str(media / "فیلم.webm"), str(tmp_path / "c.mp4"), 1, 50, cancel_check=cancel.is_set))
        except BaseException as exc:  # noqa: BLE001
            result.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    try:
        if how != "before":
            deadline = time.monotonic() + 20
            while not any(entry.proc for entry in burn_subs._active) and time.monotonic() < deadline:
                time.sleep(0.05)
            assert burn_subs.has_active_burns()
            if how == "flag":
                cancel.set()
            else:
                burn_subs.abandon_active_burns()
        worker.join(20)
    finally:
        burn_subs._closing.clear()
        cancel.set()
    assert isinstance(result[0], clip_export.ClipCancelled)
    assert _files(tmp_path) == set() and not burn_subs._active


def test_only_a_video_offers_mp4(media):
    assert clip_export.formats_for(str(media / "فیلم.webm")) == ("mp4", "mp3")
    assert clip_export.formats_for(str(media / "vbr.mp3")) == ("mp3",)
