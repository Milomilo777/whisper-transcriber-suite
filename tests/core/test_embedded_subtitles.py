import threading

import pytest

from core import embedded_subtitles as sub


def test_filter():
    rows = [dict(index=i, codec_name=c, codec_type="subtitle", disposition=d)
            for i, (c, d) in enumerate([("ass", {"forced": 1}), ("hdmv_pgs_subtitle", {}),
                                        ("subrip", {}), ("ssa", {"attached_pic": 1})])]
    assert sub.tracks(rows) == [(2, "", "subrip")]


def test_changed_or_cancelled(tmp_path):
    path = tmp_path / "می‌روم.mkv"
    path.write_bytes(b"test")
    stop = threading.Event()
    with pytest.raises(ValueError):
        sub.save(path, (0, 0, 0), (1, "", "ass"), stop)
    stop.set()
    with pytest.raises(InterruptedError):
        sub.run("ffmpeg", [], 1, stop)
    assert not path.with_suffix(".srt").exists()


@pytest.mark.parametrize("corruption", ["timeout", "cancel", "replace", "partial", "ok"])
def test_extract(tmp_path, monkeypatch, corruption):
    path = tmp_path / "می‌روم.mp4"
    path.write_bytes(b"source")
    path.with_suffix(".srt").write_bytes(b"original")
    stop = threading.Event()
    track = sub.Track(3, "fas", "mov_text")
    monkeypatch.setattr(sub, "probe", lambda *_: {"streams": [
        dict(index=3, tags={"language": "fas"}, codec_type="subtitle", codec_name="mov_text")]})

    def run(tool, args, timeout, event):
        from pathlib import Path
        assert args[args.index("-map") + 1] == "0:3"
        assert args[args.index("-protocol_whitelist") + 1] == "file"
        if corruption == "timeout":
            raise TimeoutError
        if corruption == "cancel":
            event.set()
        if corruption == "replace":
            path.write_bytes(b"replacement")
        tail = "\n2\nbroken --> broken\nB" if corruption == "partial" else ""
        Path(args[-1]).write_text("1\n00:00:01,234 --> 00:00:02,000\nمی‌روم\n" + tail, encoding="utf8")

    monkeypatch.setattr(sub, "run", run)
    identity = sub.repair_identity(path)
    if corruption == "ok":
        saved = sub.save(path, identity, track, stop)
        assert sub.convert.parse_to_segments(saved)[0]["text"] == "می‌روم"
    else:
        with pytest.raises((ValueError, OSError)):
            sub.save(path, identity, track, stop)
        assert len(list(tmp_path.glob("*.srt"))) == 1
    assert path.with_suffix(".srt").read_bytes() == b"original"


@pytest.mark.parametrize("mount, local", [(43, True), (35, True), (36, False), (99, False)])
def test_linux_btrfs_subvolume_and_nested_network_mount(tmp_path, monkeypatch, mount, local):
    import io
    from types import SimpleNamespace

    path = tmp_path / "clip.mkv"
    path.write_bytes(b"video")
    info = path.stat()
    # The Btrfs subvolume has a different st_dev from the enclosing mount.
    # Recorded root row plus the two nested mounts.
    mounts = (b"43 1 8:2 / / rw,relatime shared:1 - ext4 /dev/sda2 rw\n"
              b"35 43 0:29 /@home /home rw,relatime - btrfs /dev/sda2 rw,subvol=/@home\n"
              b"36 35 0:42 / /home/shared\\040files rw - nfs4 host:/share rw\n")
    files = {"/proc/self/mountinfo": mounts, "/proc/self/fdinfo/7": f"mnt_id:\t{mount}\n".encode()}
    monkeypatch.setattr(sub, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(sub, "os", SimpleNamespace(
        name="posix", major=lambda _: 0, minor=lambda _: 51, O_PATH=1, O_NOFOLLOW=2,
        open=lambda *args: 7, close=lambda fd: None, fstat=lambda fd: info, path=sub.os.path))
    monkeypatch.setattr(sub, "open", lambda name, mode: io.BytesIO(files[name]), raising=False)
    assert sub.local_video_or_subtitle(path) is local
