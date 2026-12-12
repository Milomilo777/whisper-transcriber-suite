"""A long encode must not replace someone else's completed video."""
from pathlib import Path

from app.services.subbed_video import subbed_output_path
from core import burn_subs


def test_changed_placeholder_survives_successful_burn(tmp_path, monkeypatch):
    video = tmp_path / "Talk.mp4"
    video.write_bytes(b"download")
    srt = tmp_path / "Talk.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
    monkeypatch.setattr(burn_subs, "_journal_dir", lambda: str(tmp_path / "journal"))
    monkeypatch.setattr(burn_subs, "probe_media", lambda _: burn_subs.MediaInfo(1, True, "aac"))
    monkeypatch.setattr(burn_subs, "bundled_binary", lambda name: name)
    monkeypatch.setattr(burn_subs, "_produced", set())
    monkeypatch.setattr(burn_subs, "_reserved", {})
    reserved = subbed_output_path(str(video))

    def encode(cmd, **kwargs):
        other = tmp_path / "other.mp4"
        other.write_bytes(b"other finished video")
        other.replace(reserved)
        Path(cmd[-1]).write_bytes(b"new encode")

    monkeypatch.setattr(burn_subs, "_run_ffmpeg", encode)
    result = burn_subs.burn(str(video), str(srt), reserved, placeholder=reserved)

    assert Path(reserved).read_bytes() == b"other finished video"
    assert Path(result).read_bytes() == b"new encode"
    assert not burn_subs.is_reserved(reserved)


def test_replaced_empty_reservation_is_not_released(tmp_path):
    path = burn_subs.reserve_output_path(str(tmp_path / "Talk-subbed.mp4"))
    other = tmp_path / "empty.mp4"
    other.touch()
    other.replace(path)
    burn_subs.release_reserved_path(path)
    assert Path(path).exists()
    assert not burn_subs.is_reserved(path)


def test_late_collision_during_burn_retry_and_salvage(tmp_path, monkeypatch):
    from core import convert

    video = tmp_path / "Talk.mp4"
    video.write_bytes(b"source")
    srt = tmp_path / "Talk.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nTalk\n", encoding="utf-8")
    monkeypatch.setattr(burn_subs, "_journal_dir", lambda: str(tmp_path / "journal"))
    monkeypatch.setattr(burn_subs, "probe_media", lambda _: burn_subs.MediaInfo(1, True, "aac"))
    monkeypatch.setattr(burn_subs, "bundled_binary", lambda name: name)
    monkeypatch.setattr(burn_subs, "_run_ffmpeg", lambda cmd, **kw: Path(cmd[-1]).write_bytes(b"new"))
    reserved = subbed_output_path(str(video))
    install = convert._install_new_output
    attempts = []

    def race(source, target):
        assert Path(source).read_bytes() == b"new"
        assert burn_subs.is_own_output(target)
        attempts.append(target)
        if len(attempts) == 1:
            raise PermissionError("busy")
        if len(attempts) in (2, 3):
            Path(target).write_bytes(b"other")
        return install(source, target)

    monkeypatch.setattr(convert, "_install_new_output", race)
    result = burn_subs.burn(str(video), str(srt), reserved, placeholder=reserved)
    assert attempts[:2] == [reserved, reserved]
    assert len(attempts) == 4
    assert all(Path(p).read_bytes() == b"other" for p in attempts[1:3])
    assert not any(burn_subs.is_reserved(p) for p in attempts)
    assert not any(burn_subs.is_own_output(p) for p in attempts[1:3])
    assert Path(result).read_bytes() == b"new"
    assert burn_subs.is_own_output(result)
    assert not list((tmp_path / "journal").iterdir())
