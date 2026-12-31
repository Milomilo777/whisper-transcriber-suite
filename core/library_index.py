"""One opt-in folder of timed transcripts, independent of transcription history."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from uuid import uuid4

from .config import user_data_dir
from .media_types import MEDIA_EXTENSIONS, VIDEO_EXTENSIONS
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


@dataclass
class Scan:
    indexed: int = 0
    missing: list[File] = field(default_factory=list)
    skipped: dict[Path, str] = field(default_factory=dict)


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
            media UNIQUE, stamp, side, side_stamp)""")
        db.execute("""CREATE TABLE IF NOT EXISTS cues(
            pair REFERENCES pairs(id) ON DELETE CASCADE, idx, start, end, text, norm,
            PRIMARY KEY(pair, idx)) WITHOUT ROWID""")
        db.execute("INSERT INTO folder(root,token) VALUES(?,?)", (str(scope.root), scope.token))
    return scope


def forget(scope: Scope) -> None:
    with closing(_connect()) as db, db:
        db.execute("DELETE FROM folder WHERE token=?", (scope.token,))


_RECALL = 0x1000 | 0x40000 | 0x400000  # Offline, recall on open or on data access.
_FORMATS = (".json", ".vtt", ".srt")


def _unavailable(info: os.stat_result) -> bool:
    # Resident cloud items can be reparse points too. Exclude junctions, not all tags.
    return bool(getattr(info, "st_file_attributes", 0) & _RECALL
                or getattr(info, "st_reparse_tag", 0) & 0x20000000)


def _directory(path: Path, root: Path | None = None) -> None:
    # Recheck the route inside the chosen tree. A refresh already checked the
    # share and the ancestors above its root, often many remote round trips.
    parents = path.parents if root is None else path.parents[:len(path.relative_to(root).parts)]
    for parent in (*reversed(parents), path):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or _unavailable(info):
            raise OSError("Linked or unavailable folder")
        try:
            (parent / ".wts-skip").lstat()
        except FileNotFoundError:
            continue
        raise OSError("Excluded folder")


def _revision(path: Path, info: os.stat_result, fd: int | None = None) -> str:
    if not stat.S_ISREG(info.st_mode) or _unavailable(info):
        raise OSError("Unavailable file")
    if os.name == "nt":
        # Windows st_ctime is birth time. Query ChangeTime without reading media.
        import _winapi
        import ctypes
        import msvcrt

        basic = (ctypes.c_longlong * 5)()  # FILE_BASIC_INFO
        handle = (msvcrt.get_osfhandle(fd) if fd is not None else
                  _winapi.CreateFile(str(path), 0x80, 7, 0, 3, 0x00200000, 0))
        try:
            # A file system without this value leaves zero, which never differs.
            ctypes.windll.kernel32.GetFileInformationByHandleEx(
                ctypes.c_void_p(handle), 0, basic, ctypes.sizeof(basic))
            changed = basic[3]
        finally:
            if fd is None:
                _winapi.CloseHandle(handle)
    else:
        changed = getattr(info, "st_ctime_ns", 0)
    return f"{info.st_size}:{info.st_mtime_ns}:{changed}:{getattr(info, 'st_ino', 0)}"


def _kept(now: str, before: str) -> bool:
    """Attributes, permissions and links move the change time, some shares renumber
    files. Only a different file under the same name does both."""
    a, b = now.split(":"), before.split(":")
    return len(b) >= 4 and a[:2] == b[:2] and (a[2] == b[2] or a[3] == b[3])


def _stamp(path: Path, info: os.stat_result | None = None) -> str:
    info = info or path.lstat()
    if path.suffix.lower() in _FORMATS:
        # Check read permission even on Windows where access() checks existence.
        if not stat.S_ISREG(info.st_mode) or _unavailable(info):
            raise OSError("Unavailable file")
        with path.open("rb") as stream:
            return _revision(path, info, stream.fileno())
    elif not info.st_size or not os.access(path, os.R_OK):
        raise PermissionError
    return _revision(path, info)


def _side_stamp(media: Path, side: Path, recordings: set[tuple[int, int]] | None = None) -> str:
    info = side.lstat()
    if getattr(info, "st_ino", 0):
        if recordings is None:
            alias = os.path.samestat(info, media.lstat())
        else:
            alias = (info.st_dev, info.st_ino) in recordings
        if alias:
            raise OSError("Recording alias")
    return _stamp(side, info)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _same_side(side: Path, now: str, before: str) -> bool:
    """The text itself decides once any metadata of a transcript changed."""
    known, _, digest = before.rpartition(":")
    if now == known:
        return True
    return now.split(":")[:2] == known.split(":")[:2] and _digest(side.read_bytes()) == digest


def segments(side: Path, raw: bytes) -> list[dict]:
    if side.suffix.lower() != ".json":
        from .convert import _parse_bytes
        return _parse_bytes(raw, str(side), keep_lines=True)
    data = json.loads(raw.decode("utf-8-sig"))
    if isinstance(data, dict):
        data = data.get("segments")
    if not isinstance(data, list) or not data:
        raise ValueError
    return data


def _cues(side: Path, raw: bytes, cancel: Event):
    for i, cue in enumerate(segments(side, raw)):
        if cancel.is_set():
            return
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


def unchanged(pair: Pair) -> bool:
    """Final delivery check after the worker verified access and ancestry."""
    try:
        return (_kept(_revision(pair.media, pair.media.lstat()), pair.stamp)
                and _kept(_revision(pair.side, pair.side.lstat()), pair.side_stamp))
    except OSError:
        return False


def ready(item: File, root: Path | None = None) -> bool:
    try:
        _directory(item.media.parent, root)
        return _kept(_stamp(item.media), item.stamp) and (
            not isinstance(item, Pair)
            or _same_side(item.side, _side_stamp(item.media, item.side), item.side_stamp))
    except OSError:
        return False


# One output number, optional retry and translation/language suffixes.
_COPY = r"(?: \([1-9][0-9]*\))?"
_SUFFIX = re.compile(
    r"(?:\.retry-[a-f0-9]{12})?" + _COPY +
    r"(?:\.en-translated|\.bilingual\.[^.]+|\.[a-z]{2,3}(?:[-_][a-z0-9]{2,8})*(?:\.sdh|\.cc)?)?"
    + _COPY, re.IGNORECASE)


def _groups(paths: list[Path]):
    media: dict[str, list[Path]] = {}
    sides: dict[str, list[Path]] = {}
    for path in paths:
        if path.suffix.lower() in MEDIA_EXTENSIONS:
            media.setdefault(os.path.normcase(path.stem), []).append(path)
    folded: dict[str, list[str]] = {}
    for name in media:
        folded.setdefault(name.lower(), []).append(name)
    for path in paths:
        if path.suffix.lower() not in _FORMATS:
            continue
        stem = os.path.normcase(path.stem)
        # A literal recording named "talk (2)" or "talk.fa" owns its outputs first.
        for end in [len(stem), *(m.start() for m in reversed(list(re.finditer(r"\.| \(", stem))))]:
            base = stem[:end]
            matches = folded.get(base.lower(), [])
            if base not in media and len(matches) == 1:
                base = matches[0]
            if base in media and _SUFFIX.fullmatch(stem[end:]):
                sides.setdefault(base, []).append(path)
                break
    for stem, recordings in media.items():
        recordings.sort(key=lambda p: (p.suffix.lower() not in VIDEO_EXTENSIONS,
                                       MEDIA_EXTENSIONS.index(p.suffix.lower()), p.name))
        candidates = sides.get(stem, [])
        candidates.sort(key=lambda p: (_FORMATS.index(p.suffix.lower()), os.path.normcase(p.stem) != stem, p.name))
        yield recordings, candidates


def still_missing(item: File, cache: dict[Path, tuple[int, set[Path]]] | None = None) -> bool:
    """Never queue a changed recording or one with a newly arrived transcript."""
    try:
        if not ready(item):
            return False
        folder = item.media.parent
        revision = folder.stat().st_mtime_ns
        if cache is None:
            cache = {}
        if folder not in cache or cache[folder][0] != revision:
            missing = set()
            for files, sides in _groups(list(folder.iterdir())):
                if not sides:
                    for path in files:
                        try:
                            _stamp(path)
                        except OSError:
                            continue
                        missing.add(path)
                        break
            cache[folder] = revision, missing
        return item.media in cache[folder][1]
    except OSError:
        return False


def _pair(row: tuple) -> Pair:
    media, stamp, side, side_stamp = row
    return Pair(Path(media), stamp, Path(side), side_stamp)


def _store(db: sqlite3.Connection, scope: Scope, pair: Pair, recordings: list[Path],
           rows: list, cancel: Event) -> bool:
    key = uuid4().hex
    with db:
        # Cancellation after promotion must not leave the old recording searchable too.
        db.executemany("DELETE FROM pairs WHERE token=? AND media=?",
                       ((scope.token, str(path)) for path in recordings))
        db.execute("DELETE FROM pairs WHERE token=? AND side=?", (scope.token, str(pair.side)))
        inserted = db.execute("""INSERT INTO pairs(id,token,media,stamp,side,side_stamp)
            SELECT ?,token,?,?,?,? FROM folder WHERE token=?""",
            (key, str(pair.media), pair.stamp, str(pair.side), pair.side_stamp, scope.token))
        if not inserted.rowcount:
            return False
        db.executemany("INSERT INTO cues VALUES(?,?,?,?,?,?)", ((key, *row) for row in rows))
        if cancel.is_set():
            db.rollback()
            return False
    return True


def refresh(scope: Scope, cancel: Event) -> Scan:
    """Commit complete recordings during the walk. Prune only after a complete pass."""
    scan = Scan()
    with closing(_connect()) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS rejected(
            token REFERENCES folder(token) ON DELETE CASCADE, side, stamp, reason, PRIMARY KEY(token,side))""")
        invalid = {path: (stamp, reason) for path, stamp, reason in db.execute(
            "SELECT side,stamp,reason FROM rejected WHERE token=?", (scope.token,))}
        rejected = {}
        old = {row[1]: (row[0], _pair(row[1:])) for row in db.execute(
            "SELECT id,media,stamp,side,side_stamp FROM pairs WHERE token=?", (scope.token,))}
        folders = [scope.root]
        inaccessible: list[Path] = []
        while folders:
            if cancel.is_set():
                return scan
            folder = folders.pop()
            try:
                _directory(folder, scope.root if folder != scope.root else None)
                entries = list(folder.iterdir())
            except OSError:
                scan.skipped[folder] = "unreadable"
                inaccessible.append(folder)
                continue
            paths = []
            identities = set()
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
                    elif path.suffix.lower() in (*MEDIA_EXTENSIONS, *_FORMATS):
                        paths.append(path)
                        if path.suffix.lower() in MEDIA_EXTENSIONS and getattr(info, "st_ino", 0):
                            identities.add((info.st_dev, info.st_ino))
                except OSError:
                    scan.skipped[path] = "unreadable"
            for recordings, sides in _groups(paths):
                if cancel.is_set():
                    return scan
                for media in recordings:
                    try:
                        stamp = _stamp(media)
                        break
                    except OSError:
                        scan.skipped[media] = "unreadable"
                else:
                    continue
                if not sides:
                    scan.missing.append(File(media, stamp))
                    continue
                for side in sides:
                    if cancel.is_set():
                        return scan
                    side_stamp = ""
                    try:
                        side_stamp = _side_stamp(media, side, identities)
                        prior = old.get(str(media))
                        if (prior and prior[1].side == side and _kept(stamp, prior[1].stamp)
                                and _same_side(side, side_stamp, prior[1].side_stamp)):
                            digest = prior[1].side_stamp.rpartition(":")[2]
                            if prior[1] != Pair(media, stamp, side, f"{side_stamp}:{digest}"):
                                with db:
                                    db.execute("UPDATE pairs SET stamp=?,side_stamp=? WHERE id=?",
                                               (stamp, f"{side_stamp}:{digest}", prior[0]))
                            del old[str(media)]
                        else:
                            previous = invalid.get(str(side))
                            if previous and previous[0] == side_stamp:
                                rejected[str(side)] = previous
                                scan.skipped[side] = previous[1]
                                continue
                            raw = side.read_bytes()
                            pair = Pair(media, stamp, side, f"{side_stamp}:{_digest(raw)}")
                            rows = [(i, start, end, text, normalize_search_text(text))
                                    for i, start, end, text in _cues(side, raw, cancel) if text]
                            if cancel.is_set():
                                return scan
                            if not rows:
                                raise ValueError
                            if not ready(pair, scope.root):
                                raise OSError
                            scan.indexed += _store(db, scope, pair, recordings, rows, cancel)
                        break
                    except OSError:
                        scan.skipped[side] = "unreadable"
                    except (ValueError, RecursionError, OverflowError) as exc:
                        damaged = isinstance(exc, (json.JSONDecodeError, UnicodeError, RecursionError))
                        reason = "unreadable" if damaged else "untimed"
                        scan.skipped[side] = reason
                        rejected[str(side)] = (side_stamp, reason)
        if not cancel.is_set():
            with db:
                stale = [(k,) for k, pair in old.values()
                         if not any(parent in pair.media.parents for parent in inaccessible)]
                db.executemany("DELETE FROM pairs WHERE id=?", stale)
                if invalid != rejected:
                    db.execute("DELETE FROM rejected WHERE token=?", (scope.token,))
                    db.executemany("INSERT INTO rejected SELECT token,?,?,? FROM folder WHERE token=?",
                                   ((p, *failure, scope.token) for p, failure in rejected.items()))
    return scan


def verify(scope: Scope, hit: Hit) -> bool:
    with closing(_connect()) as db:
        return ready(hit.pair) and bool(db.execute("SELECT 1 FROM pairs WHERE id=? AND token=?",
                                                   (hit.pair_id, scope.token)).fetchone())


def search(scope: Scope, query: str, limit: int = 101) -> list[Hit]:
    """Literal substring search using the same folded terms as history search."""
    terms = normalize_search_text(query).split()
    if not terms:
        return []
    where = " AND ".join("instr(norm, ?) > 0" for _ in terms)
    hits: list[Hit] = []
    with closing(_connect()) as db:
        pairs = db.execute("""SELECT id,media,stamp,side,side_stamp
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
