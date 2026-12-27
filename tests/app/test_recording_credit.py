import pytest

from app.services.playlist_service import downloaded
from core.history import HistoryDB
from tests.app.test_playlist_queue import videos


def record(root, options=None, body=b"hello", ext=".txt"):
    media = root / "می‌روم.wav"
    media.write_bytes(b"original")
    output = media.with_suffix(ext)
    output.write_bytes(body)
    with HistoryDB(root / "db") as db:
        db.finish_download(db.insert_download(videos(1)[0].url), "finished", [str(media)])
        row = db.insert_transcription(str(media), run_options=options)
        db.finish_transcription(row, "finished", [str(output)])
    return media


@pytest.mark.parametrize("bounds", [{"clip_start": 1}, {"clip_end": 2}, {"clip_start": 0}])
def test_bounds(tmp_path, bounds):
    record(tmp_path, bounds).unlink()
    with HistoryDB(tmp_path / "db") as db:
        assert bool(downloaded(db, videos(1))) == (bounds == {"clip_start": 0})
