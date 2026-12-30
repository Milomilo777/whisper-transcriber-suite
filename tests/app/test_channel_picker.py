"""The two microphones belong to the chosen file and track only."""
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as ui, i18n
from app.dialogs import media_audio as picker
from core.task import TranscriptionTask


def recording(*channels):
    task = TranscriptionTask("جلسه‌اول 中文.wav")
    task.audio_check = ("ok", [picker.AudioTrack(i, "", "", n, i == 0) for i, n in enumerate(channels)])
    return task


def test_regular_single_track_add_is_unchanged(monkeypatch):
    monkeypatch.setattr(picker, "choose_audio_track", lambda *a, **kw: pytest.fail("unexpected prompt"))
    task = recording(2)
    assert picker.choose_queued_audio(None, task)
    assert task.audio_track is None and not task.separate_channels


def test_file_menu_opens_the_per_file_picker(monkeypatch):
    from tests.app.test_menu_and_empty_state import _file_menu, _menu_host

    monkeypatch.setattr(ui.mac_native, "is_aqua", lambda w: False)
    try:
        root = _menu_host()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    try:
        root._build_menu()
        _file_menu(root).invoke(i18n._("Audio track or channels…"))
        root.browse.assert_called_once_with(choose_track=True)
    finally:
        root.destroy()


@pytest.fixture
def host():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    root.app_config = {}
    root.update_idletasks()
    previous = i18n.current_language()
    try:
        yield root
    finally:
        i18n.set_language(previous)
        root.destroy()


def test_explicit_browse_reaches_picker_without_starting_on_cancel(monkeypatch, tmp_path):
    source = tmp_path / "谈话.wav"
    source.write_bytes(b"x")
    host = SimpleNamespace(fv=Mock(), app_config={}, _closing=False, _apply_task_options=lambda t: True)
    host.fv.get.return_value = str(source)
    host.add = ui.App.add.__get__(host)
    host._enqueue_checked_file = ui.App._enqueue_checked_file.__get__(host)
    host._check_task_destinations = lambda tasks, after: after()
    monkeypatch.setattr(ui.filedialog, "askopenfilename", lambda **kw: str(source))
    choose = Mock(return_value=False)
    monkeypatch.setattr(picker, "choose_queued_audio", choose)
    ui.App.browse(host, choose_track=True)
    host.fv.set.assert_called_once_with(str(source))
    assert choose.call_args.args[1].file_path == str(source) and choose.call_args.kwargs == {"explicit": True}


def test_missing_probe_cannot_start_unrequested_downmix(monkeypatch):
    notice = Mock()
    monkeypatch.setattr(picker, "notify", notice)
    assert not picker.choose_queued_audio(None, recording(), explicit=True)
    notice.assert_called_once()


@pytest.mark.parametrize("language", ["en", "de", "fa"])
def test_pick_one_stereo_track(host, monkeypatch, language):
    i18n.set_language(language)
    task = recording(2)

    def choose(dialog):
        body, = dialog.winfo_children()
        check, = [w for w in body.winfo_children() if isinstance(w, ttk.Checkbutton)]
        assert check.instate(["!selected", "!disabled"])
        check.invoke()
        next(w for w in body.winfo_children() if w.cget("style") == "Accent.TButton").invoke()

    monkeypatch.setattr(host, "wait_window", choose)
    assert picker.choose_queued_audio(host, task, explicit=True)
    assert task.separate_channels and task.audio_track == 0


@pytest.mark.parametrize("backend,confirm", [("faster_whisper", True), ("other", True), ("faster_whisper", False)])
def test_choice_follows_only_the_confirmed_stereo_track(host, monkeypatch, backend, confirm):
    task = recording(1, 2)
    host.app_config["transcribe_backend"] = backend

    def choose(dialog):
        body, = dialog.winfo_children()
        check, = [w for w in body.winfo_children() if isinstance(w, ttk.Checkbutton)]
        combo, = [w for w in body.winfo_children() if isinstance(w, ttk.Combobox)]
        assert check.instate(["disabled"])
        combo.current(1)
        combo.event_generate("<<ComboboxSelected>>")
        if backend == "faster_whisper":
            check.invoke()
            assert check.instate(["selected"])
            combo.current(0)
            combo.event_generate("<<ComboboxSelected>>")
            assert check.instate(["disabled", "!selected"])
            combo.current(1)
            combo.event_generate("<<ComboboxSelected>>")
            check.invoke()
        else:
            assert check.instate(["disabled"])
            assert any("Faster-Whisper" in w.cget("text") for w in body.winfo_children() if isinstance(w, ttk.Label))
        if confirm:
            next(w for w in body.winfo_children() if w.cget("style") == "Accent.TButton").invoke()
        else:
            dialog.destroy()

    monkeypatch.setattr(host, "wait_window", choose)
    assert picker.choose_queued_audio(host, task) is confirm
    assert task.separate_channels is (confirm and backend == "faster_whisper")
    assert task.audio_track == (1 if confirm else None)


def test_independent_passes_ignore_ordinary_saved_parts(monkeypatch):
    separate, ordinary = recording(2), recording(2)
    separate.separate_channels = True
    separate.audio_track = ordinary.audio_track = 0
    separate.saved_part = ordinary.saved_part = ("receipt", 0)
    assert ui.job_choices(separate) != ui.job_choices(ordinary)
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
    ui._offer_saved_parts(SimpleNamespace(_same_job_active=lambda t: False), [separate, ordinary])
    assert ordinary.resume and not separate.resume
    row = {"run_options": {"separate_channels": True}}
    assert ui._interrupted_checkpoint(row) == ""
    assert ui._failed_checkpoint(row) is None


@pytest.mark.parametrize("retry", [ui.App._start_reruns, ui.App._bulk_resume])
def test_retry_keeps_both_track_and_mode(monkeypatch, retry):
    task = recording(1, 2)
    task.audio_track = 1
    task.separate_channels = True
    task.status = "cancelled"
    app = SimpleNamespace(queue=[], app_config={}, refresh=Mock(), _active_dup_in_queue=lambda p: False)
    monkeypatch.setattr(ui.App, "_load_worker", lambda *a: True)
    monkeypatch.setattr(ui, "_queue_approved", lambda app, job, **kw: app.queue.append(job))
    monkeypatch.setattr(ui, "_sample_sources", lambda tasks: None)
    retry(app, [task])
    new, = app.queue
    assert new.audio_track == 1 and new.separate_channels


def test_split_job_never_offers_mono_repair(monkeypatch):
    task = recording(2)
    task.status = "error"
    task.separate_channels = task.can_repair_audio = True
    offer = Mock(return_value=None)
    monkeypatch.setattr(picker, "offer_repaired_audio", offer)
    app = SimpleNamespace(_selected_tasks=lambda: [task], _active_dup_in_queue=lambda p: False)
    ui.App._repair_selected_task(app)
    offer.assert_not_called()


def test_restart_keeps_both_jobs_and_does_not_adopt_the_mono_checkpoint(tmp_path, monkeypatch):
    from core import _checkpoint
    from core.history import HistoryDB

    path = tmp_path / "درس‌یک.wav"
    path.touch()
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
    monkeypatch.setattr(_checkpoint, "has_checkpoint", lambda p: True)
    monkeypatch.setattr(_checkpoint, "checkpoint_offer_token", lambda p: "ordinary")
    with HistoryDB(tmp_path / "jobs.db") as db:
        db.insert_transcription(str(path), run_options={"audio_track": 0})
        db.insert_transcription(str(path), run_options={"audio_track": 0, "separate_channels": True})
        db.mark_interrupted()
        app = SimpleNamespace(history=db, queue=[], log=Mock(), refresh=Mock(),
                              _when_worker_ready=lambda ready, **kw: ready())
        ui.App._maybe_offer_crash_resume(app)
        assert sorted((t.separate_channels, t.resume_offer_token) for t in app.queue) == [
            (False, "ordinary"), (True, ""),
        ]
