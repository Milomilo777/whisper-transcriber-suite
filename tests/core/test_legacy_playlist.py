from core.history import HistoryDB
from app.services import playlist_service as ps, download_service as ds


def test_legacy_playlist(tmp_path):
    db = HistoryDB(tmp_path / "history.db")
    media, txt = tmp_path / "中文.wav", tmp_path / "中文.txt"
    media.write_bytes(b"abc")
    txt.write_text("می‌روم", encoding="utf8")
    entry = ps.Entry("test", "1", "https://example.org/a.wav", "speech")
    try:
        db.finish_download(db.insert_download(entry.url), "finished", [str(media)],
                           media_info={"stamp": ds._media_stamp(str(media))})
        media.rename(tmp_path / "archive.wav")
        job = db.insert_transcription(str(media))
        db.finish_transcription(job, "finished", [str(txt)])
        assert not ps.downloaded(db, [entry])
        with db._conn:
            db._conn.execute("UPDATE transcriptions SET source_stamp=NULL WHERE id=?", (job,))
        assert ps.downloaded(db, [entry]) == {("test", "1")}
    finally:
        db.close()
