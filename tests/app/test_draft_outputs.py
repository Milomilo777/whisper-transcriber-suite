"""A draft may outlive the output and even the recording's queue row."""
import json
import os
import time
from queue import Queue
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as desktop
from app.dialogs import transcript_viewer as viewer
from app.services.transcription_service import _apply_done_metadata
from core import transcriber, worker
from core.task import TranscriptionTask


@pytest.mark.parametrize("key, digests", [("file.json", None), ([], {}), ("file.json", {"file.json": 1})])
def test_invalid_optional_stamp_does_not_break_delivery(key, digests):
    outputs = transcriber._WrittenOutputs()
    outputs.append("file.json")
    outputs.by_format["json"] = key
    outputs.digests = digests
    assert worker._output_fields(outputs) == {"outputs": ["file.json"]}


@pytest.fixture
def finished(tmp_path, monkeypatch):
    source = tmp_path / "講義 می‌خوانم.wav"
    source.touch()
    job = TranscriptionTask(str(source))
    job.status = "finished"
    written = transcriber._write_outputs(
        str(source.with_suffix("")), [{"start": 0, "end": 1, "text": "می‌خوانم 01"}],
        str(source), ["json"],
    )
    event = json.loads(json.dumps(worker._output_fields(written)))
    job.output_paths = event["outputs"]
    _apply_done_metadata(job, event)
    job.draft_window = SimpleNamespace(job=job)
    callbacks = Queue()
    app = SimpleNamespace(after=lambda ms, cb: callbacks.put(cb), _open_file=Mock(),
                          _open_task_output_folder=Mock(), _closing=False,
                          _task_json_output=desktop.App._task_json_output)
    app.open_transcript_viewer_for = desktop.App.open_transcript_viewer_for.__get__(app)
    opened = Mock()
    monkeypatch.setattr(viewer, "TranscriptViewer", opened)
    monkeypatch.setattr(viewer.messagebox, "showerror", Mock())

    def drain():
        for _ in range(2000):
            if callbacks.empty():
                return
            callbacks.get_nowait()()
            time.sleep(.002)
        pytest.fail("Output resolution did not finish")

    return app, job, source.with_suffix(".json"), opened, drain


@pytest.mark.parametrize("changed", [False, True])
def test_draft_opens_exact_bytes_without_rechecking_on_tk(finished, monkeypatch, changed):
    app, job, path, opened, drain = finished
    if changed:
        before = path.stat()
        data = path.read_bytes().replace(b"01", b"02")
        path.write_bytes(data)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    expected = path.read_bytes()
    main = get_ident()
    checked = []
    original = os.path.isfile

    def check(p):
        if str(p) in (str(path), job.file_path):
            checked.append(get_ident())
        return original(p)

    monkeypatch.setattr(os.path, "isfile", check)
    desktop.App._open_completed_draft(app, job)
    desktop.App._open_completed_draft(app, job)
    drain()
    assert main not in checked
    opened.assert_called_once()
    kwargs = opened.call_args.kwargs
    assert kwargs["media_path"] == (None if changed else job.file_path)
    assert kwargs["output_paths"] == ([] if changed else job.output_paths)
    assert kwargs["allow_media_guess"] is False
    assert kwargs["prepared"].raw == expected


@pytest.mark.parametrize("stale", ["closed", "replaced", "restarted"])
def test_no_late_viewer(finished, stale):
    app, job, path, opened, drain = finished
    desktop.App._open_completed_draft(app, job)
    if stale == "closed":
        job.draft_window = None
    elif stale == "replaced":
        job.draft_window = SimpleNamespace(job=job)
    else:
        job.run_id = "another"
    drain()
    opened.assert_not_called()


def test_draft_alias_closed_during_delivery(finished, monkeypatch):
    app, job, path, opened, _ = finished
    alias = path.with_name("中文.json")
    alias.hardlink_to(path)
    key = viewer._viewer_path(str(alias))
    old = SimpleNamespace(winfo_exists=lambda: True)
    monkeypatch.setattr(viewer, "_OPEN_VIEWERS", {key: old})
    prepared = viewer.prepare_transcript(str(path), job)
    old._disk_stamp = prepared.stamp
    assert viewer.open_viewer(app, str(path), prepared=prepared, activate=False) is old
    viewer._OPEN_VIEWERS.clear()
    alias.unlink()
    alias.write_text('["中文"]', encoding="utf-8")
    viewer._OPEN_VIEWERS[key] = SimpleNamespace(winfo_exists=lambda: True, _disk_stamp=None)
    monkeypatch.setattr(viewer, "notify", Mock())
    assert viewer.open_viewer(app, str(path), prepared=prepared, activate=False) is opened.return_value
    assert prepared.key == viewer._viewer_path(str(path))


def test_reopening_a_draft_does_not_move_an_active_ear_edit(finished, monkeypatch):
    app, job, path, _, _drain = finished
    prepared = viewer.prepare_transcript(str(path), job)
    ear = SimpleNamespace(leave=Mock(return_value=False))
    existing = SimpleNamespace(winfo_exists=lambda: True, _ear=ear, _disk_stamp=prepared.stamp)
    monkeypatch.setitem(viewer._OPEN_VIEWERS, prepared.key, existing)
    assert viewer.open_viewer(app, str(path), prepared=prepared, activate=False) is existing
    ear.leave.assert_not_called()
    # Opening a search hit actually moves the cursor. Let the editor veto it.
    assert viewer.open_viewer(app, str(path), initial_seek_seconds=1.5, activate=False) is existing
    ear.leave.assert_called_once_with(1.5)


def test_txt_only_opens_reported_file(finished):
    app, job, path, opened, drain = finished
    txt = path.with_suffix(".txt")
    txt.write_text("ภาษาไทย", encoding="utf-8")
    job.output_paths = [str(txt)]
    desktop.App._open_completed_draft(app, job)
    drain()
    app._open_file.assert_called_once_with(str(txt))
    app._open_task_output_folder.assert_not_called()
    opened.assert_not_called()


def test_vanished_json_reported(finished):
    app, job, path, opened, drain = finished
    path.unlink()
    desktop.App._open_completed_draft(app, job)
    drain()
    viewer.messagebox.showerror.assert_called_once()
    assert path.name in viewer.messagebox.showerror.call_args.args[1]
    opened.assert_not_called()
    app._open_task_output_folder.assert_not_called()
