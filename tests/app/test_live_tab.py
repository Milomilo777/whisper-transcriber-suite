"""Tests for the Live tab wiring (app/widgets/live_tab.py).

Builds the tab on a real Tk root — a layout that "looks fine" in source
can still fail to construct — but never starts a real session, so no
sound card, model, or subprocess is involved.
"""
from __future__ import annotations

import sys
import threading
import time
import types
from unittest.mock import Mock

import pytest
from tests.timing import HANG_TIMEOUT

tk = pytest.importorskip("tkinter")
from tests.app.tk_pump import pump as _update, wait_for_scan
from tkinter import ttk  # noqa: E402

from app import rtl_shaping  # noqa: E402
from app.widgets import live_tab  # noqa: E402


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError:  # pragma: no cover — headless CI without a display
        pytest.skip("no Tk display available")
    r.withdraw()
    yield r
    try:
        r.destroy()
    except tk.TclError:
        pass


@pytest.fixture
def app(root):
    """The smallest object build_live_tab actually touches."""
    a = types.SimpleNamespace()
    a.app_config = {}
    a.entry_file = "gui.py"
    a.logged: list[str] = []
    a.log = a.logged.append
    a.posted: list = []
    a.post_to_main = lambda fn: (a.posted.append(fn), fn())[1]
    a.after = root.after
    a.clipboard_clear = root.clipboard_clear
    a.clipboard_append = root.clipboard_append
    a.errors: list = []
    return a


@pytest.fixture
def built(app, root, monkeypatch):
    app.mac_mic_gate_calls = []
    app.mac_mic_notice_calls = []
    if sys.platform == "darwin":
        def _allow_mic_gate(target_app, mode="mic"):
            app.mac_mic_gate_calls.append((target_app, mode))
            return True

        monkeypatch.setattr(live_tab, "_mac_mic_gate", _allow_mic_gate)
        monkeypatch.setattr(
            live_tab, "show_mic_notice",
            lambda master, reason: app.mac_mic_notice_calls.append((master, reason)),
        )
    frame = ttk.Frame(root)
    live_tab.build_live_tab(app, frame)
    wait_for_scan(root, app)
    frame.pack(fill="both", expand=True)
    _update(root)
    return app


def test_mark_shortcut_and_muted_star(built, root):
    from unittest.mock import Mock
    from core.live import LiveEvent

    session = _fake_session([LiveEvent(kind="mark", start=75.)])
    session.mark = Mock()
    built.live_session = session
    assert built.live_text.bind("<F7>")
    assert root.bind("<F7>")
    built.live_mark_btn.configure(state="normal")
    built.live_mark_btn.invoke()
    session.mark.assert_called_once()
    live_tab._poll_once(built)
    assert "★ 01:15" in built.live_text.get("1.0", "end")
    assert built.live_text.tag_ranges("live_mark")
    assert not built.live_lines


# ----------------------------------------------------------------- build


def test_tab_builds_and_starts_idle(built):
    assert built.live_session is None
    assert built.live_transcriber is None
    assert str(built.live_start_btn.cget("state")) == "normal"
    assert str(built.live_stop_btn.cget("state")) == "disabled"
    assert "Idle" in built.live_status_var.get()


@pytest.mark.parametrize("rtl", [False, True])
def test_late_gap_fits_expanded_short_tab(app, root, rtl, request, monkeypatch):
    from app import rtl_layout
    from app.widgets.tabs import fit_or_scroll

    previous = root.tk.call("tk", "scaling")
    request.addfinalizer(lambda: root.tk.call("tk", "scaling", previous))
    root.tk.call("tk", "scaling", 2.)
    root.geometry("960x510")
    app.app_config["live_more_options_open"] = True
    inner = fit_or_scroll(root)
    live_tab.build_live_tab(app, inner)
    root.deiconify()
    wait_for_scan(root, app)
    monkeypatch.setattr(rtl_layout, "active", lambda: rtl)
    rtl_layout.mirror_tree(inner)
    assert rtl_layout.mirrored(app.live_gap_label.master) == rtl
    app.live_accurate_btn.grid()
    app.live_end_share.pack(side="left")
    root.update_idletasks()
    inner.refit()
    root.update_idletasks()
    live_tab._show_capture_gap(app, types.SimpleNamespace(
        fallback_mic_name="صدای‌من USB" if rtl else "USB Audio 01", gap_detected=True))
    root.update_idletasks()
    app.live_session = types.SimpleNamespace(waiting_seconds=lambda: 2.)
    live_tab._show_waiting_audio(app, 0.)
    root.update_idletasks()
    assert int(app.live_wait_label.grid_info()["column"]) == int(rtl)
    info = app.live_gap_label.grid_info()
    assert int(info["column"]) == int(rtl)
    assert info["sticky"] == ("e" if rtl else "w")
    assert inner.winfo_height() >= inner.winfo_reqheight()
    assert app.live_text.winfo_height() >= app.live_text.winfo_reqheight()


def test_tab_asks_for_less_height_than_the_smallest_window(built):
    """The Save / Copy / Clear row sat below the fold at the default window size: the tab
    asked for more height than fit, so it scrolled. The transcript box grows with the window
    (row weight), so it only needs a small requested height."""
    from app.dpi import scaled_size

    tab = built.live_text
    while tab.master is not tab.winfo_toplevel():
        tab = tab.master
    # 640 = the window's minimum height (App.minsize); the tab shares it with the tab strip.
    assert tab.winfo_reqheight() <= scaled_size(tab, 960, 640)[1]


def test_microphone_is_always_offered(built):
    assert "Microphone" in list(built.live_source_combo.cget("values"))


def test_system_audio_is_only_offered_when_supported(app, root, monkeypatch):
    from core import live as _live

    monkeypatch.setattr(_live, "is_available", lambda mode="mic": False)
    frame = ttk.Frame(root)
    live_tab.build_live_tab(app, frame)
    wait_for_scan(root, app)
    _update(root)
    assert list(app.live_source_combo.cget("values")) == ["Microphone"]


def test_transcript_starts_empty_and_read_only(built):
    assert live_tab._transcript_text(built) == ""
    # state stays "normal" so mouse drag-selection/copy work; typing is
    # blocked by the <Key> filter instead (see test_blocks_edit below).
    assert str(built.live_text.cget("state")) == "normal"


@pytest.mark.parametrize(
    ("keysym", "state", "expected"),
    [
        ("a", 0, True),          # plain typing -> blocked
        ("BackSpace", 0, True),  # would delete text -> blocked
        ("Left", 0, False),      # navigation -> allowed
        ("Home", 0, False),
        ("c", 4, False),         # Ctrl+C (state bit 0x4) -> allowed
        ("a", 4, False),         # Ctrl+A (select all) -> allowed
    ],
)
def test_blocks_edit(keysym, state, expected):
    assert live_tab._blocks_edit(keysym, state) is expected


# -------------------------------------------------------------- language


def test_auto_language_means_let_the_model_decide(built):
    built.live_lang_var.set("Auto")
    assert live_tab._selected_language_code(built) is None


def test_language_list_has_no_duplicate_auto_entry(built):
    """yt-dlp's 'Automatic' means the same as our 'Auto' and has no code."""
    values = list(built.live_lang_combo.cget("values"))
    assert values[0] == "Auto"
    assert "Automatic" not in values[1:]


def test_every_offered_language_maps_to_a_real_code(built):
    """A blank code would be forced onto the engine as a bad language."""
    from core.language_prior import normalize_whisper_language

    assert "Zulu" not in built.live_lang_combo.cget("values")
    for name in list(built.live_lang_combo.cget("values"))[1:]:
        built.live_lang_var.set(name)
        code = live_tab._selected_language_code(built)
        assert code and normalize_whisper_language(code) == code, name


def test_unknown_language_falls_back_to_auto(built):
    built.live_lang_var.set("Klingon")
    assert live_tab._selected_language_code(built) is None


def test_language_resolution_matches_the_transcribe_tab(built):
    """Live and file transcription must not disagree about a language."""
    from app.domain.languages import SUBTITLE_LANGUAGES

    name, expected = next((n, c) for n, c in SUBTITLE_LANGUAGES if c)
    built.live_lang_var.set(name)
    assert live_tab._selected_language_code(built) == expected


# ---------------------------------------------------------------- devices


def test_device_picker_is_disabled_for_system_audio(built):
    built.live_source_var.set("System audio (what you hear)")
    live_tab._sync_device_state(built)
    assert str(built.live_device_combo.cget("state")) == "disabled"
    built.live_source_var.set("Microphone")
    live_tab._sync_device_state(built)
    assert str(built.live_device_combo.cget("state")) == "readonly"


def test_default_device_maps_to_none(built):
    built.live_device_var.set("Default input device")
    assert live_tab._selected_device_index(built) is None


def test_named_device_maps_to_its_index(built, root, monkeypatch):
    from core import live as _live

    dev = types.SimpleNamespace(index=3, name="USB Mic")
    monkeypatch.setattr(_live, "list_input_devices", lambda: [dev])
    live_tab._scan_devices(built, live_tab._first_scan)
    wait_for_scan(root, built)
    built.live_device_var.set("3: USB Mic")
    assert live_tab._selected_device_index(built) == 3


def test_device_listing_failure_does_not_break_the_tab(built, root, monkeypatch):
    from core import live as _live

    def boom():
        raise RuntimeError("audio subsystem exploded")

    monkeypatch.setattr(_live, "list_input_devices", boom)
    live_tab._scan_devices(built, live_tab._first_scan)   # must not raise
    wait_for_scan(root, built)
    assert str(built.live_start_btn.cget("state")) == "normal"
    assert "Default input device" in list(built.live_device_combo.cget("values"))


# ------------------------------------------------------------- transcript


def test_appending_text_builds_the_transcript(built):
    live_tab._append_line(built, "hello")
    live_tab._append_line(built, "world")
    assert live_tab._transcript_text(built) == "hello\nworld"
    assert str(built.live_text.cget("state")) == "normal", "must stay selectable"


def test_empty_text_is_ignored(built):
    live_tab._append_line(built, "")
    assert live_tab._transcript_text(built) == ""


def test_clear_empties_both_the_widget_and_the_buffer(built):
    live_tab._append_line(built, "hello")
    live_tab._clear(built)
    assert live_tab._transcript_text(built) == ""
    assert built.live_text.get("1.0", "end").strip() == ""


@pytest.fixture
def on_linux(monkeypatch):
    pytest.importorskip("arabic_reshaper")
    pytest.importorskip("bidi")
    monkeypatch.setattr(rtl_shaping, "SHAPED_PLATFORMS", frozenset({sys.platform}))


PERSIAN = "امروز با خانم رضایی گفتگو می‌کنیم که بیست سال معلم بوده است."


def test_right_to_left_speech_is_shaped_where_tk_cannot_do_it(on_linux, built, root):
    root.geometry("460x700")
    root.deiconify()
    _update(root)
    box = built.live_text
    for n in range(30):
        live_tab._append_line(built, f"{n} plain English")
    _update(root)
    root.geometry("620x700")  # wider before the first right-to-left line
    _update(root)
    for n in range(30):
        live_tab._append_line(built, f"{PERSIAN} {n}")
    _update(root)
    assert box.yview()[1] >= 0.999, "the box must follow the text"
    rows = box.shaped
    assert rows is not None
    assert box._shaped._look == rows._now(), "the rows are made for the width of now"
    drawn = box.get("1.0", "end")
    assert "0 plain English\n" in drawn
    assert PERSIAN not in drawn and rtl_shaping.is_shaped(drawn)
    assert live_tab._transcript_text(built).splitlines()[-1] == f"{PERSIAN} 29"

    box.event_generate("<<SelectAll>>")
    box.event_generate("<<Copy>>")
    assert root.clipboard_get() == live_tab._transcript_text(built) + "\n"
    # Reading an earlier line, the view stays there.
    box.yview("1.0")
    _update(root)
    live_tab._append_line(built, PERSIAN)
    _update(root)
    assert box.yview()[0] == 0
    before = box.get("1.0", "end")
    for keys in ("<<Paste>>", "<<Cut>>", "<<PasteSelection>>", "<Key-z>", "<BackSpace>"):
        box.event_generate(keys)
    assert box.get("1.0", "end") == before
    live_tab._clear(built)
    assert box.get("1.0", "end").strip() == "" and box.shaped is None
    live_tab._append_line(built, "after")
    assert box.get("1.0", "end").strip() == "after"


def test_the_box_stays_a_plain_text_where_tk_shapes(built):
    assert isinstance(built.live_text, live_tab.ReadingText) == rtl_shaping.applies()


def test_copy_puts_the_transcript_on_the_clipboard(built, root):
    live_tab._append_line(built, "clipboard line")
    live_tab._copy(built)
    assert "clipboard line" in root.clipboard_get()


def test_save_writes_the_transcript(built, tmp_path, monkeypatch):
    live_tab._append_line(built, "line one")
    target = tmp_path / "out.txt"
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename",
                        lambda **kw: str(target))
    live_tab._save(built)
    assert target.read_text(encoding="utf-8").strip() == "line one"


def test_save_cancelled_writes_nothing(built, tmp_path, monkeypatch):
    live_tab._append_line(built, "line one")
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: "")
    live_tab._save(built)
    assert list(tmp_path.iterdir()) == []


def test_saving_an_empty_transcript_warns_instead_of_writing(built, monkeypatch):
    shown: list = []
    monkeypatch.setattr(live_tab, "show_error",
                        lambda *a, **kw: shown.append(a))
    monkeypatch.setattr(
        live_tab.filedialog, "asksaveasfilename",
        lambda **kw: pytest.fail("asked for a path with nothing to save"),
    )
    live_tab._save(built)
    assert shown


# ------------------------------------------------------------ start guard


def test_start_refuses_when_the_backend_is_missing(built, monkeypatch):
    from core import live as _live

    shown: list = []
    monkeypatch.setattr(_live, "is_available", lambda mode="mic": False)
    monkeypatch.setattr(
        _live, "availability_reason",
        lambda mode="mic": "sounddevice not installed",
    )
    monkeypatch.setattr(live_tab, "show_error",
                        lambda *a, **kw: shown.append(kw.get("detail", "")))
    live_tab._start(built)
    assert shown, "the user got no explanation"
    assert built.live_session is None
    assert str(built.live_start_btn.cget("state")) == "normal", "controls stayed locked"


@pytest.mark.parametrize("command", ["", "sudo apt install libportaudio2"])
def test_a_missing_library_is_named_in_the_message(built, monkeypatch, command):
    from app.widgets import voice_clone_tab
    from core import live, recorder

    shown: list = []
    monkeypatch.setattr(live, "is_available", lambda mode="mic": False)
    monkeypatch.setattr(recorder, "mic_available", lambda: False)
    monkeypatch.setattr(recorder, "mic_availability_reason", lambda: "PortAudio library not found")
    monkeypatch.setattr(recorder, "portaudio_install_command", lambda: command)
    for tab, start in ((live_tab, live_tab._start), (voice_clone_tab, voice_clone_tab._record_sample)):
        monkeypatch.setattr(tab, "show_error", lambda _app, _title, message, detail: shown.append((message, detail)))
        start(built)
    assert len(shown) == 2
    for message, detail in shown:
        assert message.split("\n\n")[1:] == ([command] if command else [])
        assert detail.splitlines() == ["PortAudio library not found"] + ([command] if command else [])


def test_a_missing_sound_bridge_is_named_instead_of_a_device_error(built, monkeypatch):
    from app.widgets import voice_clone_tab
    from core import recorder

    shown: list = []
    failure = recorder.RecorderUnavailable("Error querying device -1")
    failure.install_command = "sudo apt install pipewire-alsa"
    monkeypatch.setattr(recorder, "mic_available", lambda: True)
    monkeypatch.setattr(recorder.Recorder, "start", Mock(side_effect=failure))
    built.vc_samples = []
    for tab, start in ((live_tab, lambda app: live_tab._start_failed(app, failure, "mic")),
                       (voice_clone_tab, voice_clone_tab._record_sample)):
        monkeypatch.setattr(tab, "show_error", lambda *args, detail="": shown.append((*args[1:], detail)))
        start(built)
    assert [title for title, _message, _detail in shown] == ["Cannot listen yet", "Cannot record"]
    for _title, message, detail in shown:
        assert message == ("To use the microphone, install this package and try again:"
                           "\n\nsudo apt install pipewire-alsa")
        assert detail == "Error querying device -1\nsudo apt install pipewire-alsa"


# ------------------------------------------------ stop-during-load race
#
# Found by an adversarial review (2026-09-22): Stop, pressed while the
# worker thread was still loading the model (live_session is still
# None), used to be silently dropped -- _stop() just reset the button
# state and returned with no record of the request. When the worker
# eventually reached _started(), the session was activated anyway with
# Stop disabled and Start enabled, leaving an unstoppable, unreachable
# session; a second Start then orphaned it entirely. The fix threads a
# cancellation flag from _stop() through to _started().


def test_stop_during_load_records_cancellation_instead_of_dropping_it(built):
    assert built.live_session is None  # still "loading" from the caller's POV
    built._live_cancel_pending = False

    live_tab._stop(built)

    assert built._live_cancel_pending is True
    assert str(built.live_stop_btn.cget("state")) == "disabled"
    assert "loading" in built.live_status_var.get().lower()


def test_started_after_cancel_tears_down_instead_of_activating(built):
    done = threading.Event()
    stopped: list[str] = []
    posted: list = []

    def session_stop(**kw):
        stopped.append("session")

    def transcriber_stop():
        stopped.append("worker")

    fake_session = types.SimpleNamespace(
        stop=session_stop, drain_events=lambda limit=64: []
    )
    fake_transcriber = types.SimpleNamespace(stop=transcriber_stop)

    def post_and_signal(fn):
        # Mirror the real post_to_main bridge: queue for the caller to
        # drain on the main thread rather than running fn() here. The
        # `app` fixture's own post_to_main runs fn() immediately, which
        # is fine for every other test (always called from the main
        # thread) but this is the first test where _started's
        # cancel-teardown worker calls post_to_main from a real
        # background thread -- running a Tk widget update there raises
        # "main thread is not in main loop", same as the real app would
        # hit if it called Tk directly off-thread instead of marshalling.
        posted.append(fn)
        done.set()

    built.post_to_main = post_and_signal
    built._live_cancel_pending = True
    live_tab._started(built, fake_transcriber, fake_session)

    assert done.wait(timeout=HANG_TIMEOUT), "the cancel-teardown worker never posted back"
    assert stopped == ["session", "worker"]
    assert posted, "_stopped was never queued back to the main thread"
    posted[0]()  # drain on the main (Tk) thread, like the real bridge would

    assert built.live_session is None
    assert built.live_transcriber is None
    assert built._live_cancel_pending is False
    assert "Stopped" in built.live_status_var.get()
    assert str(built.live_start_btn.cget("state")) == "normal"
    assert str(built.live_stop_btn.cget("state")) == "disabled"


def test_started_without_cancel_activates_normally(built):
    fake_session = types.SimpleNamespace(stop=lambda **kw: None)
    fake_transcriber = types.SimpleNamespace(stop=lambda: None)

    built._live_cancel_pending = False
    live_tab._started(built, fake_transcriber, fake_session)

    assert built.live_session is fake_session
    assert built.live_transcriber is fake_transcriber
    assert "Listening" in built.live_status_var.get()


# ---------------------------------------------------------------- polling


def _fake_session(events):
    return types.SimpleNamespace(
        drain_events=lambda limit=64: events,
        stop=lambda **kw: "",
    )


def test_poll_appends_text_events(built):
    from core.live import LiveEvent

    built.live_session = _fake_session([LiveEvent(kind="text", text="spoken")])
    live_tab._poll_once(built)
    assert "spoken" in live_tab._transcript_text(built)


def test_poll_surfaces_a_warning_in_the_status_line(built):
    from core.live import LiveEvent

    built.live_session = _fake_session(
        [LiveEvent(kind="warning", detail="falling behind")]
    )
    live_tab._poll_once(built)
    assert "falling behind" in built.live_status_var.get()


def test_poll_logs_errors_without_killing_the_tab(built):
    from core.live import LiveEvent

    built.live_session = _fake_session([LiveEvent(kind="error", detail="boom")])
    live_tab._poll_once(built)
    assert any("boom" in line for line in built.logged)


def test_poll_with_no_session_is_a_no_op(built):
    built.live_session = None
    live_tab._poll_once(built)   # must not raise


def test_drain_failure_does_not_propagate(built):
    def boom(limit=64):
        raise RuntimeError("queue exploded")

    built.live_session = types.SimpleNamespace(drain_events=boom)
    live_tab._poll_once(built)   # must not raise


# ---------------------------------------------------------------- teardown


def test_stop_live_session_is_safe_when_nothing_runs(built):
    live_tab.stop_live_session(built)
    assert built.live_session is None


def test_stop_live_session_stops_both_halves(built):
    stopped: list[str] = []
    built.live_session = types.SimpleNamespace(
        stop=lambda **kw: stopped.append("session")
    )
    built.live_transcriber = types.SimpleNamespace(
        stop=lambda: stopped.append("worker")
    )
    live_tab.stop_live_session(built)
    assert stopped == ["session", "worker"]
    assert built.live_session is None
    assert built.live_transcriber is None


def test_teardown_continues_when_the_session_raises(built):
    """A wedged session must not stop the worker subprocess being killed."""
    stopped: list[str] = []

    def boom(**kw):
        raise RuntimeError("wedged")

    built.live_session = types.SimpleNamespace(stop=boom)
    built.live_transcriber = types.SimpleNamespace(
        stop=lambda: stopped.append("worker")
    )
    live_tab.stop_live_session(built)
    assert stopped == ["worker"], "the worker subprocess would have leaked"


# ------------------------------------------------------ stop: drain / discard


def _drain_posted(app, root, until, timeout=HANG_TIMEOUT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not until():
        while app.posted:
            app.posted.pop(0)()
        _update(root)
        time.sleep(0.01)


@pytest.mark.parametrize("destroy_label", [False, True])
def test_first_stop_drains_backlog_second_stop_discards(built, root, monkeypatch, destroy_label):
    """First Stop: mic off, backlog keeps transcribing, button offers
    "Discard rest". Second press: backlog dropped, worker stopped."""
    finished = threading.Event()
    calls: list[str] = []
    built.post_to_main = built.posted.append  # run on the Tk thread only

    def discard_pending():
        calls.append("discard")
        finished.set()
        return 2

    session = types.SimpleNamespace(
        stop_capture=lambda: calls.append("capture"),
        wait_drained=lambda timeout=None: finished.wait(HANG_TIMEOUT),
        discard_pending=discard_pending,
        pending_chunks=lambda: 3,
        drain_events=lambda limit=64: [],
    )
    transcriber = types.SimpleNamespace(stop=lambda: calls.append("worker"))
    built.live_session, built.live_transcriber = session, transcriber
    live_tab._set_running(built, True)

    session.waiting_seconds = lambda: 3.
    monkeypatch.setattr(live_tab, "_check_health", lambda app: None)
    monkeypatch.setattr(live_tab, "_schedule_poll", lambda app: None)
    live_tab._poll(built)
    assert built.live_wait_label.grid_info()
    if destroy_label:
        built.live_wait_label.destroy()
    live_tab._stop(built)
    if not destroy_label:
        assert not built.live_wait_label.grid_info()
    _drain_posted(built, root, lambda: "capture" in calls)
    assert built._live_draining is True
    assert built.live_stop_btn.cget("text") == "Discard rest"
    assert str(built.live_stop_btn.cget("state")) == "normal"
    live_tab._poll_once(built)
    assert "3 remaining" in built.live_status_var.get()

    built._live_stop_at -= live_tab._STOP_DEBOUNCE_S + 1.0  # the user waited (no double-click)
    live_tab._stop(built)
    _drain_posted(built, root, lambda: built.live_session is None)
    assert calls.count("discard") == 1 and "worker" in calls
    assert built.live_session is None
    assert built._live_draining is False
    assert built.live_stop_btn.cget("text") == "Stop"
    assert any("discarded 2" in m for m in built.logged)


# ------------------------------------------------------------ model picker


def _menu_labels(built):
    menu = built.live_model_menu
    return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
            if menu.type(i) == "radiobutton"]


def test_model_picker_defaults_to_tiny_and_saves_choice(built, monkeypatch):
    saved: list[dict] = []
    monkeypatch.setattr("core.config.save_config", lambda cfg: saved.append(dict(cfg)))
    labels = _menu_labels(built)
    assert labels[0] == live_tab._MODEL_AUTO and labels[1] == live_tab._MODEL_MAIN
    assert len(labels) > 2  # catalog models follow
    assert live_tab._selected_live_value(built) == "tiny"

    built.live_model_var.set(live_tab._MODEL_MAIN)
    live_tab._on_live_model_selected(built)
    assert built.app_config["live_model"] == "main"
    assert saved and saved[-1]["live_model"] == "main"


@pytest.mark.parametrize("height", [640, 1200, 3000])
def test_x11_model_menu_keyboard_reaches_last_visible_choice(built, root, monkeypatch, height, request):
    if root.tk.call("tk", "windowingsystem") != "x11":
        pytest.skip("X11 menu bindings")
    monkeypatch.setattr(tk.Menu, "winfo_screenheight", lambda _: height)
    monkeypatch.setattr("core.config.save_config", lambda cfg: None)
    previous = root.tk.call("tk", "scaling")
    request.addfinalizer(lambda: root.tk.call("tk", "scaling", previous))
    root.tk.call("tk", "scaling", 2.)
    live_tab._rebuild_model_menu(built)
    expected = live_tab._live_model_choices(built)
    menu = built.live_model_menu
    seen = []
    menu.post(5, 5)
    try:
        while True:
            root.update_idletasks()
            assert menu.winfo_reqheight() <= height
            menu.activate(0)
            for _ in range(len(expected)):
                active = menu.index("active")
                if menu.type(active) == "radiobutton":
                    seen.append(menu.entrycget(active, "value"))
                if active == menu.index("end"):
                    break
                root.tk.call("tk::MenuNextEntry", menu, 1)
            if menu.type("active") != "cascade":
                break
            root.tk.call("tk::MenuRightArrow", menu)
            menu = menu.nametowidget(menu.entrycget("active", "menu"))
            assert menu.winfo_ismapped()
        assert seen == [label for label, _ in expected]
        assert (menu is built.live_model_menu) == (height == 3000)
        root.tk.call("tk::MenuInvoke", menu, 0)
        assert built.app_config["live_model"] == expected[-1][1]
    finally:
        built.live_model_menu.unpost()


def test_language_defaults_to_english(built):
    assert built.live_lang_var.get() == "English"
    assert live_tab._selected_language_code(built) == "en"


def test_missing_model_is_greyed_and_offers_download(app, root, monkeypatch, tmp_path):
    app.app_config["hub_folder"] = str(tmp_path)  # empty hub: nothing downloaded
    frame = ttk.Frame(root)
    live_tab.build_live_tab(app, frame)
    wait_for_scan(root, app)
    frame.pack()
    _update(root)
    menu = app.live_model_menu
    tiny_label = app.live_model_var.get()  # the tiny default is selected
    tiny = next(i for i in range(menu.index("end") + 1)
                if menu.type(i) == "radiobutton"
                and menu.entrycget(i, "value") == tiny_label)
    assert "not downloaded" in menu.entrycget(tiny, "label")
    assert app.live_model_btn.cget("style") == live_tab._MODEL_MISSING_STYLE
    assert app.live_model_dl_btn.grid_info()


def test_downloaded_model_is_bold_and_hides_download(app, root, monkeypatch):
    monkeypatch.setattr("core.model_manager.model_downloaded", lambda cfg, slug: True)
    frame = ttk.Frame(root)
    live_tab.build_live_tab(app, frame)
    wait_for_scan(root, app)
    frame.pack()
    _update(root)
    assert not any("not downloaded" in lbl for lbl in _menu_labels(app))
    assert app.live_model_btn.cget("style") == live_tab._MODEL_READY_STYLE
    assert not app.live_model_dl_btn.grid_info()


def test_download_button_fetches_the_selected_model(app, root, monkeypatch, tmp_path):
    app.app_config["hub_folder"] = str(tmp_path)
    frame = ttk.Frame(root)
    live_tab.build_live_tab(app, frame)
    wait_for_scan(root, app)
    frame.pack()
    _update(root)
    got: list[str] = []

    def fake_ensure(cfg, progress_cb=None, **kw):
        got.append(cfg["whisper_model"])
        if progress_cb:
            progress_cb({"percent": 50, "detail": "halfway"})
        import pathlib
        p = pathlib.Path(cfg["model_path"])
        p.mkdir(parents=True, exist_ok=True)
        (p / "model.bin").write_bytes(b"x")
        return str(p)

    monkeypatch.setattr("core.model_manager.ensure_model", fake_ensure)
    queued: list = []
    app.post_to_main = queued.append  # like the real app: run later, on Tk
    live_tab._download_live_model(app)
    deadline = time.monotonic() + HANG_TIMEOUT
    while app._live_model_downloading and time.monotonic() < deadline:
        while queued:
            queued.pop(0)()
        _update(root)
        time.sleep(0.02)
    _update(root)
    assert got == ["tiny"]
    assert app.live_model_btn.cget("style") == live_tab._MODEL_READY_STYLE
    assert not app.live_model_dl_btn.grid_info()


def test_prepare_live_model_uses_main_model_on_gpu(built, monkeypatch):
    monkeypatch.setattr(live_tab, "_live_device", lambda cfg: "cuda")
    built.app_config["live_model"] = "auto"
    assert live_tab._prepare_live_model(built, "fa") is None


def test_prepare_live_model_falls_back_when_download_fails(built, monkeypatch, tmp_path):
    monkeypatch.setattr(live_tab, "_live_device", lambda cfg: "cpu")

    def boom(cfg, *a, **kw):
        raise OSError("offline")

    monkeypatch.setattr("core.model_manager.ensure_model", boom)
    built.app_config.update(live_model="auto", hub_folder=str(tmp_path))
    assert live_tab._prepare_live_model(built, "fa") is None
    assert any("could not download" in m for m in built.logged)


# ------------------------------------------- read-only transcript (L3/L4)


@pytest.mark.parametrize(
    ("keysym", "state", "platform", "expected"),
    [
        ("v", 4, "win32", True),       # Ctrl+V pastes -> blocked
        ("x", 4, "win32", True),       # Ctrl+X cuts -> blocked
        ("h", 4, "win32", True),       # Text class Ctrl+H deletes -> blocked
        ("Tab", 0, "win32", True),     # inserts a tab character -> blocked
        ("Insert", 1, "win32", True),  # Shift+Insert pastes -> blocked
        ("Insert", 4, "win32", False), # Ctrl+Insert copies -> allowed
        ("c", 8, "darwin", False),     # Command+C on macOS -> allowed
        ("a", 8, "darwin", False),     # Command+A on macOS -> allowed
        ("v", 8, "darwin", True),      # Command+V on macOS -> blocked
        ("c", 8, "win32", True),       # 0x8 is Num Lock off macOS: no copy pass
        ("Left", 4, "win32", False),   # Ctrl+Left word jump -> allowed
    ],
)
def test_blocks_edit_per_platform(keysym, state, platform, expected):
    assert live_tab._blocks_edit(keysym, state, platform) is expected


@pytest.mark.parametrize(
    ("keycode", "expected"),
    [(67, False), (65, False), (45, False), (86, True), (88, True)],
)
def test_copy_works_with_a_non_latin_keyboard_layout(keycode, expected):
    """A Persian layout reports the layout's letter as the keysym."""
    assert live_tab._blocks_edit("Arabic_seen", 4, "win32", keycode) is expected
    assert live_tab._blocks_edit("Arabic_seen", 0, "win32", keycode) is True


def test_keys_and_paste_cannot_change_the_transcript(built, root):
    text = built.live_text
    live_tab._append_line(built, "kept line")
    before = text.get("1.0", "end")
    root.clipboard_clear()
    root.clipboard_append("PASTED")
    # A withdrawn window can silently drop every synthetic keystroke.
    root.deiconify()
    root.update_idletasks()
    text.focus_force()
    root.update()
    assert root.focus_get() is text
    for seq in ("<Tab>", "<Control-v>", "<Control-x>", "<Control-h>",
                "<Control-d>", "<Control-k>", "<Control-o>", "<Control-t>",
                "<BackSpace>", "<Delete>", "<Return>", "<Key-z>"):
        text.event_generate(seq, when="now")
    for virtual in ("<<Paste>>", "<<Cut>>", "<<Clear>>"):
        text.event_generate(virtual, when="now")
    _update(root)
    assert text.get("1.0", "end") == before


# -------------------------------------------- dead mic / dead worker (S07-2)


def _health_session(**overrides):
    calls: list[str] = []
    ns = types.SimpleNamespace(
        calls=calls,
        drain_events=lambda limit=64: [],
        capture_error=lambda: "",
        input_signal_state=lambda: "ok",
        stop_capture=lambda: calls.append("capture"),
        wait_drained=lambda timeout=None: True,
        pending_chunks=lambda: 0,
        finish_recording=lambda: calls.append("finish") or "",
        keep_recording=False,
    )
    for key, value in overrides.items():
        setattr(ns, key, value)
    return ns


def _listening(built, session, transcriber=None):
    built.post_to_main = built.posted.append  # Tk-thread only, like the app
    built.live_session = session
    built.live_transcriber = transcriber or types.SimpleNamespace(
        stop=lambda: None, is_running=lambda: True
    )
    built._live_stop_reason = ""
    live_tab._set_running(built, True)
    built.live_status_var.set("Listening…")


def test_a_microphone_that_dies_is_shown_and_the_session_stops(built, root, monkeypatch):
    from core.live import LiveEvent

    shown: list = []
    monkeypatch.setattr(live_tab, "show_error",
                        lambda *a, **kw: shown.append((a[2], kw.get("detail", ""))))
    session = _health_session(last_error="Error querying device -1")
    session.capture_error = lambda: session.last_error
    # LiveSession also emits the recorder's error as the capture thread stops.
    events = [LiveEvent(kind="error", detail=session.last_error)]
    session.drain_events = lambda: [events.pop()] if events and session.calls else []
    _listening(built, session)

    live_tab._poll(built)
    advice = "Check that the audio device is connected and selected."
    assert built.live_status_var.get() == f"Stopped listening: {advice}"
    _drain_posted(built, root, lambda: built.live_session is None)
    assert built.live_session is None
    assert shown == [(advice, "Error querying device -1")]
    from app.domain.log_line import to_person
    errors = [line for line in built.logged if "Error querying device -1" in line]
    assert errors and all(to_person(line) is None for line in errors)
    assert "capture" in session.calls, "captured audio was not drained"
    assert built.live_status_var.get() == f"Stopped: {advice}"
    assert str(built.live_start_btn.cget("state")) == "normal"


@pytest.mark.parametrize("detail", ["ورودی‌صدا", "音频设备", "Microphone"])
def test_capture_details_do_not_become_a_raw_status(built, monkeypatch, detail):
    from app.domain.log_line import to_person

    _listening(built, _health_session(capture_error=lambda: detail))
    monkeypatch.setattr(live_tab, "_stop", lambda app: None)
    monkeypatch.setattr(built, "after", lambda *args: None)
    live_tab._check_health(built)
    assert detail not in built.live_status_var.get()
    assert detail in built.logged[-1]
    assert to_person(built.logged[-1]) is None


def test_unrelated_live_errors_stay_visible(built):
    from app.domain.log_line import to_person
    from core.live import LiveEvent

    event = LiveEvent(kind="error", detail="Recognition failed")
    _listening(built, _health_session(drain_events=lambda: [event]))
    live_tab._poll_once(built)
    assert to_person(built.logged[-1]) == ("Live error: Recognition failed", "problem")


def test_a_dead_worker_is_shown_and_the_session_stops(built, root, monkeypatch):
    shown: list = []
    monkeypatch.setattr(live_tab, "show_error",
                        lambda *a, **kw: shown.append(kw.get("detail", "")))
    _listening(built, _health_session(), types.SimpleNamespace(
        stop=lambda: None, is_running=lambda: False))

    live_tab._poll(built)
    _drain_posted(built, root, lambda: built.live_session is None)
    assert shown and "stopped unexpectedly" in shown[0]
    assert built.live_status_var.get().startswith("Stopped: ")


def test_a_fatal_event_stops_the_session_once(built, root, monkeypatch):
    from core.live import LiveEvent

    shown: list = []
    monkeypatch.setattr(live_tab, "show_error",
                        lambda *a, **kw: shown.append(kw.get("detail", "")))
    events = [LiveEvent(kind="fatal", detail="worker gone"),
              LiveEvent(kind="fatal", detail="worker gone")]
    def drain_events(limit=64):
        batch = events[:limit]
        del events[:limit]
        return batch

    session = _health_session(drain_events=drain_events)
    _listening(built, session)

    live_tab._poll(built)
    _drain_posted(built, root, lambda: built.live_session is None)
    assert events == []
    assert len(shown) == 1 and "worker gone" in shown[0]
    assert session.calls.count("capture") == 1


def test_a_fatal_event_during_exit_starts_nothing(built, monkeypatch):
    from core.live import LiveEvent

    monkeypatch.setattr(live_tab, "show_error",
                        lambda *a, **kw: pytest.fail("dialog during teardown"))
    session = _health_session(
        drain_events=lambda limit=64: [LiveEvent(kind="fatal", detail="x")])
    _listening(built, session)
    built._closing = True
    live_tab._poll_once(built)
    assert "capture" not in session.calls
    assert built._live_stop_reason == ""
    built.live_session = None


def test_failed_start_removes_the_session_folder(built, root, monkeypatch, tmp_path):
    import app.services.live_service as live_service
    from core import live as _live

    class FakeTranscriber:
        def __init__(self, *a, **kw):
            pass

        def start(self, *, wait_ready=True):
            pass

        def wait_ready(self):
            pass

        def transcribe_chunk(self, path):
            return ""

        def stop(self):
            pass

    finished: list = []

    class FailingSession:
        def __init__(self, **kw):
            self.keep_recording = kw.get("keep_recording")

        def start(self):
            raise RuntimeError("device busy")

        def finish_recording(self):
            finished.append(self.keep_recording)
            return ""

    monkeypatch.setattr(live_service, "LiveTranscriber", FakeTranscriber)
    monkeypatch.setattr(_live, "LiveSession", FailingSession)
    monkeypatch.setattr(_live, "is_available", lambda mode="mic": True)
    monkeypatch.setattr(live_tab, "_prepare_live_model", lambda app, lang: None)
    monkeypatch.setattr(live_tab, "show_error", lambda *a, **kw: None)
    built.post_to_main = built.posted.append
    live_tab._start(built)
    _drain_posted(built, root, lambda: finished and "Idle" in built.live_status_var.get())
    if sys.platform == "darwin":
        assert built.mac_mic_gate_calls == [(built, "mic")]
    assert finished == [False]


def test_lines_added_during_the_save_dialog_stay_unsaved(built, tmp_path, monkeypatch):
    out = tmp_path / "mine.txt"

    def dialog(**kw):
        live_tab._append_line(built, "arrived while the dialog was open")
        return str(out)

    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", dialog)
    live_tab._append_line(built, "line one")
    assert live_tab._save(built) is True
    assert out.read_text(encoding="utf-8").splitlines() == ["line one"]
    assert live_tab.has_unsaved_transcript(built), "the late line would be lost at exit"


def test_autosave_never_overwrites_and_picks_a_free_name(built, tmp_path, monkeypatch):
    built.app_config["download_folder"] = str(tmp_path)
    monkeypatch.setattr(live_tab.time, "strftime", lambda fmt: "20260101-000000")
    taken = tmp_path / "live-transcript-20260101-000000.txt"
    taken.write_text("older file", encoding="utf-8")
    live_tab._append_line(built, "new text")
    path = live_tab.autosave_unsaved_transcript(built)
    assert path.endswith("live-transcript-20260101-000000-2.txt")
    assert taken.read_text(encoding="utf-8") == "older file"


def test_autosave_keeps_text_that_holds_a_lone_surrogate(built, tmp_path):
    """A lone surrogate cannot be encoded as UTF-8. The autosave used to delete its file
    and return "", so the unsaved live transcript was lost; the bad character is
    replaced and the rest of the text is written."""
    built.app_config["download_folder"] = str(tmp_path)
    live_tab._append_line(built, "before" + chr(0xD800) + "after")
    live_tab._append_line(built, "second line")
    path = live_tab.autosave_unsaved_transcript(built)
    assert path, "the autosave must report the file it wrote"
    text = open(path, encoding="utf-8").read()
    assert text.splitlines() == ["before" + chr(0xFFFD) + "after", "second line"]


def test_manual_save_keeps_text_that_holds_a_lone_surrogate(built, tmp_path, monkeypatch):
    target = tmp_path / "mine.txt"
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: str(target))
    live_tab._append_line(built, "x" + chr(0xDC80) + "y")
    assert live_tab._save(built) is True
    assert target.read_text(encoding="utf-8").strip() == "x" + chr(0xFFFD) + "y"


def test_copy_text_has_no_lone_surrogate(built):
    live_tab._append_line(built, "x" + chr(0xDC80) + "y")
    assert live_tab._transcript_text(built) == "x" + chr(0xFFFD) + "y"


def test_no_signal_hint_comes_and_goes(built):
    state = {"value": "no_audio"}
    _listening(built, _health_session(input_signal_state=lambda: state["value"]))
    live_tab._check_health(built)
    assert built.live_status_var.get() == live_tab._NO_AUDIO_HINT
    state["value"] = "silent"
    live_tab._check_health(built)
    assert built.live_status_var.get() == live_tab._SILENT_HINT
    state["value"] = "ok"
    live_tab._check_health(built)
    assert built.live_status_var.get() == "Listening…"
    built.live_session = None


def test_silence_names_the_missing_bridge_to_the_sound_server(built, monkeypatch):
    # Debian 13 KDE with a sound card: the app heard the card, not the input chosen on the desktop.
    calls = []
    monkeypatch.setattr("core.recorder.sound_bridge_command",
                        lambda: calls.append(1) or "sudo apt install pipewire-alsa")
    _listening(built, _health_session(input_signal_state=lambda: "silent"))
    live_tab._check_health(built)
    live_tab._check_health(built)
    shown = built.live_status_var.get()
    assert shown.startswith(live_tab._SILENT_HINT) and shown.endswith("sudo apt install pipewire-alsa")
    assert calls == [1]
    built.live_session = None


def test_poll_rearms_even_when_a_step_raises(built, monkeypatch):
    _listening(built, _health_session())

    def boom(app):
        raise RuntimeError("bad event")

    monkeypatch.setattr(live_tab, "_poll_once", boom)
    built._live_poll_scheduled = False
    live_tab._poll(built)
    assert built._live_poll_scheduled is True, "the transcript would freeze"
    built.live_session = None


# ------------------------------------------------ thread-safe log (S07-8)


def test_live_worker_gets_a_thread_safe_log(built, root, monkeypatch):
    import app.services.live_service as live_service
    from core import live as _live

    got: dict = {}

    class FakeTranscriber:
        def __init__(self, entry_file, *, language=None, log=None, model_slug=None, expected_main=None):
            got["log"] = log

        def start(self, *, wait_ready=True):
            pass

        def wait_ready(self):
            pass

        def transcribe_chunk(self, path):
            return ""

        def stop(self):
            pass

    class FakeSession:
        def __init__(self, **kw):
            got["keep"] = kw.get("keep_recording")

        def start(self):
            pass

    monkeypatch.setattr(live_service, "LiveTranscriber", FakeTranscriber)
    monkeypatch.setattr(_live, "LiveSession", FakeSession)
    monkeypatch.setattr(_live, "is_available", lambda mode="mic": True)
    monkeypatch.setattr(live_tab, "_prepare_live_model", lambda app, lang: None)
    built.post_to_main = built.posted.append
    live_tab._start(built)
    _drain_posted(built, root, lambda: "log" in got and built.live_session is not None)
    if sys.platform == "darwin":
        assert built.mac_mic_gate_calls == [(built, "mic")]
    assert got["log"] is not built.log
    assert got["keep"] is False

    worker = threading.Thread(target=lambda: got["log"]("from the reader thread"))
    worker.start()
    worker.join()
    assert "from the reader thread" not in built.logged, "Tk touched off-thread"
    _drain_posted(built, root, lambda: "from the reader thread" in built.logged)
    assert "from the reader thread" in built.logged
    built.live_session = None


def test_live_session_is_given_the_users_corrections(built, root, monkeypatch):
    import app.services.live_service as live_service
    from core import live as _live

    got: dict = {}

    class FakeTranscriber:
        def __init__(self, entry_file, **_kw):
            pass

        def start(self, *, wait_ready=True):
            pass

        def wait_ready(self):
            pass

        def stop(self):
            pass

    class FakeSession:
        def __init__(self, **kw):
            got["correct"] = kw.get("correct_line")

        def start(self):
            pass

    monkeypatch.setattr(live_service, "LiveTranscriber", FakeTranscriber)
    monkeypatch.setattr(_live, "LiveSession", FakeSession)
    monkeypatch.setattr(_live, "is_available", lambda mode="mic": True)
    monkeypatch.setattr(live_tab, "_prepare_live_model", lambda app, lang: None)
    built.app_config["corrections"] = "Jon = John"
    built.post_to_main = built.posted.append
    live_tab._start(built)
    _drain_posted(built, root, lambda: "correct" in got and built.live_session is not None)
    assert got["correct"]("Jon is here") == "John is here"
    built.live_session = None


# ----------------------------------------------- the recording (S07-6)


@pytest.mark.parametrize("keep", [False, True])
def test_stop_applies_the_keep_audio_choice(built, root, keep):
    kept_path = "C:/cache/live/x/live-session.wav"
    session = _health_session()
    session.finish_recording = lambda: kept_path if session.keep_recording else ""
    _listening(built, session)
    built.live_keep_var.set(keep)
    live_tab._stop(built)
    _drain_posted(built, root, lambda: built.live_session is None)
    assert session.keep_recording is keep
    assert any(kept_path in m for m in built.logged) is keep


def test_keep_audio_choice_is_saved(built, monkeypatch):
    saved: list = []
    monkeypatch.setattr("core.config.save_config", lambda cfg: saved.append(dict(cfg)))
    built.live_keep_var.set(True)
    live_tab._on_keep_toggled(built)
    assert built.app_config["live_keep_recording"] is True
    assert saved and saved[-1]["live_keep_recording"] is True


# --------------------------------------------- nothing lost on exit (S07-5)


def test_exit_with_nothing_unsaved_asks_nothing(built, monkeypatch):
    from tkinter import messagebox

    monkeypatch.setattr(messagebox, "askyesnocancel",
                        lambda *a, **kw: pytest.fail("asked without unsaved text"))
    assert live_tab.save_before_exit(built) is True
    live_tab._append_line(built, "said")
    built._live_saved_count = 1
    assert live_tab.save_before_exit(built) is True


@pytest.mark.parametrize(
    ("answer", "dialog_path", "exits"),
    [(None, "", False), (False, "", True), (True, "", False), (True, "OUT", True)],
)
def test_exit_question_for_unsaved_text(built, monkeypatch, tmp_path,
                                        answer, dialog_path, exits):
    from tkinter import messagebox

    out = tmp_path / "t.txt"
    monkeypatch.setattr(messagebox, "askyesnocancel", lambda *a, **kw: answer)
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename",
                        lambda **kw: str(out) if dialog_path else "")
    live_tab._append_line(built, "hello there")
    assert live_tab.save_before_exit(built) is exits
    assert out.exists() is (dialog_path == "OUT")
    assert built._live_exit_discard is (answer is False)


def test_teardown_autosaves_unsaved_text_including_the_tail(built, tmp_path):
    from core.live import LiveEvent

    built.app_config["download_folder"] = str(tmp_path)
    live_tab._append_line(built, "first line")
    tail = [LiveEvent(kind="text", text="tail line")]
    built.live_session = types.SimpleNamespace(
        stop=lambda **kw: "",
        drain_events=lambda limit=64: [tail.pop()] if tail else [],
        finish_recording=lambda: "",
    )
    built.live_transcriber = types.SimpleNamespace(stop=lambda: None)
    live_tab.stop_live_session(built)
    files = list(tmp_path.glob("live-transcript-*.txt"))
    assert len(files) == 1
    assert files[0].read_text(encoding="utf-8").splitlines() == ["first line", "tail line"]
    assert any(str(files[0]) in m for m in built.logged)


def test_teardown_respects_a_no_to_saving(built, tmp_path):
    built.app_config["download_folder"] = str(tmp_path)
    live_tab._append_line(built, "throw away")
    built._live_exit_discard = True
    live_tab.stop_live_session(built)
    assert not list(tmp_path.glob("live-transcript-*.txt"))


def test_saved_text_is_not_autosaved_again(built, tmp_path, monkeypatch):
    built.app_config["download_folder"] = str(tmp_path)
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename",
                        lambda **kw: str(tmp_path / "mine.txt"))
    live_tab._append_line(built, "saved by hand")
    assert live_tab._save(built) is True
    built._live_exit_discard = False
    live_tab.stop_live_session(built)
    assert not list(tmp_path.glob("live-transcript-*.txt"))


def test_theme_switch_recolours_the_model_picker(app, root, monkeypatch, tmp_path):
    """ttk styles belong to a theme and menu entries are not widgets: both are redone after a
    theme switch (card C2.61 review)."""
    sv_ttk = pytest.importorskip("sv_ttk")
    from app.theme import tokens

    monkeypatch.setattr(tokens, "_theme", "dark")
    sv_ttk.set_theme("dark", root)
    app.app_config["hub_folder"] = str(tmp_path)  # nothing downloaded: the grey entries
    frame = ttk.Frame(root)
    live_tab.build_live_tab(app, frame)
    wait_for_scan(root, app)
    frame.pack()
    _update(root)
    dark = tokens.DARK_VARIANTS[tokens.TEXT_MISSING]
    style = ttk.Style(root)
    assert str(style.lookup(live_tab._MODEL_MISSING_STYLE, "foreground")) == dark

    def grey_entries() -> set[str]:
        menu = app.live_model_menu
        return {str(menu.entrycget(i, "foreground")) for i in range(menu.index("end") + 1)
                if menu.type(i) == "radiobutton" and "not downloaded" in menu.entrycget(i, "label")}

    assert grey_entries() == {dark}
    sv_ttk.set_theme("light", root)
    tokens.set_theme("light")
    live_tab.apply_theme(app)
    assert str(style.lookup(live_tab._MODEL_MISSING_STYLE, "foreground")) == tokens.TEXT_MISSING
    assert grey_entries() == {tokens.TEXT_MISSING}


# ------------------------------- English-only model + another language (C2.59b)
#
# tiny.en with Persian turned Persian speech into made-up English lines
# ("Ciao, ciao, ciao") with only a log warning. The tab now asks first.


@pytest.fixture
def ask(built, monkeypatch):
    """Answer the English-only dialog with ``ask.answer``; record each prompt."""
    from app.dialogs import english_only_model as dlg

    monkeypatch.setattr(live_tab, "_live_device", lambda config: "cpu")
    monkeypatch.setattr("core.config.save_config", lambda cfg: None)
    prompts: list = []

    def fake(master, prompt):
        prompts.append(prompt)
        return fake.answer

    fake.answer = dlg.CHOICE_CANCEL
    fake.prompts = prompts
    monkeypatch.setattr(dlg, "ask_english_only", fake)
    built.post_to_main = built.posted.append
    return fake


def _pick(built, slug, language):
    built.app_config["live_model"] = slug
    label = next(lbl for lbl, v in live_tab._live_model_choices(built) if v == slug)
    built.live_model_var.set(label)
    built.live_lang_var.set(language)


def _finish_device_check(built):
    deadline = time.monotonic() + HANG_TIMEOUT
    while not built.posted and time.monotonic() < deadline:
        time.sleep(0.01)
    assert built.posted, "the Live device check never posted its result"
    built.posted.pop(0)()


def _check_language(built, *, on_start=True, probes=True):
    ready = []
    live_tab._check_model_language(built, (lambda: ready.append(True)) if on_start else None)
    if probes:
        _finish_device_check(built)
    else:
        assert not built.posted
    return bool(ready)


@pytest.mark.parametrize("slug,language,expected", [
    ("tiny.en", "English", None),
    ("tiny.en", "Persian", ("tiny.en", "small", "small", "cpu")),
    ("tiny.en", "Auto", ("tiny.en", "small", "small", "cpu")),
    ("distil-large-v3", "German", ("distil-large-v3", "small", "small", "cpu")),
    ("small", "Persian", None),
    ("auto", "Persian", None),       # Automatic picks a multilingual model on a CPU
])
def test_english_only_pair_decision(built, slug, language, expected):
    _pick(built, slug, language)
    lang = live_tab._selected_language_code(built)
    assert live_tab._english_only_pair(built, lang, "cpu") == expected


def test_main_model_counts_when_live_uses_it(built):
    built.app_config["whisper_model"] = "medium.en"
    _pick(built, "main", "Persian")
    assert live_tab._english_only_pair(built, "fa", "cpu") == ("medium.en", "small", "small", "cpu")


def test_automatic_on_a_gpu_with_an_english_only_main_model(built):
    built.app_config["whisper_model"] = "distil-large-v3"
    _pick(built, "auto", "Persian")
    assert live_tab._english_only_pair(built, "fa", "cuda") == (
        "distil-large-v3", "large-v3-turbo", "large-v3-turbo", "cuda",
    )


def test_automatic_on_cpu_does_not_warn_about_the_main_model(built, ask):
    built.app_config["whisper_model"] = "tiny.en"
    _pick(built, "auto", "Persian")
    assert _check_language(built)
    assert ask.prompts == []


def test_fine_pair_never_asks(built, ask):
    _pick(built, "tiny.en", "English")
    assert _check_language(built, probes=False)
    _pick(built, "small", "Persian")
    assert _check_language(built, probes=False)
    assert ask.prompts == []


def test_prompt_names_the_problem_and_the_fix(built, ask):
    _pick(built, "tiny.en", "Persian")
    _check_language(built)
    prompt = ask.prompts[0]
    assert prompt.model == "tiny.en" and prompt.alternative == "small"
    assert "Persian speech will come out as wrong English text" in prompt.problem()
    assert "Persian" in prompt.reason
    assert "500 MB" in prompt.recommendation() or "Already" in prompt.recommendation()


def test_switch_changes_the_live_model_and_lets_start_go_on(built, ask):
    from app.dialogs import english_only_model as dlg

    ask.answer = dlg.CHOICE_SWITCH
    _pick(built, "tiny.en", "Persian")
    assert _check_language(built)
    assert built.app_config["live_model"] == "small"
    assert live_tab._selected_live_value(built) == "small"
    assert len(ask.prompts) == 1  # the switch itself does not ask again


def test_switch_on_a_change_downloads_a_missing_model(built, ask, monkeypatch, tmp_path):
    from app.dialogs import english_only_model as dlg

    built.app_config["hub_folder"] = str(tmp_path)  # nothing downloaded
    fetched: list[str] = []
    monkeypatch.setattr(live_tab, "_download_live_model",
                        lambda app: fetched.append(live_tab._selected_live_value(app)))
    ask.answer = dlg.CHOICE_SWITCH
    _pick(built, "tiny.en", "Persian")
    _check_language(built, on_start=False)
    assert fetched == ["small"]


def test_keep_is_remembered_for_the_session(built, ask):
    from app.dialogs import english_only_model as dlg

    ask.answer = dlg.CHOICE_KEEP
    _pick(built, "tiny.en", "Persian")
    assert _check_language(built)
    assert built.app_config["live_model"] == "tiny.en"  # never switched silently
    assert _check_language(built, probes=False)
    assert len(ask.prompts) == 1
    built.live_lang_var.set("German")  # a different pair asks again
    _check_language(built)
    assert len(ask.prompts) == 2


def test_cancel_stops_start_before_anything_runs(built, ask, monkeypatch):
    from core import live as _live

    monkeypatch.setattr(_live, "is_available", lambda mode="mic": True)
    _pick(built, "tiny.en", "Persian")
    live_tab._start(built)
    if sys.platform == "darwin":
        assert built.mac_mic_gate_calls == [(built, "mic")]
    _finish_device_check(built)
    assert len(ask.prompts) == 1
    assert built.live_status_var.get() == "Idle."
    assert str(built.live_start_btn.cget("state")) == "normal"
    assert built.app_config["live_model"] == "tiny.en"


def test_choose_another_opens_the_model_menu(built, ask, monkeypatch, root):
    from app.dialogs import english_only_model as dlg

    opened: list = []
    monkeypatch.setattr(live_tab, "_open_model_menu", lambda app: opened.append(app))
    ask.answer = dlg.CHOICE_CHOOSE
    _pick(built, "tiny.en", "Persian")
    assert not _check_language(built)
    deadline = time.monotonic() + HANG_TIMEOUT
    while not opened and time.monotonic() < deadline:
        _update(root)
        time.sleep(0.02)
    assert opened == [built]


def test_changing_the_language_asks(built, ask, root):
    _pick(built, "tiny.en", "English")
    built.live_lang_var.set("Persian")
    built.live_lang_combo.event_generate("<<ComboboxSelected>>")
    _update(root)
    _finish_device_check(built)
    assert len(ask.prompts) == 1


def test_live_language_callback_returns_during_device_probe(built, ask, root, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    threads = []
    built.post_to_main = built.posted.append
    _pick(built, "auto", "Persian")
    built.app_config["whisper_model"] = "tiny.en"

    def device(_config):
        threads.append(threading.current_thread())
        entered.set()
        if threading.current_thread() is not threading.main_thread():
            release.wait(HANG_TIMEOUT)
        return "cuda"

    monkeypatch.setattr(live_tab, "_live_device", device)
    try:
        built.live_lang_combo.event_generate("<<ComboboxSelected>>")
        _update(root)
        assert entered.wait(HANG_TIMEOUT)
        assert threads[0] is not threading.current_thread()
        assert ask.prompts == []
    finally:
        release.set()
    _drain_posted(built, root, lambda: bool(ask.prompts))
    assert [prompt.model for prompt in ask.prompts] == ["tiny.en"]


@pytest.mark.parametrize("change", [
    "language", "device", "source", "destroy", "stop",
    "_closing", "_exit_prompt_open", "_exit_waiting",
])
def test_pending_live_start_discards_stale_device_result(built, ask, monkeypatch, change):
    from app.dialogs import english_only_model as dlg
    from core import live as _live

    starts = []
    ask.answer = dlg.CHOICE_KEEP
    _pick(built, "tiny.en", "Persian")
    monkeypatch.setattr(_live, "is_available", lambda mode="mic": True)
    monkeypatch.setattr(live_tab, "_start_session", lambda app, mode: starts.append(mode))
    built.live_start_btn.invoke()
    if sys.platform == "darwin":
        assert built.mac_mic_gate_calls == [(built, "mic")]

    if change == "language":
        # Change away and back while the result is queued. The newer checks
        # supersede the start request even when its values match again.
        built.live_lang_var.set("English")
        live_tab._check_model_language(built)
        built.live_lang_var.set("Persian")
        live_tab._check_model_language(built)
    elif change == "device":
        built.app_config["device"] = "cuda"
    elif change == "source":
        built.live_source_var.set(live_tab._SOURCE_SYSTEM)
    elif change == "destroy":
        built.live_start_btn.destroy()
    elif change == "stop":
        live_tab._stop(built)
    else:
        setattr(built, change, True)

    _finish_device_check(built)
    if change == "language":
        _finish_device_check(built)
        assert len(ask.prompts) == 1
    else:
        assert ask.prompts == []
    assert starts == []


def test_current_live_start_continues_once_after_confirmation(built, ask, monkeypatch):
    from app.dialogs import english_only_model as dlg
    from core import live as _live

    starts = []
    ask.answer = dlg.CHOICE_KEEP
    _pick(built, "tiny.en", "Persian")
    monkeypatch.setattr(_live, "is_available", lambda mode="mic": True)
    monkeypatch.setattr(live_tab, "_start_session", lambda app, mode: starts.append(mode))
    built.live_start_btn.invoke()
    built.live_start_btn.invoke()
    if sys.platform == "darwin":
        assert built.mac_mic_gate_calls == [(built, "mic"), (built, "mic")]
    assert starts == []
    _finish_device_check(built)
    _finish_device_check(built)
    assert len(ask.prompts) == 1
    assert starts == ["mic"]


def test_changing_the_model_asks(built, ask):
    _pick(built, "small", "Persian")
    label = next(lbl for lbl, v in live_tab._live_model_choices(built) if v == "base.en")
    built.live_model_var.set(label)
    live_tab._on_live_model_selected(built)
    _finish_device_check(built)
    assert [p.model for p in ask.prompts] == ["base.en"]


def test_model_menu_marks_english_only_models(built):
    labels = _menu_labels(built)
    tiny_en = next(lbl for lbl in labels if lbl.startswith("Tiny (English)"))
    assert "English-only" in tiny_en
    tiny = next(lbl for lbl in labels if lbl.startswith("Tiny —"))
    assert "English-only" not in tiny
    distil = [lbl for lbl in labels if lbl.startswith("Distil")]
    assert distil and all(lbl.count("English-only") == 1 for lbl in distil)


def test_no_fallback_to_an_english_only_main_model(built, monkeypatch, tmp_path):
    """Reviewer finding: a failed download of the switched-to model fell back
    to the main model, which may itself be English-only."""
    monkeypatch.setattr("core.hardware.detect_device_for", lambda cfg: ("cpu", "int8"))

    def boom(cfg, *a, **kw):
        raise OSError("offline")

    monkeypatch.setattr("core.model_manager.ensure_model", boom)
    built.app_config.update(live_model="small", whisper_model="small.en",
                            hub_folder=str(tmp_path))
    with pytest.raises(RuntimeError, match="understands English only"):
        live_tab._prepare_live_model(built, "fa")
    with pytest.raises(RuntimeError, match="understands English only"):
        live_tab._prepare_live_model(built, None)
    # English speech may still fall back to it.
    assert live_tab._prepare_live_model(built, "en") is None
    # So may an unknown live model, unless the language rules it out.
    built.app_config["live_model"] = "no-such-model"
    assert live_tab._prepare_live_model(built, "en") is None
    with pytest.raises(RuntimeError, match="not in the model list"):
        live_tab._prepare_live_model(built, "fa")


# ---- exit: the transcript is saved before its audio goes, and the audio is
# ---- kept when the transcript could not be saved

def _exit_session(events: list[str], keep_flags: list[bool]):
    session = types.SimpleNamespace(
        stop=lambda **kw: "", drain_events=lambda limit=64: [], keep_recording=False,
    )

    def finish() -> str:
        events.append("audio")
        keep_flags.append(bool(session.keep_recording))
        return ""

    session.finish_recording = finish
    return session


def test_exit_saves_the_transcript_before_the_audio_is_removed(built, tmp_path, monkeypatch):
    built.app_config["download_folder"] = str(tmp_path)
    events: list[str] = []
    keep_flags: list[bool] = []
    built.live_session = _exit_session(events, keep_flags)
    built.live_transcriber = types.SimpleNamespace(stop=lambda: None)
    live_tab._append_line(built, "unsaved words")
    real = live_tab.autosave_unsaved_transcript

    def spy(app):
        events.append("text")
        return real(app)

    monkeypatch.setattr(live_tab, "autosave_unsaved_transcript", spy)
    live_tab.stop_live_session(built)
    assert events == ["text", "audio"]
    assert keep_flags == [False], "saved text: the recording may go"


def test_exit_keeps_the_audio_when_the_transcript_could_not_be_saved(built, monkeypatch):
    events: list[str] = []
    keep_flags: list[bool] = []
    built.live_session = _exit_session(events, keep_flags)
    built.live_transcriber = types.SimpleNamespace(stop=lambda: None)
    live_tab._append_line(built, "unsaved words")
    monkeypatch.setattr(live_tab, "autosave_unsaved_transcript", lambda app: "")
    live_tab.stop_live_session(built)
    assert keep_flags == [True], "the audio is the only copy of the words left"


def test_exit_with_an_unwritable_line_saves_the_text_and_finishes_the_recording(built, tmp_path):
    """A lone surrogate cannot be encoded as UTF-8. The exit autosave used to fail on it,
    delete its file and force the audio to be kept; the character is now replaced, the
    transcript is written in full and the recorder is finished as for any saved text."""
    built.app_config["download_folder"] = str(tmp_path)
    events: list[str] = []
    keep_flags: list[bool] = []
    built.live_session = _exit_session(events, keep_flags)
    built.live_transcriber = types.SimpleNamespace(stop=lambda: None)
    built.live_lines = ["ok line", "bad " + chr(0xD800) + " surrogate"]
    built._live_saved_count = 0
    live_tab.stop_live_session(built)
    assert events == ["audio"]
    assert keep_flags == [False], "the words are saved, so the audio is not forced to stay"
    assert built.live_session is None
    files = list(tmp_path.glob("live-transcript-*.txt"))
    assert len(files) == 1
    assert files[0].read_text(encoding="utf-8").splitlines() == [
        "ok line", "bad " + chr(0xFFFD) + " surrogate"]


def test_exit_finishes_the_recording_when_the_autosave_raises(built, monkeypatch):
    events: list[str] = []
    keep_flags: list[bool] = []
    built.live_session = _exit_session(events, keep_flags)
    built.live_transcriber = types.SimpleNamespace(stop=lambda: None)
    live_tab._append_line(built, "unsaved words")

    def boom(app):
        raise RuntimeError("disk exploded")

    monkeypatch.setattr(live_tab, "autosave_unsaved_transcript", boom)
    live_tab.stop_live_session(built)
    assert events == ["audio"] and keep_flags == [True]
    assert built.live_session is None


def test_exit_removes_the_audio_when_the_user_threw_the_text_away(built, monkeypatch):
    events: list[str] = []
    keep_flags: list[bool] = []
    built.live_session = _exit_session(events, keep_flags)
    built.live_transcriber = types.SimpleNamespace(stop=lambda: None)
    live_tab._append_line(built, "unsaved words")
    built._live_exit_discard = True
    live_tab.stop_live_session(built)
    assert keep_flags == [False]


def test_dual_choice_keep_and_persistence(app, root, monkeypatch):
    from core import config, live

    saved = []
    monkeypatch.setattr(config, "save_config", lambda cfg: saved.append(dict(cfg)))
    monkeypatch.setattr(live, "is_available", lambda mode: True)
    monkeypatch.setattr(live, "list_input_devices", lambda: [])
    monkeypatch.setattr(live_tab, "_windows_mic_blocked", lambda: False)
    app.app_config["live_source"] = "dual"
    live_tab.build_live_tab(app, ttk.Frame(root))
    wait_for_scan(root, app)
    assert app.live_source_combo.get() == "Microphone + computer sound"
    assert app.live_device_combo.instate(["readonly"])
    assert app.live_keep_check.instate(["disabled", "selected"])
    assert "headphones" in app.live_source_hint.cget("text").lower()
    for index, mode in [(1, "loopback"), (0, "mic"), (2, "dual")]:
        app.live_source_combo.current(index)
        app.live_source_combo.event_generate("<<ComboboxSelected>>")
        _update(root)
        assert saved[-1]["live_source"] == mode
        assert app.live_keep_var.get() is (mode == "dual")
        assert not saved[-1].get("live_keep_recording")


def test_dual_unavailable_falls_back_without_recording(app, root, monkeypatch):
    from core import live

    app.app_config["live_source"] = "dual"
    monkeypatch.setattr(live, "is_available", lambda mode: mode == "mic")
    monkeypatch.setattr(live, "list_input_devices", lambda: [])
    live_tab.build_live_tab(app, ttk.Frame(root))
    wait_for_scan(root, app)
    assert app.live_source_combo.get() == "Microphone"
    assert "computer sound" in app.live_source_hint.cget("text").lower()
    assert app.app_config["live_source"] == "dual"


def test_dual_warning_and_exports(built, monkeypatch, tmp_path):
    import json

    raw = "می‌دانم نعم 中文 ไทย tiếng Việt"
    events = [types.SimpleNamespace(kind="text", speaker=name, raw_text=raw,
                                    text=f"{name}: {raw}", start=1.25, end=3)
              for name in ("Computer", "Me")]
    built.live_session = _fake_session(events)
    built.live_session.source_warning = "Computer stopped"
    live_tab._show_capture_gap(built, built.live_session)
    assert "Computer" in built.live_gap_label.cget("text")
    built.live_session.source_warning = ""
    built.live_session.gap_detected = True
    live_tab._show_capture_gap(built, built.live_session)
    assert "Some audio may be missing" in built.live_gap_label.cget("text")
    assert live_tab._poll_once(built) == 2
    for suffix in ("txt", "srt", "vtt", "json", "ass", "tsv", "md", "eaf", "otr", "lrc", "inqscr"):
        target = tmp_path / ("تماس." + suffix)
        monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: str(target))
        assert live_tab._save(built)
        content = target.read_text(encoding="utf-8")
        assert "Computer" in content and "Me" in content
        assert "live-session.wav" not in content and "MEDIA_DESCRIPTOR" not in content
        if suffix == "json":
            items = json.loads(content)
            assert [s["speaker"] for s in items] == ["Computer", "Me"]
            assert [s["text"] for s in items] == [raw, raw]
        if suffix == "srt":
            assert content.count("00:00:01,250 --> 00:00:03,000") == 2
            assert content.count(raw) == 2
    live_tab._clear(built)
    assert not built._live_segments


def test_dual_save_cannot_replace_audio_or_clocks(built, monkeypatch, tmp_path):
    from core import recording_recovery

    monkeypatch.setattr(live_tab, "show_error", lambda *a, **kw: None)
    built.live_lines = ["Me: hello"]
    built.live_session = types.SimpleNamespace(mode="dual", work_dir=str(tmp_path))
    for name in ("live-session.wav", "live-computer.wav", "live-mic.clock",
                 "live-loopback.clock", recording_recovery.MARKER):
        target = tmp_path / name
        target.write_bytes(b"keep")
        alias = tmp_path / (name + ".txt")
        alias.hardlink_to(target)
        for choice in (target, alias):
            monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: str(choice))
            assert not live_tab._save(built)
            assert choice.read_bytes() == b"keep"


def test_permission_refresh_keeps_saved_dual_preference(built, monkeypatch):
    from core import live

    built.app_config["live_source"] = "dual"
    monkeypatch.setattr(live, "is_available", lambda mode: True)
    for denied in (True, False, True):
        monkeypatch.setattr(live_tab, "_windows_mic_blocked", lambda: denied)
        live_tab._refresh_sources(built, {"loopback": True, "dual": True})
        assert ("Microphone + computer sound" in built.live_source_combo["values"]) != denied
        assert built.live_source_combo.get() == (
            "Microphone" if denied else "Microphone + computer sound"
        )
        assert built.app_config["live_source"] == "dual"


# --- the first level: source, language, one button (More options holds the rest) -------------

def test_device_and_model_wait_under_more_options(built):
    body = str(built.live_more_options.body)
    assert not built.live_more_options.is_open
    for widget in (built.live_device_combo, built.live_refresh_btn, built.live_model_btn):
        assert str(widget).startswith(body)
    for widget in (built.live_source_combo, built.live_lang_combo, built.live_start_btn):
        assert not str(widget).startswith(body)


def test_start_turns_into_stop_and_back(built, monkeypatch):
    start, stop = built.live_start_btn, built.live_stop_btn
    assert str(start.cget("style")) == "Accent.TButton"
    assert start.winfo_manager() and not stop.winfo_manager()
    live_tab._set_running(built, True)
    assert stop.winfo_manager() and not start.winfo_manager()
    assert stop.instate(["!disabled"])
    live_tab._set_running(built, False)
    assert start.winfo_manager() and not stop.winfo_manager()


def test_a_double_click_does_not_press_both_buttons(built, monkeypatch):
    stopped = []
    monkeypatch.setattr(live_tab, "_stop", lambda _app: stopped.append(True))
    live_tab._set_running(built, True)
    built.live_stop_btn.invoke()  # the second click of a double-click on Start listening
    assert stopped == []
    built._live_swapped_at -= live_tab._SWAP_GUARD_S + 0.1
    built.live_stop_btn.invoke()
    assert stopped == [True]


def test_choosing_a_model_opens_more_options_for_this_session_only(built, monkeypatch):
    monkeypatch.setattr(built.live_model_menu, "post", lambda *_a: None)
    live_tab._open_model_menu(built)
    assert built.live_more_options.is_open
    assert "live_more_options_open" not in built.app_config


def test_a_failed_start_says_what_to_try_and_shows_the_device(built, monkeypatch):
    shown = []
    monkeypatch.setattr(live_tab, "show_error", lambda _app, title, text, **_k: shown.append(text))
    monkeypatch.setattr(live_tab, "_windows_mic_blocked", lambda: False)
    live_tab._start_failed(built, OSError("no such device"))
    assert len(shown) == 1 and "Refresh" in shown[0] and "another device" in shown[0]
    assert built.live_more_options.is_open


def test_silence_on_the_computer_is_said_in_words_and_taken_back(built):
    session = types.SimpleNamespace(
        mode="loopback", capture_error=lambda: "", input_signal_state=lambda: "ok")
    built.live_session = session
    built._live_listening_at = time.monotonic()
    built.live_status_var.set("Listening…")
    live_tab._check_health(built)
    assert built.live_status_var.get() == "Listening…"  # a short pause is not worth a word
    built._live_listening_at -= live_tab._QUIET_S
    live_tab._check_health(built)
    assert "nothing is playing" in built.live_status_var.get()
    built.live_visualizer.push_frames(b"\x00\x10" * 64, 16000)
    live_tab._check_health(built)
    assert built.live_status_var.get() == "Listening…"


def test_digital_silence_does_not_count_as_sound(built):
    built.live_visualizer.push_frames(b"\x00\x00" * 64, 16000)
    assert built.live_visualizer.last_sound_at == 0.0


@pytest.mark.skipif(sys.platform != "win32", reason="the button opens a Windows page")
def test_the_microphone_page_is_offered_for_a_microphone_only(built):
    built.live_source_var.set(live_tab._SOURCE_SYSTEM)
    live_tab._sync_device_state(built)
    assert not built.live_settings_btn.winfo_manager()
    built.live_source_var.set(live_tab._SOURCE_MIC)
    live_tab._sync_device_state(built)
    assert built.live_settings_btn.winfo_manager() == "pack"


def test_the_language_starts_english_and_is_remembered(built, root, monkeypatch):
    saved: list = []
    monkeypatch.setattr("core.config.save_config", lambda cfg: saved.append(dict(cfg)))
    assert built.live_lang_var.get() == "English"
    built.live_lang_combo.set("German")
    built.live_lang_combo.event_generate("<<ComboboxSelected>>")
    root.update()
    assert saved[-1]["live_language"] == "German"
    for stored, shown in (("German", "German"), ("Auto", "Auto"), ("Klingon", "English"), (7, "English")):
        built.app_config["live_language"] = stored
        live_tab.build_live_tab(built, ttk.Frame(root))
        wait_for_scan(root, built)
        assert built.live_lang_var.get() == shown


@pytest.fixture(params=[True, False], ids=["shaped", "plain-box"])
def each_box(request, monkeypatch):
    """The box of Linux, and the one of the systems whose Tk draws right-to-left text itself."""
    if request.param:
        request.getfixturevalue("on_linux")
    else:
        monkeypatch.setattr(rtl_shaping, "SHAPED_PLATFORMS", frozenset())
    return request.param


@pytest.mark.parametrize("line", ["plain English", PERSIAN], ids=["english", "persian"])
def test_the_text_is_followed_when_the_gap_note_takes_its_room(each_box, built, root, line):
    assert isinstance(built.live_text, live_tab.ReadingText) is each_box
    root.geometry("620x520")
    root.deiconify()
    _update(root)
    box = built.live_text
    for n in range(40):
        live_tab._append_line(built, f"{n} {line}")
    _update(root)
    height = box.winfo_height()
    live_tab._show_capture_gap(built, types.SimpleNamespace(gap_detected=True))
    _update(root)
    assert box.winfo_height() < height
    assert box.yview()[1] >= 0.999, "the note must not hide the newest line"
    live_tab._append_line(built, line)
    _update(root)
    assert box.yview()[1] >= 0.999, "the box must follow the text"
    root.geometry("440x480")  # narrower: the lines break anew
    _update(root)
    time.sleep(0.3)  # shaped rows are made again a moment later
    _update(root)
    assert box.yview()[1] >= 0.999

    box.yview_moveto(0.2)  # a person who reads further up is left alone
    _update(root)
    first = box.index("@0,0")
    built.live_gap_label.grid_remove()
    _update(root)
    live_tab._append_line(built, line)
    _update(root)
    assert box.index("@0,0") == first


# ------------------------------------------------- a sound system that does not answer


def test_the_tab_opens_while_the_sound_system_does_not_answer(app, root, monkeypatch):
    """The import of the sound library waits for the system's sound service: on the window's
    thread that kept the whole app from opening."""
    from app.widgets import voice_clone_tab
    from core import recorder

    answers, asked = threading.Event(), threading.Event()

    def import_failure(name):
        assert threading.current_thread() is not threading.main_thread(), f"{name} imported by the window"
        asked.set()
        assert answers.wait(HANG_TIMEOUT)
        return None

    monkeypatch.setattr(recorder, "_import_failure", import_failure)
    monkeypatch.setattr(recorder, "_list_mic_devices", lambda: (
        recorder.mic_available() and [recorder.InputDevice(3, "USB Mic", 1, 48000, "MME")]))
    monkeypatch.setattr(live_tab, "_windows_mic_blocked", lambda: False)
    errors: list[str] = []
    monkeypatch.setattr(voice_clone_tab, "show_error", lambda _app, _title, text, **_kw: errors.append(text))
    app.app_config["live_source"] = "loopback" if live_tab.os.name == "nt" else "mic"
    app.vc_recorder, app.vc_samples = None, []
    try:
        live_tab.build_live_tab(app, ttk.Frame(root))
        assert asked.wait(HANG_TIMEOUT)
        _update(root)
        assert "not ready yet" in app.live_status_var.get()
        assert app.live_start_btn.instate(["disabled"]) and app.live_refresh_btn.instate(["disabled"])
        assert app.live_device_combo.get() == "Default input device"
        assert live_tab._SOURCE_MODES[app.live_source_var.get()] == app.app_config["live_source"]
        if live_tab.os.name == "nt":  # nothing is said to be missing yet
            assert not app.live_source_hint.cget("text")
        app.live_lang_combo.set("German")  # the rest of the tab works
        live_tab._start(app)
        live_tab._rescan_devices(app)
        voice_clone_tab._record_sample(app)
        assert app.live_session is None and app.vc_recorder is None
        assert len(errors) == 1 and "not ready yet" in errors[0]
    finally:
        answers.set()
    wait_for_scan(root, app)
    assert app.live_status_var.get() == "Idle." and app.live_start_btn.instate(["!disabled"])
    assert app.live_device_map == {"3: USB Mic": 3}
    assert live_tab._SOURCE_MODES[app.live_source_var.get()] == app.app_config["live_source"]


def test_live_catalog_uses_translated_labels_without_changing_selection(app):
    from app import i18n
    from app.model_text import localize_model_label
    from core.model_manager import catalog_models

    previous = i18n.current_language()
    try:
        i18n.set_language("de")
        choices = live_tab._live_model_choices(app)
        assert len(dict(choices)) == len(choices)
        tiny = dict(catalog_models(app.app_config))["tiny"]
        label = localize_model_label(app.app_config, "tiny", tiny)
        assert (label, "tiny") in choices
        app.live_model_var = types.SimpleNamespace(get=lambda: label)
        assert live_tab._selected_live_value(app) == "tiny"
    finally:
        i18n.set_language(previous)


def test_live_custom_model_names_keep_distinct_suffixes(app, monkeypatch):
    from app import i18n
    from core import model_manager

    previous = i18n.current_language()
    try:
        i18n.set_language("de")
        rows = [("lab-a", "Lab — A"), ("lab-b", "Lab — B")]
        monkeypatch.setattr(model_manager, "catalog_models", lambda config: rows)
        choices = dict(live_tab._live_model_choices(app))
        for slug, name in rows:
            assert choices[name] == slug
    finally:
        i18n.set_language(previous)


def test_mac_refusal_after_start(built, root, monkeypatch):
    permissions = live_tab.mac_permissions
    monkeypatch.setattr(permissions, "is_macos", lambda: True)
    notices = []
    monkeypatch.setattr(live_tab, "show_mic_notice", lambda app, reason: notices.append(reason))
    session = _health_session(mode="mic")
    _listening(built, session)
    for status in (permissions.AUTHORIZED, permissions.NOT_DETERMINED, permissions.UNKNOWN, permissions.DENIED):
        if status == permissions.NOT_DETERMINED:
            built._live_mac_authorized = False  # a fresh permission request
        monkeypatch.setattr(permissions, "microphone_status", lambda: status)
        live_tab._check_health(built)
        root.update()
        if status != permissions.DENIED:
            assert not notices and not session.calls
    assert notices == [permissions.REASON_BLOCKED]
    assert built._live_draining or "capture" in session.calls


def test_mac_refusal_after_silence_notice(built, root, monkeypatch):
    permissions = live_tab.mac_permissions
    monkeypatch.setattr(permissions, "is_macos", lambda: True)
    monkeypatch.setattr(permissions, "microphone_status", lambda: permissions.DENIED)
    notices = []
    monkeypatch.setattr(live_tab, "show_mic_notice", lambda *args: notices.append(args))
    _listening(built, _health_session(mode="mic"))
    built._live_mac_notice_shown = True
    live_tab._check_health(built)
    root.update()
    assert not notices and built._live_stop_reason


def test_waiting_audio_poll(built):
    read = Mock(side_effect=[.999, 1., 1.001, 0., 4.])
    built.live_session = types.SimpleNamespace(waiting_seconds=read)
    built.live_status_var.set("Warning")
    label = built.live_wait_label
    for now, expected in [(0, ""), (.99, ""), (1, "1"), (2, "2"), (3, ""), (4, "4")]:
        live_tab._show_waiting_audio(built, now)
        assert bool(label.grid_info()) == bool(expected)
        if expected:
            assert label.cget("text") == f"{expected} s of audio waiting"
    built._live_draining = True
    live_tab._show_waiting_audio(built, 4.1)
    assert not label.grid_info()
    assert built.live_status_var.get() == "Warning"


def test_replaceable_words_stay_out_of_finals_and_phones(built, root):
    from core.live import LiveEvent

    assert not built.live_drafts_var.get()
    phones = built._live_phones = Mock()
    events = [LiveEvent("text", text="Confirmed"), LiveEvent("draft", text="می‌روم")]
    built.live_session = _fake_session(events)
    live_tab._poll_once(built)
    live_tab._check_health(built)
    assert built._live_draft == "می‌روم"
    assert built.live_lines == ["Confirmed"]
    assert [s["text"] for s in built._live_segments] == ["Confirmed"]
    assert "می‌روم" not in live_tab._transcript_text(built)
    phones.publish.assert_called_once_with("Confirmed", "und")
    events[:] = [LiveEvent("draft", text="今天" * 64)]
    live_tab._poll_once(built)
    live_tab._open_captions(built)
    try:
        _update(root)
        window = built._live_captions
        window._draw()
        lines = [window.canvas.itemcget(i, "text") for i in window.canvas.find_all()]
        assert any("Confirmed" in line for line in lines)
        assert any("Draft" in line for line in lines)
        assert built._live_draft == "今天" * 64
        events[:] = [LiveEvent("draft")]
        live_tab._poll_once(built)
        assert not built._live_draft
        assert not built.live_draft_row.winfo_manager()
        assert built.live_lines == ["Confirmed"]
        assert phones.publish.call_count == 1
    finally:
        built._live_captions.close()


def test_clear_dismisses_draft_and_blocks_old_audio(built):
    from core.live import LiveEvent

    built.live_session = _fake_session([LiveEvent("draft", text="Live فارسی")])
    built.live_session.clear_draft = Mock()
    live_tab._poll_once(built)
    live_tab._clear(built)
    assert not built._live_draft
    built.live_session.clear_draft.assert_called_once()


def test_phone_finals_ignore_journal_delay(monkeypatch):
    from app.widgets import live_share_window
    from core.live import LiveEvent

    events = [LiveEvent("warning", detail="Disk full"),
              LiveEvent("text", text="می‌روم", journal_line=1, durable=False)]
    phones = Mock()
    app = types.SimpleNamespace(live_lines=[], _live_languages=[], _live_phones=phones,
                                live_status_var=Mock(), log=Mock(), live_session=_fake_session(events))
    live_tab._poll_once(app)
    assert app.live_lines == ["می‌روم"]
    app.live_status_var.set.assert_called_once_with("Disk full")
    phones.publish.assert_called_once_with("می‌روم", "und")
    fresh = Mock()
    monkeypatch.setattr(live_share_window, "PhoneWindow", lambda app: fresh)
    monkeypatch.setattr(live_tab.distribution, "is_store_build", lambda: False)
    app._live_phones = None
    live_tab._open_phones(app)
    fresh.publish.assert_called_once_with("می‌روم", "und")
    events[:] = [LiveEvent("text", text="第二行", journal_line=2, durable=True)]
    live_tab._poll_once(app)
    assert [c.args[0] for c in fresh.publish.call_args_list] == ["می‌روم", "第二行"]


def test_draft_cleanup_failure_cannot_cost_a_final(built, monkeypatch):
    from core.live import LiveEvent

    built._live_draft = "وقت"
    built.live_session = _fake_session([LiveEvent("text", text="final")])
    monkeypatch.setattr(built.live_draft_label, "configure", Mock(side_effect=RuntimeError()))
    live_tab._poll_once(built)
    assert built.live_lines == ["final"]
    assert not built.live_draft_row.winfo_manager()


@pytest.mark.parametrize("device,engine,model,allowed", [
    ("cpu", "faster_whisper", "small", False),
    ("cuda", "whisper_cpp", "main", False),
    ("cuda", "mlx_whisper", "auto", False),
    ("cuda", "nvidia_asr", "main", False),
    ("cuda", "nvidia_asr", "large-v3-turbo", True),
    ("cuda", "faster_whisper", "main", True),
])
def test_draft_availability(built, monkeypatch, device, engine, model, allowed):
    built.app_config.update(live_model=model, transcribe_backend=engine)
    monkeypatch.setattr(live_tab.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(live_tab, "_live_device", lambda cfg: device)
    monkeypatch.setattr(live_tab.threading.Thread, "start", lambda t: t.run())
    live_tab._check_drafts(built)
    assert built.live_drafts_check.instate(["!disabled"]) == allowed
    assert bool(built.live_draft_hint.cget("text")) != allowed
    built.live_more_options.set_open(True, remember=False)
    built.live_source_var.set(live_tab._SOURCE_DUAL)
    live_tab._sync_device_state(built)
    assert built.live_drafts_check.instate(["disabled"])
    assert built.live_draft_hint.cget("text")


@pytest.mark.parametrize("case", ["installed", "offline", "declined", "cancelled", "accepted"])
def test_draft_consent_and_preference(built, monkeypatch, case):
    from core import config, live_draft, offline
    from tkinter import messagebox
    saved = []
    monkeypatch.setattr(config, "save_config", lambda cfg: saved.append(cfg.copy()))
    monkeypatch.setattr(live_tab.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(live_tab, "_live_device", lambda cfg: "cuda")
    monkeypatch.setattr(live_tab.threading.Thread, "start", lambda t: t.run())
    monkeypatch.setattr(offline, "is_offline", lambda: case == "offline")
    monkeypatch.setattr(live_draft, "installed_model", lambda cfg: "base" if case == "installed" else None)
    ask = Mock(return_value=case != "declined")
    monkeypatch.setattr(messagebox, "askyesno", ask)
    built.wait_window = Mock()
    modal = Mock(return_value=types.SimpleNamespace(success=case == "accepted"))
    monkeypatch.setattr("app.dialogs.model_download.ModelDownloadDialog", modal)
    live_tab._check_drafts(built)
    built.live_drafts_check.invoke()
    assert ask.call_count == int(case not in ("installed", "offline"))
    if ask.called:
        assert "75 MB" in ask.call_args.args[1] and "Tiny" in ask.call_args.args[1]
    if case in ("accepted", "cancelled"):
        modal.assert_called_once_with(built, draft=True)
    else:
        modal.assert_not_called()
    assert built.live_drafts_var.get() == (case in ("accepted", "installed"))
    if built.live_drafts_var.get():
        assert saved[-1]["live_drafts"] is True
        built.live_drafts_check.invoke()
        assert saved[-1]["live_drafts"] is False
    else:
        assert not saved and built.live_draft_hint.cget("text")


def test_remembered_draft_never_downloads_and_busy_clears(app, root, monkeypatch):
    from core import live_draft
    from tkinter import messagebox
    app.app_config["live_drafts"] = True
    monkeypatch.setattr(live_tab.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(live_tab, "_live_device", lambda cfg: "cuda")
    monkeypatch.setattr(live_tab, "_scan_devices", lambda *a: None)
    monkeypatch.setattr(live_tab.threading.Thread, "start", lambda t: t.run())
    monkeypatch.setattr(live_draft, "installed_model", lambda cfg: None)
    ask = Mock()
    monkeypatch.setattr(messagebox, "askyesno", ask)
    live_tab.build_live_tab(app, ttk.Frame(root))
    live_tab._check_drafts(app)
    assert app.live_drafts_var.get() and "Tiny" in app.live_draft_hint.cget("text")
    ask.assert_not_called()
    app.live_session = _fake_session([])
    for status in ("busy", "missing", "unsupported", "failed", ""):
        app.live_session.draft_status = status
        live_tab._poll_once(app)
        assert bool(app.live_draft_hint.winfo_manager()) == bool(status)


def test_draft_hint_failure_keeps_stop_and_poll(built, monkeypatch):
    monkeypatch.setattr(built.live_draft_hint, "cget", Mock(side_effect=tk.TclError()))
    live_tab._set_running(built, True)
    assert built.live_stop_btn.instate(["!disabled"])
    built.live_session = _fake_session([])
    built.live_session.draft_status = "busy"
    assert live_tab._poll_once(built) == 0


def test_draft_probe_invalidated_before_consent(built, monkeypatch):
    from core import live_draft, offline
    from tkinter import messagebox
    monkeypatch.setattr(live_tab.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(live_tab, "_live_device", lambda cfg: "cuda")
    monkeypatch.setattr(live_draft, "installed_model", lambda cfg: None)
    monkeypatch.setattr(offline, "is_offline", lambda: False)
    ask = Mock(return_value=True)
    monkeypatch.setattr(messagebox, "askyesno", ask)
    threads, callbacks = [], []
    monkeypatch.setattr(live_tab.threading.Thread, "start", lambda t: threads.append(t))
    built.after = lambda ms, fn: callbacks.append(fn)
    live_tab._check_drafts(built)
    built.app_config["device"] = "cpu"
    threads.pop().run()
    callbacks.pop()()
    ask.assert_not_called()
    assert len(threads) == 1 and built.live_drafts_check.instate(["disabled"])
    assert not built.live_drafts_var.get()


def test_draft_download_does_not_claim_main_setup(built, monkeypatch):
    from app.dialogs import model_download
    from core import live_draft, offline
    from tkinter import messagebox

    built.model_setup_running = False
    seen = []
    built.wait_window = lambda dialog: seen.append(built.model_setup_running)
    modal = Mock(return_value=types.SimpleNamespace(success=False))
    monkeypatch.setattr(model_download, "ModelDownloadDialog", modal)
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: True)
    monkeypatch.setattr(live_tab.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(live_tab, "_live_device", lambda cfg: "cuda")
    monkeypatch.setattr(live_tab.threading.Thread, "start", lambda t: t.run())
    monkeypatch.setattr(live_draft, "installed_model", lambda cfg: None)
    monkeypatch.setattr(offline, "is_offline", lambda: False)
    live_tab._check_drafts(built)
    built.live_drafts_check.invoke()
    assert seen == [False] and not built.live_drafts_var.get()


def test_immediate_start_keeps_draft_choice(built, monkeypatch):
    from core import live_draft
    monkeypatch.setattr(live_tab.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(live_tab, "_live_device", lambda cfg: "cuda")
    monkeypatch.setattr(live_tab.threading.Thread, "start", lambda t: t.run())
    monkeypatch.setattr(live_draft, "installed_model", lambda cfg: "base")
    monkeypatch.setattr(live_tab, "_save_config", lambda app: None)
    live_tab._check_drafts(built)
    monkeypatch.setattr(live_tab.threading.Thread, "start", lambda t: None)
    built.live_drafts_check.invoke()
    live_tab._set_running(built, True)
    assert built.live_drafts_var.get() and built.app_config["live_drafts"]


def test_draft_rechecks_after_live_download(built, monkeypatch):
    from core import live_draft
    monkeypatch.setattr(live_tab.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(live_tab, "_live_device", lambda cfg: "cuda")
    monkeypatch.setattr(live_tab.threading.Thread, "start", lambda t: t.run())
    monkeypatch.setattr(live_draft, "installed_model", lambda cfg: None)
    live_tab._check_drafts(built)
    assert built._live_draft_status == "missing"
    monkeypatch.setattr(live_draft, "installed_model", lambda cfg: "base")
    live_tab._download_finished(built, "base", None)
    assert not built._live_draft_status


def test_draft_probes_coalesce_and_survive_cancelled_exit(built, monkeypatch):
    threads, callbacks = [], []
    monkeypatch.setattr(live_tab.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(live_tab, "_live_device", lambda cfg: "cpu")
    monkeypatch.setattr(live_tab.threading.Thread, "start", lambda t: threads.append(t))
    built.after = lambda ms, fn: callbacks.append(fn)
    live_tab._check_drafts(built)
    built.app_config["live_model"] = "base"
    live_tab._check_drafts(built)
    assert len(threads) == 1
    built._exit_prompt_open = True
    threads.pop().run()
    callbacks.pop()()
    built._exit_prompt_open = False
    live_tab._check_drafts(built)
    assert len(threads) == 1
    threads.pop().run()
    callbacks.pop()()
    assert built.live_draft_hint.cget("text")


def test_draft_never_offers_download_below_cpu_floor(built, monkeypatch):
    from core import live_draft
    monkeypatch.setattr(live_tab, "_live_device", lambda cfg: "cuda")
    monkeypatch.setattr(live_tab.threading.Thread, "start", lambda t: t.run())
    monkeypatch.setattr(live_draft, "installed_model", lambda cfg: None)
    for count in (4, 8):
        monkeypatch.setattr(live_draft.os, "cpu_count", lambda: count)
        live_tab._check_drafts(built)
        assert built.live_drafts_check.instate(["disabled"]) == (count < 8)
        assert bool(built.live_draft_hint.cget("text")) == (count < 8)


def test_live_override_keeps_draft_path_and_effective_engine(built, root, monkeypatch, tmp_path):
    from core import live, live_draft
    from app.services import live_service
    cfg = live_draft.draft_config({"hub_folder": str(tmp_path)}, "base")
    cfg.update(live_model="large-v3-turbo", transcribe_backend="whisper_cpp",
               model_path=str(tmp_path / "می‌روم"), live_drafts=True)
    built.app_config.update(cfg)
    built.live_drafts_var.set(True)
    decoder = Mock(device="cuda", language="fa")
    monkeypatch.setattr(live_service, "LiveTranscriber", Mock(return_value=decoder))
    monkeypatch.setattr(live, "LiveSession", Mock(return_value=Mock()))
    monkeypatch.setattr(live, "is_available", lambda mode="mic": True)
    monkeypatch.setattr(live_tab, "_prepare_live_model", lambda app, lang: "large-v3-turbo")
    start = Mock()
    monkeypatch.setattr(live_draft, "start", start)
    built.post_to_main = built.posted.append
    live_tab._start(built)
    _drain_posted(built, root, lambda: built.live_session is not None)
    assert start.call_count == 1
    passed = start.call_args.args[1]
    assert passed["model_path"] == cfg["model_path"]
    assert passed["transcribe_backend"] == "faster_whisper"
    assert built.app_config["transcribe_backend"] == "whisper_cpp"
