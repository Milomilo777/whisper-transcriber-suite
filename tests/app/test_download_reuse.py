"""Real download history, fake form, no Tk window or network."""
from unittest.mock import Mock
from queue import Queue

import pytest

from app.services import download_service as ds
from core.history import HistoryDB
from tests.app.test_link_handoff import _Var
from tests.core.test_download_timecode_submission import _enqueue_app


@pytest.fixture
def saved(tmp_path, monkeypatch):
    app, _ = _enqueue_app("", "")
    app.download_folder_var.set(str(tmp_path))
    app.auto_transcribe_var = _Var(False)
    app.current_video_title = "می‌خوانم 講座"
    app.log, app.bell = Mock(), Mock()
    app.chime_on_complete_var = _Var(True)
    app.history = HistoryDB(tmp_path / "history.db")
    app.enqueue_transcription_from_download = Mock()
    app._open_file = Mock()
    app.download_current = None
    monkeypatch.setattr(ds, "save_config", Mock())
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    monkeypatch.setattr(ds.desktop_alert, "download_done", Mock())
    svc = ds.DownloadService(app)
    svc.process_queue = Mock()
    svc.enqueue_from_form()
    task, = app.download_queue
    task.status = "running"
    app.download_current = task
    svc._start_history(task)
    path = tmp_path / (task.title + ".mp4")
    path.write_bytes(b"saved file")
    svc._finish(task, "finished", str(path))
    svc.process_queue.reset_mock()
    svc._ask_saved = Mock(return_value="use")
    try:
        yield svc, task, path
    finally:
        app.history.close()


@pytest.mark.parametrize("choice,speech", [("use", False), ("use", True), ("again", True), ("cancel", False)])
def test_repeat_does_not_transfer_without_explicit_fresh_copy(saved, choice, speech):
    svc, task, path = saved
    app = svc.app
    app.auto_transcribe_var.set(speech)
    svc._ask_saved.return_value = choice
    svc.enqueue_from_form()
    svc._ask_saved.assert_called_once_with(str(path), speech, False)
    assert svc.process_queue.call_count == int(choice == "again")
    assert len(app.download_queue) == 1 + int(choice == "again")
    assert app._open_file.call_count == int(choice == "use" and not speech)
    assert app.enqueue_transcription_from_download.call_count == int(choice == "use" and speech)
    if choice == "use" and speech:
        app.enqueue_transcription_from_download.assert_called_with(
            str(path), task.detected_language, source_download=task)
        assert task.status == "transcribing"
    assert path.read_bytes() == b"saved file"


@pytest.mark.parametrize("change", ["url", "range", "output", "stream", "changed", "gone",
                                    "replaced", "cleared", "unattended"])
def test_no_offer_for_another_job_or_file(saved, change):
    import os

    svc, task, path = saved
    app = svc.app
    if change == "url":
        app.download_url_var.set(task.url + "2")
    elif change == "range":
        app.download_end_time_var.set("0:01:00")
    elif change == "output":
        app.output_format_var.set("mkv")
    elif change == "stream":
        app.video_format_map["Best video"] = {"kind": "format_id", "format_id": "137"}
    elif change == "changed":
        path.write_bytes(b"changed file")
    elif change == "gone":
        path.unlink()
    elif change == "replaced":
        before = path.stat()
        path.rename(path.with_suffix(".old"))
        path.write_bytes(b"other file")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    elif change == "cleared":
        with app.history._txn() as conn:
            conn.execute("DELETE FROM downloads")
    svc.enqueue_from_form(interactive=change != "unattended")
    svc._ask_saved.assert_not_called()
    svc.process_queue.assert_called_once()


def test_changed_during_modal_is_never_used(saved):
    svc, _, path = saved
    svc._ask_saved.side_effect = lambda *_: path.write_bytes(b"swapped") and "use"
    svc.enqueue_from_form()
    svc.app._open_file.assert_not_called()
    svc.process_queue.assert_not_called()


@pytest.mark.parametrize("status", ["running", "waiting", "transcribing"])
def test_active_selected_before_saved_offer(saved, status):
    svc, task, _ = saved
    task.status = status
    svc.app.download_row_map = {"id": task}
    svc.app.download_tree = Mock()
    svc.enqueue_from_form()
    svc.app.download_tree.selection_set.assert_called_once_with("id")
    svc._ask_saved.assert_not_called()
    svc.process_queue.assert_not_called()


@pytest.mark.parametrize("clip", [False, True])
def test_legacy_requires_visible_uncertainty_and_matching_range(saved, clip):
    svc, task, path = saved
    with svc.app.history._txn() as conn:
        conn.execute("UPDATE downloads SET media_info=NULL")
    if clip:
        svc.app.download_start_time_var.set("5")
    svc.enqueue_from_form()
    if clip:
        svc._ask_saved.assert_not_called()
    else:
        svc._ask_saved.assert_called_once_with(str(path), False, True)
        svc.app._open_file.assert_called_once_with(str(path))


def test_history_pending_even_if_transfer_event_is_lost(saved):
    svc, task, path = saved
    task.status = "running"
    task.auto_transcribe = True
    svc.app.download_events = Queue()
    svc._post_terminal("done_full", task, {"status": "finished", "saved_path": str(path)}, None)
    record, = svc.app.history.pending_downloads()
    assert svc._saved_row(record).saved_path == str(path)
    path.write_bytes(b"new")
    assert svc._saved_row(record) is None


def test_no_combined_success_cues_before_transcript(saved):
    svc, task, path = saved
    svc.app.bell.reset_mock()
    ds.desktop_alert.download_done.reset_mock()
    task.status = "running"
    task.auto_transcribe = True
    svc._finish(task, "finished", str(path))
    svc.app.bell.assert_not_called()
    ds.desktop_alert.download_done.assert_not_called()


def test_offline_model_repair_restart_and_repeat(saved, tmp_path):
    from app.app import App
    from tests.core.test_enqueue_after_download_async import _FakeAfter, _FakeService

    svc, row, path = saved
    app = svc.app
    app.download_service = svc
    app.transcription_service = workers = _FakeService()
    app.after = _FakeAfter()
    app._when_worker_ready = App._when_worker_ready.__get__(app)
    app.enqueue_transcription_from_download = App.enqueue_transcription_from_download.__get__(app)
    app.refresh = app._warn_english_only = Mock()
    app.queue = []
    offline = tmp_path / "offline"
    app.app_config["storage_folder"] = str(offline)
    assert not offline.exists()
    row.status = "running"
    row.auto_transcribe = True
    app.auto_transcribe_var.set(True)
    svc._finish(row, "finished", str(path))
    workers._active = False
    app.model_setup_running = True
    app.after.pump()
    assert row.status == "transcribing" and not app.queue
    from app.widgets.tabs import _model_folder_unavailable
    assert _model_folder_unavailable(str(offline), "", "")
    restored = Mock(history=app.history, download_service=svc, download_queue=[])
    App._restore_download_requests(restored)
    App._restore_download_requests(restored)
    pending, = restored.download_queue
    assert pending.transcript_error == "paused" and App._can_transcribe_saved(pending)
    restored.enqueue_transcription_from_download.assert_not_called()
    offline.mkdir()
    app.model_setup_running = False
    App._settle_model_requests(app, True)
    workers._ready = True
    app.after.pump()
    assert [t.file_path for t in app.queue] == [str(path)]
    svc.enqueue_from_form()
    svc._ask_saved.assert_not_called()
    assert len(app.download_queue) == 1
    row.status = "finished"
    app.auto_transcribe_var.set(False)
    svc.enqueue_from_form()
    app._open_file.assert_called_once_with(str(path))
    assert len(app.download_queue) == 1
    svc._ask_saved.return_value = "again"
    svc.enqueue_from_form()
    assert len(app.download_queue) == 2


def test_missing_requested_subtitles_are_not_reused(saved):
    svc, _, _ = saved
    svc.app.download_subtitles_var.set(True)
    svc.enqueue_from_form()
    svc._ask_saved.assert_not_called()
    svc.process_queue.assert_called_once()


@pytest.mark.parametrize("speech", [False, True])
@pytest.mark.parametrize("met_by", ["saved", "active", "cancel", "changed"])
def test_a_met_clip_request_does_not_cut_the_next_link(saved, speech, met_by):
    svc, clip, path = saved
    app = svc.app
    app.download_start_time_var.set("0:00:30")
    app.download_end_time_var.set("0:01:00")
    clip.section_start, clip.section_end = 30.0, 60.0
    clip.status = "running"
    app.download_current = clip
    if met_by != "active":
        clip.completed_media = {}
        svc._finish(clip, "finished", str(path))
    svc._ask_saved.reset_mock()
    if met_by == "cancel":
        svc._ask_saved.return_value = "cancel"
    if met_by == "changed":
        svc._ask_saved.side_effect = lambda *_: path.write_bytes(b"swapped") and "use"
    app.auto_transcribe_var.set(speech)
    svc.enqueue_from_form()
    assert svc._ask_saved.call_count == int(met_by != "active")
    assert len(app.download_queue) == 1
    kept = met_by in ("cancel", "changed")       # nothing was done, so nothing is lost
    assert app.download_start_time_var.get() == ("0:00:30" if kept else "0:00:00")
    assert app.download_end_time_var.get() == ("0:01:00" if kept else "0:00:00")
    if kept:
        return
    app.download_url_var.set("https://x.test/next")
    svc.enqueue_from_form()
    following = app.download_queue[-1]
    assert (following.section_start, following.section_end) == (None, None)
    assert not any("--download-sections" in a for a in ds.build_download_command(
        following, yt_dlp_path="y", bin_path=""))


def test_volatile_mount_does_not_excuse_a_replaced_file_on_same_volume(tmp_path, monkeypatch):
    from app.services import download_service as ds

    media = tmp_path / "خانه‌ام 中文.mp4"
    media.write_bytes(b"clip")
    monkeypatch.setattr(ds, "keeps_file_identity", lambda _: False)
    path = str(media)
    device, inode, size, written = ds._media_stamp(path)
    assert ds._saved_media_stamp([device, inode, size, written], path)
    assert ds._saved_media_stamp([device + 1, inode + 1, size, written], path)
    assert not ds._saved_media_stamp([device, inode + 1, size, written], path)
