"""Manual subtitle translation. Each keep commits the text and cursor together."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import unicodedata
from collections import Counter
from contextlib import closing, suppress
from dataclasses import dataclass, replace
from pathlib import Path

from core import convert, subtitle_qc
from core.config import _write_text_atomic, user_data_dir
from core.paths import save_suggestion
from core.writers.base import (
    escape_cue_separator, escape_vtt_text, fmt_srt_time, fmt_vtt_time,
    normalize_subtitle_text, speaker_prefix,
)


class InvalidTarget(ValueError):
    pass


class UnsupportedFormat(ValueError):
    pass


class IncompleteDraft(ValueError):
    pass


class SourceChanged(ValueError):
    pass


class InvalidRow(ValueError):
    pass


class StaleDraft(ValueError):
    pass


_TARGET = re.compile(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}")


def _root() -> Path:
    return user_data_dir() / "translation-drafts"


def last_target() -> str:
    with suppress(OSError, UnicodeError):
        code = (_root() / "last-target").read_text("utf8")
        if _TARGET.fullmatch(code):
            return code
    return ""


@dataclass
class Line:
    start: float
    end: float
    original: str
    prefix: str
    translation: str = ""
    number: str = ""
    payload: str = ""
    machine: str = ""

    @property
    def key_text(self) -> str:
        # Formatted machine output is only portable to the same markup.
        return self.payload if self.payload and any(c in self.payload for c in "<{&") else self.original


_NON_TEXT = re.compile(
    r"</?[a-z][^<>]*>|{\\[^{}]*}|(?:https?://|www\.)\S+|(?<!\S)[^\s@]+@[\w.-]+\.\w+", re.I)
_EASTERN = ("ARABIC ", "CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-",
            "HIRAGANA ", "KATAKANA ", "HALFWIDTH KATAKANA ", "HANGUL ", "HALFWIDTH HANGUL ", "THAI ")


def _plain(text: str) -> str:
    return " ".join(_NON_TEXT.sub("", unicodedata.normalize("NFC", text)).split())


def _matches_source(line: Line, latin: bool) -> bool:
    if not line.translation:
        return False
    source = _plain(line.original)
    if source.casefold() != _plain(line.translation).casefold():
        return False
    # Lists of quoted names often stay in the original script.
    if re.search(r"""["'”’»」』] *[,،、] *["'“‘«「『]""", source):
        return False
    letters = [c for c in source if c.isalpha()]
    if len(letters) < 12 or (latin and source.isupper()):
        return False
    scripts = ("LATIN ",) if latin else _EASTERN
    count = sum(unicodedata.name(c, "").startswith(scripts) for c in letters)
    return count * 10 >= len(letters) * 9


def _read(path: Path, raw: bytes, *, require_order: bool = False,
          lint_info: dict | None = None) -> list[dict]:
    lint = lint_info is not None
    ext = path.suffix.lower()
    if ext == ".json":
        data = json.loads(convert._decode_text(raw, str(path)))
        rows = data.get("segments") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ValueError("Expected transcript segments.")
        for i, row in enumerate(rows, 1):
            if not isinstance(row, dict) or not isinstance(row.get("text"), str) or not (
                subtitle_qc.has_visible_text(normalize_subtitle_text(row["text"]))
            ):
                raise InvalidRow(i)
            try:
                a, b = row["start"], row["end"]
                if isinstance(a, bool) or isinstance(b, bool) or not 0 <= float(a) <= float(b) <= 1e12:
                    raise InvalidRow(i)
            except (KeyError, TypeError, ValueError, OverflowError) as error:
                raise InvalidRow(i) from error
        if lint_info is not None:
            if isinstance(data, dict):
                lint_info["language"] = data.get("language")
            for row in rows:
                row.pop("_qc_markup", None)
                row["start"], row["end"] = float(row["start"]), float(row["end"])
            return rows
        return [dict(row, start=float(row["start"]), end=float(row["end"]), text=row["text"].strip())
                for row in rows]
    if ext not in {".srt", ".vtt"}:
        raise UnsupportedFormat("Choose an SRT, VTT or transcript JSON file.")
    # Convert deliberately tolerates dropped cues. Here even one would
    # invalidate the promise that all the original times will survive.
    text = convert._decode_text(raw, str(path))
    vtt = ext == ".vtt"
    if lint and vtt and not re.match(r"WEBVTT(?:[ \t\r\n]|$)", text):
        raise ValueError("Missing WebVTT header.")
    rows = convert._parse_cue_format(text, str(path), vtt=vtt, keep_lines=True, lint=lint, keep_payload=not lint)
    timings: list[tuple[float, str]] = []
    note = False
    block_start = True
    previous_number = ""
    numbered = False
    payload_seen = False
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not line.strip():
            note = False
        elif block_start and vtt and re.match(r"^\s*NOTE(?:[ \t]|$)", line):
            note = True
        if not note and "-->" in line and (
            block_start or convert._timing(line) or re.search(r"(?:^\s*\d+:|-->\s*\d+:)", line)
        ):
            match = convert._timing(line)
            if not match:
                raise ValueError("Check for missing text or invalid subtitle times.")
            if lint:
                suffix = match.string[match.end():].rstrip()
                settings = r"(?:\s+[\w-]+:\S+)+" if vtt else r"(?:\s+[XY][12]:\d+)+"
                if (any(int(match[k]) >= 60 for k in (2, 3, 6, 7)) or
                        (suffix and not re.fullmatch(settings, suffix))):
                    raise ValueError("Invalid subtitle clock.")
            start = convert._clock_to_seconds(match[1], match[2], match[3], match[4])
            timings.append((start, previous_number))
            numbered = numbered or bool(previous_number)
            payload_seen = False
            previous_number = ""
        else:
            # In compact numbered files a number after dialogue can head
            # the next cue. A number alone as the payload stays dialogue.
            counter = block_start or (numbered and payload_seen)
            previous_number = line.strip() if counter and convert._is_ascii_digits(line) else ""
            payload_seen = bool(line.strip()) and bool(timings)
        block_start = not line.strip()
    if len(timings) != len(rows):
        raise ValueError("Check for missing text or invalid subtitle times.")
    # Convert sorts stably by start time, including simultaneous cues.
    order = sorted(range(len(rows)), key=lambda i: timings[i][0])
    if require_order and any(i != index for i, index in enumerate(order)):
        raise ValueError("Subtitle cues are out of order.")
    original = dict(zip(order, rows))
    for i, (start, number) in enumerate(timings):
        if original[i]["start"] != start:
            raise ValueError("Check for missing text or invalid subtitle times.")
        # Convert can retain an isolated year after a blank as dialogue.
        if (number and i and not vtt and not original[i - 1].get("cue_number")
                and original[i - 1]["text"].split("\n")[-1] == number):
            number = ""
        original[i]["cue_number"] = number
    # Report cue positions and timing errors in physical file order.
    return [original[i] for i in range(len(rows))] if lint else rows


@dataclass
class Draft:
    source: Path
    target: str
    lines: list[Line]
    database: Path
    position: int = 0
    revision: int = 0
    damaged: Path | None = None
    carried: int | None = None
    fingerprint: bytes | None = None

    @classmethod
    def open(cls, source: Path, target: str, *, folder: Path | None = None,
             segments: list[dict] | None = None) -> Draft:
        if not _TARGET.fullmatch(target):
            raise InvalidTarget("Enter a language code such as es.")
        target = {"zh-hans": "zh-Hans", "zh-hant": "zh-Hant"}.get(target.lower(), target.lower())
        raw = source.read_bytes() if segments is None else b""
        rows = _read(source, raw) if segments is None else segments
        lines = [Line(float(s["start"]), float(s["end"]), str(s["text"]), speaker_prefix(s))
                 for s in rows]
        # Numbers belong to the opened file, not the shared translation database.
        if segments is None and source.suffix.lower() in (".srt", ".vtt"):
            for line, row in zip(lines, rows):
                line.number = row.get("cue_number", "")
                line.payload = row.get("_payload", "")
        if not lines or any(not normalize_subtitle_text(line.original) or
                            not 0 <= line.start <= line.end <= 1e12 for line in lines):
            raise ValueError("Check the subtitle text and times.")
        identity = [target.lower(), [(s.start, s.end, s.key_text, s.prefix) for s in lines]]
        key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        root = folder or _root()
        root.mkdir(parents=True, exist_ok=True)
        suffix = f".{target.lower()}.sqlite3"
        draft = cls(source, target, lines, root / (key + suffix))
        if segments is None:
            draft.fingerprint = hashlib.sha256(raw).digest()
        try:
            draft._load()
        except sqlite3.DatabaseError as exc:
            # A lock or a full disk must never appear to be an empty draft.
            if getattr(exc, "sqlite_errorname", "") not in {"SQLITE_NOTADB", "SQLITE_CORRUPT"}:
                raise
            draft.damaged = draft.database
            draft.database = root / (key + ".recovered" + suffix)
            draft._load()
        with suppress(OSError):
            _write_text_atomic(root / "last-target", target)
        return draft

    def _sibling_rows(self, db: sqlite3.Connection, path: Path, *, edits: bool) -> list[tuple]:
        # A truncated draft can make a repeated line look unique. Verify the
        # complete cue list against the content key before matching any line.
        query = "SELECT id, start, end, original, prefix, translation"
        query += ", edited FROM cues LEFT JOIN edits USING(id)" if edits else " FROM cues"
        rows = db.execute(query + " ORDER BY id").fetchall()
        if any(row[0] != i for i, row in enumerate(rows)):
            return []
        identity = [self.target.lower(), [row[1:5] for row in rows]]
        try:
            key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        except TypeError:  # Unexpected SQLite blob in the cue data.
            return []
        if not path.name.startswith(key + "."):
            return []
        return [(r[4], r[3], *r[5:]) for r in rows]

    def _carry(self, source: str) -> None:
        """Seed a new version from one related draft. Never align by time alone."""
        keyed = [(line.prefix, line.key_text) for line in self.lines]
        # Drafts from 2.8.0 and earlier hold the text without its markup.
        plain = [(line.prefix, line.original) for line in self.lines]
        best = None
        for path in self.database.parent.glob(f"*.{self.target.lower()}.sqlite3"):
            if path == self.database:
                continue
            try:
                modified = path.stat().st_mtime_ns
                # Never wait on optional siblings while holding our own write lock.
                with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                    same_file = db.execute("SELECT 1 FROM sources WHERE path=?", (source,)).fetchone()
                    if not same_file and ".local-" in path.name:
                        continue
                    rows = self._sibling_rows(db, path, edits=False)
            except (OSError, sqlite3.DatabaseError):
                # An unreadable sibling must not prevent opening this file.
                continue
            if not rows or any(not isinstance(v, str) for row in rows for v in row):
                continue
            previous = [(prefix, text) for prefix, text, _ in rows]
            old_counts = Counter(previous)
            current = max((keyed, plain), key=lambda rows: (Counter(rows) & old_counts).total())
            counts = Counter(current)
            overlap = (counts & old_counts).total()
            if not same_file and 2 * overlap <= max(len(rows), len(current)):
                continue
            score = (overlap, bool(same_file), modified)
            if best is not None and score <= best:
                continue
            best = score
            if previous == current:
                # A timing-only change preserves even repeated dialogue in order.
                translations = [row[2] for row in rows]
            else:
                unique = {(p, s): t for p, s, t in rows if old_counts[p, s] == counts[p, s] == 1}
                translations = [unique.get(key, "") for key in current]
            for line, translation in zip(self.lines, translations):
                line.translation = translation
            self.carried = len(self.lines) - self.empty

    def _restore(self, db: sqlite3.Connection, *, legacy: bool = False, verify: bool = False,
                 plain: bool = False) -> None:
        state = db.execute("SELECT position, revision FROM state").fetchone()
        prefix = "''" if legacy else "prefix"
        saved = db.execute(f"SELECT id, translation, original, start, end, {prefix} FROM cues ORDER BY id").fetchall()
        if not state or len(saved) != len(self.lines) or not 0 <= state[0] < len(self.lines):
            raise IncompleteDraft("Incomplete translation draft.")
        if verify and state != (self.position, self.revision):
            raise StaleDraft
        suggestions = {} if legacy or plain else {
            i: (lang, text, payload) for i, lang, text, payload in db.execute("SELECT * FROM suggestions")
        }
        for i, (row_id, translation, original, a, b, label) in enumerate(saved):
            line = self.lines[i]
            expected = line.prefix + line.original if legacy else line.original if plain else line.key_text
            if (row_id != i or not isinstance(translation, str)
                    or (original, a, b) != (expected, line.start, line.end)
                    or (not legacy and label != line.prefix)):
                raise IncompleteDraft("Incomplete translation draft.")
            lang = ""
            if not translation and i in suggestions:
                src, value, payload = suggestions[i]
                if payload == line.payload:
                    if not isinstance(value, str) or not isinstance(src, str) or not src:
                        raise IncompleteDraft
                    lang, translation = src, value
            if verify:
                if line.translation != translation or line.machine != lang:
                    raise StaleDraft
            else:
                line.translation = translation
                line.machine = lang
        if not verify:
            self.position, self.revision = state

    def _seed(self, source: str) -> None:
        # Path-bound drafts have no language column. Only their full original
        # key proves a match. Leave the old database intact for rollback.
        identity = [source, self.target, [(s.start, s.end, s.original, s.prefix) for s in self.lines]]
        key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        old = self.database.with_name(key + ".sqlite3")
        if self.target != self.target.lower() and not old.is_file():
            identity[1] = self.target.lower()
            old = self.database.with_name(hashlib.sha256(json.dumps(identity).encode()).hexdigest() + ".sqlite3")
        if old.is_file():
            try:
                with closing(sqlite3.connect(old.absolute().as_uri() + "?mode=ro", uri=True)) as db:
                    db.execute("BEGIN")
                    self._restore(db, legacy=True)
            except sqlite3.DatabaseError as exc:
                raise IncompleteDraft("Cannot read the old draft.") from exc
        else:
            # Before markup was retained these files shared the plain-text draft.
            # Read it once, without ever writing formatted text back to it.
            if any(line.key_text != line.original for line in self.lines):
                plain = [self.target.lower(), identity[2]]
                digest = hashlib.sha256(json.dumps(plain).encode()).hexdigest()
                previous = self.database.with_name(f"{digest}.{self.target.lower()}.sqlite3")
                private = replace(self, database=previous)._private_path(source)
                if private.is_file():
                    previous = private
                if previous.is_file():
                    with closing(sqlite3.connect(previous.absolute().as_uri() + "?mode=ro", uri=True)) as db:
                        db.execute("BEGIN")
                        self._restore(db, plain=True)
                        return
            self._carry(source)

    def _sync_edits(self, db: sqlite3.Connection, source: str) -> None:
        """Follow actual edits across revisions, including explicit clears."""
        db.execute("CREATE TABLE IF NOT EXISTS edits (id INTEGER PRIMARY KEY, edited INTEGER)")
        latest = dict(db.execute("SELECT id, edited FROM edits"))
        dialogue = [(line.prefix, line.key_text) for line in self.lines]
        counts = Counter(dialogue)
        unique = {key: i for i, key in enumerate(dialogue) if counts[key] == 1}
        changes = {}
        for path in self.database.parent.glob(f"*.{self.target.lower()}.sqlite3"):
            if path == self.database:
                continue
            try:
                with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0)) as other:
                    other.execute("BEGIN")
                    if not other.execute("SELECT 1 FROM sources WHERE path=?", (source,)).fetchone():
                        continue
                    rows = self._sibling_rows(other, path, edits=True)
            except sqlite3.DatabaseError:
                continue
            previous = [(r[0], r[1]) for r in rows]
            # Timing changes alone preserve repeated dialogue by position.
            repeats = Counter(previous) if previous != dialogue else None
            for pos, key in enumerate(previous):
                i = pos
                if repeats is not None:
                    if repeats[key] != 1 or key not in unique:
                        continue
                    i = unique[key]
                text, edited = rows[pos][2:]
                if (isinstance(text, str) and isinstance(edited, int)
                        and edited > latest.get(i, 0)):
                    latest[i] = edited
                    changes[i] = text
        if changes:
            # Identical files share a draft until an edit from a different cut
            # belongs to just one path. Preserve the other file's text and
            # invalidate open windows that still point at the shared draft.
            if (".local-" not in self.database.name
                    and db.execute("SELECT 1 FROM sources WHERE path<>?", (source,)).fetchone()):
                for i, text in changes.items():
                    self.lines[i].translation = text
                    self.lines[i].machine = ""
                self.revision += 1
                self.database = self._private_path(source)
                self._load(seed_edits=latest)
                db.execute("DELETE FROM sources WHERE path=?", (source,))
                db.execute("UPDATE state SET revision=revision+1")
                return
            for i, text in changes.items():
                self.lines[i].translation = text
                self.lines[i].machine = ""
                db.execute("DELETE FROM suggestions WHERE id=?", (i,))
                db.execute("UPDATE cues SET translation=? WHERE id=?", (text, i))
                db.execute("INSERT OR REPLACE INTO edits VALUES (?, ?)", (i, latest[i]))
            self.revision += 1
            db.execute("UPDATE state SET revision=?", (self.revision,))
            if self.carried is not None:
                self.carried = len(self.lines) - self.empty

    def _private_path(self, source: str) -> Path:
        tag = hashlib.sha256(os.fsencode(source)).hexdigest()[:24]
        key, suffix = self.database.name.split(".", 1)
        # Keep the path across editor replacements. A single-link file ID
        # also follows a rename without probing other (possibly offline) paths.
        prefix = f"{key}.local-{tag}"
        existing = next(self.database.parent.glob(f"{prefix}.*.{suffix}"), None)
        if existing is not None:
            return existing
        identity = "path"
        if self.fingerprint is not None:
            with suppress(OSError):
                info = self.source.stat()
                if info.st_ino and info.st_nlink == 1:
                    birth = getattr(info, "st_birthtime_ns", 0)
                    identity = f"{info.st_dev:x}-{info.st_ino:x}-{birth:x}"
                    moved = next(self.database.parent.glob(f"{key}.local-*.{identity}.{suffix}"), None)
                    if moved is not None:
                        return moved
        return self.database.with_name(f"{prefix}.{identity}.{suffix}")

    def _load(self, *, seed_edits: dict[int, int] | None = None) -> None:
        lines = self.lines
        source = os.path.normcase(str(self.source.absolute()))
        if seed_edits is None and (private := self._private_path(source)).is_file():
            self.database = private
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='state'").fetchone()
            db.execute("CREATE TABLE IF NOT EXISTS state (position INTEGER, revision INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS sources (path TEXT PRIMARY KEY)")
            db.execute("INSERT OR IGNORE INTO sources VALUES (?)", (source,))
            db.execute("CREATE TABLE IF NOT EXISTS cues (id INTEGER PRIMARY KEY, prefix TEXT, original TEXT, "
                       "start REAL, end REAL, translation TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS suggestions "
                       "(id INTEGER PRIMARY KEY, language TEXT, translation TEXT, payload TEXT)")
            if existing:
                self._restore(db)
            else:
                if seed_edits is None:
                    self._seed(source)
                db.execute("INSERT INTO state VALUES (?, ?)", (self.position, self.revision))
                db.executemany("INSERT INTO cues VALUES (?, ?, ?, ?, ?, ?)",
                               ((i, s.prefix, s.key_text, s.start, s.end, "" if s.machine else s.translation)
                                for i, s in enumerate(lines)))

                db.executemany("INSERT INTO suggestions VALUES (?, ?, ?, ?)",
                               ((i, s.machine, s.translation, s.payload)
                                for i, s in enumerate(lines) if s.machine))
                if seed_edits is not None:
                    db.execute("CREATE TABLE edits (id INTEGER PRIMARY KEY, edited INTEGER)")
                    db.executemany("INSERT INTO edits VALUES (?, ?)", seed_edits.items())
                    return
            self._sync_edits(db, source)

    def suggest(self, index: int, source: str, text: str) -> None:
        """An empty suggestion records a failed attempt. Never seed another cut with it."""
        line = self.lines[index]
        if line.translation or not source:
            raise StaleDraft
        with closing(sqlite3.connect(self.database)) as db, db:
            updated = db.execute("UPDATE state SET revision=revision+1 WHERE revision=?", (self.revision,))
            if updated.rowcount != 1 or not db.execute(
                    "SELECT 1 FROM cues WHERE id=? AND original=? AND prefix=? AND start=? AND end=? "
                    "AND translation=''", (index, line.key_text, line.prefix, line.start, line.end)).fetchone():
                raise StaleDraft
            db.execute("INSERT OR REPLACE INTO suggestions VALUES (?, ?, ?, ?)",
                       (index, source, text, line.payload))
        self.revision += 1
        line.machine, line.translation = source, text

    def clear_machine(self) -> None:
        """Drop only unreviewed suggestions, including failed attempts."""
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._restore(db, verify=True)
            db.execute("DELETE FROM suggestions")
            db.execute("UPDATE state SET revision=revision+1")
        self.revision += 1
        for line in self.lines:
            if line.machine:
                line.machine = line.translation = ""

    def keep(self, index: int, text: str, position: int, *, accept: bool = True) -> None:
        if not 0 <= position < len(self.lines) or not 0 <= index < len(self.lines):
            raise IndexError
        if not subtitle_qc.has_visible_text(normalize_subtitle_text(text)):
            text = ""
        with closing(sqlite3.connect(self.database)) as db, db:
            updated = db.execute("UPDATE state SET position=?, revision=revision+1 WHERE revision=?",
                                 (position, self.revision))
            if updated.rowcount != 1:
                raise StaleDraft("The draft changed in another window. Copy your text and reopen it.")
            line = self.lines[index]
            promote = not line.machine or text != line.translation or accept
            stored = "" if line.machine else line.translation
            changed = db.execute(
                "UPDATE cues SET translation=? WHERE id=? AND original=? AND prefix=? "
                "AND start=? AND end=? AND translation=?",
                (text if promote else stored, index, line.key_text, line.prefix, line.start, line.end, stored),
            )
            if changed.rowcount != 1:
                raise IncompleteDraft("Incomplete translation draft.")
            if promote:
                db.execute("DELETE FROM suggestions WHERE id=?", (index,))
            if promote and text != stored:
                db.execute("INSERT OR REPLACE INTO edits VALUES (?, ?)", (index, time.time_ns()))
        self.revision += 1
        if promote:
            line.machine = ""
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

    def copied(self, index: int) -> bool:
        """Only flag runs of matching lines across clearly different scripts."""
        target = self.target.partition("-")[0].lower()
        if target not in {"ar", "fa", "zh", "ja", "ko", "th", "en"}:
            return False
        latin = target != "en"
        return _matches_source(self.lines[index], latin) and any(
            0 <= i < len(self.lines) and _matches_source(self.lines[i], latin)
            for i in (index - 1, index + 1))

    def warning(self, index: int) -> bool:
        line = self.lines[index]
        if not line.translation:
            return False
        issues = subtitle_qc.check_segments(
            [dict(start=line.start, end=line.end, text=line.prefix + line.translation)],
            subtitle_qc.limits_for_language(self.target))
        return any(issue.code in {"reading_speed", "line_too_long"} for issue in issues)

    @property
    def suggested_name(self) -> str:
        ext = ".vtt" if self.source.suffix.lower() == ".vtt" else ".srt"
        suffix = "." + self.target + ext
        return save_suggestion(self.source.stem, suffix)

    def save(self, *, use_original: bool = False, folder: Path | None = None,
             destination: Path | None = None, snapshot: bool = False, allow_machine: bool = False) -> Path:
        if not allow_machine and any(s.machine for s in self.lines):
            raise ValueError("Confirm machine drafts before saving.")
        if self.empty and not use_original:
            raise ValueError("Untranslated lines remain.")
        vtt = self.source.suffix.lower() == ".vtt"
        ext = ".vtt" if vtt else ".srt"
        path = destination or (folder or self.source.parent) / self.suggested_name
        if path.suffix.lower() != ext:
            path = Path(str(path) + ext)
        clock = fmt_vtt_time if vtt else fmt_srt_time
        escape = escape_vtt_text if vtt else escape_cue_separator
        # Do not call prepare_cues here. It repairs short/overlapping cues.
        parts = ["WEBVTT\n\n"] if vtt else []
        reserved = {s.number.lstrip("0") for s in self.lines if s.number}
        next_number = 1
        for i, line in enumerate(self.lines, 1):
            text = normalize_subtitle_text(line.prefix + (line.translation or line.original))
            rendered = escape(text)
            # Only reinstate tags/entities already present in the input, in order.
            if vtt and line.payload and (line.machine or line.translation):
                raw = line.translation or line.payload
                tags = r"</?[^<>\n]+>"
                expected = re.findall(tags, line.payload)
                if re.findall(tags, raw) == expected:
                    tokens = rf"({tags}|&(?:#\d+|#x[\da-fA-F]+|[a-zA-Z]+);)"
                    rendered = "".join(part if j % 2 and part in line.payload else escape(part)
                                       for j, part in enumerate(re.split(tokens, normalize_subtitle_text(raw))))
            if line.number:
                parts.append(f"{line.number}\n")
            elif not vtt:
                next_number = max(next_number, i)
                while str(next_number) in reserved:
                    next_number += 1
                parts.append(f"{next_number}\n")
                next_number += 1
            parts.append(f"{clock(line.start)} --> {clock(line.end)}\n{rendered}\n\n")
        payload = "".join(parts).encode("utf8")
        # Hold the writer lock through publication so no other keep can supersede this check.
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._restore(db, verify=True)
            if self.fingerprint is not None and not (snapshot and destination):
                try:
                    current = hashlib.sha256(self.source.read_bytes()).digest()
                except OSError as error:
                    raise SourceChanged from error
                if current != self.fingerprint:
                    raise SourceChanged
            return Path(convert._publish_new_output(str(path), payload))
