"""Recover bitmap subtitle tracks with local libavcodec and local OCR."""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Any, Callable, Iterator, NamedTuple

from .embedded_subtitles import FORMATS, local_video_or_subtitle, probe
from .media_audio import repair_identity
from .paths import publish_new_file, save_suggestion, user_cache_dir
from .writers import ass, srt

_CODECS = {"hdmv_pgs_subtitle": "pgssub", "dvd_subtitle": "dvdsub", "dvb_subtitle": "dvbsub"}
_LANG = dict(en="eng", de="deu", ger="deu", fa="fas", per="fas", ar="ara", ja="jpn",
             zh="chi_sim", chi="chi_sim", zho="chi_sim", fr="fra", fre="fra", es="spa",
             it="ita", ko="kor", ru="rus", pt="por", nl="nld", dut="nld", pl="pol",
             tr="tur", th="tha", vi="vie", he="heb", hi="hin", uk="ukr", cs="ces", cze="ces",
             sv="swe", no="nor", da="dan", fi="fin", el="ell", gre="ell", hu="hun", ro="ron",
             rum="ron", bg="bul", hr="hrv", sl="slv", sk="slk", id="ind", bn="ben", ur="urd")

OCR_LANGUAGES = {value: key for key, value in _LANG.items() if len(key) == 2}
OCR_LANGUAGES.update(chi_sim="zh-Hans", chi_tra="zh-Hant")


class Track(NamedTuple):
    index: int
    language: str
    codec: str
    forced: bool


def tracks(streams: list[dict]) -> list[Track]:
    return [Track(s["index"], s.get("tags", {}).get("language", "")[:32], s["codec_name"],
                  bool(s.get("disposition", {}).get("forced"))) for s in streams
            if s.get("codec_type") == "subtitle" and s.get("codec_name") in _CODECS
            and not s.get("disposition", {}).get("attached_pic")]


def language(tag: str) -> str:
    code = tag.lower().replace("_", "-")
    if code in ("zh-tw", "zh-hant", "zh-hk", "chi-tra"):
        return "chi_tra"
    code = code.split("-")[0]
    return _LANG.get(code, code if code != "und" and re.fullmatch("[a-z]{3}", code) else "eng")


class MissingOCR(Exception):
    """No usable local executable or language data."""


class NoObjects(Exception):
    """No forced objects in the selected track."""


def command(args: list[str], stop: Event, data: bytes = b"", cwd: Path | None = None) -> str:
    if stop.is_set():
        raise InterruptedError
    env = dict(os.environ, OMP_THREAD_LIMIT="1")
    if "LD_LIBRARY_PATH_ORIG" in env:
        env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    try:
        with tempfile.TemporaryFile() as source:
            source.write(data)
            source.seek(0)
            with subprocess.Popen(args, stdin=source, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, env=env, cwd=cwd,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
                deadline = time.monotonic() + 30
                try:
                    while not stop.is_set():
                        try:
                            output, _ = proc.communicate(None, timeout=.25)
                            break
                        except subprocess.TimeoutExpired:
                            if time.monotonic() >= deadline:
                                raise
                    else:
                        raise InterruptedError
                finally:
                    if proc.poll() is None:
                        proc.kill()
    except InterruptedError:
        raise
    except OSError as exc:
        raise MissingOCR from exc
    if stop.is_set():
        raise InterruptedError
    if proc.returncode:
        raise MissingOCR
    return output.decode("utf8", "replace")


def installed(stop: Event) -> tuple[str, list[str]]:
    from .distribution import is_store_build
    if is_store_build():
        raise MissingOCR
    exe = shutil.which("tesseract") or next((str(p) for p in (
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Tesseract-OCR/tesseract.exe",
        Path("/opt/homebrew/bin/tesseract"), Path("/usr/local/bin/tesseract")
    ) if p.is_file()), None)
    if not exe:
        raise MissingOCR
    return exe, [name for name in command([exe, "--list-langs"], stop).splitlines()
                 if re.fullmatch("[a-z]{3}(_(sim|tra))?(_vert)?", name) and name != "osd"]


def words(tsv: str, lang: str) -> tuple[str, bool]:
    lines: dict[tuple[str, ...], list[str]] = {}
    doubtful = False
    for line in tsv.splitlines():
        fields = line.split("\t", 11)
        if fields[0] != "5" or len(fields) != 12 or not fields[11].strip():
            continue
        doubtful |= float(fields[10]) < 75
        lines.setdefault(tuple(fields[1:5]), []).append(fields[11].strip())
    sep = "" if lang.startswith(("chi_", "jpn")) else " "
    text = "\n".join(sep.join(parts) for parts in lines.values())
    if lang == "eng":
        # In sans serif subtitles an initial capital I often reads as a bar.
        text = re.sub(r"(?m)^\|(?= [a-z])", "I", text)
    return text or "?", doubtful or not text


@dataclass
class Result:
    source: Path
    identity: tuple[int, int, int]
    rows: list[dict]
    paths: list[Path] = field(default_factory=list)
    track: int = 0

    def check(self) -> None:
        if not local_video_or_subtitle(self.source) or repair_identity(self.source) != self.identity:
            raise ValueError

    def cache(self) -> Path:
        key = repr((str(self.source.absolute()), self.identity, self.track))
        folder = user_cache_dir() / "picture-subtitles" / hashlib.sha256(key.encode()).hexdigest()
        folder.mkdir(parents=True, exist_ok=True)
        return folder


def stage(target: Path, data: bytes) -> None:
    # Not a tempfile: those are readable by one account only, and this becomes a normal document.
    path = target.with_name(f".{os.urandom(8).hex()}.tmp")
    with path.open("xb") as f:
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            path.unlink(missing_ok=True)
            raise
    try:
        if path.read_bytes() != data:
            raise OSError
        publish_new_file(path, target)
    finally:
        path.unlink(missing_ok=True)


def recognize(folder: Path, exe: str, langs: list[str], lang: str, rows: list[dict], stop: Event,
              reader: Callable[[dict], tuple[str, bool]] | None = None) -> None:
    groups: dict[tuple[str, str], dict[Path, list[dict]]] = {}
    for row in rows:
        model = lang + "_vert" if row["vertical"] and lang + "_vert" in langs else lang
        psm = "5" if model.endswith("_vert") else "6" if row["multi"] else "7"
        engine = f"pp5-v2:{lang}:{row['vertical']}:" if reader else "v1:"
        key = hashlib.sha256((engine + model + psm).encode() + row["png"]).hexdigest()
        record = folder / (key + ".json")
        if record.is_file():
            try:
                text, doubtful = json.loads(record.read_bytes())
                if isinstance(text, str) and text.strip() and isinstance(doubtful, bool):
                    text.encode("utf-8")  # Reject unpaired surrogates before export.
                    row["text"] = text
                    row["doubtful"] |= doubtful
                    continue
            except (TypeError, ValueError, RecursionError):
                pass  # Leave damaged records alone and read the image again.
        groups.setdefault((model, psm), {}).setdefault(record, []).append(row)
    for (model, psm), group in groups.items():
        if reader:
            for record, copies in group.items():
                if stop.is_set():
                    raise InterruptedError
                text, doubtful = reader(copies[0])
                _remember(record, copies, text, doubtful)
            continue
        args = [exe, "stdin", "stdout", "-l", model, "--psm", psm, "-c", "tessedit_create_tsv=1"]
        with tempfile.TemporaryDirectory() as tmp:
            names = []
            for i, copies in enumerate(group.values()):
                names.append(f"{i}.png")
                (Path(tmp) / names[-1]).write_bytes(copies[0]["png"])
            tsv = command(args, stop, ("\n".join(names) + "\n").encode(), Path(tmp))
        pages = re.split(r"(?m)^1\t", tsv)[1:]
        if len(pages) != len(group):
            raise ValueError
        for i, ((record, copies), page) in enumerate(zip(group.items(), pages), 1):
            if not page.startswith(f"{i}\t"):
                raise ValueError
            text, doubtful = words(page.partition("\n")[2], model)
            if text == "?":
                png = copies[0]["png"]
                if copies[0]["vertical"]:
                    from PIL import Image
                    output = io.BytesIO()
                    with Image.open(io.BytesIO(png)) as image:
                        image.transpose(Image.Transpose.ROTATE_90).save(output, "PNG")
                    png = output.getvalue()
                args[6] = "13"
                text, _ = words(command(args, stop, png), model)
            _remember(record, copies, text, doubtful)


def _remember(record: Path, copies: list[dict], text: str, doubtful: bool) -> None:
    try:
        stage(record, json.dumps([text, doubtful]).encode())
    except FileExistsError:
        pass
    for row in copies:
        row["text"] = text
        row["doubtful"] |= doubtful


class Composition:
    """PGS metadata missing from PyAV's index-only bitmap plane."""

    def __init__(self) -> None:
        self.size = (0, 0)
        self.forced: list[bool] = []
        self.palettes: dict[int, list[int]] = {}
        self.palette_id = 0
        self.pending = False

    def feed(self, packet: bytes) -> None:
        pos = 0
        while pos < len(packet):
            kind = packet[pos]
            end = pos + 3 + int.from_bytes(packet[pos+1:pos+3], "big")
            if end > len(packet):
                raise ValueError
            body = packet[pos+3:end]
            pos = end
            if kind == 0x16:
                if self.pending or len(body) < 11:
                    raise ValueError
                self.pending = True
                self.size = int.from_bytes(body[:2], "big"), int.from_bytes(body[2:4], "big")
                if body[7] & 128:
                    self.palettes.clear()
                self.palette_id = body[9]
                self.forced = []
                offset = 11
                for _ in range(body[10]):
                    if offset + 8 > len(body):
                        raise ValueError
                    flags = body[offset + 3]
                    self.forced.append(bool(flags & 64))
                    offset += 16 if flags & 128 else 8
                if offset > len(body):
                    raise ValueError
            elif kind == 0x14:
                palette = self.palettes.setdefault(body[0], [255] * 256)
                for i in range(2, len(body), 5):
                    index, y, _, _, alpha = body[i:i+5]
                    # Keep dark opaque strokes distinct from transparency.
                    palette[index] = -alpha if y <= 16 and alpha else 255 - min(255, round((y - 16) * alpha / 219))


def pictures(rect: Any, palette: list[int] | None) -> Iterator[tuple[bytes, int, int, int, int, bool]]:
    """Split separated bands even in a single DVD rectangle."""
    from PIL import Image, ImageOps
    w, h = rect.width, rect.height
    if min(w, h) <= 0 or w*h > 4096*2160:
        raise ValueError
    image = Image.frombytes("L", (w, h), bytes(rect.planes[0]))
    if palette:
        ink = image.point([255 if v < 0 else v for v in palette])
        if not any(ink.histogram()[:223]):
            ink = image.point([255 + min(0, v) for v in palette])
    else:
        hist = image.histogram()
        bg = max(range(256), key=hist.__getitem__)
        colors = sorted((i for i in range(256) if i != bg and hist[i]), key=hist.__getitem__, reverse=True)
        fg = colors[1] if len(colors) > 1 and hist[colors[1]] > hist[colors[0]] / 4 else colors[0] if colors else bg
        ink = image.point(lambda i: 0 if i == fg else 255)
    mask = ImageOps.invert(ink).point([0]*33 + [255]*223)
    ys = [i for i, value in enumerate(mask.getprojection()[1]) if value]
    cuts = [(a+b)//2 for a, b in zip(ys, ys[1:]) if b-a > max(48, w//12)]
    for top, bottom in zip([0, *cuts], [*cuts, h]):
        l, t, r, b = 0, top, w, bottom
        box = mask.crop((0, top, w, bottom)).getbbox()
        if box and (cuts or w > 2*(box[2]-box[0]) or h > 2*(box[3]-box[1])):
            l, t, r, b = box[0], top+box[1], box[2], top+box[3]
        output = io.BytesIO()
        ImageOps.expand(ink.crop((l, t, r, b)), 12, 255).save(output, "PNG")
        multi = any(t+(b-t)*0.25 < a < z < t+(b-t)*0.75 and z-a > 3 for a, z in zip(ys, ys[1:]))
        yield output.getvalue(), rect.x+l, rect.y+t, r-l, b-t, multi



def dvd_forced(packet: bytes) -> bool:
    """Read the SPU display command independently of Matroska disposition."""
    pos = int.from_bytes(packet[2:4], "big") + 4
    while pos < len(packet):
        op = packet[pos]
        if op not in (3, 4, 5, 6):
            return op == 0
        pos += {3: 3, 4: 3, 5: 7, 6: 5}[op]
    return False


def _frames(path: Path, track: Track, stop: Event) -> Iterator[tuple]:
    import av
    pgs = Composition() if track.codec == "hdmv_pgs_subtitle" else None
    with av.open(str(path.absolute()), format=FORMATS[path.suffix.lower()],
                 options={"protocol_whitelist": "file"}) as media:
        stream: Any = media.streams[track.index]
        if stream.name != _CODECS[track.codec]:
            raise ValueError
        video = media.streams.video[0]
        canvas = video.width, video.height
        extra = stream.codec_context.extradata or b""
        if match := re.search(rb"size:\s*(\d+)x(\d+)", extra):
            canvas = int(match[1]), int(match[2])
        elif stream.name == "dvbsub":
            # Without a display definition the positions count on 720 x 576 (ETSI EN 300 743),
            # also when a channel sends a narrower picture.
            canvas = max(canvas[0], 720), max(canvas[1], 576)
        duration = (media.duration or 0) / 1e6
        base = (media.start_time or 0) / 1e6
        for packet in media.demux(stream):
            if stop.is_set():
                raise InterruptedError
            if not packet.size:
                continue
            if pgs:
                pgs.feed(bytes(packet))
            frame = stream.codec_context.decode2(packet)
            if frame is None:
                continue
            if pgs:
                if not pgs.pending or len(pgs.forced) != len(frame):
                    raise ValueError
                pgs.pending = False
                canvas = pgs.size
            start = frame.pts / 1e6 - base + frame.start_display_time / 1000
            end = frame.pts / 1e6 - base + frame.end_display_time / 1000
            if frame.end_display_time in (0, 0xffffffff):
                end = start + float(packet.duration * packet.time_base) if packet.duration else 0
            for i, rect in enumerate(frame):
                forced = (track.forced or bool(pgs and pgs.forced[i])
                          or stream.name == "dvdsub" and dvd_forced(bytes(packet)))
                palette = pgs.palettes[pgs.palette_id] if pgs else None
                yield start, end, duration, canvas, forced, pictures(rect, palette)
            if not len(frame):
                yield start, 0, duration, canvas, False, None
        if pgs and pgs.pending:
            raise ValueError


def extract(path: Path, identity: tuple[int, int, int], track: Track, stop: Event,
            progress: Callable[[int, float], None], forced_only: bool = False, lang: str = "") -> Result:
    result = Result(path, identity, [], track=track.index)
    result.check()
    if track not in tracks(probe(path, stop, 10)["streams"]):
        raise ValueError
    lang = lang or language(track.language)
    try:
        exe, langs = installed(stop)
    except (MissingOCR, subprocess.TimeoutExpired):
        exe, langs = "", []

    def load_reader():
        from .picture_reader import Reader, verified
        if stop.is_set():
            raise InterruptedError
        data = verified(lang)
        if not data:
            raise MissingOCR
        return Reader(data, lang, stop)

    reader = None if lang in langs else load_reader()

    def read_batch() -> None:
        nonlocal reader
        if lang in langs and reader is None:
            try:
                recognize(folder, exe, langs, lang, batch, stop)
                return
            except (MissingOCR, subprocess.TimeoutExpired, ValueError):
                # A listed language may fail to load or produce malformed TSV.
                reader = load_reader()
        assert reader is not None
        recognize(folder, "", [], lang, batch, stop, reader)

    folder = result.cache()
    active: list[dict] = []
    batch: list[dict] = []
    pixels = total_bytes = 0
    duration = 0
    for start, end, duration, (width, height), forced, objects in _frames(path, track, stop):
        if active and start != active[0]["start"]:
            for row in active:
                row["end"] = min(start, row["end"] or start)
            active.clear()
        if objects is None or forced_only and not forced:
            continue
        for png, x, y, w, h, multi in objects:
            if stop.is_set():
                raise InterruptedError
            total_bytes += len(png)
            if total_bytes > 128 * 1024**2 or len(result.rows) >= 100_000:
                raise ValueError
            vertical = h > 1.6*w and lang.startswith(("chi_", "jpn"))
            if batch and (len(batch) >= 24 or pixels + w*h > 9_000_000):
                read_batch()
                progress(len(result.rows), start / duration if duration else 0)
                batch.clear()
                pixels = 0
            pixels += w*h
            doubtful = False
            for other in active:
                if (x < other["x"] + other["w"] and other["x"] < x+w and
                        y < other["y"] + other["h"] and other["y"] < y+h):
                    doubtful = other["doubtful"] = True
            row = dict(start=start, end=end, width=width, height=height, x=x, y=y, w=w, h=h,
                       multi=multi, doubtful=doubtful, forced=forced, png=png, vertical=vertical)
            active.append(row)
            result.rows.append(row)
            batch.append(row)
    read_batch()
    if not result.rows:
        raise NoObjects
    # A fade or a repeated page sends the same line again without a gap. Keep it as one cue.
    kept: list[dict] = []
    for row in result.rows:
        before = next((r for r in reversed(kept[-4:]) if r["end"] == row["start"]
                       and all(r[k] == row[k] for k in ("text", "x", "y", "forced"))), None)
        if before:
            before.update(end=row["end"], doubtful=before["doubtful"] and row["doubtful"])
        else:
            kept.append(row)
    result.rows[:] = kept
    # Repair decoded clocks only. User edits still have to pass publish unchanged.
    for row in result.rows:
        if not 0 <= row["start"] < math.inf:
            row.update(start=0., doubtful=True)
        if not row["start"] < row["end"] < math.inf:
            end = row["start"] + 2.
            if duration > row["start"]:
                end = min(duration, end)
            row.update(end=end, doubtful=True)
    if stop.is_set():
        raise InterruptedError
    result.paths = publish(result, result.rows, stop)
    return result


def publish(result: Result, rows: list[dict], stop: Event | None = None) -> list[Path]:
    """Verify a revision, then finish any missing part of an interrupted save."""
    result.check()
    positioned = False
    if not rows or len(rows) != len(result.rows):
        raise ValueError
    for row, original in zip(rows, result.rows):
        if (any(row[k] != original[k] for k in ("start", "end", "width", "height", "w", "h", "png"))
                or not 0 <= row["start"] < row["end"] or not row["text"].strip()
                or not 0 <= row["x"] <= row["width"] - row["w"]
                or not 0 <= row["y"] <= row["height"] - row["h"]):
            raise ValueError
        positioned |= (row["y"] + row["h"]/2 < row["height"] * .8
                       or abs(row["x"] + row["w"]/2 - row["width"]/2) > row["width"] * .05
                       or row["x"] != original["x"] or row["y"] != original["y"])
    parts = {".srt": srt.write(rows).encode()}
    if positioned:
        parts[".ass"] = ass.write_positioned(rows).encode()
    cache = result.cache()
    digest = hashlib.sha256(b"\0".join(parts.values())).hexdigest()
    for i in range(10000):
        suffix = f" ({i})" if i else ""
        paths = [result.source.with_name(save_suggestion(result.source.stem, suffix + ext)) for ext in parts]
        intent = cache / f"{digest}-{i}.save"
        if not intent.exists():
            if any(os.path.lexists(p) for p in paths):
                continue
            try:
                stage(intent, digest.encode())
            except FileExistsError:
                pass
        if intent.read_bytes() != digest.encode():
            continue
        for path, data in zip(paths, parts.values()):
            if os.path.lexists(path) and (not local_video_or_subtitle(path)
                    or path.stat().st_size != len(data) or path.read_bytes() != data):
                break
        else:
            for path, data in zip(paths, parts.values()):
                result.check()
                if stop and stop.is_set():
                    raise InterruptedError
                if not os.path.lexists(path):
                    try:
                        stage(path, data)
                    except FileExistsError:
                        pass
                if not local_video_or_subtitle(path) or path.read_bytes() != data:
                    raise OSError
            result.check()
            return paths
    raise FileExistsError
