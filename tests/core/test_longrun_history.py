"""Keep launch-time resume lookups bounded even with many newer completions."""
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from core.history import HistoryDB


@pytest.mark.parametrize("lookup", [
    "list_interrupted_transcriptions",
    "list_resumable_transcription_failures",
])
def test_resume_lookup_does_not_rescan_history_per_candidate(tmp_path, lookup):
    def entries():
        for i in range(100_000):
            if i < 5000 and i % 10 == 0:
                yield f"talk-{i}.wav", "error", '{"resume_checkpoint_id":"abcdef1234567890abcdef1234567890"}'
            elif i < 5000 and i % 10 == 1:
                yield f"talk-{i}.wav", "interrupted", "{}"
            else:
                yield f"talk-{i}.wav", "finished", "{}"

    with TemporaryDirectory(dir=tmp_path) as folder, HistoryDB(Path(folder) / "history.db") as db:
        with db._txn() as conn:
            conn.executemany(
                "INSERT INTO transcriptions(file_path, status, run_options) VALUES (?, ?, ?)", entries()
            )

        # Allow even a full scan at 100 SQLite instructions per history row.
        # Abort repeated scans early without relying on the speed of the host.
        steps = 0

        def over_budget():
            nonlocal steps
            steps += 10_000
            return steps > 10_000_000

        db._conn.set_progress_handler(over_budget, 10_000)
        try:
            rows = getattr(db, lookup)()
        except sqlite3.OperationalError:
            if steps > 10_000_000:
                pytest.fail(f"{lookup} exceeded 10 million SQLite instructions for 100,000 rows")
            raise
        finally:
            db._conn.set_progress_handler(None, 0)
        assert len(rows) == 500


def test_opening_existing_history_indexes_recovery_without_changing_rows(tmp_path):
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        db.insert_transcription("older.wav")
        db.mark_interrupted()
        before = db.list_transcriptions()
        with db._txn() as conn:
            conn.execute("DROP INDEX IF EXISTS idx_transcriptions_file_id")
    with HistoryDB(path) as db:
        columns = db._conn.execute("PRAGMA index_info(idx_transcriptions_file_id)")
        assert [row["name"] for row in columns] == ["file_path", "id"]
        assert db.list_transcriptions() == before
