"""burn() must drop the source's embedded subtitle streams from the output.

The ``subtitles`` filter burns the SRT into the PICTURE; the source's own
soft-subtitle streams are unrelated. Without ``-sn``, ffmpeg's automatic
stream selection still picks the first subtitle stream and muxes it into
the output — and for the .mp4 the Save dialog suggests that fails the
whole burn with "Could not find tag for codec <subs codec>, codec not
currently supported in container" (ffmpeg trac ticket #2260), because
MP4 cannot carry the source's SubRip/ASS/PGS track. The same stderr also
tripwires burn()'s AAC retry (a container-rejection heuristic), which
re-encodes the audio for nothing and fails the same way.

Sources with embedded subtitles are the norm for downloaded .mkv/.mp4,
so the burn command must always pass ``-sn``: the burned video carries
the subtitle, and soft subs would render ON TOP of it (double subtitles)
in players that honour them.
"""
from __future__ import annotations

import os
import subprocess

import pytest

from core import burn_subs


def _make_files(tmp_path, srt_name="subs.srt"):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftyp")  # not a real mp4; existence is all burn() checks
    srt = tmp_path / srt_name
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8")
    out = tmp_path / "out.mp4"
    return str(video), str(srt), str(out)


def _capture_cmds(monkeypatch):
    """Record every ffmpeg command burn() builds (copy + any AAC retry)."""
    captured: list[list[str]] = []

    def fake_run(cmd, **kwargs):  # noqa: ARG001
        captured.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(burn_subs, "bundled_binary", lambda name: "ffmpeg")
    monkeypatch.setattr(burn_subs, "_run_ffmpeg", fake_run)
    return captured


def test_burn_drops_embedded_subtitle_streams(tmp_path, monkeypatch):
    video, srt, out = _make_files(tmp_path)
    captured = _capture_cmds(monkeypatch)

    burn_subs.burn(video, srt, out)

    assert len(captured) == 1
    cmd = captured[0]
    assert "-sn" in cmd, f"burn command lacks -sn; a source subtitle stream is auto-muxed: {cmd}"
    # Ours sits with our other standard options, before the encode target,
    # so caller extra_args (later) keep the ability to override options
    # that accept values.
    assert cmd.index("-sn") > cmd.index("-vf")
    assert cmd.index("-sn") < len(cmd) - 1


def test_aac_retry_also_drops_embedded_subtitle_streams(tmp_path, monkeypatch):
    """The codec-retry path builds a second command; it needs -sn too."""
    video, srt, out = _make_files(tmp_path)
    captured = _capture_cmds(monkeypatch)

    calls = {"n": 0}

    def flaky_then_ok(cmd, **kwargs):  # noqa: ARG001
        calls["n"] += 1
        captured.append(list(cmd))
        if calls["n"] == 1:
            raise subprocess.CalledProcessError(
                1, cmd, b"",
                b"[mp4 @ 0x0] Could not find tag for codec opus in stream #1, "
                b"codec not currently supported in container\n",
            )
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(burn_subs, "_run_ffmpeg", flaky_then_ok)
    burn_subs.burn(video, srt, out, extra_args=["-b:a", "160k"])

    assert calls["n"] == 2
    for cmd in captured:
        assert "-sn" in cmd


def test_caller_extra_args_still_come_after_standard_flags(tmp_path, monkeypatch):
    video, srt, out = _make_files(tmp_path)
    captured = _capture_cmds(monkeypatch)

    burn_subs.burn(video, srt, out, extra_args=["-b:a", "160k"])

    cmd = captured[0]
    # extra_args are appended right before the temp output target.
    assert cmd[-3] == "-b:a" and cmd[-2] == "160k"
    assert cmd[-1] != str(out)  # encode target stays the temp sibling
    assert os.path.dirname(cmd[-1]) == os.path.dirname(str(out))


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-q"])
