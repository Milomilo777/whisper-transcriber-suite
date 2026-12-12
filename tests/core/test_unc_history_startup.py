"""A writable UNC profile should have history on the first launch."""
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from core import history


@pytest.mark.skipif(os.name != "nt", reason="Uses the Windows loopback file share")
def test_new_history_on_a_writable_unc_share(tmp_path):
    if len(tmp_path.drive) != 2 or not tmp_path.drive.endswith(":"):
        pytest.skip("Requires a local temporary directory with a drive letter")
    root = Path(f"\\\\localhost\\{tmp_path.drive[0]}$")
    folder = root / tmp_path.relative_to(tmp_path.anchor)
    try:
        if not folder.samefile(tmp_path):
            pytest.skip("The loopback share does not identify this temporary directory")
    except OSError:
        pytest.skip("Local administrative share unavailable")

    # A real SQLite write and reopen in the same directory, under the same account.
    control = folder / "control.db"
    with closing(sqlite3.connect(control)) as connection:
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("CREATE TABLE probe(value INTEGER)")
        connection.execute("INSERT INTO probe VALUES (42)")
        connection.commit()
    with closing(sqlite3.connect(control)) as connection:
        assert connection.execute("SELECT value FROM probe").fetchone() == (42,)

    # Isolate SQLite's Windows mapped-file errors from the pytest process.
    script = """
import sys
from core.history import HistoryDB

with HistoryDB(sys.argv[1]) as history:
    if history.mark_interrupted_on_launch() != 0:
        raise RuntimeError("Unexpected jobs in new history")
    row = history.insert_transcription("meeting.wav")
    if not history.finish_transcription(row, "finished"):
        raise RuntimeError("Could not finish the history row")
with HistoryDB(sys.argv[1]) as history:
    if not history.has_finished_transcription():
        raise RuntimeError("Completed job missing on reopen")
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, str(folder / "history.db")],
        cwd=Path(__file__).resolve().parents[2], capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        text=True, errors="replace", timeout=30,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows drive names")
def test_share_detection_includes_extended_and_mapped_drives(monkeypatch):
    monkeypatch.setattr(history, "_remote_drive", lambda root: root == "M:\\")
    for name in (r"\\server\share\file", r"\\?\UNC\server\share\file",
                 r"M:\folder\file", r"\\?\M:\folder\file"):
        assert history._on_windows_share(Path(name))
    for name in (r"C:\folder\file", r"\\?\C:\folder\file"):
        assert not history._on_windows_share(Path(name))


def test_share_starts_in_full_sync_rollback_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "_on_windows_share", lambda path: True)
    with history.HistoryDB(tmp_path / "history.db") as db:
        assert db._conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert db._conn.execute("PRAGMA synchronous").fetchone()[0] == 2


def test_active_wal_keeps_committed_rows(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    with history.HistoryDB(path) as owner:
        owner.insert_transcription("first.wav")
        monkeypatch.setattr(history, "_on_windows_share", lambda path: True)
        with history.HistoryDB(path) as second:
            assert second._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert second.list_transcriptions()[0]["file_path"] == "first.wav"
            second.insert_transcription("second.wav")
        assert len(owner.list_transcriptions()) == 2
    with history.HistoryDB(path) as db:
        assert len(db.list_transcriptions()) == 2


def test_incomplete_schema_never_returns_a_broken_connection(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    with monkeypatch.context() as patch:
        patch.setattr(history, "SCHEMA", "CREATE TABLE downloads(status TEXT); INVALID;")
        with pytest.raises(sqlite3.DatabaseError, match="no such table"):
            history.HistoryDB(path)
    path.unlink()  # The failed connection must have released its handle.


def test_existing_history_recovers_from_a_startup_lock(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    monkeypatch.setattr(history, "_on_windows_share", lambda path: True)
    with history.HistoryDB(path) as owner:
        owner.insert_transcription("keep.wav")
        connect = sqlite3.connect
        monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, timeout=0.01, **kw))
        owner._conn.execute("BEGIN EXCLUSIVE")
        with history.HistoryDB(path) as reopened:
            assert reopened.mark_interrupted_on_launch() is None
            owner._conn.rollback()
            assert reopened.list_transcriptions()[0]["file_path"] == "keep.wav"
            reopened.insert_transcription("next.wav")
            assert reopened._instance_lock is not None
            assert len(reopened.list_transcriptions()) == 2
