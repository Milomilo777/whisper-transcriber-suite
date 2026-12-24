"""The same video asked for again, with another folder or other speech options, is its own request."""
from __future__ import annotations

from queue import Queue
from unittest.mock import Mock

import pytest

from app.services import download_service as ds
from tests.app.test_download_reuse import saved  # noqa: F401 - a fixture


@pytest.fixture
def first(saved, monkeypatch):  # noqa: F811
    """(service, first row, its file): the first request transcribes; transfers are only recorded."""
    svc, row, path = saved
    app = svc.app
    app.auto_transcribe_var.set(True)
    app.download_events = Queue()
    app.after = Mock()
    app.entry_file = __file__
    row.auto_transcribe = True
    row.status = "running"
    app.download_current = row
    del svc.process_queue                               # the real one
    svc.transfers = []
    monkeypatch.setattr("core._threads.safe_thread", lambda _fn, args=(), name="": svc.transfers.append(args[0]))
    return svc, row, path


def _choose(monkeypatch, svc, language, translate=False):
    """What the Transcribe tab's settings give the next submission."""
    enqueue = svc.offer_saved

    def offer(task, *args):
        task.transcribe_language, task.translate_to_english = language, translate
        return enqueue(task, *args)

    monkeypatch.setattr(svc, "offer_saved", offer)


def _transcribed(app):
    return [(c.kwargs["source_download"], c.args[0]) for c in app.enqueue_transcription_from_download.call_args_list]


@pytest.mark.parametrize("status", ["waiting", "running", "transcribing"])
def test_another_folder_gets_its_own_row_and_its_own_file(first, tmp_path, status):
    svc, row, path = first
    app = svc.app
    row.status = status
    if status != "running":
        app.download_current = Mock()
    app.download_folder_var.set(str(tmp_path / "B"))
    svc.enqueue_from_form()
    assert len(app.download_queue) == 2
    second = app.download_queue[1]
    assert (second.folder, second.status, second.media_source) == (str(tmp_path / "B"), "waiting", None)
    svc._ask_saved.assert_not_called()
    svc.enqueue_from_form()                              # exactly the second request again
    assert len(app.download_queue) == 2
    row.status = "finished"
    app.download_current = None
    svc.process_queue()
    assert svc.transfers == [second]
    assert row.folder == str(tmp_path) and path.exists()


@pytest.mark.parametrize("spelling", [str.upper, lambda p: p + "\\", lambda p: p + "/"])
def test_another_spelling_of_the_folder_is_the_same_folder(first, tmp_path, spelling):
    import os

    if os.name != "nt":
        pytest.skip("Windows folder names")
    svc, _, _ = first
    svc.app.download_folder_var.set(spelling(str(tmp_path)))
    svc.enqueue_from_form()
    assert len(svc.app.download_queue) == 1


@pytest.mark.parametrize("language, translate", [("es", False), (None, True), ("es", True)])
def test_other_speech_options_reuse_the_file_after_the_first_transcript(first, monkeypatch, language, translate):
    svc, row, path = first
    app = svc.app
    _choose(monkeypatch, svc, language, translate)
    svc.enqueue_from_form()
    assert len(app.download_queue) == 2
    second = app.download_queue[1]
    assert (row.transcribe_language, row.translate_to_english) == (None, False)      # the first keeps its own

    row.missing_parts = 3
    svc._finish(row, "finished", str(path))              # the transfer is done, its transcription starts
    assert _transcribed(app) == [(row, str(path))]
    svc.poll()
    assert second.status == "waiting" and svc.transfers == []     # one job at a time on one file

    row.status = "finished"                              # the transcription service settles the row
    svc.poll()
    assert _transcribed(app) == [(row, str(path)), (second, str(path))]
    assert svc.transfers == [] and second.status == "transcribing" and app.download_current is None
    assert (second.transcribe_language, second.translate_to_english) == (language, translate)
    assert second.missing_parts == 3 and second.saved_path == str(path)
    records = app.history.matching_downloads(row.url)
    assert len(records) == 2 and {r["output_paths"][0] for r in records} == {str(path)}
    assert [r["media_info"]["transcribe_language"] for r in records] == [language, None]


@pytest.mark.parametrize("ending", ["error", "cancelled", "paused", "removed", "changed", "gone"])
def test_without_the_first_file_the_second_request_downloads(first, monkeypatch, ending):
    svc, row, path = first
    app = svc.app
    _choose(monkeypatch, svc, "es")
    svc.enqueue_from_form()
    second = app.download_queue[1]
    if ending in ("changed", "gone", "removed"):
        svc._finish(row, "finished", str(path))
        if ending == "removed":
            app.download_queue.remove(row)               # still transcribing, but nobody settles this row
        else:
            path.write_bytes(b"another recording") if ending == "changed" else path.unlink()
            row.status = "finished"
    else:
        row.status = ending
        app.download_current = None
    svc.poll()
    assert svc.transfers == [second] and second.status == "running" and second.media_source is None


def test_a_waiting_second_request_does_not_hold_up_other_downloads(first, monkeypatch):
    svc, row, path = first
    app = svc.app
    _choose(monkeypatch, svc, "es")
    svc.enqueue_from_form()
    app.download_url_var.set("https://x.test/other")
    svc.enqueue_from_form()
    svc._finish(row, "finished", str(path))
    _, second, third = app.download_queue
    assert svc.transfers == [third] and second.status == "waiting"


def test_the_same_request_is_still_one_row(first):
    svc, row, _ = first
    for speech in (True, False):                         # without a transcript asks for less
        svc.app.auto_transcribe_var.set(speech)
        svc.enqueue_from_form()
    assert svc.app.download_queue == [row]


def test_a_transcript_can_still_be_added_to_a_running_download(first, monkeypatch):
    svc, row, _ = first
    row.auto_transcribe = False
    _choose(monkeypatch, svc, "es", True)
    svc.enqueue_from_form()
    assert svc.app.download_queue == [row]
    assert (row.auto_transcribe, row.transcribe_language, row.translate_to_english) == (True, "es", True)
    assert ds._speech_choice(row) == ("es", True)
