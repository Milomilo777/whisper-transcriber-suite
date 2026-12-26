"""Manual subtitle translation. Each keep commits the text and cursor together."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from core import convert, subtitle_qc
from core.config import user_data_dir
from core.writers.base import (
    escape_cue_separator, escape_vtt_text, fmt_srt_time, fmt_vtt_time,
    normalize_subtitle_text, speaker_prefix,
)


@dataclass
class Line:
    start: float
    end: float
    original: str
    prefix: str
    translation: str = ""


def _read(path: Path) -> list[dict]:
    ext = path.suffix.lower()
    if ext == ".json":
        return convert.parse_to_segments(str(path), keep_lines=True)
    if ext not in {".srt", ".vtt"}:
        raise ValueError("Choose an SRT, VTT or transcript JSON file.")
    # Convert deliberately tolerates dropped cues. Here even one would
    # invalidate the promise that all the original times will survive.
    text = convert._decode_text(path.read_bytes(), str(path))
    vtt = ext == ".vtt"
    rows = convert._parse_cue_format(text, str(path), vtt=vtt, keep_lines=True)
    timing_count = 0
    note = False
    block_start = True
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not line.strip():
            note = False
        elif block_start and vtt and re.match(r"^\s*NOTE(?:[ \t]|$)", line):
            note = True
        block_start = not line.strip()
        if not note and "-->" in line:
            timing_count += 1
    if timing_count != len(rows):
        raise ValueError("Check for missing text or invalid subtitle times.")
    return rows


@dataclass
class Draft:
    source: Path
    target: str
    lines: list[Line]
    database: Path
    position: int = 0
    revision: int = 0
    damaged: Path | None = None

    @classmethod
    def open(cls, source: Path, target: str, *, folder: Path | None = None,
             segments: list[dict] | None = None) -> Draft:
        if not re.fullmatch(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}", target):
            raise ValueError("Enter a language code such as es.")
        rows = _read(source) if segments is None else segments
        lines = [Line(float(s["start"]), float(s["end"]), str(s["text"]), speaker_prefix(s))
                 for s in rows]
        if not lines or any(not normalize_subtitle_text(line.original) or
                            not 0 <= line.start <= line.end <= 1e12 for line in lines):
            raise ValueError("Check the subtitle text and times.")
        identity = [os.path.normcase(str(source.absolute())), target,
                    [(s.start, s.end, s.original, s.prefix) for s in lines]]
        key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        root = folder or user_data_dir() / "translation-drafts"
        root.mkdir(parents=True, exist_ok=True)
        draft = cls(source, target, lines, root / (key + ".sqlite3"))
        try:
            draft._load()
        except sqlite3.DatabaseError as exc:
            # A lock or a full disk must never appear to be an empty draft.
            if getattr(exc, "sqlite_errorname", "") not in {"SQLITE_NOTADB", "SQLITE_CORRUPT"}:
                raise
            draft.damaged = draft.database
            draft.database = root / (key + ".recovered.sqlite3")
            draft._load()
        return draft

    def _load(self) -> None:
        lines = self.lines
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS state (position INTEGER, revision INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS cues (id INTEGER PRIMARY KEY, original TEXT, "
                       "start REAL, end REAL, translation TEXT)")
            state = db.execute("SELECT position, revision FROM state").fetchone()
            if state is None:
                db.execute("INSERT INTO state VALUES (0, 0)")
                db.executemany("INSERT INTO cues VALUES (?, ?, ?, ?, '')",
                               ((i, s.prefix + s.original, s.start, s.end) for i, s in enumerate(lines)))
            else:
                self.position, self.revision = state
                saved = db.execute("SELECT id, translation FROM cues ORDER BY id").fetchall()
                if len(saved) != len(lines) or not 0 <= self.position < len(lines):
                    raise ValueError("Incomplete translation draft.")
                for i, (row_id, translation) in enumerate(saved):
                    if row_id != i or not isinstance(translation, str):
                        raise ValueError("Incomplete translation draft.")
                    lines[i].translation = translation

    def keep(self, index: int, text: str, position: int) -> None:
        if not 0 <= position < len(self.lines) or not 0 <= index < len(self.lines):
            raise IndexError
        if not subtitle_qc.has_visible_text(normalize_subtitle_text(text)):
            text = ""
        with closing(sqlite3.connect(self.database)) as db, db:
            updated = db.execute("UPDATE state SET position=?, revision=revision+1 WHERE revision=?",
                                 (position, self.revision))
            if updated.rowcount != 1:
                raise ValueError("The draft changed in another window. Copy your text and reopen it.")
            if db.execute("UPDATE cues SET translation=? WHERE id=?", (text, index)).rowcount != 1:
                raise ValueError("Incomplete translation draft.")
        self.revision += 1
        self.lines[index].translation = text
        self.position = position

    @property
    def empty(self) -> int:
        return sum(not s.translation for s in self.lines)

    def find(self, query: str) -> int | None:
        needle = query.casefold()
        for offset in range(1, len(self.lines) + 1):
            i = (self.position + offset) % len(self.lines)
            line = self.lines[i]
            if not needle:
                if not line.translation:
                    return i
            elif needle in (line.prefix + line.original).casefold() or needle in line.translation.casefold():
                return i
        return None

    def warning(self, index: int) -> bool:
        line = self.lines[index]
        if not line.translation:
            return False
        issues = subtitle_qc.check_segments(
            [dict(start=line.start, end=line.end, text=line.prefix + line.translation)],
            subtitle_qc.limits_for_language(self.target))
        return any(issue.code in {"reading_speed", "line_too_long"} for issue in issues)

    def save(self, *, use_original: bool = False, folder: Path | None = None) -> Path:
        if self.empty and not use_original:
            raise ValueError("Untranslated lines remain.")
        vtt = self.source.suffix.lower() == ".vtt"
        ext = ".vtt" if vtt else ".srt"
        path = (folder or self.source.parent) / (self.source.stem + "." + self.target + ext)
        clock = fmt_vtt_time if vtt else fmt_srt_time
        escape = escape_vtt_text if vtt else escape_cue_separator
        # Do not call prepare_cues here. It repairs short/overlapping cues.
        parts = ["WEBVTT\n\n"] if vtt else []
        for i, line in enumerate(self.lines, 1):
            text = normalize_subtitle_text(line.prefix + (line.translation or line.original))
            if not vtt:
                parts.append(f"{i}\n")
            parts.append(f"{clock(line.start)} --> {clock(line.end)}\n{escape(text)}\n\n")
        return Path(convert._publish_new_output(str(path), "".join(parts).encode("utf8")))
