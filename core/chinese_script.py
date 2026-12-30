"""Review Chinese spelling on physical lines, without serializing subtitle cues."""
from __future__ import annotations

import codecs
import hashlib
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Event

from . import convert
from .paths import name_excess, resource_base, shorten_stem, windows_io_path

_DIGEST = "292a4471f6b77668f268be4a126445691bcb14155729cd7788600d6ce42be54c"
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_LITERAL = re.compile(r"""<(?:[^<>"']|"[^"]*"|'[^']*')*>|\{\\[^{}]*\}|&(?:#[0-9]+|#x[\da-fA-F]+|[a-zA-Z]\w*);""")
_CLOCK = r"(?:[0-9]{2,}:)?[0-5][0-9]:[0-5][0-9]\.[0-9]{3}"
_SRT = r"[0-9]{2,}:[0-5][0-9]:[0-5][0-9],[0-9]{3}"


class Cancelled(Exception):
    pass


class Unavailable(Exception):
    pass


@dataclass(frozen=True)
class Change:
    index: int
    before: str
    after: str


@dataclass(frozen=True)
class Preview:
    source: Path
    raw: bytes
    target: str
    changes: tuple[Change, ...]
    skipped: int = 0


@lru_cache(maxsize=2)
def _dictionary(target: str) -> tuple[dict[str, str], int]:
    # OpenCC data from opencc-python-reimplemented 0.1.7 (Apache-2.0).
    # https://pypi.org/project/opencc-python-reimplemented/0.1.7/
    try:
        data = (Path(resource_base()) / "core/opencc.zip").read_bytes()
        if hashlib.sha256(data).hexdigest() != _DIGEST:
            raise Unavailable
        words = {}
        prefix = {"Hant": "ST", "Hans": "TS"}[target]
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for kind in ("Characters", "Phrases"):
                for line in archive.read(prefix + kind + ".txt").decode().splitlines():
                    key, values = line.split("\t")
                    value = values.split()[0]
                    if len(key) == len(value):
                        words[key] = value
        return words, max(map(len, words))
    except OSError as exc:
        raise Unavailable from exc


def _translate(line: str, words: dict[str, str], longest: int) -> str | None:
    def replace(match: re.Match[str]) -> str:
        text = match[0]
        result = []
        start = 0
        while start < len(text):
            for end in range(min(len(text), start + longest), start, -1):
                token = text[start:end]
                if token in words or end == start + 1:
                    result.append(words.get(token, token))
                    start = end
                    break
        return "".join(result)

    # Join words across formatting tags only. Preserve entity boundaries
    # and require one replacement character per original position.
    plain = _LITERAL.sub(lambda m: " " if m[0].startswith("&") else "", line)
    if not _HAN.search(plain):
        return line
    if any(c in plain for c in "<>{}"):
        return None
    if any(unicodedata.category(c)[0] in "LM" and not unicodedata.name(c, "").startswith("LATIN ")
           for c in _HAN.sub("", unicodedata.normalize("NFC", plain))):
        return None
    translated = _HAN.sub(replace, plain)
    if len(translated) != len(plain):
        return None
    parts = []
    pos = offset = 0
    for literal in _LITERAL.finditer(line):
        end = offset + literal.start() - pos
        parts.extend((translated[offset:end], literal[0]))
        offset = end + int(literal[0].startswith("&"))
        pos = literal.end()
    return "".join(parts) + translated[offset:]


def _ticks(clock: str) -> int:
    value = 0
    for unit in clock[:-4].split(":"):
        value = value * 60 + int(unit)
    return value * 1000 + int(clock[-3:])


def _payload(lines: list[str], ext: str) -> tuple[list[int], int]:
    if ext == ".txt":
        return list(range(len(lines))), 0
    vtt = ext == ".vtt"
    clock = _CLOCK if vtt else _SRT
    timing = re.compile(rf"({clock})[ \t]+-->[ \t]+({clock})(?:[ \t]+.*)?")
    pos = 0
    if vtt:
        if not re.fullmatch(r"WEBVTT(?:[ \t].*)?", lines[0]):
            raise ValueError
        while pos < len(lines) and lines[pos].strip():
            if "-->" in lines[pos]:
                raise ValueError
            pos += 1
    indices = []
    skipped = 0
    saw_cue = False
    while pos < len(lines):
        if not lines[pos].strip():
            pos += 1
            continue
        start = pos
        while pos < len(lines) and lines[pos].strip():
            pos += 1
        first = lines[start]
        if vtt and re.fullmatch(r"NOTE(?:[ \t].*)?|STYLE|REGION", first):
            if any("-->" in row for row in lines[start:pos]):
                raise ValueError
            continue
        if "-->" not in first:
            if not vtt and not re.fullmatch(r"[0-9]+", first.strip()):
                raise ValueError
            start += 1
        if start + 1 >= pos or any("-->" in row for row in lines[start+1:pos]):
            raise ValueError
        match = timing.fullmatch(lines[start].strip())
        if not match or _ticks(match[1]) >= _ticks(match[2]) or lines[start].count("-->") != 1:
            raise ValueError
        saw_cue = True
        if any(re.search(r"<lang\s+(?!zh(?:-|>))", line, re.I) for line in lines[start+1:pos]):
            skipped += sum(bool(_HAN.search(line)) for line in lines[start+1:pos])
            continue
        indices.extend(range(start + 1, pos))
    if not saw_cue:
        raise ValueError
    return indices, skipped


def _decode(raw: bytes) -> tuple[bytes, str, list[str]]:
    bom, codec = b"", "utf-8"
    for mark, name in ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"),
                       (codecs.BOM_UTF16_BE, "utf-16-be")):
        if raw.startswith(mark):
            bom, codec = mark, name
            break
    text = raw[len(bom):].decode(codec)
    if not text or "\0" in text or text.count("\n") + text.count("\r") > 400_000:
        raise ValueError
    return bom, codec, re.split(r"(\r\n|\r|\n)", text)


def _read(source: Path) -> bytes:
    with Path(windows_io_path(str(source))).open("rb") as stream:
        raw = stream.read(16 * 1024 * 1024 + 1)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError
    return raw


def preview(source: Path, target: str, cancel: Event | None = None) -> Preview:
    ext = source.suffix.lower()
    if ext not in (".srt", ".vtt", ".txt") or target not in ("Hans", "Hant"):
        raise ValueError
    raw = _read(source)
    _, _, pieces = _decode(raw)
    lines = pieces[::2]
    dictionary = _dictionary(target)
    changes = []
    indices, skipped = _payload(lines, ext)
    for index in indices:
        if cancel and cancel.is_set():
            raise Cancelled
        line = lines[index]
        if len(line) > 32768:
            raise ValueError
        after = _translate(line, *dictionary)
        if after is None:
            skipped += 1
        elif after != line:
            changes.append(Change(index, line, after))
    return Preview(source, raw, target, tuple(changes), skipped)


def save(plan: Preview, keep: set[int], cancel: Event) -> Path:
    bom, codec, pieces = _decode(plan.raw)
    for change in plan.changes:
        if change.index not in keep:
            pieces[2 * change.index] = change.after
    payload = bom + "".join(pieces).encode(codec)
    if payload == plan.raw:
        raise ValueError
    suffix = "." + plan.target + plan.source.suffix
    excess = name_excess(str(plan.source.with_suffix(suffix)))
    path = str(Path(shorten_stem(str(plan.source), excess)).with_suffix(suffix))

    def check() -> None:
        if cancel.is_set():
            raise Cancelled
        if _read(plan.source) != plan.raw:
            raise ValueError
        if cancel.is_set():
            raise Cancelled

    check()
    staged = convert._stage_output(path, payload)
    try:
        if Path(staged).read_bytes() != payload:
            raise OSError
    except BaseException:
        convert._remove_staging(staged)
        raise
    return Path(convert._publish_staged_output(staged, path, require_atomic=True, before_publish=check))
