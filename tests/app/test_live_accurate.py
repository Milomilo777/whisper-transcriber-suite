from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import live_tab as tab
from core import live
from tests.timing import HANG_TIMEOUT


def stopped(tmp_path, monkeypatch, keep=False, text="می‌روم"):
    folder = tmp_path / "音声"
    folder.mkdir()
    session = live.LiveSession(lambda _: "", str(tmp_path / "session"), language="fa")
    session.recording_path = live.write_wav(str(tmp_path / "session/live-session.wav"),
                                             b"\x12\x34" * 16000, 16000)
    session._text_events = session._delivered_text_events = 1
    session._journal(text)
    posted = []
    app = SimpleNamespace(live_session=session, live_lines=[text], _live_saved_count=0,
                          _live_segments=[dict(text=text, start=0., end=1., speaker="")],
                          live_accurate_btn=Mock(), live_stop_btn=Mock(), live_status_var=Mock(),
                          app_config={"download_folder": str(folder)}, log=Mock(),
                          post_to_main=posted.append, posted=posted, _enqueue_checked_file=Mock(),
                          _check_task_destinations=lambda tasks, callback: callback())
    monkeypatch.setattr(tab, "_set_running", lambda *a: None)
    tab._stopped(app, tab._finish_take(app, session, keep))
    return app, session


def settle(app):
    for thread in app._live_deliveries:
        thread.join(HANG_TIMEOUT)
        assert not thread.is_alive()
    for callback in app.posted:
        callback()
    app.posted.clear()


@pytest.mark.parametrize("name", ["میکروفون‌من", "USB microphone", None])
@pytest.mark.parametrize("gap", [False, True])
def test_system_microphone_fallback_keeps_gap_notice(tmp_path, name, gap):
    session = live.LiveSession(lambda _: "", str(tmp_path))
    session._recorder = SimpleNamespace(fallback_mic_name=name, gap_detected=gap)
    app = SimpleNamespace(live_gap_label=Mock(), log=Mock())
    app.live_gap_label.winfo_manager.return_value = ""
    tab._show_capture_gap(app, session)
    message = app.live_gap_label.configure.call_args
    if name:
        assert name in message.kwargs["text"]
        assert ("Some audio may be missing" in message.kwargs["text"]) == gap
        app.live_gap_label.grid.assert_called_once()
    elif not gap:
        app.live_gap_label.grid.assert_not_called()
    else:
        app.live_gap_label.grid.assert_called_once()


@pytest.mark.parametrize("keep", [False, True])
def test_queue_once_even_after_saving_live_text(tmp_path, monkeypatch, keep):
    app, session = stopped(tmp_path, monkeypatch, keep)
    monkeypatch.setattr(tab.filedialog, "asksaveasfilename", lambda **kw: str(tmp_path / "out.srt"))
    assert tab._save(app)
    assert "00:00:01" in (tmp_path / "out.srt").read_text(encoding="utf-8-sig")
    tab._accurate(app)
    tab._accurate(app)
    settle(app)
    app._enqueue_checked_file.assert_called_once()
    task, = app._enqueue_checked_file.call_args.args
    assert task.language == "fa" and task.source_identity and task.clip_start is None
    assert list(Path(app.app_config["download_folder"]).glob("*.wav")) == [Path(task.file_path)]
    assert app.live_lines == ["می‌روم"]
    tab._clear(app)
    assert Path(task.file_path).stat().st_size > 44


@pytest.mark.parametrize("end", ["clear", "start", "close"])
def test_saved_take_expires(tmp_path, monkeypatch, end):
    app, session = stopped(tmp_path, monkeypatch)
    app._live_saved_count = 1
    tab._release_saved(app)
    assert Path(session.recording_path).exists()
    {"clear": tab._clear, "start": tab._expire_take, "close": tab.stop_live_session}[end](app)
    assert not Path(session.recording_path).exists()
    assert app._live_take is None


@pytest.mark.parametrize("end", ["clear", "failed_start", "full_disk"])
def test_unsaved_take_keeps_both_journal_and_audio(tmp_path, monkeypatch, end):
    app, session = stopped(tmp_path, monkeypatch)
    original = Path(session.recording_path).read_bytes()
    if end == "clear":
        tab._clear(app)
    elif end == "failed_start":
        import queue
        posted = queue.Queue()
        app.post_to_main = posted.put
        app.live_lang_var, app.live_device_var = Mock(), Mock()
        app.live_lang_var.get.return_value = "Auto"
        failed = Mock()
        monkeypatch.setattr(tab, "_prepare_live_model", Mock(side_effect=RuntimeError("missing model")))
        monkeypatch.setattr(tab, "_start_failed", failed)
        tab._start_session(app, "mic")
        posted.get(timeout=HANG_TIMEOUT)()
        failed.assert_called_once()
    else:
        write = Mock(side_effect=OSError(28, "No space left"))
        monkeypatch.setattr(tab, "_save_text_atomically", write)
        tab.stop_live_session(app)
        write.assert_called_once()
    assert "می‌روم" in Path(session.journal_path).read_text(encoding="utf8")
    assert Path(session.recording_path).read_bytes() == original
    if end == "failed_start":
        app._live_saved_count = 1
        tab._release_saved(app)
        assert not Path(session.recording_path).exists()


@pytest.mark.parametrize("manual", [True, False])
@pytest.mark.parametrize("corrupt", [True, False])
def test_read_back_saved_words_before_releasing_audio(tmp_path, monkeypatch, manual, corrupt):
    from core import paths
    app, session = stopped(tmp_path, monkeypatch, text="می‌روم العربية 中文 ไทย Việt English")
    app.log.reset_mock()
    wav = Path(session.recording_path)
    original = wav.read_bytes()
    publish = paths.publish_new_file
    targets = []

    def publish_then_change(part, target):
        publish(part, target)
        targets.append(target)
        if corrupt:
            target.write_bytes(b"x" * target.stat().st_size)

    monkeypatch.setattr(paths, "publish_new_file", publish_then_change)
    if manual:
        monkeypatch.setattr(tab.filedialog, "asksaveasfilename", lambda **kw: str(tmp_path / "out.json"))
        monkeypatch.setattr(tab, "show_error", Mock())
        assert tab._save(app) is not corrupt
        tab._expire_take(app)
    else:
        tab.stop_live_session(app)
    assert len(targets) == 1
    if corrupt:
        assert wav.read_bytes() == original
        assert Path(session.journal_path).exists()
        assert app._live_saved_count == 0
        assert any(str(session.work_dir) in call.args[0] for call in app.log.call_args_list)
    else:
        assert not wav.exists()


def test_changed_delivery_never_enters_queue(tmp_path, monkeypatch):
    app, session = stopped(tmp_path, monkeypatch, True)
    settle(app)
    Path(session.delivered_files(".wav")[0]).write_bytes(b"other")
    monkeypatch.setattr(tab, "show_error", Mock())
    tab._accurate(app)
    settle(app)
    tab.show_error.assert_called_once()
    app._enqueue_checked_file.assert_not_called()
    assert Path(session.recording_path).exists()


def test_full_callback_queue_still_delivers_once(tmp_path, monkeypatch):
    app, _ = stopped(tmp_path, monkeypatch)
    timers = []
    app.after = lambda ms, fn: timers.append(fn)
    tab._accurate(app)
    for thread in app._live_deliveries:
        thread.join(HANG_TIMEOUT)
    assert timers
    timers.pop(0)()
    app._enqueue_checked_file.assert_called_once()
    settle(app)  # A late callback must never enqueue a second copy.
    app._enqueue_checked_file.assert_called_once()


@pytest.mark.parametrize("fmt", ["docx", "pdf", "json"])
def test_single_source_document_exports(tmp_path, monkeypatch, fmt):
    app, _ = stopped(tmp_path, monkeypatch)
    target = tmp_path / ("گفت‌وگو." + fmt)
    monkeypatch.setattr(tab.filedialog, "asksaveasfilename", lambda **kw: str(target))
    monkeypatch.setattr(tab, "show_error", lambda *args, **kw: pytest.fail(str(kw)))
    assert tab._save(app)
    signature = tab.viewer_exports.signature(fmt, target.read_bytes())
    assert signature
    if fmt == "docx":
        assert "می‌روم" in signature["word/document.xml"].decode()
    elif fmt == "json":
        import json
        assert json.loads(signature)[0]["text"] == "می‌روم"


@pytest.mark.parametrize("lost_clock", [False, True])
def test_dual_uses_own_clocks_or_queues_both(tmp_path, monkeypatch, lost_clock):
    from tests.core.test_live_mix import pair

    paths, clocks = pair(tmp_path, monkeypatch)
    app, session = stopped(tmp_path, monkeypatch)
    app._live_offset = 5000
    session.mode = "dual"
    session.labels = ("Me", "Computer")
    session.hold_for_transcription = False
    session.deliver_recording = Mock(return_value=[])
    app._enqueue_checked_batch = Mock()

    def delivered(ext):
        if ext == ".wav":
            return paths
        if lost_clock:
            raise FileNotFoundError()
        return clocks

    session.delivered_files = delivered
    tab._accurate(app)
    settle(app)
    if lost_clock:
        tasks, = app._enqueue_checked_batch.call_args.args
        assert [t.file_path for t in tasks] == paths
        app._enqueue_checked_file.assert_not_called()
    else:
        task, = app._enqueue_checked_file.call_args.args
        assert task.file_path not in paths
        assert Path(task.file_path).stat().st_size == 44 + 123200 * 2
        tab._accurate(app)
        settle(app)
        assert app._enqueue_checked_file.call_args.args[0].file_path == task.file_path


def test_replaced_held_take_is_refused(tmp_path, monkeypatch):
    app, session = stopped(tmp_path, monkeypatch)
    replacement = tmp_path / "replacement.wav"
    live.write_wav(str(replacement), b"ab" * 16000, 16000)
    replacement.replace(session.recording_path)
    monkeypatch.setattr(tab, "show_error", Mock())
    tab._accurate(app)
    settle(app)
    app._enqueue_checked_file.assert_not_called()
    assert Path(session.recording_path).exists()


def test_change_between_delivery_and_identity(tmp_path, monkeypatch):
    from core import media_audio
    app, session = stopped(tmp_path, monkeypatch, True)
    settle(app)
    original = media_audio.repair_identity

    def swap(path):
        replacement = tmp_path / "replacement.wav"
        live.write_wav(str(replacement), b"ac" * 16000, 16000)
        replacement.replace(path)
        return original(path)

    monkeypatch.setattr(media_audio, "repair_identity", swap)
    monkeypatch.setattr(tab, "show_error", Mock())
    tab._accurate(app)
    settle(app)
    app._enqueue_checked_file.assert_not_called()


def test_metadata_never_blocks_queue(tmp_path, monkeypatch):
    import threading
    from core import live_sidecar
    from tests.core.test_live_mix import pair
    paths, clocks = pair(tmp_path, monkeypatch)
    app, session = stopped(tmp_path, monkeypatch)
    session.mode, session.labels = "dual", ("Me", "Computer")
    session.deliver_recording = Mock(return_value=[])
    session.delivered_files = lambda ext: paths if ext == ".wav" else clocks
    entered, release = threading.Event(), threading.Event()

    def slow(*args, **kwargs):
        entered.set()
        release.wait(10)

    monkeypatch.setattr(live_sidecar, "save", slow)
    try:
        tab._accurate(app)
        assert entered.wait(5)
        app._live_deliveries[-1].join(2)
        assert app.posted
    finally:
        release.set()
        settle(app)
    app._enqueue_checked_file.assert_called_once()


@pytest.mark.parametrize("changed", ["no", "append", "replace", "before_button", "no_button", "foreign_stamp"])
def test_late_writer_stamp(tmp_path, monkeypatch, changed):
    import sys
    from core import recorder

    path = tmp_path / "می‌روم" / "live-session.wav"
    path.parent.mkdir()
    path.touch()
    session = live.LiveSession(lambda _: "", str(tmp_path), keep_recording=True)
    session.recording_path = str(path)
    device = session._recorder = recorder.Recorder(output_path=str(path), mode="mic")
    device.reserved_output = path.stat()

    class Mic:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, count):
            if path.stat().st_size:
                session._take_stamps = {str(path): path.stat()}
                device.request_stop()
            return b"ab" * count, False

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(RawInputStream=lambda **kw: Mic()))
    device._mic_loop()
    assert path.stat().st_size > session._take_stamps[str(path)].st_size
    if changed == "no":
        expected = path.read_bytes()
        saved, = session.deliver_recording(str(tmp_path / "音声"))
        assert Path(saved).read_bytes() == expected
    else:
        if changed == "foreign_stamp":
            session._take_stamps[str(path)] = tmp_path.stat()
        elif changed in ("replace", "before_button", "no_button"):
            if changed == "no_button":
                session._take_stamps.clear()
            path.rename(tmp_path / "old.wav")
            live.write_wav(str(path), b"xy" * 2048, 16000)
            if changed == "before_button":
                session._take_stamps[str(path)] = path.stat()
        else:
            with path.open("ab") as stream:
                stream.write(b"xy")
        with pytest.raises(OSError, match="Held recording changed"):
            session.deliver_recording(str(tmp_path / "out"))
