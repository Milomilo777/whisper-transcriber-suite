from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import download_guard
from app.app import App
from app.services.download_service import _media_stamp
from app.services.folder_scan import scan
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


@pytest.mark.parametrize("ext,body", [(".txt", b""), (".txt", b"\xff"), (".txt", b"  "),
                                     (".srt", b"1\n00:00:00 --> 00:00:01\n\n"), (".json", b"[]")])
def test_content(tmp_path, ext, body):
    record(tmp_path, body=body, ext=ext).unlink()
    with HistoryDB(tmp_path / "db") as db:
        assert not downloaded(db, videos(1))


def test_stamp(tmp_path):
    media = record(tmp_path, body="العربية".encode())
    with HistoryDB(tmp_path / "db") as db:
        assert scan([str(tmp_path)], history=db).done == {str(media)}
        media.write_bytes(b"new")
        assert not scan([str(tmp_path)], history=db).done


@pytest.mark.parametrize("flat", [False, True])
def test_siblings(tmp_path, flat):
    media = tmp_path / "中文.wav"
    media.touch()
    media.with_suffix(".json").write_text('[{"start":0,"end":1,"text":"ไทย"}]', encoding="utf8")

    def found():
        return scan([], files=[str(media)]) if flat else scan([str(tmp_path)])

    assert found().done == {str(media)}
    media.with_suffix(".MP3").touch()
    assert not found().done


def test_open(tmp_path, monkeypatch):
    warn = Mock()
    monkeypatch.setattr("app.app.show_error", warn)
    path = tmp_path / "bài.wav"
    path.write_bytes(b"a")
    task = SimpleNamespace(status="finished", saved_path=str(path),
                           completed_media={download_guard.norm(str(path)): _media_stamp(str(path))})
    app = SimpleNamespace(_selected_downloads=lambda: [task], _open_file=Mock())
    App._download_action_open(app)
    app._open_file.assert_called_once_with(str(path))
    warn.assert_not_called()
    path.write_bytes(b"other")
    App._download_action_open(app)
    app._open_file.assert_called_once()
    warn.assert_called_once()


def test_mixed_drop_budget(tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.folder_scan._MAX_ENTRIES", 3)
    folder = tmp_path / "folder"
    folder.mkdir()
    other = folder / "other.wav"
    other.touch()
    media = tmp_path / "中文.wav"
    media.touch()
    media.with_suffix(".json").write_text('[{"start":0,"end":1,"text":"ไทย"}]', encoding="utf8")
    assert str(other) in scan([str(folder)], files=[str(media)]).selected()


def test_reused(tmp_path):
    media = record(tmp_path)
    media.unlink()
    with HistoryDB(tmp_path / "db") as db:
        assert downloaded(db, videos(1))
        row = db.insert_transcription(str(media), run_options={"clip_end": 1})
        db.finish_transcription(row, "finished", [str(media.with_suffix(".txt"))])
        assert not downloaded(db, videos(1))
