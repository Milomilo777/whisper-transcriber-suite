"""History keeps its transactions in a Turkish system language."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from core.history import HistoryDB

_BATCH = """
import locale, sys
try:
    locale.setlocale(locale.LC_ALL, "tr_TR.UTF-8")
except locale.Error:
    sys.exit(77)
from core.history import HistoryDB
with HistoryDB(sys.argv[1]) as db:
    try:
        with db._txn() as conn:
            conn.execute("INSERT INTO transcriptions (file_path, status) VALUES ('a.wav', 'waiting')")
            raise RuntimeError
    except RuntimeError:
        pass
    print(len(db.list_transcriptions()))
"""


def test_a_failed_batch_leaves_no_row_in_turkish(tmp_path):
    done = subprocess.run([sys.executable, "-c", _BATCH, str(tmp_path / "h.db")], capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": os.getcwd()}, timeout=60)
    if done.returncode == 77:
        pytest.skip("no Turkish locale on this system")
    assert done.stdout.strip() == "0", done.stderr


@pytest.mark.parametrize("many", [False, True])
def test_the_app_opens_the_transaction_of_an_insert_itself(tmp_path, many):
    with HistoryDB(tmp_path / "h.db") as db:
        seen: list[str] = []
        db._conn.set_trace_callback(seen.append)
        sql = "\n  INSERT INTO transcriptions (file_path, status) VALUES (?, 'waiting')"
        if many:
            db._conn.executemany(sql, [("a.wav",), ("b.wav",)])
        else:
            db._conn.execute(sql, ("a.wav",))
        assert seen[0] == "BEGIN", "sqlite3 itself writes it with a space"
        db._conn.rollback()
        assert db.list_transcriptions() == []
