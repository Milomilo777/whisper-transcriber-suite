"""SQLite history of downloads + transcriptions.

Schema is created on first open and is idempotent. Database lives at
``user_data_dir() / "history.db"``. Calls are cheap (one connection per
HistoryDB instance) and use ``with conn`` blocks to commit-or-rollback.

The Tk app does not call this from the main thread for long queries — but
small writes (insert / mark_finished / mark_interrupted) are fast enough.
"""
from __future__ import annotations

import errno
import heapq
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unicodedata
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote
from urllib.request import pathname2url

from .config import user_data_dir
from .paths import (
    saved_device, is_other_form, names_alias_unicode_forms, path_key, same_existing_file, same_file, unique_other_form_key,
)

logger = logging.getLogger(__name__)


# One lock for every HistoryDB in this process. SQLite serialises writes
# between connections itself, but only by making the loser wait out its
# busy timeout; the download and transcription services each hold their own
# HistoryDB instance, so a per-instance lock would not stop their worker
# threads from contending at the SQLite layer and surfacing "database is
# locked" to callers that swallow it. Sharing the lock keeps in-process
# writers strictly queued (and stats()/list_* consistent with them).
_WRITE_LOCK = threading.Lock()

#: ``error`` text of a transcription row whose job the user ended by quitting
#: the app (see ``HistoryDB.mark_transcriptions_closed_by_user``). A crash
#: leaves no text there, which is how the resume offer tells the two apart.
EXIT_REASON = "app closed"


SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    title TEXT,
    folder TEXT,
    format_label TEXT,
    status TEXT NOT NULL,
    started_at INTEGER,
    finished_at INTEGER,
    output_paths TEXT,
    detected_language TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS transcriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path TEXT NOT NULL,
    model TEXT,
    status TEXT NOT NULL,
    started_at INTEGER,
    finished_at INTEGER,
    duration_seconds REAL,
    language TEXT,
    output_paths TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_downloads_status ON downloads(status);
CREATE INDEX IF NOT EXISTS idx_transcriptions_status ON transcriptions(status);
CREATE INDEX IF NOT EXISTS idx_transcriptions_file_id ON transcriptions(file_path, id);
CREATE TABLE IF NOT EXISTS local_dispatches (
    dispatch_id INTEGER PRIMARY KEY,
    transcription_id INTEGER NOT NULL UNIQUE
);
CREATE TRIGGER IF NOT EXISTS forget_dispatch AFTER DELETE ON transcriptions
BEGIN
    DELETE FROM local_dispatches WHERE transcription_id = OLD.id;
END;
CREATE TABLE IF NOT EXISTS transcript_comparisons (
    id INTEGER PRIMARY KEY,
    original_key TEXT NOT NULL,
    result_key TEXT NOT NULL,
    original_path TEXT NOT NULL,
    result_path TEXT NOT NULL,
    preferred_path TEXT,
    UNIQUE (original_key, result_key)
);
CREATE INDEX IF NOT EXISTS idx_comparison_result ON transcript_comparisons(result_key);
"""


def default_db_path() -> Path:
    return user_data_dir() / "history.db"


def has_transcript_comparison(path: Path, outputs: Iterable[str]) -> bool:
    """Check indexed comparison keys without opening the History maintenance path."""
    uri = _read_only_uri(str(path.absolute()))
    with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as conn:
        for output in outputs:
            if _comparison_rows(conn, path_key(output)):
                return True
    return False


def _remote_drive(root: str) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    drive_type = ctypes.WinDLL("kernel32").GetDriveTypeW
    drive_type.argtypes = [ctypes.c_wchar_p]
    drive_type.restype = ctypes.c_uint
    return drive_type(root) == 4  # DRIVE_REMOTE


def _on_windows_share(path: Path) -> bool:
    """Recognize UNC names and network drives, including extended paths."""
    if os.name != "nt":
        return False
    drive = path.absolute().drive
    if drive.startswith("\\\\?\\"):
        drive = drive[4:]
        if drive.upper().startswith("UNC\\"):
            return True
    return drive.startswith("\\\\") or _remote_drive(drive + "\\")


def _legacy_history_busy(source: Path) -> bool:
    # Pre-rebrand releases have no instance lock. Check before our own
    # read-only connection opens the database and its WAL sidecars.
    if sys.platform == "linux":
        # WAL sidecars survive crashes. SQLite keeps a shared database
        # lock while the connection is active, even between transactions.
        try:
            entry = source.stat()
            device = f"{os.major(entry.st_dev):02x}:{os.minor(entry.st_dev):02x}"
            with open("/proc/locks", encoding="ascii") as locks:
                return any(f"{device}:{entry.st_ino}" in line.split() for line in locks)
        except OSError:
            pass
    if os.name != "nt":
        return Path(str(source) + "-shm").exists()
    import _winapi

    try:
        handle = _winapi.CreateFile(str(source), 0x80000000, 0, 0, 3, 0, 0)
    except OSError:
        return True
    _winapi.CloseHandle(handle)
    return False


def import_legacy_history(source: Path, destination: Path, source_key: str) -> None:
    """Merge one legacy snapshot and its retry receipt in ONE transaction.

    Never back up directly over the destination: it may already contain new
    jobs. A read-only source connection includes committed WAL rows without
    copying unrelated generations of the database and its sidecars.
    """
    if destination.exists() and os.path.samefile(source, destination):
        raise ValueError("Legacy history source and destination are the same file")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".history-migration-", dir=destination.parent) as folder:
        snapshot_path = Path(folder) / "snapshot.db"
        deadline = time.monotonic() + 5

        def check_deadline(_status: int, _remaining: int, _total: int) -> None:
            if time.monotonic() >= deadline:
                raise TimeoutError("Legacy history snapshot timed out")

        busy = _legacy_history_busy(source)
        with closing(sqlite3.connect(_read_only_uri(str(source)), uri=True)) as original:
            with closing(sqlite3.connect(snapshot_path)) as snapshot:
                original.backup(snapshot, pages=64, progress=check_deadline, sleep=0.02)
                if snapshot.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise sqlite3.DatabaseError("Legacy history snapshot is damaged")
                if busy:
                    columns = {r[1] for r in snapshot.execute("PRAGMA table_info(transcriptions)")}
                    if "status" in columns and "run_options" not in columns and snapshot.execute(
                        "SELECT 1 FROM transcriptions WHERE status IN ('running','waiting') LIMIT 1"
                    ).fetchone():
                        raise OSError("Previous version may still be transcribing; retry on next launch")
                _merge_legacy_history(snapshot, destination, source_key)


def _free_legacy_id(snapshot: sqlite3.Connection, connection: sqlite3.Connection, table: str) -> int:
    """Find a positive gap when the source already uses SQLite's largest ID."""
    candidate = 1
    for value in heapq.merge(
        (row[0] for row in snapshot.execute(f'SELECT id FROM "{table}" ORDER BY id')),
        (row[0] for row in connection.execute(f'SELECT id FROM "{table}" ORDER BY id')),
    ):
        if value < candidate:
            continue
        if value > candidate:
            return candidate
        candidate += 1
    if candidate > (1 << 63) - 1:
        raise ValueError("No available history IDs; keeping the source for retry")
    return candidate


def _insert_job(conn: sqlite3.Connection, table: str, columns: str, values: tuple[Any, ...]) -> sqlite3.Cursor:
    """Keep imported IDs, including the maximum that exhausts AUTOINCREMENT."""
    marks = ",".join("?" for _ in values)
    try:
        return conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", values)
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_FULL:
            raise
        # SQLITE_FULL rolls back the failed insert. Serialize gap selection
        # with other writers and propagate genuine storage failures.
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        if not conn.execute(
            "SELECT 1 FROM sqlite_sequence WHERE name=? AND seq=?", (table, (1 << 63) - 1),
        ).fetchone():
            raise
        next_id = conn.execute(
            f"SELECT COALESCE(MAX(id), 0) + 1 FROM {table} WHERE id > 0 AND id < ?",
            ((1 << 63) - 1,),
        ).fetchone()[0]
        if next_id == (1 << 63) - 1:
            next_id = _free_legacy_id(conn, conn, table)
        return conn.execute(f"INSERT INTO {table} (id,{columns}) VALUES (?,{marks})", (next_id, *values))


def _merge_legacy_history(snapshot: sqlite3.Connection, destination: Path, source_key: str) -> None:
    if not snapshot.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name IN ('downloads', 'transcriptions')"
    ).fetchone():
        raise ValueError("Legacy database has no history tables; keeping the source for retry")
    with HistoryDB(destination) as database:
        # The receipt must not outlive its imported rows after power failure.
        database._conn.execute("PRAGMA synchronous=FULL")
        with database._txn() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS legacy_history_imports (source TEXT PRIMARY KEY)"
            )
            if connection.execute(
                "SELECT 1 FROM legacy_history_imports WHERE source=?", (source_key,),
            ).fetchone():
                return
            for table in ("downloads", "transcriptions"):
                schema = snapshot.execute(f'PRAGMA table_info("{table}")').fetchall()
                columns = [row[1] for row in schema]
                if not columns:
                    continue
                target_columns = {
                    row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')
                }
                id_columns = [row for row in schema if row[1] == "id"]
                if not id_columns or str(id_columns[0][2]).upper() != "INTEGER" or (
                    id_columns[0][5] != 1 or set(columns) - target_columns
                    or any(row[5] and row[1] != "id" for row in schema)
                    or snapshot.execute(
                        f'SELECT 1 FROM "{table}" WHERE typeof(id) != \'integer\' LIMIT 1'
                    ).fetchone() is not None
                ):
                    raise ValueError(f"Unsupported legacy {table} schema; keeping the source for retry")
                names = ','.join('"' + name.replace('"', '""') + '"' for name in columns)
                id_index = columns.index("id")
                source_max = snapshot.execute(f'SELECT MAX(id) FROM "{table}"').fetchone()[0] or 0
                target_max = connection.execute(f'SELECT MAX(id) FROM "{table}"').fetchone()[0] or 0
                next_id = max(source_max, target_max, 0) + 1
                for row in snapshot.execute(f'SELECT {names} FROM "{table}" ORDER BY id'):
                    if connection.execute(
                        f'SELECT 1 FROM "{table}" WHERE id=?', (row[id_index],),
                    ).fetchone():
                        replacement_id = next_id if next_id < (1 << 63) else _free_legacy_id(
                            snapshot, connection, table,
                        )
                        values = tuple(replacement_id if i == id_index else value
                                       for i, value in enumerate(row))
                        next_id += 1
                    else:
                        values = row
                    marks = ','.join('?' for _ in values)
                    connection.execute(
                        f'INSERT INTO "{table}" ({names}) VALUES ({marks})', values,
                    )
            connection.execute("INSERT INTO legacy_history_imports VALUES (?)", (source_key,))


def _read_only_uri(path: str) -> str:
    # Python 3.11's pathname2url drops the UNC root of extended UNC paths.
    if path.upper().startswith("\\\\?\\UNC\\"):
        path = "\\\\" + path[8:]
    if path.startswith("\\\\"):
        # Keep SQLite's empty-authority UNC form across Python URL converters.
        return "file:////" + quote(path[2:].replace("\\", "/"), safe="/") + "?mode=ro"
    return "file:" + pathname2url(path) + "?mode=ro"


def _archive_stamp() -> str:
    """Local time stamp for a corrupt-DB archive name (second resolution)."""
    return time.strftime("%Y%m%d-%H%M%S")


def _unique_archive_path(db_path: str) -> str:
    """Return ``<db_path>.corrupt.<stamp>`` (``-2``, ``-3``, ... appended when
    taken) such that neither it nor its ``-wal`` / ``-shm`` sidecar names
    exist yet. ``os.replace`` overwrites silently, so a name that is only
    unique to the second would let two recoveries within one second destroy
    the first archive."""
    import os as _os
    base = f"{db_path}.corrupt.{_archive_stamp()}"
    candidate = base
    n = 1
    while any(_os.path.lexists(candidate + ext) for ext in ("", "-wal", "-shm")):
        n += 1
        candidate = f"{base}-{n}"
    return candidate


def _is_transient_lock_error(exc: sqlite3.Error) -> bool:
    """True when ``exc`` is lock contention, NOT on-disk corruption.

    ``SQLITE_BUSY`` / ``SQLITE_LOCKED`` only mean another connection (the
    GUI plus a second app instance, or a worker) currently holds the DB;
    the file itself can be perfectly healthy. Treating a lock as
    corruption would rename a good ``history.db`` to ``.corrupt`` and
    recreate it empty — silently losing the user's entire history
    because two processes overlapped for a moment. The error *name* is
    authoritative (``sqlite3`` attaches it on 3.11+); the message check
    is a fallback for manually-constructed errors.
    """
    name = str(getattr(exc, "sqlite_errorname", "") or "")
    if name.startswith(("SQLITE_BUSY", "SQLITE_LOCKED")):
        return True
    message = str(exc).lower()
    return (
        "database is locked" in message
        or "database table is locked" in message
        or "database schema is locked" in message
    )


def _is_corruption_error(exc: sqlite3.Error) -> bool:
    """True only for errors that mean the file itself is unreadable.

    ``SQLITE_IOERR`` / ``SQLITE_CANTOPEN`` / ``SQLITE_PERM`` / ``SQLITE_FULL``
    are transient or environmental: antivirus, a network share, or a full
    disk can make one read fail while the file is perfectly healthy.
    Renaming the DB to ``.corrupt`` for those costs the user their entire
    history — the same reasoning that exempts lock errors in
    :func:`_is_transient_lock_error`. Only corruption-class errors get the
    recover-aside treatment.
    """
    name = str(getattr(exc, "sqlite_errorname", "") or "")
    if name.startswith(("SQLITE_CORRUPT", "SQLITE_NOTADB")):
        return True
    message = str(exc).lower()
    return (
        "database disk image is malformed" in message
        or "file is not a database" in message
        or "malformed database schema" in message
    )


def _comparison_key(key: str, path: str) -> str:
    if sys.platform == "darwin":
        # Keep a searchable folded prefix and a case-preserving suffix.
        # The length makes the delimiter unambiguous inside a file name.
        return f"mac:{len(key)}:{key}:" + os.path.realpath(path)
    # Reserve a separate namespace for new Windows keys. A legacy
    # lowercased key may already occupy the slot for a different file.
    return "win:" + key if sys.platform == "win32" else key


def _comparison_rows(conn: sqlite3.Connection, key: str) -> list[sqlite3.Row]:
    """Indexed candidates, including older Windows keys. Check the paths before use."""
    if sys.platform == "darwin":
        prefix = f"mac:{len(key)}:{key}"
        # ':' and ';' are adjacent under SQLite's default binary collation.
        bounds = key, prefix + ":", prefix + ";"
        return conn.execute(
            "SELECT * FROM transcript_comparisons WHERE original_key=? OR "
            "(original_key>=? AND original_key<?) OR result_key=? OR "
            "(result_key>=? AND result_key<?) "
            "ORDER BY (result_key=? OR (result_key>=? AND result_key<?)) DESC, id DESC",
            bounds * 3,
        ).fetchall()
    keys = _comparison_key(key, key), key.lower() if sys.platform == "win32" else key
    return conn.execute(
        "SELECT * FROM transcript_comparisons WHERE original_key IN (?, ?) OR result_key IN (?, ?) "
        "ORDER BY (result_key IN (?, ?)) DESC, id DESC", keys * 3,
    ).fetchall()


def _matches_transcript(path: str, stored: str, *, other_form: bool = False) -> bool:
    key, candidate = path_key(path), path_key(stored)
    if key != candidate and not (other_form and is_other_form(key, candidate)):
        return False
    try:
        return same_existing_file(path, stored)
    except FileNotFoundError:
        if sys.platform == "darwin" and key == candidate:
            # Different case can identify a separate, now offline file.
            return os.path.realpath(path) == os.path.realpath(stored)
        return True  # Keep the unique spelling fallback for offline files.
    except OSError:
        return False


def _comparisons_for_path(conn: sqlite3.Connection, path: str) -> list[sqlite3.Row]:
    """Use the same path matching rules for reading and invalidating votes."""
    key = path_key(path)
    matches = [row for row in _comparison_rows(conn, key) if any(
        _matches_transcript(path, row[side + "_path"]) for side in ("result", "original")
    )]
    if matches or not names_alias_unicode_forms():
        return matches
    stored = conn.execute(
        "SELECT original_key FROM transcript_comparisons UNION SELECT result_key FROM transcript_comparisons"
    )
    def folded(value: str) -> str:
        if value.startswith("mac:"):
            _, length, rest = value.split(":", 2)
            return rest[:int(length)]
        return value

    other = unique_other_form_key(key, (folded(name[0]) for name in stored))
    if other is None:
        return []
    return [row for row in _comparison_rows(conn, other) if any(
        _matches_transcript(path, row[side + "_path"], other_form=True) for side in ("result", "original")
    )]


class _Connection(sqlite3.Connection):
    """Opens the transaction of an INSERT itself.

    Python compares the first word with the C library's ``tolower``. In a Turkish system language on
    Linux that leaves the I of INSERT as it is, so the row was saved at once and no rollback removed it.
    """

    def _open_transaction(self, sql: str) -> None:
        if sql.lstrip()[:6].upper() == "INSERT" and not self.in_transaction:
            super().execute("BEGIN")

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        self._open_transaction(sql)
        return super().execute(sql, *args)

    def executemany(self, sql: str, *args: Any) -> sqlite3.Cursor:
        self._open_transaction(sql)
        return super().executemany(sql, *args)


class WaitingJobUnavailable(sqlite3.OperationalError):
    """The queued row no longer belongs to this dispatch."""


class HistoryDB:
    def __init__(self, path: str | Path | None = None, *,
                 recover_corrupt: bool = True) -> None:
        self.path: Path = Path(path) if path else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False — the transcription / download
        # services dispatch from worker threads, not the Tk main
        # thread. Without this flag every cross-thread insert
        # raises sqlite3.ProgrammingError (silently swallowed by
        # the callers' broad `except Exception`), so the entire
        # history is empty in real usage.
        # Module-level write lock (see _WRITE_LOCK) — the Python
        # connection object is not thread-safe for concurrent write
        # attempts; the lock gives us deterministic queue + commit
        # semantics across every instance in this process, not just
        # this connection.
        self._write_lock = _WRITE_LOCK
        self._pending_finishes: dict[int, dict[str, Any]] = {}
        # Open lock file while this object holds the app-instance lock
        # (see claim_instance_lock); None otherwise.
        self._instance_lock: Any = None
        self._schema_pending = False
        if self.path.exists() or not recover_corrupt:
            # Closing a writable connection after NOTADB can delete a hot WAL
            # without checkpointing it. Inspect existing files read-only first.
            self._conn = sqlite3.connect(
                _read_only_uri(str(self.path.resolve())),
                uri=True, check_same_thread=False,
            )
            self._conn.row_factory = sqlite3.Row
            try:
                if recover_corrupt:
                    self._check_integrity_or_recover()
                else:
                    # Retention cleanup must not replace history with an empty
                    # database and then delete files its archived rows named.
                    row = self._conn.execute("PRAGMA integrity_check").fetchone()
                    if row is None or str(row[0]).lower() != "ok":
                        raise sqlite3.DatabaseError("History database requires recovery")
            finally:
                self.close()
        established = self.path.exists() and self.path.stat().st_size > 0
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, factory=_Connection)
        self._conn.row_factory = sqlite3.Row
        try:
            self._setup_pragmas()
            self._create_schema()
        except sqlite3.Error as exc:
            if established and _is_transient_lock_error(exc):
                logger.warning("History schema check deferred while the database is locked")
                self._schema_pending = True
                return
            self.close()
            raise

    def _create_schema(self) -> None:
        try:
            with self._conn:
                self._conn.executescript(SCHEMA)
        except sqlite3.Error as e:
            # Defer a locked upgrade even if only the dispatch table or trigger is missing.
            if _is_transient_lock_error(e):
                raise
            logger.exception("history.db schema creation failed: %s", e)
            self._conn.execute("SELECT transcription_id, dispatch_id FROM local_dispatches LIMIT 0")
            if not self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='forget_dispatch'"
            ).fetchone():
                raise
        self._migrate_schema()
        # Do not give callers a partially initialized database after an I/O
        # error. Compile queries against the tables and migrated columns.
        self._conn.execute("SELECT word_count, task, speed_x, device, run_options FROM transcriptions LIMIT 0")
        self._conn.execute("SELECT status, media_info, transcript_pending FROM downloads LIMIT 0")
        self._conn.execute("SELECT preferred_path FROM transcript_comparisons LIMIT 0")

    def _setup_pragmas(self) -> None:
        """Enable WAL mode (audit D2) and the matching synchronous level.

        WAL lets a read proceed while a write is in-flight and recovers
        automatically after a crash; the default DELETE journal locks the
        whole DB during writes and can leave the file unopenable after a
        hard reset mid-write. NORMAL sync is the standard WAL trade-off —
        slightly weaker durability than FULL but no fsync per commit.

        WAL is not always granted (redirected/network ``user_data_dir``,
        some VFS): SQLite does not raise then, it simply keeps the rollback
        journal and *returns* the mode. NORMAL sync is only corruption-safe
        in WAL mode, so FULL is kept for the rollback journal instead of
        silently weakening it.
        """
        if _on_windows_share(self.path):
            # SMB can accept WAL and fail only on the first schema write.
            # Leave an existing WAL to SQLite and its current clients.
            self._conn.execute("PRAGMA synchronous=FULL")
            if self._conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                self._conn.execute("PRAGMA journal_mode=DELETE").fetchone()
            return
        try:
            row = self._conn.execute("PRAGMA journal_mode=WAL").fetchone()
            mode = str(row[0]).lower() if row is not None else ""
            if mode == "wal":
                self._conn.execute("PRAGMA synchronous=NORMAL")
            else:
                logger.warning(
                    "history.db WAL not enabled (journal_mode=%r); "
                    "keeping synchronous=FULL for the rollback journal.",
                    mode,
                )
                self._conn.execute("PRAGMA synchronous=FULL")
        except sqlite3.Error as e:
            logger.exception("history.db PRAGMA setup failed: %s", e)

    def _migrate_schema(self) -> None:
        """Idempotent ADD COLUMN migrations guarded by a PRAGMA table_info
        check (SQLite has no ``ADD COLUMN IF NOT EXISTS``). Safe to run on
        every open: a column already present is skipped.

        P4-4: ``transcriptions.word_count`` — total words in the produced
        transcript text (INTEGER, default 0), populated by
        ``finish_transcription``.
        """
        try:
            cols = {
                row[1]
                for row in self._conn.execute(
                    "PRAGMA table_info(transcriptions)"
                ).fetchall()
            }
            if "word_count" not in cols:
                with self._conn:
                    self._conn.execute(
                        "ALTER TABLE transcriptions "
                        "ADD COLUMN word_count INTEGER DEFAULT 0"
                    )
            # ``task``: the Whisper task of the run, "transcribe" or
            # "translate" (English text straight from the speech).
            if "task" not in cols:
                with self._conn:
                    self._conn.execute(
                        "ALTER TABLE transcriptions "
                        "ADD COLUMN task TEXT DEFAULT 'transcribe'"
                    )
            # ``speed_x``: the finished run's overall speed (audio seconds per
            # decode second, core.speed_meter); 0 = not measured. ``device``:
            # what it ran on ("cpu", "cuda", ...), "" when unknown.
            if "speed_x" not in cols:
                with self._conn:
                    self._conn.execute(
                        "ALTER TABLE transcriptions "
                        "ADD COLUMN speed_x REAL DEFAULT 0"
                    )
            if "device" not in cols:
                with self._conn:
                    self._conn.execute(
                        "ALTER TABLE transcriptions "
                        "ADD COLUMN device TEXT DEFAULT ''"
                    )
            # ``run_options``: JSON of the options a crash-resume needs back
            # (core.task.task_run_options: time range, mixed languages); "" =
            # a plain run.
            if "run_options" not in cols:
                with self._conn:
                    self._conn.execute(
                        "ALTER TABLE transcriptions "
                        "ADD COLUMN run_options TEXT DEFAULT ''"
                    )
            if "source_stamp" not in cols:
                with self._conn:
                    self._conn.execute("ALTER TABLE transcriptions ADD COLUMN source_stamp TEXT")
            # The transfer owns its reuse evidence and outstanding request.
            # Deleting the row clears both. Only pre-migration rows have NULL
            # evidence, which permits a less certain, user-confirmed match.
            cols = {row[1] for row in self._conn.execute("PRAGMA table_info(downloads)")}
            with self._conn:
                if "queue_options" not in cols:
                    self._conn.execute("ALTER TABLE downloads ADD COLUMN queue_options TEXT")
                if "media_info" not in cols:
                    self._conn.execute("ALTER TABLE downloads ADD COLUMN media_info TEXT")
                if "transcript_pending" not in cols:
                    self._conn.execute(
                        "ALTER TABLE downloads ADD COLUMN transcript_pending INTEGER NOT NULL DEFAULT 0"
                    )
                self._conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_downloads_finished_url "
                    "ON downloads(url) WHERE status='finished'"
                )
                self._conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_downloads_pending "
                    "ON downloads(id) WHERE transcript_pending=1"
                )
        except sqlite3.Error as e:
            logger.exception("history.db column migration failed: %s", e)

    def _check_integrity_or_recover(self) -> None:
        """Run ``PRAGMA integrity_check``. On a non-``ok`` result, close the
        read-only connection, archive the DB and its sidecars to
        ``history.db.corrupt.<timestamp>`` (see :func:`_unique_archive_path`),
        then recreate it fresh. The
        user loses history but the app launches; trade-off chosen over a
        launch crash.

        A badly-mangled file makes the PRAGMA itself raise
        ``sqlite3.DatabaseError`` ("file is not a database") rather than
        returning a non-``ok`` row — that is ALSO corruption and must trigger
        the same recover-aside, otherwise every later statement would run
        against a file SQLite cannot read at all.

        A LOCK error is deliberately NOT corruption (see
        :func:`_is_transient_lock_error`), and neither is a transient
        environmental failure (see :func:`_is_corruption_error`): another
        connection merely holding the DB, or one unreadable page during an
        antivirus scan / network hiccup / full disk, must never cost the
        user their history.
        """
        try:
            # A cursor left open holds the file, and Windows then refuses to move it aside.
            with closing(self._conn.execute("PRAGMA integrity_check")) as cursor:
                row = cursor.fetchone()
        except sqlite3.Error as e:
            if _is_transient_lock_error(e):
                logger.warning(
                    "history.db is locked by another connection (%s); "
                    "skipping this open's integrity_check instead of "
                    "treating a healthy DB as corrupt.", e,
                )
                return
            if not _is_corruption_error(e):
                logger.error(
                    "history.db integrity_check raised a non-corruption "
                    "error (%s); leaving the database in place and skipping "
                    "the check instead of renaming a healthy history aside.",
                    e,
                )
                return
            logger.error(
                "history.db integrity_check raised (%s); treating as "
                "corruption and recovering.", e,
            )
            self._recover_corrupt_db(str(e))
            return
        if row is None:
            return
        result = (str(row[0]) if not hasattr(row, "keys")
                  else str(list(row)[0])).lower()
        if result == "ok":
            return
        if "index " in result:
            if self._rebuild_indexes():
                return
        logger.error(
            "history.db failed integrity_check (%s); moving it aside and "
            "recreating.", result,
        )
        self._recover_corrupt_db(result)

    def _rebuild_indexes(self) -> bool:
        """An index that disagrees with its table has lost no row: rebuild it.

        False when the file still fails the check afterwards. A locked file is
        left for a later launch.
        """
        try:
            with closing(sqlite3.connect(str(self.path))) as conn:
                conn.execute("REINDEX")
                conn.commit()
                row = conn.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.Error as e:
            logger.warning("history.db indexes could not be rebuilt: %s", e)
            return _is_transient_lock_error(e)
        if row is None or str(row[0]).lower() != "ok":
            return False
        logger.warning("history.db had a damaged index; rebuilt it")
        return True

    def _recover_corrupt_db(self, reason: str) -> None:
        """Archive the corrupt DB and sidecars before replacing any originals.

        On failure raise DatabaseError; callers can disable history while its
        original files or a complete durable archive remain available to repair.
        """
        logger.debug("history.db recovery starting (reason=%s)", reason)
        if not self.claim_instance_lock() or self._instance_lock is None:
            raise sqlite3.DatabaseError(
                "Cannot preserve damaged history while another instance owns "
                "it or its instance lock is unavailable."
            )
        try:
            self._conn.close()
        except sqlite3.Error:
            pass
        # Never overwrite an earlier archive: a second corruption must not
        # cost the user the first damaged copy (it may still be salvageable).
        corrupt_path = _unique_archive_path(str(self.path))
        copied: list[str] = []
        try:
            from ._checkpoint import _strict_sync

            for ext in ("", "-wal", "-shm"):
                try:
                    source = open(str(self.path) + ext, "rb")
                except FileNotFoundError:
                    if ext:
                        continue
                    raise
                destination = corrupt_path + ext
                with source:
                    with open(destination, "xb") as archive:
                        copied.append(destination)
                        shutil.copyfileobj(source, archive)
                        _strict_sync(archive)
        except OSError as e:
            for destination in copied:
                try:
                    os.unlink(destination)
                except OSError:
                    logger.exception("Could not remove incomplete history archive %s", destination)
            raise sqlite3.DatabaseError(
                "Could not preserve damaged history; its original files "
                "have been left in place."
            ) from e
        # Every file is now archived durably. Keep the original main until its
        # sidecars are gone so a failed isolation cannot attach an old WAL to a
        # newly created database. The archived group is never removed here.
        for ext in ("-wal", "-shm", ""):
            try:
                os.unlink(str(self.path) + ext)
            except FileNotFoundError:
                continue
            except OSError as e:
                raise sqlite3.DatabaseError(
                    f"History is preserved at {corrupt_path}, but its original "
                    "files could not be isolated safely."
                ) from e
        logger.warning(
            "history.db was corrupt (%s); archived to %s, starting a fresh history.",
            reason, corrupt_path,
        )
        # Reopen fresh.
        self._conn = sqlite3.connect(
            str(self.path), check_same_thread=False, factory=_Connection
        )
        self._conn.row_factory = sqlite3.Row
        self._setup_pragmas()

    def defer_finish(self, row_id: int, *, receipt: Path | None = None, **fields: Any) -> None:
        """Finish the row at the next write that works; *receipt* is then no longer needed."""
        with self._write_lock:
            self._pending_finishes[row_id] = {"receipt": receipt, **fields}

    def _retry_finishes(self) -> None:
        from . import output_receipt

        # Detach before retrying: each retry itself commits a transaction.
        with self._write_lock:
            pending, self._pending_finishes = self._pending_finishes, {}
        failed = {}
        for row_id, fields in pending.items():
            try:
                self.mark_transcription_finished_after_exit(
                    row_id, **{k: v for k, v in fields.items() if k != "receipt"})
                output_receipt.discard(fields["receipt"])
            except Exception:
                failed[row_id] = fields
                logger.warning("History finish still pending for row %s", row_id, exc_info=True)
        with self._write_lock:
            self._pending_finishes.update(failed)

    def close(self) -> None:
        if self._pending_finishes:
            self._retry_finishes()
        # Every write path serialises on _write_lock; closing without it
        # can tear down the shared connection while a worker thread is
        # between execute() and commit() inside _txn(), losing a
        # just-finished write the caller already believes is durable.
        with self._write_lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
        lock, self._instance_lock = self._instance_lock, None
        if lock is not None:
            lock.close()  # closing the handle releases the OS lock

    def claim_instance_lock(self) -> bool:
        """Register every window for its lifetime. Only a solo launch can sweep.

        Reuse numbered slots, keeping the first slot compatible with older
        versions. A crash releases the OS lock. Never unlink a slot: another
        process might already have the same file open.
        """
        base = self.path.with_name(self.path.name + ".instance.lock")
        alone = True
        try:
            prefix = base.name + "."
            slots = [base] + [p for p in base.parent.iterdir()
                              if p.name.startswith(prefix) and p.name[len(prefix):].isdigit()]
            for path in slots:
                if self._instance_lock is not None and path == Path(self._instance_lock.name):
                    continue
                try:
                    handle = self._lock_slot(path)
                except OSError as exc:
                    # Preserve the legacy fallback only when locking itself
                    # is unsupported. An incomplete scan proves nothing.
                    if (path == base and self._instance_lock is None and len(slots) == 1
                            and exc.errno == getattr(errno, "ENOLCK", errno.EINVAL)):
                        logger.warning("History locking unavailable on this filesystem: %s", exc)
                        return True
                    raise
                if handle is None:
                    alone = False
                elif self._instance_lock is None:
                    self._instance_lock = handle
                else:
                    handle.close()
                if not alone and self._instance_lock is not None:
                    return False
            if self._instance_lock is None:
                # Every known slot is busy. Try just one new slot: some
                # filesystems report lock denial even for brand new files.
                free = next(i for i in range(1, len(slots) + 1) if base.with_name(prefix + str(i)) not in slots)
                self._instance_lock = self._lock_slot(base.with_name(prefix + str(free)))
            return alone and self._instance_lock is not None
        except OSError as e:
            logger.warning("Cannot verify other History writers for %s (%s)", base, e)
            return False

    @staticmethod
    def _lock_slot(path: Path) -> Any:
        fh = open(path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            fh.close()
            if e.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK,
                           getattr(errno, "EDEADLK", errno.EACCES)):
                return None  # another instance holds it
            raise
        return fh

    def __enter__(self) -> "HistoryDB":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @contextmanager
    def _txn(self):
        # Serialise all writes through _write_lock so concurrent
        # worker-thread inserts (transcription + download services
        # both fire from background threads) never trample each
        # other's commit boundaries.
        try:
            with self._write_lock, self._conn:
                yield self._conn
        except sqlite3.Error as e:
            logger.error("history.db transaction failed: %s", e)
            raise
        if self._pending_finishes:
            self._retry_finishes()

    def _retry_pending_schema(self) -> None:
        if self._schema_pending:
            self._setup_pragmas()
            self._create_schema()
            self._schema_pending = False

    def _register_writer(self, conn: sqlite3.Connection) -> None:
        """Register even non-GUI writers before their running rows become visible."""
        self._retry_pending_schema()
        if self._instance_lock is None:
            # Serialize with a competing launch, including a CLI that never
            # performs a startup sweep or a window whose first scan failed.
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            # False also means a secondary slot was acquired. Only the
            # unsupported-lock fallback can admit a writer without a slot.
            if not self.claim_instance_lock() and self._instance_lock is None:
                raise sqlite3.OperationalError("Could not register this History writer")

    # ----- downloads --------------------------------------------------

    def queue_downloads(self, changes: list[tuple[int, str, str, str, str, str, str]]) -> list[int]:
        """One transaction for a whole picker submission or automatic hold."""
        ids = []
        with self._txn() as conn:
            # Exit waits for this receipt. Queue snapshots can retry, so bound
            # contention with another writer without changing other transactions.
            timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            try:
                conn.execute("PRAGMA busy_timeout=300")
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
            finally:
                conn.execute(f"PRAGMA busy_timeout={timeout}")
            self._register_writer(conn)
            for row, url, title, folder, label, status, options in changes:
                if not row:
                    cur = _insert_job(
                        conn, "downloads", "url,title,folder,format_label,status,queue_options,started_at",
                        (url, title, folder, label, status, options, int(time.time())),
                    )
                    row = int(cur.lastrowid or 0)
                else:
                    updated = conn.execute(
                        "UPDATE downloads SET status=?, queue_options=? WHERE id=?"
                        " AND status IN ('waiting','running','paused')",
                        (status, options or None, row),
                    )
                    if updated.rowcount != 1:
                        row = 0  # A clear or finish won. Never reinsert a removed row.
                ids.append(row)
        return ids

    def save_subtitle_receipts(self, row: int, receipts: dict[str, Any]) -> None:
        """Checkpoint exports without racing a pause, clear or terminal event."""
        with self._txn() as conn:
            conn.execute(
                "UPDATE downloads SET queue_options=json_set(queue_options,'$.subtitle_receipts',json(?))"
                " WHERE id=? AND status IN ('running','paused','waiting') AND json_valid(queue_options)",
                (json.dumps(receipts), row),
            )

    def saved_download_states(self) -> dict[int, str]:
        """An exit receipt must reflect a clear since the last queue refresh."""
        with self._write_lock:
            return dict(self._conn.execute(
                "SELECT id,status FROM downloads WHERE status IN ('waiting','running','paused')"
                " AND queue_options IS NOT NULL"
            ))

    def recovery_download_ids(self) -> set[int]:
        """Snapshot before the delayed launch question. New pauses are live work."""
        with self._write_lock:
            return {r[0] for r in self._conn.execute(
                "SELECT id FROM downloads WHERE status IN ('interrupted','paused')"
                " AND queue_options IS NOT NULL"
            )}

    def interrupted_downloads(self) -> list[dict[str, Any]]:
        # SQLite can contain invalid UTF-8 even in a TEXT column. A single
        # decoding error in fetchall() would conceal every intact neighbour.
        fields = ("url", "title", "folder", "format_label", "queue_options")
        columns = ", ".join(f"CAST({field} AS BLOB) AS {field}" for field in fields)
        text = " AND ".join(f"typeof({field})='text'" for field in fields)
        with self._write_lock:
            rows = self._conn.execute(
                f"SELECT id,status,{columns},({text}) AS valid_text FROM downloads"
                " WHERE status IN ('interrupted','paused')"
                " AND queue_options IS NOT NULL ORDER BY id"
            ).fetchall()
        results = []
        for raw in rows:
            row = dict(raw)
            for field in fields:
                data = raw[field]
                if data is not None:
                    try:
                        row[field] = data.decode("utf-8")
                    except UnicodeDecodeError:
                        row["valid_text"] = False
                        # Keep the original bytes for the conditional update.
            results.append(row)
        return results

    def mark_damaged_downloads(self, rows: list[dict[str, Any]], reason: str) -> int:
        """Keep a readable error row unless a newer edit, finish or clear won."""
        changed = 0
        with self._txn() as conn:
            self._register_writer(conn)
            for row in rows:
                values = [row[k] for k in ("url", "title", "folder", "format_label")]
                # Escape only unreadable bytes. Never put a malformed TEXT
                # value back where opening History would fail to decode it.
                readable = [v.decode("utf-8", "backslashreplace") if isinstance(v, bytes) else v
                            for v in values]
                changed += conn.execute(
                    "UPDATE downloads SET status='error',finished_at=?,error=?,queue_options=NULL,"
                    " url=?,title=?,folder=?,format_label=? WHERE id=? AND status=?"
                    " AND CAST(url AS BLOB) IS CAST(? AS BLOB)"
                    " AND CAST(title AS BLOB) IS CAST(? AS BLOB)"
                    " AND CAST(folder AS BLOB) IS CAST(? AS BLOB)"
                    " AND CAST(format_label AS BLOB) IS CAST(? AS BLOB)"
                    " AND CAST(queue_options AS BLOB) IS CAST(? AS BLOB)",
                    (int(time.time()), reason, *readable, row["id"], row["status"],
                     *values, row["queue_options"]),
                ).rowcount
        return changed

    def answer_download_offer(self, offered: list[dict[str, Any]], accepted: bool) -> set[int]:
        """History may have been cleared or another run completed during the dialog."""
        claimed = set()
        with self._txn() as conn:
            self._register_writer(conn)
            for row in offered:
                status = "paused" if row["status"] == "paused" else "waiting"
                if conn.execute(
                    "UPDATE downloads SET status=?, queue_options=? WHERE id=? AND status=?"
                    " AND queue_options=? AND url=?",
                    (status if accepted else "cancelled", row["queue_options"] if accepted else None,
                     row["id"], row["status"], row["queue_options"], row["url"]),
                ).rowcount:
                    claimed.add(row["id"])
        return claimed

    def insert_download(self, url: str, title: str = "", folder: str = "",
                        format_label: str = "", started_at: int | None = None) -> int:
        started_at = started_at if started_at is not None else int(time.time())
        with self._txn() as conn:
            self._register_writer(conn)
            cur = _insert_job(
                conn, "downloads", "url, title, folder, format_label, status, started_at",
                (url, title, folder, format_label, "running", started_at),
            )
            return int(cur.lastrowid or 0)

    def reopen_download(self, row_id: int) -> bool:
        """Mark an existing row running again (a paused or retried download
        continues as the same job). Returns True iff the row exists."""
        with self._txn() as conn:
            self._register_writer(conn)
            cur = conn.execute(
                "UPDATE downloads SET status='running', finished_at=NULL, error='',"
                " media_info='{}', transcript_pending=0"
                " WHERE id=?",
                (row_id,),
            )
            return cur.rowcount == 1

    def finish_download(self, row_id: int, status: str,
                        output_paths: Iterable[str] = (),
                        detected_language: str = "",
                        error: str = "", *,
                        media_info: dict[str, Any] | None = None,
                        transcript_pending: bool = False) -> bool:
        """Returns True iff a row was actually updated.

        ``row_id=0`` (the caller's ``insert_download`` failed/was
        swallowed and returned the ``lastrowid or 0`` fallback) or a
        stale id from a recovered/recreated DB would otherwise UPDATE
        zero rows and still return normally -- the caller reports
        success with no durable record of the finished work.
        """
        paths_json = json.dumps(list(output_paths))
        with self._txn() as conn:
            cur = conn.execute(
                "UPDATE downloads SET status=?, finished_at=?, output_paths=?,"
                " detected_language=?, error=?, media_info=?, transcript_pending=?,"
                " queue_options=CASE WHEN ?='paused' THEN queue_options END WHERE id=?",
                (status, int(time.time()), paths_json, detected_language, error,
                 json.dumps(media_info or {}), status == "finished" and transcript_pending, status, row_id),
            )
            if cur.rowcount != 1:
                logger.error(
                    "finish_download(row_id=%s) matched %d rows, expected 1 "
                    "-- the finished download was not persisted.",
                    row_id, cur.rowcount,
                )
            return cur.rowcount == 1

    def set_transcript_pending(self, row_id: int, pending: bool, *,
                               media_info: dict[str, Any] | None = None) -> bool:
        """Record a local retry or receipt without rewriting the transfer."""
        with self._txn() as conn:
            return conn.execute(
                "UPDATE downloads SET transcript_pending=?, media_info=COALESCE(?,media_info)"
                " WHERE id=? AND status='finished'",
                (pending, json.dumps(media_info) if media_info is not None else None, row_id),
            ).rowcount == 1

    def pending_downloads(self) -> list[dict[str, Any]]:
        """Saved media awaiting a manual retry on the next launch."""
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT * FROM downloads WHERE transcript_pending=1 AND status='finished' ORDER BY id DESC"
            ).fetchall()
        return [_download_row(row) for row in rows]

    def playlist_history(self) -> list[dict[str, Any]]:
        """One snapshot for the picker. Check paths only after releasing the DB lock."""
        with self._write_lock:
            rows = self._conn.execute(
                """SELECT url, output_paths, media_info, COALESCE(finished_at, started_at) AS at_time,
                          NULL AS file_path, NULL AS source_stamp, NULL AS run_options, NULL AS word_count,
                          NULL AS completed, NULL AS job
                   FROM downloads WHERE status='finished'
                   UNION ALL
                   SELECT NULL, output_paths, NULL, started_at, file_path, source_stamp, run_options,
                          word_count, COALESCE(finished_at, started_at), id
                   FROM transcriptions WHERE status='finished'
                   ORDER BY at_time"""
            ).fetchall()
        return [_row_to_dict(row, ("output_paths", "media_info", "source_stamp", "run_options")) for row in rows]

    def matching_downloads(self, url: str, *, video_key: tuple[str, str] | None = None) -> list[dict[str, Any]]:
        """Candidates only. The caller checks format, clip bounds and file identity."""
        match = "url=?"
        args = [url]
        if video_key and all(video_key):
            match += (" OR CASE WHEN json_valid(media_info) THEN "
                      "json_extract(media_info, '$.video_key[0]')=? AND "
                      "json_extract(media_info, '$.video_key[1]')=? END")
            args.extend(video_key)
        with self._write_lock:
            rows = self._conn.execute(
                f"SELECT * FROM downloads WHERE ({match}) AND status='finished' ORDER BY id DESC",
                args,
            ).fetchall()
        return [_download_row(row) for row in rows]

    def list_downloads(self, limit: int = 200) -> list[dict[str, Any]]:
        # Serialise the read through _write_lock (same rationale as
        # stats()): list_* runs on the Tk main thread while download /
        # transcription worker threads concurrently run insert_/finish_
        # on the SAME shared self._conn. Two simultaneous executes on one
        # sqlite3.Connection are documented-unsafe and can raise
        # sqlite3.ProgrammingError or return a half-stepped result set.
        with self._write_lock:
            cur = self._conn.execute(
                "SELECT * FROM downloads ORDER BY id DESC LIMIT ?", (limit,)
            )
            return [_download_row(r) for r in cur.fetchall()]

    # ----- transcriptions ---------------------------------------------

    def model_waits(self) -> list[dict[str, Any]]:
        """Undispatched jobs awaiting explicit approval to continue a model download."""
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT * FROM transcriptions WHERE status IN ('model_wait','sample_wait') "
                "ORDER BY COALESCE(CASE WHEN json_valid(run_options) "
                "THEN json_extract(run_options, '$.waiting_order') END, id), id"
            )
            return self._resume_rows(rows)

    def record_waiting_batch(self, jobs: Iterable[tuple[str, str, str, dict[str, Any]]], *,
                             waiting_model: str = "", sample: bool = False) -> list[int]:
        """Keep an accepted batch in queue order before any worker is free."""
        ids = []
        with self._txn() as conn:
            self._register_writer(conn)
            now = int(time.time())
            for path, language, task, options in jobs:
                cur = _insert_job(
                    conn, "transcriptions", "file_path, language, task, status, started_at, run_options, model",
                    (path, language, task, "sample_wait" if sample else "model_wait" if waiting_model else "waiting",
                     now, json.dumps({**options, "queued_only": True}), waiting_model),
                )
                ids.append(int(cur.lastrowid or 0))
        return ids

    def reorder_waiting(self, ids: list[int]) -> None:
        """Permute existing positions so later additions still sort after this queue."""
        with self._txn() as conn:
            conn.executemany(
                "UPDATE transcriptions SET run_options=json_set(run_options, '$.waiting_order', ?) "
                "WHERE id=? AND status IN ('waiting','interrupted','model_wait','sample_wait') "
                "AND json_extract(run_options, '$.queued_only')=1",
                zip(sorted(ids), ids),
            )

    _QUEUED = ("status IN ('waiting','interrupted','model_wait','sample_wait') "
               "AND json_extract(run_options, '$.queued_only')=1")

    def cancel_waiting_transcription(self, row_id: int, *, output_paths: list[str] | None = None) -> None:
        with self._txn() as conn:
            conn.execute(
                "UPDATE transcriptions SET status='cancelled', output_paths=COALESCE(?, output_paths, '[]') "
                "WHERE id=? AND " + self._QUEUED, (json.dumps(output_paths) if output_paths else None, row_id),
            )

    @staticmethod
    def _record_dispatch(conn: sqlite3.Connection, row_id: int) -> None:
        # A queued row can predate a job dispatched before it. Keep this order
        # local to the database, separate from imported transcription IDs.
        conn.execute("INSERT INTO local_dispatches (transcription_id) VALUES (?)", (row_id,))

    def insert_transcription(self, file_path: str, model: str = "",
                             started_at: int | None = None,
                             language: str = "",
                             task: str = "transcribe",
                             run_options: dict[str, Any] | None = None,
                             resume_interrupted_ids: Iterable[int] = (), waiting_id: int = 0) -> int:
        started_at = started_at if started_at is not None else int(time.time())
        # Capture the input before dispatch. The same path can point to another
        # recording by the time the transcript is saved.
        try:
            stat = os.stat(file_path, follow_symlinks=False)
            stamp = json.dumps([saved_device(stat.st_dev), stat.st_ino, stat.st_size, stat.st_mtime_ns])
        except (OSError, ValueError):
            stamp = "[]"  # NULL belongs to recordings dispatched before source stamps.
        with self._txn() as conn:
            self._register_writer(conn)
            if waiting_id:
                changed = conn.execute(
                    "UPDATE transcriptions SET status='running', model=?, started_at=?, language=?, task=?,"
                    " source_stamp=?, run_options=?, error='' WHERE id=? AND file_path=? AND " + self._QUEUED,
                    (model, started_at, language, task, stamp, json.dumps(run_options or {}), waiting_id, file_path),
                ).rowcount
                if changed != 1:
                    raise WaitingJobUnavailable("The waiting transcription is no longer available")
                self._record_dispatch(conn, waiting_id)
                return waiting_id
            cur = _insert_job(
                conn, "transcriptions", "file_path, model, status, started_at, language, task, source_stamp, run_options",
                (file_path, model, "running", started_at, language, task or "transcribe", stamp,
                 json.dumps(run_options) if run_options else ""),
            )
            row_id = int(cur.lastrowid or 0)
            self._record_dispatch(conn, row_id)
            # Both operations must roll back together on a failed dispatch.
            if resume_interrupted_ids:
                conn.executemany(
                    "UPDATE transcriptions SET status='cancelled' WHERE id=? AND status='interrupted'",
                    ((row_id,) for row_id in resume_interrupted_ids),
                )
            return row_id

    def finish_transcription(self, row_id: int, status: str,
                             output_paths: Iterable[str] = (),
                             duration_seconds: float = 0.0,
                             language: str = "",
                             error: str = "",
                             word_count: int = 0,
                             speed_x: float = 0.0,
                             device: str = "",
                             model: str = "",
                             run_options: dict[str, Any] | None = None,
                             waiting_path: str = "") -> bool:
        """Returns True iff a row was actually updated.

        ``speed_x`` / ``device`` record how fast the run went and on what;
        a non-empty ``model`` replaces the model stored at insert time with
        the one the worker reports it actually used; likewise a non-empty
        ``language`` (the detected one) replaces the insert-time value, while
        an empty one — an error/cancel before detection ran — keeps it
        (same COALESCE as mark_transcription_finished_after_exit).

        See finish_download's docstring: an id that matches no row
        (a swallowed insert_transcription failure, or a stale id after
        a corrupt-DB recovery reopened an empty database) must not be
        reported as a successful, durable finish.
        """
        paths = list(output_paths)
        paths_json = json.dumps(paths)
        with self._txn() as conn:
            fresh = False
            if status == "finished" and paths:
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                previous = conn.execute(
                    "SELECT status FROM transcriptions WHERE id=?", (row_id,),
                ).fetchone()
                fresh = previous is not None and previous[0] != "finished"
            cur = conn.execute(
                "UPDATE transcriptions SET status=?, finished_at=?,"
                " output_paths=?, duration_seconds=?,"
                " language=COALESCE(NULLIF(?, ''), language), error=?,"
                " word_count=?, speed_x=?, device=?,"
                " model=COALESCE(NULLIF(?, ''), model),"
                " run_options=COALESCE(?, run_options) WHERE id=?"
                + (" AND file_path=? AND " + self._QUEUED if waiting_path else ""),
                (status, int(time.time()), paths_json, duration_seconds,
                 language, error, int(word_count or 0), float(speed_x or 0.0),
                 str(device or ""), str(model or ""),
                 json.dumps(run_options) if run_options is not None else None, row_id)
                + ((waiting_path,) if waiting_path else ()),
            )
            if cur.rowcount != 1:
                logger.error(
                    "finish_transcription(row_id=%s) matched %d rows, "
                    "expected 1 -- the finished transcription was not "
                    "persisted.", row_id, cur.rowcount,
                )
            elif fresh:
                self._clear_reused_preferences(conn, paths)
            return cur.rowcount == 1

    @staticmethod
    def _clear_reused_preferences(conn: sqlite3.Connection, paths: list[str]) -> None:
        # Only a fresh output invalidates a vote. Reopening or recording the
        # same comparison again must keep the user's choice.
        for path in paths:
            if not isinstance(path, str) or not path.lower().endswith(".json"):
                continue
            try:
                rows = _comparisons_for_path(conn, path)
            except (UnicodeError, ValueError):
                # JSON can store filenames that SQLite TEXT cannot represent
                # as a comparison key. Still save these completed outputs.
                continue
            for row in rows:
                if row["result_path"] == os.path.abspath(path):
                    # Reclaiming a lower numbered result is a new comparison.
                    # Keep the pair, but order it after the older results.
                    conn.execute(
                        "UPDATE transcript_comparisons SET preferred_path=NULL,"
                        " id=(SELECT MAX(id)+1 FROM transcript_comparisons) WHERE id=?", (row["id"],),
                    )
                elif row["preferred_path"]:
                    conn.execute("UPDATE transcript_comparisons SET preferred_path=NULL WHERE id=?", (row["id"],))

    def relocate_transcription_outputs(self, replacements: dict[str, str]) -> int:
        """Commit retained-file locations without changing completion metadata.

        Cleanup may remove the old files only after this returns. Read and
        rewrite under one writer transaction; page by row id to bound memory
        without imposing the history viewer's 200-row limit.
        """
        if not replacements:
            return 0
        locations = {os.path.normcase(os.path.abspath(old)): new
                     for old, new in replacements.items()}
        changed = 0
        with self._txn() as conn:
            # A WAL commit must survive power loss before cleanup removes the
            # old paths, even while another GUI connection keeps the WAL open.
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("BEGIN IMMEDIATE")
            after: int | None = None
            while True:
                if after is None:
                    rows = conn.execute(
                        "SELECT id, output_paths FROM transcriptions ORDER BY id LIMIT 256"
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT id, output_paths FROM transcriptions WHERE id > ? "
                        "ORDER BY id LIMIT 256", (after,),
                    ).fetchall()
                if not rows:
                    break
                for row in rows:
                    paths = json.loads(row["output_paths"]) if row["output_paths"] else []
                    if not isinstance(paths, list):
                        raise ValueError("History output paths are unreadable")
                    updated: list[str] = []
                    for path in paths:
                        if not isinstance(path, str):
                            raise ValueError("History output paths are unreadable")
                        key = os.path.normcase(os.path.abspath(path))
                        updated.append(locations.get(key, path))
                    if updated != paths:
                        conn.execute("UPDATE transcriptions SET output_paths=? WHERE id=?",
                                     (json.dumps(updated), row["id"]))
                        changed += 1
                after = int(rows[-1]["id"])
            self._relocate_comparisons(conn, {os.path.abspath(old): os.path.abspath(new)
                                              for old, new in replacements.items()})
        return changed

    @staticmethod
    def _relocate_comparisons(conn: sqlite3.Connection, destinations: dict[str, str]) -> None:
        by_id: dict[int, sqlite3.Row] = {}
        for path in destinations:
            for row in _comparison_rows(conn, path_key(path)):
                by_id[row["id"]] = row

        def moved(path: str) -> str:
            if path in destinations:
                return destinations[path]
            for old, new in destinations.items():
                if sys.platform == "darwin" and (not os.path.exists(old) or not os.path.exists(path)):
                    continue
                if _matches_transcript(old, path):
                    return new
            return path

        for row in by_id.values():
            original = moved(row["original_path"])
            result = moved(row["result_path"])
            if (original, result) == (row["original_path"], row["result_path"]):
                continue
            original_key, result_key = path_key(original), path_key(result)
            if original_key == result_key and same_file(original, result):
                raise ValueError("Relocation would combine two transcript versions")
            if sys.platform == "win32" and not row["original_key"].startswith("win:"):
                # An older client may have saved its own preference for
                # the same pair. Keep both rows in their original namespaces.
                original_key, result_key = original_key.lower(), result_key.lower()
            else:
                original_key, result_key = _comparison_key(original_key, original), _comparison_key(result_key, result)
            preferred = row["preferred_path"]
            if preferred is not None:
                preferred = moved(preferred)
            conn.execute(
                "UPDATE transcript_comparisons SET original_key = ?, result_key = ?, original_path = ?, "
                "result_path = ?, preferred_path = ? WHERE id = ?",
                (original_key, result_key, original, result, preferred, row["id"]),
            )

    def list_transcriptions(self, limit: int = 200, *, by_id: bool = False) -> list[dict[str, Any]]:
        order = "id DESC" if by_id else "COALESCE(finished_at, started_at) DESC, id DESC"
        with self._write_lock:
            cur = self._conn.execute(
                f"SELECT * FROM transcriptions ORDER BY {order} LIMIT ?", (limit,)
            )
            return [_row_to_dict(r, ("output_paths", "run_options", "source_stamp")) for r in cur.fetchall()]

    def can_infer_outputs(self, row_id: int, paths: list[str], previous: tuple[str, ...]) -> bool:
        """Reject ambiguous crash recovery when another job could own the files.

        Each queue serializes by source, but another window can write the same
        names. Check after finding the files, including jobs still publishing
        and jobs that started first but finished during this attempt.
        """
        with self._write_lock:
            current = self._conn.execute(
                "SELECT file_path, started_at FROM transcriptions WHERE id=?", (row_id,),
            ).fetchone()
            if not current:
                return False
            # Even an old export can reappear with a fresh timestamp after a
            # move. Only probe matching names, outside the database lock.
            def filename(p: str) -> str:
                return unicodedata.normalize("NFC", os.path.basename(p)).lower()

            candidates = {filename(p) for p in paths}
            matching = []
            overlapping = []
            unreported = []
            for row in self._conn.execute(
                "SELECT id, file_path, output_paths, finished_at, status FROM transcriptions WHERE id<>?",
                (row_id,),
            ):
                outputs = _row_to_dict(row, ("output_paths",))["output_paths"]
                claimed = [p for p in outputs if isinstance(p, str)] if isinstance(outputs, list) else []
                matching.extend(p for p in claimed if filename(p) in candidates)
                if (row["id"] > row_id or row["status"] == "running"
                        or (row["finished_at"] or 0) >= current["started_at"]):
                    # History timestamps have second precision. An immediate
                    # rerun can prove its predecessor's outputs were present.
                    if (row["id"] < row_id and row["status"] == "finished"
                            and row["finished_at"] == current["started_at"]
                            and claimed and all(p in previous for p in claimed)):
                        continue
                    overlapping.append(row["file_path"])
                    if not claimed:
                        unreported.append(row["file_path"])
        if any(same_file(current["file_path"], other) for other in overlapping):
            return False
        # A custom layout may omit the recording stem and write into any
        # subfolder. Without a publication receipt, the candidate could
        # belong to an overlapping job outside its immediate directory.
        if unreported:
            def resolved(path: str) -> Path:
                return Path(unicodedata.normalize("NFC", path_key(path)))

            writers = {resolved(os.path.dirname(other) or ".") for other in unreported}
            if any(writers.intersection(resolved(path).parents) for path in paths):
                return False
        return not any(same_file(path, other) for other in matching for path in paths)

    def outputs_for_transcript(self, transcript_path: str) -> list[str] | None:
        """Return only exports recorded alongside this exact transcript."""
        with self._write_lock:
            row = self._conn.execute(
                "SELECT output_paths FROM transcriptions WHERE status='finished' AND EXISTS ("
                "SELECT 1 FROM json_each(CASE WHEN json_valid(output_paths) THEN output_paths END) "
                "WHERE type='text' AND value=?) "
                "ORDER BY COALESCE(finished_at, started_at, 0) DESC, "
                "COALESCE(started_at, 0) DESC, id DESC LIMIT 1",
                (transcript_path,),
            ).fetchone()
        if row is None:
            return None
        paths = _row_to_dict(row, ("output_paths",))["output_paths"]
        return [p for p in paths if isinstance(p, str)] if isinstance(paths, list) else []

    def add_transcript_output(self, transcript_path: str, path: str) -> bool:
        """Record one more export of this exact transcript, in the row that
        :meth:`outputs_for_transcript` reads. False when no run has this transcript."""
        with self._txn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, output_paths FROM transcriptions WHERE status='finished' AND EXISTS ("
                "SELECT 1 FROM json_each(CASE WHEN json_valid(output_paths) THEN output_paths END) "
                "WHERE type='text' AND value=?) "
                "ORDER BY COALESCE(finished_at, started_at, 0) DESC, "
                "COALESCE(started_at, 0) DESC, id DESC LIMIT 1",
                (transcript_path,),
            ).fetchone()
            if row is None:
                return False
            paths = json.loads(row["output_paths"])
            if path not in paths:
                conn.execute("UPDATE transcriptions SET output_paths=? WHERE id=?",
                             (json.dumps([*paths, path]), row["id"]))
        return True

    def iter_transcription_outputs(self) -> Iterable[dict[str, Any]]:
        """Walk all output rows newest first, releasing the lock before yielding."""
        before: int | None = None
        while True:
            with self._write_lock:
                rows = self._conn.execute(
                    "SELECT id, status, output_paths FROM transcriptions "
                    + ("WHERE id < ? " if before is not None else "")
                    + "ORDER BY id DESC LIMIT 512",
                    (before,) if before is not None else (),
                ).fetchall()
            if not rows:
                return
            before = rows[-1]["id"]
            for row in rows:
                yield _row_to_dict(row, ("output_paths",))

    def finished_outputs(self) -> dict[str, list[str]]:
        """Snapshot finished runs for folder import without one query per recording."""
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT file_path, output_paths FROM transcriptions "
                "WHERE status='finished' AND output_paths IS NOT NULL"
            ).fetchall()
        outputs: dict[str, list[str]] = {}
        for row in rows:
            source = row["file_path"]
            paths = _row_to_dict(row, ("output_paths",))["output_paths"]
            if isinstance(source, str) and source and isinstance(paths, list):
                key = os.path.normcase(os.path.abspath(source))
                outputs.setdefault(key, []).extend(p for p in paths if isinstance(p, str) and p)
        return outputs

    def finished_runs_for(self, media_path: str) -> list[dict[str, Any]]:
        """``output_paths`` (a list), ``language`` and ``task`` of each finished run of this media file,
        newest first."""
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT output_paths, language, task FROM transcriptions "
                "WHERE file_path=? AND status='finished' AND output_paths IS NOT NULL "
                "ORDER BY COALESCE(finished_at, started_at, 0) DESC, COALESCE(started_at, 0) DESC, id DESC",
                (media_path,),
            ).fetchall()
        runs = [_row_to_dict(row, ("output_paths",)) for row in rows]
        return [run for run in runs if isinstance(run["output_paths"], list)]

    def media_for_transcript(self, transcript_path: str) -> str | None:
        """Find the source by the exact output path stored in the search index."""
        with self._write_lock:
            row = self._conn.execute(
                "SELECT file_path FROM transcriptions WHERE EXISTS ("
                "SELECT 1 FROM json_each(CASE WHEN json_valid(output_paths) THEN output_paths END) "
                "WHERE type='text' AND value=?) "
                "ORDER BY COALESCE(finished_at, started_at, 0) DESC, COALESCE(started_at, 0) DESC, id DESC LIMIT 1",
                (transcript_path,),
            ).fetchone()
            return row[0] if row and isinstance(row[0], str) and row[0] else None

    def original_recording(self, media_path: str, transcript_path: str) -> int | None:
        """Return the latest output's run ID only for its intact, unclipped source."""
        from .paths import saved_stamp

        with self._write_lock:
            rows = self._conn.execute(
                "SELECT id, file_path, status, task, source_stamp, run_options, output_paths FROM transcriptions "
                "WHERE output_paths IS NOT NULL ORDER BY COALESCE(finished_at, started_at, 0) DESC, "
                "started_at DESC, id DESC"
            )
        # Do not resolve links on unrelated network shares while scanning history.
        def key(path: str) -> str:
            name = os.path.normcase(os.path.normpath(path))
            return name.lower() if sys.platform == "darwin" else name

        target = key(transcript_path)
        while True:
            with self._write_lock:
                page = rows.fetchmany(128)
            if not page:
                return None
            for row in page:
                outputs = _row_to_dict(row, ("output_paths",))["output_paths"]
                if isinstance(outputs, list) and any(isinstance(p, str) and key(p) == target for p in outputs):
                    break
            else:
                continue
            break
        if row["status"] != "finished" or row["task"] != "transcribe" or row["file_path"] != media_path:
            return None
        run = _row_to_dict(row, ("source_stamp", "run_options"))
        options = run["run_options"]
        if options in ("", None):
            options = {}
        if not isinstance(options, dict) or any(k in options for k in ("clip_start", "clip_end", "repair_name")):
            return None
        dispatch = options.get("checkpoint_dispatch", {})
        if not isinstance(dispatch, dict) or dispatch.get("missing_parts") or options.get("audio_track") not in (None, 0):
            return None
        st = os.stat(media_path)
        if st.st_ino and saved_stamp(run["source_stamp"]) == [
            saved_device(st.st_dev), st.st_ino, st.st_size, st.st_mtime_ns,
        ]:
            return row["id"]
        return None

    def audio_track_for_transcript(self, media_path: str, transcript_path: str) -> int | None:
        """Look up the track for this output, including JSON with no cues."""
        from .media_audio import audio_ordinal

        try:
            options = self.run_options_for_transcript(media_path, transcript_path)
        except ValueError:
            return None
        return audio_ordinal(options.get("audio_track"))

    def run_options_for_transcript(self, media_path: str, transcript_path: str) -> dict[str, Any]:
        """Return the latest finished run for this media/output pair, including plain runs."""
        return self.matched_run_options(media_path, transcript_path) or {}

    def matched_run_options(self, media_path: str, transcript_path: str) -> dict[str, Any] | None:
        """Distinguish an unbounded run from no entry. Prefer recorded time to imported IDs."""
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT file_path, output_paths, run_options FROM transcriptions "
                "WHERE status='finished' AND output_paths IS NOT NULL "
                "ORDER BY COALESCE(finished_at, started_at, 0) DESC, COALESCE(started_at, 0) DESC, id DESC",
            )
        while True:
            with self._write_lock:
                page = rows.fetchmany(128)
            if not page:
                return None
            for row in page:
                saved = _row_to_dict(row, ("output_paths", "run_options"))
                outputs, options = saved["output_paths"], saved["run_options"]
                if not isinstance(outputs, list):
                    continue
                # Compare output names first. Do not probe unrelated media
                # on a disconnected drive for every row in the library.
                if transcript_path not in outputs and not any(
                    isinstance(p, str) and p.lower().endswith(".json") and same_file(p, transcript_path)
                    for p in outputs
                ):
                    continue
                saved_media = row["file_path"]
                if not isinstance(saved_media, str) or (saved_media != media_path and not same_file(saved_media, media_path)):
                    continue
                if not row["run_options"]:
                    return {}
                if not isinstance(options, dict):
                    raise ValueError("Invalid transcription options")
                return options

    def record_transcript_comparison(self, original: str, result: str) -> None:
        """Remember two saved files without changing an existing preference."""
        original_key, result_key = path_key(original), path_key(result)
        if original_key == result_key and same_file(original, result):
            raise ValueError("A comparison requires two distinct paths")
        with self._txn() as conn:
            if sys.platform == "win32" and self._comparison_for_pair(conn, original, result) is not None:
                return
            if sys.platform == "darwin" and any(
                _matches_transcript(original, row["original_path"])
                and _matches_transcript(result, row["result_path"])
                for row in _comparison_rows(conn, original_key)
            ):
                return
            conn.execute(
                "INSERT INTO transcript_comparisons (original_key, result_key, original_path, result_path) "
                "VALUES (?, ?, ?, ?) ON CONFLICT (original_key, result_key) DO NOTHING",
                (_comparison_key(original_key, original), _comparison_key(result_key, result),
                 os.path.abspath(original), os.path.abspath(result)),
            )

    def transcript_comparison_for(self, path: str) -> tuple[str, str, str | None] | None:
        """An exact rerun first, otherwise the most recent comparison of the original.

        On macOS a path may arrive in another Unicode normal form than the one stored; see
        :func:`core.paths.unique_other_form_key`. Only a miss tries it, and only one candidate counts.
        """
        with self._write_lock:
            for row in _comparisons_for_path(self._conn, path):
                return row["original_path"], row["result_path"], row["preferred_path"]
        return None

    @staticmethod
    def _comparison_for_pair(conn: sqlite3.Connection, original: str, result: str) -> sqlite3.Row | None:
        """Only accept a matching stored pair, preferring exact keys."""
        original_key = path_key(original)
        for row in _comparison_rows(conn, original_key):
            if (_matches_transcript(original, row["original_path"])
                    and _matches_transcript(result, row["result_path"])):
                return row
        if not names_alias_unicode_forms():
            return None
        found = [row for row in conn.execute("SELECT * FROM transcript_comparisons")
                 if _matches_transcript(original, row["original_path"], other_form=True)
                 and _matches_transcript(result, row["result_path"], other_form=True)]
        return found[0] if len(found) == 1 else None

    def comparison_generation(self, original: str, result: str) -> int:
        """A reused result path receives a new row ID at publication."""
        with self._write_lock:
            row = self._comparison_for_pair(self._conn, original, result)
            if row is None:
                raise LookupError("The comparison no longer exists")
            return int(row["id"])

    def prefer_transcript(self, original: str, result: str, preferred: str | None,
                          *, generation: int | None = None) -> None:
        """Set or clear a preference. Both files and their history rows are retained."""
        with self._txn() as conn:
            row = self._comparison_for_pair(conn, original, result)
            if row is None:
                raise LookupError("The comparison no longer exists")
            if generation is not None and generation != row["id"]:
                raise LookupError("This comparison has changed. Reopen it before choosing a transcript.")
            if preferred is not None:
                pair = (row["original_path"], row["result_path"])
                matches = [path for path in pair if _matches_transcript(preferred, path)]
                if not matches:
                    matches = [path for path in pair if _matches_transcript(preferred, path, other_form=True)]
                if len(matches) != 1:
                    raise ValueError("The preferred file must belong to this comparison")
                preferred = matches[0]
            conn.execute("UPDATE transcript_comparisons SET preferred_path = ? WHERE id = ?", (preferred, row["id"]))

    def recent_finished_languages(self, limit: int = 20) -> list[str]:
        """Detected languages of the last finished jobs, including empty entries in the limit."""
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT language FROM transcriptions WHERE status='finished' "
                "ORDER BY finished_at DESC, id DESC LIMIT ?", (limit,),
            ).fetchall()
            return [str(row[0] or "") for row in rows]

    def has_finished_transcription(self, *, before: int | None = None) -> bool:
        """Read committed history without borrowing the shared write connection."""
        uri = _read_only_uri(str(self.path.absolute()))
        with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as conn:
            row = conn.execute(
                "SELECT 1 FROM transcriptions WHERE status='finished' "
                "AND (? IS NULL OR finished_at IS NULL OR finished_at < ?) LIMIT 1",
                (before, before),
            ).fetchone()
            return row is not None

    def _resume_rows(self, cursor: sqlite3.Cursor) -> list[dict[str, Any]]:
        # Call under _write_lock. SQLite otherwise aborts iteration at the
        # first invalid UTF-8 cell, hiding even the rows after it.
        def decode(raw: bytes) -> str | bytes:
            try:
                return raw.decode()
            except UnicodeDecodeError:
                return raw

        previous = self._conn.text_factory
        try:
            self._conn.text_factory = decode
            result = []
            for row in cursor:
                if any(isinstance(value, bytes) for value in row):
                    continue
                item = _row_to_dict(row, ("output_paths", "run_options"))
                options = item.get("run_options")
                # A JSON integer may be too large for the clip clock.
                if isinstance(options, dict) and any(
                    type(value) is int and value > sys.float_info.max
                    for value in (options.get("clip_start"), options.get("clip_end"))
                ):
                    continue
                result.append(item)
            return result
        finally:
            self._conn.text_factory = previous

    def list_interrupted_transcriptions(self, limit: int = -1) -> list[dict[str, Any]]:
        """Every ``interrupted`` row, newest first, however old.

        The resume offer must not miss an interrupted job just because 200
        newer rows were added since (``list_transcriptions`` pages by recency).
        Include whether a later run finished with matching recorded options
        so the caller can check for any remaining checkpoint before offering it.
        """
        # A waiting job without explicit settings inherits them at dispatch.
        # Compare the recorded choices, including any explicit snapshot and source stamp.
        # Sampling can finish after the queue row was saved. A bare source stamp
        # must still match all three numbers, and a recorded digest stays binding.
        source = "$.checkpoint_dispatch.source_identity"
        completed = (
            "CASE WHEN json_valid(original.run_options) THEN CASE WHEN "
            "json_extract(original.run_options, '$.queued_only')=1 AND "
            f"json_type(original.run_options, '{source}')='array' AND "
            f"json_type(finished.run_options, '{source}.source_identity')='array' AND "
            f"json_type(finished.run_options, '{source}.repair_identity') IS NULL "
            f"THEN json_replace(finished.run_options, '{source}', "
            f"json_extract(finished.run_options, '{source}.source_identity')) "
            "ELSE finished.run_options END ELSE finished.run_options END"
        )
        settings_path = (
            "CASE WHEN json_valid(original.run_options) THEN CASE WHEN "
            "json_extract(original.run_options, '$.queued_only')=1 AND "
            "json_extract(original.run_options, '$.checkpoint_dispatch.settings')='{}' "
            "THEN '$.checkpoint_dispatch.settings' ELSE '$.queued_only' END ELSE '$.queued_only' END"
        )
        with self._write_lock:
            self._retry_pending_schema()
            cur = self._conn.execute(
                "SELECT original.*, EXISTS ("
                " SELECT 1 FROM transcriptions AS finished"
                " LEFT JOIN local_dispatches AS later ON later.transcription_id=finished.id"
                " WHERE finished.status='finished'"
                # A clock rollback cannot turn an earlier finish into a later dispatch.
                # Keep the timeline fallback for pre-migration and imported attempts.
                " AND CASE WHEN attempt.dispatch_id IS NOT NULL"
                " THEN later.dispatch_id > attempt.dispatch_id"
                " ELSE (COALESCE(finished.started_at, finished.finished_at, 0), finished.id)"
                " > (COALESCE(original.started_at, original.finished_at, 0), original.id) END"
                " AND finished.file_path = original.file_path"
                " AND COALESCE(finished.task, 'transcribe') = COALESCE(original.task, 'transcribe')"
                # Each attempt has its own checkpoint owner, even for identical options, and only
                # the run a download started names that download.
                " AND CASE WHEN json_valid(finished.run_options)"
                f" THEN json_remove({completed}, {settings_path}, '$.checkpoint_dispatch.owner',"
                " '$.checkpoint_dispatch.download_id', '$.checkpoint_dispatch.missing_parts',"
                " '$.checkpoint_dispatch.selected', '$.checkpoint_dispatch.offer',"
                " '$.checkpoint_dispatch.retry_checkpoint_id', '$.checkpoint_dispatch.retry_checkpoint_owner')"
                " ELSE COALESCE(finished.run_options, '') END"
                " = CASE WHEN json_valid(original.run_options)"
                f" THEN json_remove(original.run_options, {settings_path}, '$.queued_only', '$.waiting_order',"
                " '$.checkpoint_dispatch.owner',"
                " '$.checkpoint_dispatch.download_id', '$.checkpoint_dispatch.missing_parts',"
                " '$.checkpoint_dispatch.selected', '$.checkpoint_dispatch.offer',"
                " '$.checkpoint_dispatch.retry_checkpoint_id', '$.checkpoint_dispatch.retry_checkpoint_owner')"
                " ELSE COALESCE(original.run_options, '') END"
                " AND (COALESCE(original.language, '') = '' OR finished.language = original.language)"
                " AND (COALESCE(original.model, '') = '' OR finished.model = original.model)"
                ") AS has_matching_finished_run"
                " FROM transcriptions AS original"
                " LEFT JOIN local_dispatches AS attempt ON attempt.transcription_id=original.id"
                " WHERE original.status='interrupted'"
                " ORDER BY COALESCE(original.started_at, original.finished_at, 0) DESC,"
                " original.id DESC LIMIT ?", (limit,)
            )
            return self._resume_rows(cur)

    def list_resumable_transcription_failures(self, limit: int = -1) -> list[dict[str, Any]]:
        """Return the latest failed attempt for each source with a resume offer.

        Launch checks media and receipt availability after this query. A
        default cap here could hide every available job behind missing ones.
        """
        with self._write_lock:
            rows = self._conn.execute(
                "SELECT failed.* FROM transcriptions AS failed WHERE failed.status='error' "
                "AND CASE WHEN json_valid(failed.run_options) "
                "THEN json_type(failed.run_options, '$.resume_checkpoint_id')='text' "
                "OR json_type(failed.run_options, '$.resume_legacy_digest')='text' END "
                "AND NOT EXISTS (SELECT 1 FROM transcriptions AS newer "
                # Import can place much older attempts above current IDs.
                # Break same-second ties by insertion order as before.
                "WHERE newer.file_path=failed.file_path "
                "AND (COALESCE(newer.started_at, newer.finished_at, 0), newer.id) "
                "> (COALESCE(failed.started_at, failed.finished_at, 0), failed.id) "
                # Only a whole-file run can replace a whole-file checkpoint.
                # Legacy or malformed options count as whole-file attempts.
                # A fresh dispatch has not consumed any earlier progress.
                # Only the selected predecessor is superseded at dispatch.
                "AND CASE WHEN json_valid(newer.run_options) THEN ("
                "json_type(newer.run_options, '$.checkpoint_dispatch.owner') IS NULL OR "
                "COALESCE(json_extract(newer.run_options, '$.checkpoint_dispatch.selected'),"
                " json_extract(newer.run_options, '$.checkpoint_dispatch.offer'),"
                " json_extract(newer.run_options, '$.checkpoint_dispatch.retry_checkpoint_id'), '')"
                " = COALESCE(json_extract(failed.run_options, '$.resume_checkpoint_id'),"
                " json_extract(failed.run_options, '$.resume_legacy_digest'))) AND NOT EXISTS ("
                "SELECT 1 FROM json_each(newer.run_options) "
                "WHERE key IN ('clip_start','clip_end') AND type IN ('integer','real') "
                "AND value>0 AND value<=?"
                ") ELSE 1 END) "
                "ORDER BY COALESCE(failed.started_at, failed.finished_at, 0) DESC, "
                "failed.id DESC LIMIT ?", (sys.float_info.max, limit),
            )
            return self._resume_rows(rows)

    def dismiss_failed_resume_offers(
        self, row_ids: Iterable[int], *, expected_receipt: str | None = None,
    ) -> None:
        """Remember a declined offer while keeping the failed run in History."""
        with self._txn() as conn:
            conn.executemany(
                "UPDATE transcriptions SET run_options=json_remove(run_options, '$.resume_checkpoint_id', "
                "'$.resume_legacy_digest') "
                "WHERE status='error' AND id=? AND json_valid(run_options) "
                "AND (? IS NULL OR COALESCE(json_extract(run_options, '$.resume_checkpoint_id'), "
                "json_extract(run_options, '$.resume_legacy_digest'))=?)",
                ((int(row_id), expected_receipt, expected_receipt) for row_id in row_ids),
            )

    # ----- maintenance -------------------------------------------------

    def mark_interrupted(self) -> int:
        """Move every still-running row to ``interrupted``. Returns rows touched."""
        with self._txn() as conn:
            return self._mark_interrupted(conn)

    @staticmethod
    def _mark_interrupted(conn: sqlite3.Connection) -> int:
        d = conn.execute(
            "UPDATE downloads SET status='interrupted' WHERE status IN ('running','waiting')"
        ).rowcount
        t = conn.execute(
            "UPDATE transcriptions SET status='interrupted' WHERE status IN ('running','waiting')"
        ).rowcount
        return int(d) + int(t)

    def mark_interrupted_on_launch(self) -> int | None:
        """:meth:`mark_interrupted`, but only in the app instance that owns
        the history (:meth:`claim_instance_lock`). Returns None, touching
        nothing, while another instance runs: its rows are live."""
        try:
            with self._txn() as conn:
                # Serialize registration with the sweep and other windows' inserts.
                conn.execute("BEGIN IMMEDIATE")
                if not self.claim_instance_lock():
                    return None
                return self._mark_interrupted(conn)
        except sqlite3.Error as exc:
            if not _is_transient_lock_error(exc):
                raise
            logger.warning("History busy at startup, deferring recovery until a later launch")
            return None

    def mark_transcriptions_closed_by_user(self, row_ids: Iterable[int]) -> int:
        """Move the given still-running transcription rows to ``interrupted``
        with :data:`EXIT_REASON`, for an app exit the user confirmed.

        Left as ``running``, those rows would be swept to ``interrupted`` by
        the next launch exactly like a crash, and the resume offer would
        blame "a previous crash". Same status, so the resume scan still
        offers them; only the ``error`` text differs. Rows already finished
        (or not in *row_ids*, e.g. another app instance's) are untouched.
        Returns rows touched.
        """
        ids = [int(i) for i in row_ids if int(i or 0) > 0]
        if not ids:
            return 0
        with self._txn() as conn:
            n = conn.executemany(
                "UPDATE transcriptions SET status='interrupted', error=? "
                "WHERE status IN ('running','waiting') AND id=?",
                ((EXIT_REASON, i) for i in ids),
            ).rowcount
        return int(n)

    def record_interrupted_outputs(self, row_id: int, output_paths: list[str]) -> None:
        """Attach recovered text without retiring a pending restart or changing a settled row."""
        with self._txn() as conn:
            conn.execute(
                "UPDATE transcriptions SET output_paths=? "
                "WHERE id=? AND status IN ('running','waiting','interrupted')",
                (json.dumps(output_paths), row_id),
            )

    def mark_transcription_cancelled_after_exit(self, row_id: int, output_paths: list[str]) -> None:
        """Keep a user's cancellation and any partial exports if Quit beat the next poll."""
        with self._txn() as conn:
            conn.execute(
                "UPDATE transcriptions SET status='cancelled', finished_at=?, output_paths=? "
                "WHERE id=? AND status IN ('running','waiting','interrupted')",
                (int(time.time()), json.dumps(output_paths), row_id),
            )

    def mark_transcription_finished_after_exit(
        self, row_id: int, output_paths: Iterable[str], duration_seconds: float,
        word_count: int, error: str = "", language: str = "",
        speed_x: float = 0.0, device: str = "", model: str = "",
        audio_track: int | None = None, waiting_path: str = "",
    ) -> bool:
        """Finish a row whose job completed while the app was exiting.

        The exit had already moved the row to ``interrupted``; the worker then
        finished and wrote its outputs, so the next launch must not offer to run
        the file again. Touches only a row that is still open (``running``,
        ``waiting`` or ``interrupted``), never a ``cancelled``/``finished`` one. A
        non-empty ``language`` or ``model`` replaces the row's value (an Auto
        job's row starts with ""); an empty one leaves it as it was. Returns True
        iff a row was updated.
        """
        if int(row_id or 0) <= 0:
            return False
        paths = list(output_paths)
        with self._txn() as conn:
            n = conn.execute(
                "UPDATE transcriptions SET status='finished', finished_at=?, output_paths=?,"
                " duration_seconds=?, word_count=?, error=?,"
                " language=COALESCE(NULLIF(?, ''), language), speed_x=?, device=?,"
                " model=COALESCE(NULLIF(?, ''), model)"
                " WHERE id=? AND " + ("file_path=? AND " + self._QUEUED if waiting_path
                                      else "status IN ('running','waiting','interrupted')"),
                (int(time.time()), json.dumps(paths), float(duration_seconds),
                 int(word_count or 0), error, str(language or ""), float(speed_x or 0.0),
                 str(device or ""), str(model or ""), int(row_id)) + ((waiting_path,) if waiting_path else ()),
            ).rowcount
            if n == 1:
                self._clear_reused_preferences(conn, paths)
            if n == 1 and audio_track is not None:
                row = conn.execute("SELECT run_options FROM transcriptions WHERE id=?", (row_id,)).fetchone()
                options = _row_to_dict(row, ("run_options",))["run_options"]
                if options in ("", None):
                    options = {}
                if isinstance(options, dict):
                    options["audio_track"] = audio_track
                    conn.execute("UPDATE transcriptions SET run_options=? WHERE id=?",
                                 (json.dumps(options), row_id))
        return n == 1

    def dismiss_interrupted_transcriptions(self, row_ids: Iterable[int]) -> int:
        """Move the given interrupted transcription rows to ``cancelled``.

        Crash-resume offers interrupted rows once per launch. Without
        this, clicking "No" left them ``interrupted`` so the same
        prompt reappeared on every later launch — the only way to
        clear it was to actually re-run the transcription. Marking the
        declined rows ``cancelled`` (a terminal status the resume scan
        skips and ``stats`` does not count) stops the nag while keeping
        the row in history. Returns rows touched.
        """
        ids = [int(i) for i in row_ids]
        if not ids:
            return 0
        with self._txn() as conn:
            n = conn.executemany(
                "UPDATE transcriptions SET status='cancelled' "
                "WHERE status='interrupted' AND id=?",
                ((i,) for i in ids),
            ).rowcount
        return int(n)

    def stats(self) -> dict[str, Any]:
        """Quick stats for the Statistics dialog.

        Audit A10: this method spans 6 SELECTs. Without holding a
        consistent snapshot, a concurrent insert could land between
        two of them and produce inconsistent totals (downloads_total
        less than downloads_finished, etc.). The lock protects this shared
        connection. An explicit read transaction covers other desktops.
        """
        with self._txn() as conn:
            conn.execute("BEGIN")
            rows = {}
            rows["downloads_total"] = self._conn.execute(
                "SELECT COUNT(*) FROM downloads"
            ).fetchone()[0]
            rows["downloads_finished"] = self._conn.execute(
                "SELECT COUNT(*) FROM downloads WHERE status='finished'"
            ).fetchone()[0]
            rows["transcriptions_total"] = self._conn.execute(
                "SELECT COUNT(*) FROM transcriptions"
            ).fetchone()[0]
            rows["transcriptions_finished"] = self._conn.execute(
                "SELECT COUNT(*) FROM transcriptions WHERE status='finished'"
            ).fetchone()[0]
            rows["transcription_minutes"] = round(
                (self._conn.execute(
                    "SELECT COALESCE(SUM(duration_seconds), 0) FROM transcriptions WHERE status='finished'"
                ).fetchone()[0] or 0) / 60.0,
                1,
            )
            top_langs = self._conn.execute(
                "SELECT language, COUNT(*) c FROM transcriptions "
                "WHERE status='finished' AND language != '' "
                "GROUP BY language ORDER BY c DESC LIMIT 5"
            ).fetchall()
            rows["top_languages"] = [(r[0], int(r[1])) for r in top_langs]
            return rows


def _download_row(row: sqlite3.Row) -> dict[str, Any]:
    data = _row_to_dict(row, ("output_paths", "media_info"))
    # A damaged stamp (including JSON null) must never downgrade to legacy.
    if "media_info" in data and row["media_info"] is not None and not isinstance(data["media_info"], dict):
        data["media_info"] = {}
    return data


def _row_to_dict(row: sqlite3.Row, json_fields: tuple[str, ...]) -> dict[str, Any]:
    out = dict(row)
    for key in json_fields:
        raw = out.get(key)
        if raw:
            try:
                out[key] = json.loads(raw)
            except (TypeError, ValueError, RecursionError):
                pass
    return out
