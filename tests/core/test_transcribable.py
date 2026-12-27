"""core.watcher.is_transcribable: what the Transcribe button and a multi-file drop accept.

A known media extension is accepted without running ffprobe; any other file is accepted
only when ffprobe finds an audio stream in it (formats the extension list does not name),
so a README picked by mistake is turned away instead of queued as a job that fails. When
ffprobe cannot answer, the file is accepted and that non-answer is remembered for that version.
"""
from __future__ import annotations

import subprocess

import pytest

from core import watcher


@pytest.fixture
def probes(monkeypatch):
    seen: list[str] = []
    answers: dict[str, bool | None] = {".amr": True, ".md": False, ".txt": False, ".bin": None}

    def fake_probe(path):
        seen.append(path)
        return answers[path[path.rfind("."):]]

    monkeypatch.setattr(watcher, "_ffprobe_has_audio", fake_probe)
    watcher._probe_cache.clear()
    yield seen
    watcher._probe_cache.clear()


def _touch(tmp_path, name, data=b"x"):
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def test_known_media_needs_no_probe(tmp_path, probes):
    assert watcher.is_transcribable(_touch(tmp_path, "talk.mp3"))
    assert probes == []


def test_a_text_file_is_refused(tmp_path, probes):
    path = _touch(tmp_path, "README.md", b"# notes\n")
    assert not watcher.is_transcribable(path)
    assert probes == [path]


def test_other_audio_formats_pass_the_probe(tmp_path, probes):
    assert watcher.is_transcribable(_touch(tmp_path, "call.amr"))


def test_a_missing_file_is_refused_without_a_probe(tmp_path, probes):
    assert not watcher.is_transcribable(str(tmp_path / "gone.amr"))
    assert probes == []


def test_the_answer_is_cached_until_the_file_changes(tmp_path, probes):
    path = _touch(tmp_path, "README.md", b"a")
    assert not watcher.is_transcribable(path)
    assert not watcher.is_transcribable(path), "the cached answer is the probe's answer"
    assert len(probes) == 1
    _touch(tmp_path, "README.md", b"longer now")
    watcher.is_transcribable(path)
    assert len(probes) == 2


def test_no_answer_is_cached_as_accepted_until_the_file_changes(tmp_path, probes):
    path = _touch(tmp_path, "locked.bin")
    assert watcher.is_transcribable(path)
    assert watcher.is_transcribable(path)
    assert probes == [path]
    _touch(tmp_path, "locked.bin", b"changed")
    assert watcher.is_transcribable(path)
    assert probes == [path, path]


@pytest.mark.parametrize("error", [
    FileNotFoundError("ffprobe"), subprocess.TimeoutExpired("ffprobe", 5.0),
])
def test_ffprobe_that_cannot_run_gives_no_answer(monkeypatch, tmp_path, error):
    def boom(*a, **k):
        raise error

    monkeypatch.setattr(watcher.subprocess, "run", boom)
    assert watcher._ffprobe_has_audio(_touch(tmp_path, "x.amr")) is None


@pytest.mark.parametrize("returncode, stdout, expected", [
    (0, b"audio\n", True), (0, b"", False), (1, b"audio\n", False),
])
def test_ffprobe_answers(monkeypatch, tmp_path, returncode, stdout, expected):
    monkeypatch.setattr(
        watcher.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a, returncode, stdout=stdout),
    )
    assert watcher._ffprobe_has_audio(_touch(tmp_path, "x.amr")) is expected


# --- media_duration: the recording length on the ready line ------------------


@pytest.fixture
def ffprobe_out(monkeypatch):
    """Fake ffprobe: ``out["stdout"]`` is what it prints; ``out["raise"]`` makes it fail."""
    out: dict = {"stdout": b"6372.48\n", "raise": None, "calls": 0}

    def fake_run(args, **_kw):
        out["calls"] += 1
        if out["raise"] is not None:
            raise out["raise"]
        return subprocess.CompletedProcess(args, 0, out["stdout"], b"")

    monkeypatch.setattr(watcher.subprocess, "run", fake_run)
    watcher._duration_cache.clear()
    yield out
    watcher._duration_cache.clear()


def test_the_length_is_read_once_per_file(tmp_path, ffprobe_out):
    path = _touch(tmp_path, "class.flac")
    assert watcher.cached_media_duration(path) is watcher.UNKNOWN_DURATION
    assert watcher.media_duration(path) == pytest.approx(6372.48)
    assert watcher.cached_media_duration(path) == pytest.approx(6372.48)
    watcher.media_duration(path)
    assert ffprobe_out["calls"] == 1


def test_no_length_in_the_container_is_none(tmp_path, ffprobe_out):
    ffprobe_out["stdout"] = b"N/A\n"
    path = _touch(tmp_path, "broken.mp4")
    assert watcher.media_duration(path) is None
    assert watcher.cached_media_duration(path) is None


def test_a_failed_ffprobe_is_remembered_so_the_ready_line_does_not_loop(tmp_path, ffprobe_out):
    ffprobe_out["raise"] = FileNotFoundError("no ffprobe")
    path = _touch(tmp_path, "talk.mp3")
    assert watcher.media_duration(path) is None
    assert watcher.cached_media_duration(path) is None
    watcher.media_duration(path)
    assert ffprobe_out["calls"] == 1


def test_a_missing_file_has_no_length(tmp_path, ffprobe_out):
    path = str(tmp_path / "gone.mp3")
    assert watcher.cached_media_duration(path) is None
    assert watcher.media_duration(path) is None
    assert ffprobe_out["calls"] == 0


def test_the_ready_line_shows_the_length(tmp_path):
    from app.widgets.tabs import clock_length, file_ready_state

    assert [clock_length(s) for s in (0, 7.4, 185, 6372.48)] == ["0:00", "0:07", "3:05", "1:46:12"]
    path = _touch(tmp_path, "class.flac", b"x" * 2048)
    assert file_ready_state(path, duration=6372.48) == ("file", "Ready: class.flac (1:46:12, 2.0 KB)")
    assert file_ready_state(path) == ("file", "Ready: class.flac (2.0 KB)")


def test_a_long_name_is_cut_in_the_middle_on_the_ready_line(tmp_path):
    """A long name pushed "Advanced settings..." out of the window (2026-10-21)."""
    from app.widgets.tabs import READY_NAME_MAX, elide_middle, file_ready_state

    long_name = ("Interview with the head of the regional teachers association about the new "
                 "school year (full recording, part 1 of 3).mp4")
    short = elide_middle(long_name)
    assert len(short) == READY_NAME_MAX and "…" in short and short.endswith("1 of 3).mp4")
    assert elide_middle("talk.mp3") == "talk.mp3"
    path = _touch(tmp_path, long_name, b"x" * 2048)
    kind, line = file_ready_state(path, duration=19)
    assert kind == "file" and line == f"Ready: {short} (0:19, 2.0 KB)"


def _replace_preserving_time(path):
    import os

    stamp = path.stat().st_mtime_ns
    other = path.with_suffix(".tmp")
    other.write_bytes(b"b")
    other.replace(path)
    os.utime(path, ns=(stamp, stamp))


def test_replaced_audio(tmp_path, probes, monkeypatch):
    path = tmp_path / "می‌روم.md"
    path.write_bytes(b"a")
    assert not watcher.is_transcribable(str(path))
    assert watcher.cached_transcribable(str(path)) is False
    _replace_preserving_time(path)
    monkeypatch.setattr(watcher, "_ffprobe_has_audio", lambda _: True)
    assert watcher.cached_transcribable(str(path)) is None
    assert watcher.is_transcribable(str(path))


def test_probe_file_identity(tmp_path, probes, monkeypatch):
    import stat
    from types import SimpleNamespace

    path = _touch(tmp_path, "ไทย.md")
    info = SimpleNamespace(st_mode=stat.S_IFREG, st_size=1, st_mtime_ns=1, st_dev=1, st_ino=1, st_ctime_ns=1)
    monkeypatch.setattr(watcher, "os", SimpleNamespace(stat=lambda _: info, path=watcher.os.path))
    for info.st_dev, info.st_ino, info.st_ctime_ns in [(1, 1, 1), (2, 1, 1), (2, 0, 1), (2, 0, 2)]:
        assert watcher.cached_transcribable(path) is None
        assert not watcher.is_transcribable(path)
        assert watcher.cached_transcribable(path) is False


def test_replaced_duration(tmp_path, ffprobe_out):
    path = tmp_path / "中文.wav"
    path.write_bytes(b"a")
    assert watcher.media_duration(str(path)) == 6372.48
    _replace_preserving_time(path)
    ffprobe_out["stdout"] = b"4"
    assert watcher.cached_media_duration(str(path)) is watcher.UNKNOWN_DURATION
    assert watcher.media_duration(str(path)) == 4
