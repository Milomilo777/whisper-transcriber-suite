"""One local, user-confirmed collection, independent of transcription history.

A matching filename is a proposal only. Confirmations cover both revisions
and the collection generation. No filesystem changes or automatic scans.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from uuid import uuid4

from .config import user_data_dir
from .media_types import MEDIA_EXTENSIONS
from .paths import change_time, input_stamp
from .search import SearchHit, normalize_search_text
from .writers.base import MAX_SECONDS, unwrapped_text


@dataclass(frozen=True)
class Scope:
    root: Path
    token: str


@dataclass(frozen=True)
class File:
    media: Path
    stamp: str


@dataclass(frozen=True)
class Pair(File):
    side: Path
    side_stamp: str
    media_hash: bytes
    side_hash: bytes


@dataclass
class Scan:
    pending: list[Pair] = field(default_factory=list)
    missing: list[File] = field(default_factory=list)
    skipped: int = 0


@dataclass(kw_only=True)
class Hit(SearchHit):
    pair: Pair
    pair_id: str


def db_path() -> Path:
    return user_data_dir() / "library.db"


def _connect() -> sqlite3.Connection:
    db = sqlite3.connect(db_path(), timeout=3)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA secure_delete=ON")
    return db


def current() -> Scope | None:
    if not db_path().exists():
        return None
    with closing(_connect()) as db:
        # A process killed before the first schema commit leaves an empty database.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='folder'").fetchone():
            return None
        row = db.execute("SELECT root, token FROM folder").fetchone()
        return Scope(Path(row[0]), row[1]) if row else None


def add(root: Path) -> Scope:
    scope = Scope(root.absolute(), uuid4().hex)
    _directory(scope.root)
    db_path().parent.mkdir(parents=True, exist_ok=True)
    with closing(_connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS folder(root, token UNIQUE, singleton UNIQUE DEFAULT 1)")
        db.execute("""CREATE TABLE IF NOT EXISTS pairs(
            id TEXT PRIMARY KEY, token REFERENCES folder(token) ON DELETE CASCADE,
            media UNIQUE, stamp, side, side_stamp, media_hash, side_hash)""")
        db.execute("""CREATE TABLE IF NOT EXISTS cues(
            pair REFERENCES pairs(id) ON DELETE CASCADE, idx, start, end, text, norm,
            PRIMARY KEY(pair, idx)) WITHOUT ROWID""")
        db.execute("INSERT INTO folder(root,token) VALUES(?,?)", (str(scope.root), scope.token))
    return scope


def forget(scope: Scope) -> None:
    with closing(_connect()) as db, db:
        db.execute("DELETE FROM folder WHERE token=?", (scope.token,))


_UNAVAILABLE = 0x400 | 0x1000 | 0x40000 | 0x400000  # Reparse point, offline or recall on access.


def _directory(path: Path) -> None:
    for parent in (*reversed(path.parents), path):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & _UNAVAILABLE:
            raise OSError("Linked or unavailable folder")
        try:
            (parent / ".wts-skip").lstat()
        except FileNotFoundError:
            continue
        raise OSError("Excluded folder")


def _stamp(path: Path) -> str:
    _directory(path.parent)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size
            or getattr(info, "st_file_attributes", 0) & _UNAVAILABLE):
        raise OSError("Not an independent file")
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise OSError("Changed file")
        changed = change_time(path, info)
        if not changed:
            raise OSError("Unknown file revision")
    return str((*input_stamp(info), changed))


def _digest(path: Path, cancel: Event) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            if cancel.is_set():
                raise InterruptedError
            digest.update(block)
    return digest.digest()


def _cues(raw: bytes):
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, list) or not data:
        raise ValueError
    for i, cue in enumerate(data):
        if not isinstance(cue, dict) or not isinstance(cue.get("text"), str):
            raise ValueError
        start, end = cue.get("start"), cue.get("end")
        if (not isinstance(start, (int, float)) or not isinstance(end, (int, float))
                or isinstance(start, bool) or isinstance(end, bool)
                or not 0 <= start <= end <= MAX_SECONDS or cue.get("audio_repaired")):
            raise ValueError
        text = unwrapped_text(cue).strip()
        text.encode("utf-8")
        yield i, start, end, text


def ready(item: File) -> bool:
    try:
        return _stamp(item.media) == item.stamp and (
            not isinstance(item, Pair) or _stamp(item.side) == item.side_stamp)
    except OSError:
        return False


def still_missing(item: File) -> bool:
    """Queue only this revision and only while it lacks a sidecar."""
    try:
        return ready(item) and not any(
            p.stem.casefold() == item.media.stem.casefold() and p.suffix.lower() == ".json"
            for p in item.media.parent.iterdir())
    except OSError:
        return False


def _pair(row: tuple) -> Pair:
    media, stamp, side, side_stamp, media_hash, side_hash = row
    return Pair(Path(media), stamp, Path(side), side_stamp, media_hash, side_hash)


def refresh(scope: Scope, cancel: Event) -> Scan:
    """Propose new pairs, pruning stale entries only after a complete walk."""
    scan = Scan()
    with closing(_connect()) as db:
        old = {row[1]: (row[0], _pair(row[1:])) for row in db.execute(
            "SELECT id,media,stamp,side,side_stamp,media_hash,side_hash FROM pairs WHERE token=?",
            (scope.token,))}
        folders = [scope.root]
        inaccessible: list[Path] = []
        while folders:
            if cancel.is_set():
                return scan
            folder = folders.pop()
            try:
                _directory(folder)
                entries = list(folder.iterdir())
            except OSError:
                scan.skipped += 1
                inaccessible.append(folder)
                continue
            groups: dict[str, list[Path]] = {}
            for path in entries:
                if cancel.is_set():
                    return scan
                try:
                    info = path.lstat()
                    if (path.name.startswith(".") or path.name.lower() == "$recycle.bin"
                            or getattr(info, "st_file_attributes", 0) & 6):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        folders.append(path)
                    elif path.suffix.lower() in (*MEDIA_EXTENSIONS, ".json"):
                        groups.setdefault(path.stem.casefold(), []).append(path)
                except OSError:
                    scan.skipped += 1
            for paths in groups.values():
                if cancel.is_set():
                    return scan
                recordings = [p for p in paths if p.suffix.lower() != ".json"]
                if not recordings:
                    continue
                if len(recordings) != 1 or len(paths) > 2:
                    scan.skipped += len(recordings)
                    continue
                media, = recordings
                try:
                    stamp = _stamp(media)
                    if len(paths) == 1:
                        scan.missing.append(File(media, stamp))
                        continue
                    side = next(p for p in paths if p != media)
                    side_stamp = _stamp(side)
                    prior = old.get(str(media))
                    if prior and (prior[1].stamp, str(prior[1].side), prior[1].side_stamp) == (
                            stamp, str(side), side_stamp):
                        del old[str(media)]
                        continue
                    raw = side.read_bytes()
                    for _ in _cues(raw):
                        if cancel.is_set():
                            return scan
                    pair = Pair(media, stamp, side, side_stamp, _digest(media, cancel),
                                hashlib.sha256(raw).digest())
                    if ready(pair):
                        scan.pending.append(pair)
                except (OSError, ValueError, RecursionError):
                    scan.skipped += 1
        if not cancel.is_set():
            with db:
                stale = [(k,) for k, pair in old.values()
                         if not any(parent in pair.media.parents for parent in inaccessible)]
                db.executemany("DELETE FROM pairs WHERE id=?", stale)
    return scan


def confirm(scope: Scope, selected: list[Pair], cancel: Event) -> int:
    """Commit one complete recording at a time. Never revive a forgotten folder."""
    count = 0
    with closing(_connect()) as db:
        for pair in selected:
            if cancel.is_set():
                break
            if not ready(pair):
                continue
            try:
                raw = pair.side.read_bytes()
                if hashlib.sha256(raw).digest() != pair.side_hash:
                    continue
                key = uuid4().hex
                rows = []
                for i, start, end, text in _cues(raw):
                    if cancel.is_set():
                        return count
                    if text:
                        rows.append((key, i, start, end, text, normalize_search_text(text)))
                if not rows or not ready(pair):
                    continue
            except (OSError, ValueError, RecursionError):
                continue
            with db:
                inserted = db.execute("""INSERT OR IGNORE INTO pairs
                    SELECT ?,token,?,?,?,?,?,? FROM folder WHERE token=?""",
                    (key, str(pair.media), pair.stamp, str(pair.side), pair.side_stamp,
                     pair.media_hash, pair.side_hash, scope.token))
                if not inserted.rowcount:
                    continue
                db.executemany("INSERT INTO cues VALUES(?,?,?,?,?,?)", rows)
                if cancel.is_set():
                    db.rollback()
                    break
            count += 1
    return count


def verify(scope: Scope, hit: Hit, cancel: Event | None = None) -> bool:
    """Check the exact binding again at open, including the full media content."""
    pair = hit.pair
    try:
        return (_bound(scope, hit) and ready(pair) and _digest(pair.media, cancel or Event()) == pair.media_hash
                and hashlib.sha256(pair.side.read_bytes()).digest() == pair.side_hash
                and ready(pair) and _bound(scope, hit))
    except OSError:
        return False


def _bound(scope: Scope, hit: Hit) -> bool:
    with closing(_connect()) as db:
        return bool(db.execute("SELECT 1 FROM pairs WHERE id=? AND token=?",
                               (hit.pair_id, scope.token)).fetchone())


def search(scope: Scope, query: str, limit: int = 101) -> list[Hit]:
    """Literal substring search using the same folded terms as history search."""
    terms = normalize_search_text(query).split()
    if not terms:
        return []
    where = " AND ".join("instr(norm, ?) > 0" for _ in terms)
    hits: list[Hit] = []
    with closing(_connect()) as db:
        pairs = db.execute("""SELECT id,media,stamp,side,side_stamp,media_hash,side_hash
            FROM pairs WHERE token=? ORDER BY media""", (scope.token,)).fetchall()
        for key, *values in pairs:
            pair = _pair(tuple(values))
            rows = db.execute(f"""SELECT idx,start,end,text FROM cues WHERE pair=? AND {where}
                ORDER BY idx LIMIT ?""", (key, *terms, limit - len(hits))).fetchall()
            if rows and ready(pair):
                hits.extend(Hit(str(pair.side), i, text, 1.0, start, end, pair=pair, pair_id=key)
                            for i, start, end, text in rows)
            if len(hits) >= limit:
                break
    # A slow later lookup can outlive a revision checked earlier in this search.
    checked = {pair: ready(pair) for pair in {hit.pair for hit in hits}}
    return [h for h in hits if checked[h.pair]] if current() == scope else []
