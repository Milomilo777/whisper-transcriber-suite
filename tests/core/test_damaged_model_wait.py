from core.history import HistoryDB


def test_damaged_model_wait(tmp_path):
    db = HistoryDB(tmp_path / "jobs.db")
    try:
        ids = db.record_waiting_batch([(p, "", "transcribe", {}) for p in ("فارسی", "a", "中文")], waiting_model="tiny")
        db.reorder_waiting(ids[::-1])
        with db._conn:
            db._conn.execute("UPDATE transcriptions SET file_path=CAST(x'ff' AS TEXT) WHERE id=?", (ids[1],))
        assert [r["id"] for r in db.model_waits()] == ids[::-2]
    finally:
        db.close()
