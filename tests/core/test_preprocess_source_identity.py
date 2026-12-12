"""A cache hit must never substitute a different recording before ASR."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
from types import SimpleNamespace
import wave

import pytest

from core import denoise, separator


def _record(path, sample, mtime_ns):
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(sample * 16000)
    os.utime(path, ns=(mtime_ns, mtime_ns))


@pytest.mark.parametrize("kind", ["denoise", "demucs"])
def test_a_parallel_cache_hit_is_not_a_source_replacement(tmp_path, monkeypatch, kind):
    from core.paths import audio_input_guard

    process = _processor(monkeypatch, tmp_path, kind)
    source = tmp_path / "lecture.wav"
    _record(source, b"\x10\x00", 1_700_000_000_100_000_000)
    cached = Path(process(str(source)))
    assert cached != source
    os.utime(cached, (1_700_000_000, 1_700_000_000))
    check = audio_input_guard(str(cached), require_stamp=True)
    assert Path(process(str(source))) == cached
    assert cached.stat().st_mtime != 1_700_000_000
    check()
    replacement = tmp_path / "other.wav"
    _record(replacement, b"\x20\x00", 1_700_000_002_100_000_000)
    replacement.replace(cached)
    with pytest.raises(OSError):
        check()


def _processor(monkeypatch, tmp_path, kind):
    # Replace the expensive audio operations with a lossless copy. Both
    # cache lookups and publication use the production paths.
    module = denoise if kind == "denoise" else separator
    monkeypatch.setattr(module, "cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(module, "is_available", lambda: True)
    monkeypatch.setattr(module, "_cache_budget_mb", lambda: 10)
    if kind == "demucs":
        def render(source, directory, **kwargs):
            shutil.copyfile(source, directory / "vocals.wav")

        monkeypatch.setattr(separator, "_run_demucs_cli", render)
        return separator.separate_vocals

    stats = denoise.AudioStats(rms_level=-20, rms_peak=-10, noise_floor=-40, entropy=0.5)
    profile = denoise.NoiseProfile(stats, stats, snr_db=12.0, windows=1, window=(0, 0))
    monkeypatch.setattr(denoise, "analyze", lambda *a, **kw: profile)
    monkeypatch.setattr(denoise, "verdict", lambda *a: (True, "ok"))
    monkeypatch.setattr(denoise, "_apply_chain",
                        lambda src, dst, chain, **kw: bool(shutil.copyfile(src, dst)))
    return lambda path: denoise.denoise_audio(path, level="strong")


@pytest.mark.parametrize("kind", ["denoise", "demucs"])
@pytest.mark.parametrize("already_cached", [True, False])
def test_reject_a_truncated_wave_even_above_the_size_threshold(tmp_path, monkeypatch, kind, already_cached):
    process = _processor(monkeypatch, tmp_path, kind)
    source = tmp_path / "lecture.wav"
    _record(source, b"\x10\x00", 1_700_000_000_100_000_000)
    if already_cached:
        cached = Path(process(str(source)))
        assert cached != source
        cached.write_bytes(cached.read_bytes()[:4096])
        assert Path(process(str(source))).read_bytes() == source.read_bytes()
        assert cached.read_bytes() == source.read_bytes()
    else:
        def truncate(src, dst):
            Path(dst).write_bytes(Path(src).read_bytes()[:4096])
            return dst

        monkeypatch.setattr(shutil, "copyfile", truncate)
        assert Path(process(str(source))) == source
        assert not list((tmp_path / "cache").rglob("*.wav"))


@pytest.mark.parametrize("kind", ["denoise", "demucs"])
def test_render_cannot_publish_a_replacement_under_the_old_key(tmp_path, monkeypatch, kind):
    process = _processor(monkeypatch, tmp_path, kind)
    source = tmp_path / "lecture.wav"
    _record(source, b"\x10\x00", 1_700_000_000_100_000_000)
    copy = shutil.copyfile
    calls = []

    def render(src, dst):
        calls.append(src)
        _record(source, b"\x20\x00", 1_700_000_002_100_000_000)
        return copy(src, dst)

    monkeypatch.setattr(shutil, "copyfile", render)
    assert Path(process(str(source))) == source
    assert calls
    assert not list((tmp_path / "cache").rglob("*.wav"))
    assert not list((tmp_path / "cache").rglob("*.part"))


@pytest.mark.parametrize("kind, change", [
    ("denoise", "distinct_names"),
    ("denoise", "replaced"),
    ("demucs", "replaced"),
    ("demucs", "distinct_names"),
    ("denoise", "same_time"),
    ("demucs", "same_time"),
    ("denoise", "in_place"),
    ("demucs", "in_place"),
    ("denoise", "no_id"),
    ("demucs", "no_id"),
    ("denoise", "stat_failure"),
    ("demucs", "stat_failure"),
])
def test_cache_never_returns_another_recording(tmp_path, monkeypatch, kind, change):
    process = _processor(monkeypatch, tmp_path, kind)
    first = tmp_path / "caf\u00e9.wav"
    stamp = 1_700_000_000_100_000_000
    _record(first, b"\x10\x00", stamp)
    if change in ("no_id", "stat_failure"):
        stat = os.stat

        def without_id(path, *args, **kw):
            result = stat(path, *args, **kw)
            if path == str(first):
                if change == "stat_failure":
                    raise OSError("metadata unavailable")
                return SimpleNamespace(st_ino=0, st_dev=result.st_dev, st_mode=result.st_mode, st_size=result.st_size,
                                       st_mtime_ns=result.st_mtime_ns, st_ctime_ns=result.st_ctime_ns)
            return result

        monkeypatch.setattr(os, "stat", without_id)
    old = Path(process(str(first)))
    assert old != first and old.read_bytes() == first.read_bytes()

    if change == "distinct_names":
        current = tmp_path / "cafe\u0301.wav"
        if current.exists():
            pytest.skip("This filesystem aliases the two spellings")
        _record(current, b"\x20\x00", stamp)
        assert not first.samefile(current)
    elif change in ("in_place", "no_id", "stat_failure"):
        current = first
        _record(current, b"\x20\x00", stamp if change == "no_id" else stamp + 800_000_000)
    else:
        current = first
        replacement = tmp_path / "replacement.wav"
        _record(replacement, b"\x20\x00", stamp if change == "same_time" else stamp + 800_000_000)
        replacement.replace(current)

    result = Path(process(str(current)))
    with wave.open(str(result), "rb") as audio:
        assert audio.readframes(1) == b"\x20\x00"
