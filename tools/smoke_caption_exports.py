"""Exercise both installed subtitle exporters in an isolated interpreter."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from threading import Event


def check(soft, hard, before, after, outside, inside):
    if ([s["codec_type"] for s in soft] != ["video", "audio", "subtitle"]
            or soft[-1]["codec_name"] != "mov_text"
            or [s["codec_type"] for s in hard] != ["video", "audio"]):
        raise ValueError("Unexpected caption streams")
    if not before or before != after:
        raise ValueError("Video packets changed")
    bright = sum(b - a > 40 for a, b in zip(outside, inside))
    if len(outside) != len(inside) or not 40 <= bright < len(inside) // 4:
        raise ValueError("No visible subtitles")


def exercise(root: Path, folder: Path) -> None:
    sys.path[:0] = [str(root), str(root / "Lib" / "site-packages")]
    from core import burn_subs, embedded_subtitles as sub, paths, soft_subs

    if not all(Path(m.__file__).resolve().is_relative_to(root)
               for m in (burn_subs, sub, paths, soft_subs)):
        raise ValueError("Foreign module")
    for name in ("ffprobe", "ffmpeg"):
        exe = root / "bin" / (name + ".exe")
        if not exe.is_file() or Path(paths.bundled_binary(name)).resolve() != exe:
            raise ValueError("Foreign executable")

    stop = Event()
    video = folder / "source.mp4"
    srt = folder / "text.srt"
    srt.write_bytes(b"1\n00:00:01,000 --> 00:00:02,000\nCaption test\n")
    sub.run("ffmpeg", ["-nostdin", "-f", "lavfi", "-i", "color=black:s=640x360:r=24",
                       "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "3",
                       "-c:v", "libx264", "-threads", "2", "-c:a", "aac", str(video)], 30, stop)
    soft = Path(soft_subs.save(video, srt, folder / "soft.mp4", srt.read_bytes()))
    hard = Path(burn_subs.burn(str(video), str(srt), str(folder / "hard.mp4"), timeout=60))

    def streams(path):
        info = sub.probe(path, stop, 15)
        if not float(info["format"]["duration"]) >= 2.5:
            raise ValueError("Short video")
        return info["streams"]

    def hashes(path):
        return sub.run("ffprobe", ["-select_streams", "v:0", "-show_packets", "-show_data_hash",
                                   "sha256", "-show_entries", "packet=data_hash", "-of", "csv=p=0",
                                   str(path)], 15, stop)

    def frame(at):
        return sub.run("ffmpeg", ["-ss", at, "-i", str(hard), "-frames:v", "1", "-pix_fmt", "gray",
                                  "-f", "rawvideo", "-"], 15, stop)

    check(streams(soft), streams(hard), hashes(video), hashes(soft), frame("0.5"), frame("1.5"))
    if sub.read_track(soft, 2, stop) != [{"start": 1, "end": 2, "text": "Caption test"}]:
        raise ValueError("Wrong subtitle")


def main(root: Path) -> int:
    if not Path(sys.executable).resolve().is_relative_to(root):
        return 1
    try:
        with tempfile.TemporaryDirectory(prefix="Caption 測試 ") as tmp:
            folder = Path(tmp)
            os.environ.update(PATH=str(root / "bin"), WTS_PROFILE_DIR=tmp, WHISPER_TELEMETRY_URL="")
            (folder / "config").mkdir()
            (folder / "config" / "config.json").write_text('{"telemetry_opt_in":false,"update_check_enabled":false}')
            exercise(root, folder)
    except Exception as exc:
        print("Caption export failed:", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]).resolve()))
