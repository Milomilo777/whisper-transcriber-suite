"""Drive the recovery controls without a display, microphone or worker."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.widgets import live_tab
from core import live, recording_recovery


class Widget:
    def __init__(self, *args, **options):
        self.options = options
        self.index = -1
        self.visible = False

    def grid(self, **options):
        self.visible = True

    def grid_remove(self):
        self.visible = False

    def columnconfigure(self, *args, **options):
        pass

    def bind(self, event, callback, **kwargs):
        self.options[event] = callback

    def configure(self, **options):
        self.options.update(options)

    def current(self, index=None):
        if index is not None:
            self.index = index
        return self.index


@pytest.fixture
def panel(tmp_path, monkeypatch):
    from core import config

    monkeypatch.setattr(config, "user_cache_dir", lambda: tmp_path)
    for name in ("LabelFrame", "Combobox", "Button"):
        monkeypatch.setattr(live_tab.ttk, name, Widget)
    actions = []
    parent = Widget()
    app = SimpleNamespace(
        _open_folder=lambda folder: actions.append(("folder", folder)),
        open_paths=lambda files: actions.append(("files", files)),
        after=lambda _delay, callback: callback(), log=lambda message: None,
        post_to_main=lambda _callback: None,  # simulate a full callback queue
    )
    monkeypatch.setattr(live_tab, "show_error", lambda *args, **kw: actions.append(("error", kw)))
    monkeypatch.setattr(live_tab.filedialog, "askdirectory", lambda **kw: str(tmp_path))
    monkeypatch.setattr(live_tab, "_recovery_thread", lambda work: work())
    view = live_tab._InterruptedRecordings(app, parent)
    return view, parent.options["<Map>"], actions


def test_live_tab_shows_date_duration_and_transcript_before_start(tmp_path, panel):
    view, show, actions = panel
    folder = tmp_path / "live" / "one"
    folder.mkdir(parents=True)
    path = folder / "live-session.wav"
    lease = recording_recovery.CaptureLease(path)
    live.write_wav(str(path), b"\x01\x02" * 24000, 16000)
    (folder / live.JOURNAL_NAME).write_bytes(b"finished\n")
    show(None)
    assert not view.frame.visible
    lease.release()
    show(None)
    assert view.frame.visible
    label, = view.picker.options["values"]
    assert "0:00:01.5" in label and "Transcript" in label and "-" in label
    assert not actions
    view.open_btn.options["command"]()
    assert actions == [("folder", str(folder))]
    view.copy_btn.options["command"]()
    kind, files = actions[-1]
    assert kind == "files" and len(files) == 1
    copied = Path(files[0])
    assert copied.parent == tmp_path and copied.read_bytes() == path.read_bytes()
    assert (folder / live.JOURNAL_NAME).read_bytes() == b"finished\n"


def test_text_only_still_opens_the_folder(tmp_path, panel):
    view, show, actions = panel
    folder = tmp_path / "live" / "text"
    folder.mkdir(parents=True)
    recording_recovery.CaptureLease(folder / "live-session.wav").release()
    (folder / live.JOURNAL_NAME).write_bytes(b"kept\n")
    show(None)
    assert view.copy_btn.options["state"] == "disabled"
    view.open_btn.options["command"]()
    assert actions == [("folder", str(folder))]


@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_or_inaccessible_destination_never_stages_a_job(tmp_path, panel, monkeypatch, cancel):
    view, show, actions = panel
    folder = tmp_path / "live" / "audio"
    folder.mkdir(parents=True)
    path = folder / "live-session.wav"
    recording_recovery.CaptureLease(path).release()
    live.write_wav(str(path), b"\x01\x02" * 80, 16000)
    show(None)
    monkeypatch.setattr(live_tab.filedialog, "askdirectory",
                        lambda **kw: "" if cancel else str(tmp_path / "missing"))
    view.copy_btn.options["command"]()
    assert [a[0] for a in actions] == ([] if cancel else ["error"])
    assert path.is_file() and view.copy_btn.options["state"] == "normal"


def test_scan_survives_a_dropped_callback_and_worker_launch_failure(panel, monkeypatch):
    view, show, _ = panel
    callbacks = []
    work = []
    view.app.after = lambda _delay, fn: callbacks.append(fn)
    monkeypatch.setattr(live_tab, "_recovery_thread", work.append)
    show(None)
    assert view.busy
    callbacks.pop()()
    work.pop()()
    callbacks.pop()()
    assert not view.busy and not callbacks

    def no_thread(_work):
        raise RuntimeError("thread limit")

    monkeypatch.setattr(live_tab, "_recovery_thread", no_thread)
    show(None)
    assert not view.busy and not callbacks
