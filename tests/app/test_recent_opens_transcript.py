"""File > Recent files leads back to the saved transcript after a restart (the queue is empty then)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as main
from core.history import HistoryDB


@pytest.fixture
def person(tmp_path, monkeypatch):
    in_box, warned = [], []
    monkeypatch.setattr(main, "_show_file_in_box", lambda _app, path: in_box.append(path))
    monkeypatch.setattr(main.messagebox, "showwarning", lambda *a, **k: warned.append(a))
    media = tmp_path / "talk.mp4"
    media.touch()
    db = HistoryDB(tmp_path / "history.db")
    app = SimpleNamespace(history=db, nb=Mock(), t1=object(), open_transcript_viewer_for=Mock())

    def run(*names, status="finished", touch=True, **kwargs):
        paths = [str(tmp_path / name) for name in names]
        for path in paths if touch else ():
            open(path, "w").close()
        db.finish_transcription(db.insert_transcription(str(media)), status, output_paths=paths, **kwargs)
        return paths

    yield SimpleNamespace(app=app, media=media, run=run, in_box=in_box, warned=warned,
                          open=lambda: main.App._open_recent(app, str(media)))
    db.close()


def test_the_newest_transcript_that_still_exists_opens(person) -> None:
    person.run("talk.srt", "talk.json", "talk.chapters.json", language="fr")
    newer = person.run("talk (1).srt", "talk (1).chapters.json", "talk (1).json", language="de")
    person.run("talk (2).json", touch=False)
    person.run("talk (3).json", status="error")
    person.open()
    person.app.open_transcript_viewer_for.assert_called_once_with(
        str(person.media), newer[2], "de", allow_guess=False, output_paths=newer)
    assert person.in_box == []


def test_a_file_another_recording_wrote_since_is_not_opened(person, tmp_path) -> None:
    """One output folder, two recordings called talk: the words and the sound would not belong together."""
    person.run("talk.json")
    other = tmp_path / "other" / "talk.mp4"
    other.parent.mkdir()
    db = person.app.history
    db.finish_transcription(db.insert_transcription(str(other)), "finished", output_paths=[str(tmp_path / "talk.json")])
    person.open()
    person.app.open_transcript_viewer_for.assert_not_called()
    assert person.in_box == [str(person.media)]


def test_a_transcript_outlives_its_recording(person) -> None:
    saved = person.run("talk.json")
    person.media.unlink()
    person.open()
    assert person.app.open_transcript_viewer_for.call_args.args[1] == saved[0]
    assert person.warned == []


def test_without_a_saved_transcript_the_recording_goes_back_in_the_box(person) -> None:
    person.run("talk.srt")
    person.open()
    assert person.in_box == [str(person.media)]
    person.app.history = None
    person.open()
    assert len(person.in_box) == 2
    person.app.open_transcript_viewer_for.assert_not_called()


def test_an_unreadable_history_still_offers_the_recording(person) -> None:
    person.app.history = SimpleNamespace(finished_runs_for=Mock(side_effect=OSError("locked")))
    person.open()
    assert person.in_box == [str(person.media)]
