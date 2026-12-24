"""Tests for the system-tray controller helpers."""
from __future__ import annotations

import sys
import types

import pytest

from tests.timing import HANG_TIMEOUT


def _watch_stop_join(monkeypatch):
    import threading

    joins = []
    join = threading.Thread.join

    def observe(thread, timeout=None):
        if thread.name == "tray-stop":
            joins.append(timeout)
            assert timeout is not None and 0 < timeout < 6
        return join(thread, timeout)

    monkeypatch.setattr(threading.Thread, "join", observe)
    return joins


def test_stop_returns_even_when_the_icon_stop_blocks(monkeypatch):
    """stop() runs on every App.destroy(), so it must never hang the exit.

    pystray's Xorg backend can block inside icon.stop() while its loop
    thread holds the X display (no system tray, docking never finishes);
    Linux CI timed out in App.destroy() exactly there.
    """
    import threading

    from app.widgets import tray as tray_mod

    joins = _watch_stop_join(monkeypatch)
    release = threading.Event()

    class _BlockingIcon:
        def stop(self):
            release.wait(HANG_TIMEOUT)

    fake_app = types.SimpleNamespace(post_to_main=lambda fn: None)
    c = tray_mod.TrayController(fake_app)  # type: ignore[arg-type]
    c._icon = _BlockingIcon()
    caller = threading.Thread(target=c.stop, daemon=True)
    caller.start()
    try:
        caller.join(timeout=HANG_TIMEOUT)
        assert joins == [2.0]
        assert not caller.is_alive(), "TrayController.stop() hung on a blocking icon.stop()"
        assert c._icon is None
    finally:
        release.set()


def test_stop_without_wait_returns_at_once_and_still_asks_the_icon_to_stop(monkeypatch):
    """App.destroy() uses stop(wait=False): no waiting at all, but the
    icon loop must still be told to end (it holds a reference to the App)."""
    import threading

    from app.widgets import tray as tray_mod

    asked = threading.Event()
    joins = _watch_stop_join(monkeypatch)
    release = threading.Event()

    class _BlockingIcon:
        def stop(self):
            asked.set()
            release.wait(HANG_TIMEOUT)

    fake_app = types.SimpleNamespace(post_to_main=lambda fn: None)
    c = tray_mod.TrayController(fake_app)  # type: ignore[arg-type]
    c._icon = _BlockingIcon()
    try:
        c.stop(wait=False)
        assert joins == []
        assert c._icon is None
        assert asked.wait(HANG_TIMEOUT), "icon.stop() was never called"
    finally:
        release.set()


def test_is_available_returns_false_without_pystray(monkeypatch):
    # Force pystray import to fail.
    monkeypatch.setitem(sys.modules, "pystray", None)
    from app.widgets import tray
    assert tray.is_available() is False
    assert "pystray" in tray.availability_reason()


def test_controller_without_pystray_is_no_op(monkeypatch):
    """If pystray is missing, TrayController.start / stop / set_active
    must not raise."""
    fake_app = types.SimpleNamespace(after=lambda _ms, _fn: None, log=lambda _m: None)
    monkeypatch.setitem(sys.modules, "pystray", None)
    from app.widgets import tray
    c = tray.TrayController(fake_app)  # type: ignore[arg-type]
    assert c.is_supported() is False
    c.start()  # noop
    c.set_active(True)  # noop
    c.notify("title", "body")  # noop
    c.stop()  # noop


def test_build_icon_image_idle_and_active():
    pytest.importorskip("PIL")
    from app.widgets import tray
    idle = tray._build_icon_image(active=False)
    active = tray._build_icon_image(active=True)
    assert idle.size == (64, 64)
    assert active.size == (64, 64)
    # The two images shouldn't be identical (different pixels).
    assert idle.tobytes() != active.tobytes()


def test_failed_start_reports_the_tray_as_unsupported(monkeypatch):
    """If building/starting the icon raises, the controller must stop
    claiming support.

    The App keeps this controller after a failed start(), and its
    minimise-to-tray check only looks at ``is_supported()``. Returning
    True there let the X button withdraw the window with no tray icon to
    restore it — an invisible, stranded process.
    """
    from app.widgets import tray as tray_mod

    class _FakeMenu:
        SEPARATOR = object()

        def __init__(self, *args, **kwargs):
            pass

    class _FailingIcon:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("no notification area")

    fake_pystray = types.SimpleNamespace(
        Menu=_FakeMenu,
        MenuItem=lambda *a, **k: None,
        Icon=_FailingIcon,
    )
    monkeypatch.setattr(tray_mod, "_try_load_pystray", lambda: (fake_pystray, object()))
    # The tray is disabled on macOS by design (see TrayController.is_supported);
    # this test is about the failed-start logic, so pin a tray platform.
    monkeypatch.setattr(sys, "platform", "win32")

    fake_app = types.SimpleNamespace(post_to_main=lambda fn: None)
    c = tray_mod.TrayController(fake_app)  # type: ignore[arg-type]

    assert c.is_supported() is True  # platform + libs are present...
    c.start()  # ...but the icon cannot be brought up
    assert c._icon is None
    assert c.is_supported() is False


def test_successful_retry_after_a_failed_start_reports_supported(monkeypatch):
    """A transient start failure must stay retryable.

    start() gates on platform/libs support (not the failure flag), so a
    second start() after the notification area appears actually retries;
    success clears the flag and the controller reports supported again.
    """
    from app.widgets import tray as tray_mod

    attempts: list[str] = []

    class _FakeMenu:
        SEPARATOR = object()

        def __init__(self, *args, **kwargs):
            pass

    class _FlakyIcon:
        def __init__(self, *args, **kwargs):
            attempts.append("try")
            if len(attempts) == 1:
                raise RuntimeError("notification area not ready")

    fake_pystray = types.SimpleNamespace(
        Menu=_FakeMenu,
        MenuItem=lambda *a, **k: None,
        Icon=_FlakyIcon,
    )
    monkeypatch.setattr(tray_mod, "_try_load_pystray", lambda: (fake_pystray, object()))

    import threading as _threading

    def _fake_safe_thread(fn, name=None):
        # Don't run the icon loop; just hand back a dead thread handle.
        t = _threading.Thread(target=lambda: None, daemon=True)
        return t

    monkeypatch.setattr("core._threads.safe_thread", _fake_safe_thread)
    monkeypatch.setattr(sys, "platform", "win32")  # tray is off on macOS by design

    fake_app = types.SimpleNamespace(post_to_main=lambda fn: None)
    c = tray_mod.TrayController(fake_app)  # type: ignore[arg-type]

    c.start()
    assert c.is_supported() is False  # first attempt failed

    c.start()  # retry once the backend is ready
    assert len(attempts) == 2
    assert c._icon is not None
    assert c.is_supported() is True


def _xorg_pystray(created: list[str]):
    """A fake pystray whose Icon class claims to be the Xorg backend's."""

    class _FakeMenu:
        SEPARATOR = object()

        def __init__(self, *args, **kwargs):
            pass

    class _XorgIcon:
        def __init__(self, *args, **kwargs):
            created.append("icon")
            self._window = types.SimpleNamespace(change_attributes=lambda event_mask: None)
            self._display = types.SimpleNamespace(flush=lambda: None)

    _XorgIcon.__module__ = "pystray._xorg"
    return types.SimpleNamespace(Menu=_FakeMenu, MenuItem=lambda *a, **k: None, Icon=_XorgIcon)


def test_tray_refresh_recovers_dropped_exit(monkeypatch):
    from app.widgets import tray

    posted, actions = [], []
    app = types.SimpleNamespace(
        state=lambda: "withdrawn", post_to_main=posted.append,
        deiconify=lambda: actions.append("show"), lift=lambda: actions.append("lift"),
        withdraw=lambda: actions.append("hide"),
    )
    fake = _xorg_pystray([])
    fake.Icon.__module__ = "fake"
    fake.Icon.run = lambda self: None
    monkeypatch.setattr(tray, "_try_load_pystray", lambda: (fake, object()))
    monkeypatch.setattr(tray, "_build_icon_image", lambda active: object())
    monkeypatch.setattr(sys, "platform", "win32")
    runner = []
    monkeypatch.setattr("core._threads.safe_thread", lambda fn, name: runner.append(fn) or object())
    controller = app.tray = tray.TrayController(app)
    controller.start()
    runner.pop()()
    assert not controller.is_supported()
    controller.set_active(False)
    assert app.tray is None
    controller._hide_window()
    posted.pop()()
    assert actions == ["show", "lift"]


def _fake_xlib(monkeypatch, owner):
    """Install fake Xlib.display / Xlib.X modules; the tray selection owner is ``owner``."""
    calls: list[str] = []

    class _Display:
        def get_default_screen(self):
            return 0

        def intern_atom(self, name):
            calls.append(name)
            return 42

        def get_selection_owner(self, atom):
            return owner

        def close(self):
            calls.append("close")

    xlib = types.ModuleType("Xlib")
    display_mod = types.ModuleType("Xlib.display")
    display_mod.Display = _Display  # type: ignore[attr-defined]
    x_mod = types.ModuleType("Xlib.X")
    x_mod.NONE = 0  # type: ignore[attr-defined]
    x_mod.ExposureMask = x_mod.StructureNotifyMask = x_mod.ButtonPressMask = 0  # type: ignore[attr-defined]
    xlib.display = display_mod  # type: ignore[attr-defined]
    xlib.X = x_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "Xlib", xlib)
    monkeypatch.setitem(sys.modules, "Xlib.display", display_mod)
    monkeypatch.setitem(sys.modules, "Xlib.X", x_mod)
    return calls


def _no_loop(monkeypatch):
    import threading as _threading

    monkeypatch.setattr("core._threads.safe_thread",
                        lambda fn, name=None: _threading.Thread(target=lambda: None, daemon=True))


def test_no_x11_system_tray_keeps_the_icon_off(monkeypatch):
    """Xvfb and trayless X11 desktops: pystray's Xorg backend can never dock
    there, and its loop thread left Tk's destroy() hanging on Linux CI (the X
    server stopped answering). No tray owner -> no icon, and minimise-to-tray
    must not hide the window."""
    from app.widgets import tray as tray_mod

    created: list[str] = []
    monkeypatch.setattr(tray_mod, "_try_load_pystray", lambda: (_xorg_pystray(created), object()))
    calls = _fake_xlib(monkeypatch, owner=0)
    _no_loop(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    c = tray_mod.TrayController(types.SimpleNamespace(post_to_main=lambda fn: None))  # type: ignore[arg-type]
    c.start()
    assert created == []
    assert c._icon is None
    assert c.is_supported() is False
    assert calls == ["_NET_SYSTEM_TRAY_S0", "close"]


def test_an_x11_system_tray_lets_the_icon_start(monkeypatch):
    from app.widgets import tray as tray_mod

    created: list[str] = []
    monkeypatch.setattr(tray_mod, "_try_load_pystray", lambda: (_xorg_pystray(created), object()))
    _fake_xlib(monkeypatch, owner=types.SimpleNamespace(id=7))
    _no_loop(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    c = tray_mod.TrayController(types.SimpleNamespace(post_to_main=lambda fn: None))  # type: ignore[arg-type]
    c.start()
    assert created == ["icon"]
    monkeypatch.setattr(tray_mod.tray_linux, "x11_icon_shown", lambda icon: icon is c._icon)
    assert c.is_supported() is True


def test_the_tray_check_is_retried_on_the_next_start(monkeypatch):
    """A panel that starts after the app (login) must still get the icon."""
    from app.widgets import tray as tray_mod

    created: list[str] = []
    monkeypatch.setattr(tray_mod, "_try_load_pystray", lambda: (_xorg_pystray(created), object()))
    _no_loop(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    c = tray_mod.TrayController(types.SimpleNamespace(post_to_main=lambda fn: None))  # type: ignore[arg-type]
    _fake_xlib(monkeypatch, owner=0)
    c.start()
    assert c.is_supported() is False
    _fake_xlib(monkeypatch, owner=types.SimpleNamespace(id=7))
    monkeypatch.setattr(tray_mod.tray_linux, "x11_icon_shown", lambda icon: icon is c._icon)
    c.start()
    assert created == ["icon"] and c.is_supported() is True


def test_other_backends_skip_the_x11_tray_check(monkeypatch):
    from app.widgets import tray as tray_mod

    created: list[str] = []
    fake = _xorg_pystray(created)
    fake.Icon.__module__ = "pystray._appindicator"
    monkeypatch.setattr(tray_mod, "_try_load_pystray", lambda: (fake, object()))
    calls = _fake_xlib(monkeypatch, owner=0)
    _no_loop(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    c = tray_mod.TrayController(types.SimpleNamespace(post_to_main=lambda fn: None))  # type: ignore[arg-type]
    c.start()
    assert created == ["icon"] and calls == []


def test_an_x11_error_during_the_check_does_not_block_the_icon(monkeypatch):
    """The check only exists to avoid a known hang; if it cannot ask X, behave as before."""
    from app.widgets import tray as tray_mod

    created: list[str] = []
    monkeypatch.setattr(tray_mod, "_try_load_pystray", lambda: (_xorg_pystray(created), object()))
    _fake_xlib(monkeypatch, owner=0)

    def boom(self):
        raise OSError("cannot open display")

    monkeypatch.setattr(sys.modules["Xlib.display"].Display, "__init__", boom)
    _no_loop(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    c = tray_mod.TrayController(types.SimpleNamespace(post_to_main=lambda fn: None))  # type: ignore[arg-type]
    c.start()
    assert created == ["icon"]


def test_tray_is_unsupported_on_macos_even_with_the_libraries(monkeypatch):
    """pystray's AppKit backend needs the main thread, which Tk owns, so the
    tray is off on macOS (the app lives in the Dock)."""
    from app.widgets import tray as tray_mod

    monkeypatch.setattr(tray_mod, "_try_load_pystray", lambda: (object(), object()))
    monkeypatch.setattr(sys, "platform", "darwin")
    c = tray_mod.TrayController(types.SimpleNamespace(post_to_main=lambda fn: None))  # type: ignore[arg-type]
    assert c.is_supported() is False


def test_tests_never_add_real_icons_to_the_system_tray(monkeypatch):
    """A real App started by a test must not add an icon to the OS tray.

    Icons left behind by test processes piled up as hundreds of dead icons in
    the Windows notification area; tests/conftest.py swaps pystray.Icon out.
    """
    pystray = pytest.importorskip("pystray")
    pytest.importorskip("PIL")
    from app.widgets import tray as tray_mod

    assert getattr(pystray.Icon, "no_os_tray", False)
    monkeypatch.setattr(sys, "platform", "win32")
    c = tray_mod.TrayController(types.SimpleNamespace(post_to_main=lambda fn: None))  # type: ignore[arg-type]
    c.start()
    try:
        assert getattr(c._icon, "no_os_tray", False)
    finally:
        thread = c._thread
        c.stop()
    assert thread is not None
    thread.join(timeout=HANG_TIMEOUT)
    assert not thread.is_alive()


# ------------------------------------------------------------------ notifications

class _IconWithout:
    """pystray's Xorg icon: it has the method, and the method only raises."""

    HAS_NOTIFICATION = False

    def notify(self, message, title=None):
        raise NotImplementedError()


class _BrokenIcon:
    def notify(self, message, title=None):
        raise RuntimeError()


def _controller(monkeypatch, icon, platform):
    from app.widgets import tray

    monkeypatch.setattr(tray.sys, "platform", platform)
    asked: list[tuple[str, str]] = []
    monkeypatch.setattr(tray.desktop_alert, "post_linux", lambda text, title: asked.append((text, title)))
    controller = tray.TrayController(types.SimpleNamespace(post_to_main=lambda fn: None))  # type: ignore[arg-type]
    controller._icon = icon
    return controller, asked


@pytest.mark.parametrize("icon", [_IconWithout(), _BrokenIcon(), None], ids=["xorg", "broken", "no-icon"])
def test_linux_asks_the_desktop_when_the_icon_cannot_notify(monkeypatch, icon):
    controller, asked = _controller(monkeypatch, icon, "linux")
    controller.notify("Title", "Body")
    assert asked == [("Body", "Title")]


def test_an_icon_that_notifies_is_enough(monkeypatch):
    shown: list[tuple[str, str]] = []
    icon = types.SimpleNamespace(notify=lambda message, title=None: shown.append((message, title)))
    controller, asked = _controller(monkeypatch, icon, "linux")
    controller.notify("Title", "Body")
    assert shown == [("Body", "Title")] and asked == []


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_other_systems_never_ask_the_linux_service(monkeypatch, platform):
    for icon in (_BrokenIcon(), None):
        controller, asked = _controller(monkeypatch, icon, platform)
        controller.notify("Title", "Body")
        assert asked == []


def test_a_program_that_closes_asks_nothing(monkeypatch):
    controller, asked = _controller(monkeypatch, None, "linux")
    controller.stop()
    controller.notify("Title", "Body")
    assert asked == []


def test_a_failed_notification_names_its_error(monkeypatch, caplog):
    controller, _asked = _controller(monkeypatch, _BrokenIcon(), "linux")
    with caplog.at_level("INFO"):
        controller.notify("Title", "Body")
    assert "RuntimeError" in caplog.text


def test_the_linux_request_keeps_the_text_and_is_one_argument_each(monkeypatch):
    import json

    from app import desktop_alert as da

    text, title = 'a & b <b>x</b> \\n "q"\n\x00.mp3', "-پایان"
    argv = da.build_gdbus_argv(text, title)
    values = argv[argv.index("--") + 1:]
    assert len(values) == 8 and values[-1] == "-1"
    assert json.loads(values[3]) == title
    assert json.loads(values[4]) == 'a &amp; b &lt;b&gt;x&lt;/b&gt; \\n "q"\n.mp3'
    ran: list[list[str]] = []
    monkeypatch.setattr(da.shutil, "which", lambda _name: "/usr/bin/gdbus")
    monkeypatch.setattr(da, "_run", ran.append)
    da.post_linux(text, title)
    da.join_pending_for_tests()
    assert ran == [["/usr/bin/gdbus", *argv[1:]]]


def test_a_system_without_gdbus_starts_nothing(monkeypatch, caplog):
    from app import desktop_alert as da

    monkeypatch.setattr(da.shutil, "which", lambda _name: None)
    monkeypatch.setattr(da, "_start", lambda *_args: pytest.fail("nothing to start"))
    with caplog.at_level("INFO"):
        da.post_linux("Body", "Title")
    assert "gdbus not found" in caplog.text


# --------------------------------------------------------------- Linux desktops

def _linux_controller(monkeypatch, *, watcher, legacy_tray=True):
    from app.widgets import tray as tray_mod

    created: list[str] = []
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(tray_mod, "_try_load_pystray", lambda: (_xorg_pystray(created), object()))
    monkeypatch.setattr(tray_mod.tray_linux, "has_watcher", lambda: watcher)
    _fake_xlib(monkeypatch, owner=types.SimpleNamespace(id=7) if legacy_tray else 0)
    _no_loop(monkeypatch)
    calls: list[str] = []
    app = types.SimpleNamespace(
        post_to_main=lambda fn: fn(), window="normal", state=lambda: app.window,
        withdraw=lambda: (setattr(app, "window", "withdrawn"), calls.append("hide")),
        deiconify=lambda: (setattr(app, "window", "normal"), calls.append("show")),
        lift=lambda: None, focus_force=lambda: None, update_idletasks=lambda: None,
        winfo_id=lambda: 5, on_exit=lambda: calls.append("exit"))
    controller = app.tray = tray_mod.TrayController(app)  # type: ignore[arg-type]
    controller.start()
    return controller, app, created, calls


def test_a_desktop_with_status_icons_gets_one_instead_of_the_x11_icon(monkeypatch):
    pytest.importorskip("PIL")
    from app.widgets import tray_linux

    controller, _app, created, _calls = _linux_controller(monkeypatch, watcher=True)
    assert created == [] and isinstance(controller._icon, tray_linux.StatusIcon)
    # Taken by nobody yet: closing the window must not hide it.
    assert controller.is_supported() is False
    controller._icon.visible = True
    assert controller.is_supported() is True


def test_an_x11_icon_nobody_displays_does_not_count(monkeypatch):
    """KDE Plasma took pystray's icon and left it 1x1: the window vanished for good."""
    from app.widgets import tray_linux

    controller, _app, created, _calls = _linux_controller(monkeypatch, watcher=False)
    assert created == ["icon"]
    monkeypatch.setattr(tray_linux, "x11_icon_shown", lambda icon: False)
    assert controller.is_supported() is False
    monkeypatch.setattr(tray_linux, "x11_icon_shown", lambda icon: True)
    assert controller.is_supported() is True


@pytest.mark.parametrize("width, height, mapped, owner, shown", [
    (1, 1, 2, 8, False), (24, 24, 0, 8, False), (24, 24, 2, 0, False), (24, 24, 2, 8, True)])
def test_the_x11_icon_is_measured(monkeypatch, width, height, mapped, owner, shown):
    from app.widgets import tray_linux

    _fake_xlib(monkeypatch, owner=owner)
    window = types.SimpleNamespace(
        get_geometry=lambda: types.SimpleNamespace(width=width, height=height),
        get_attributes=lambda: types.SimpleNamespace(map_state=mapped))
    monkeypatch.setattr(sys.modules["Xlib.X"], "IsViewable", 2, raising=False)
    monkeypatch.setattr(sys.modules["Xlib.display"].Display, "create_resource_object",
                        lambda self, kind, number: window, raising=False)
    icon = types.SimpleNamespace(_window=types.SimpleNamespace(id=9))
    assert tray_linux.x11_icon_shown(icon) is shown


def test_the_x11_icon_asks_for_clicks(monkeypatch):
    """pystray's window never asked X for button events, so a click in a classic tray did nothing."""
    from app.widgets import tray_linux

    _fake_xlib(monkeypatch, owner=0)
    for number, name in enumerate(("ExposureMask", "StructureNotifyMask", "ButtonPressMask")):
        monkeypatch.setattr(sys.modules["Xlib.X"], name, 1 << number, raising=False)
    masks: list[int] = []
    icon = types.SimpleNamespace(
        _window=types.SimpleNamespace(change_attributes=lambda event_mask: masks.append(event_mask)),
        _display=types.SimpleNamespace(flush=lambda: masks.append(0)))
    tray_linux.x11_accept_clicks(icon)
    assert masks == [7, 0]


def test_a_hidden_window_comes_back_when_its_icon_is_gone(monkeypatch):
    pytest.importorskip("PIL")
    from app.widgets import tray

    clock = types.SimpleNamespace(now=100.0)
    monkeypatch.setattr(tray, "time", types.SimpleNamespace(monotonic=lambda: clock.now))
    controller, app, _created, calls = _linux_controller(monkeypatch, watcher=True)
    controller._icon.visible = True
    app.withdraw()
    controller.set_active(False)
    controller._icon.visible = False
    controller._icon.locked = True  # GNOME's lock screen takes the icon away until it ends
    for _ in range(3):
        controller.set_active(False)
        clock.now += 10
    controller._icon.locked = False
    controller.set_active(False)
    clock.now += tray.ICON_GONE_S - 0.1
    controller.set_active(False)
    assert calls == ["hide"]  # a panel that restarts gets the time to show it again
    clock.now += 0.2
    controller.set_active(False)
    assert calls == ["hide", "show"]


def test_show_asks_the_window_manager_on_linux_only(monkeypatch):
    """GNOME keeps a minimised window mapped, so Tk's deiconify alone changed nothing."""
    from app.widgets import tray_linux

    asked: list[int] = []
    monkeypatch.setattr(tray_linux, "activate_window", asked.append)
    controller, _app, _created, calls = _linux_controller(monkeypatch, watcher=False)
    controller._show_window()
    assert calls == ["show"] and asked == [5]
    monkeypatch.setattr(sys, "platform", "win32")
    controller._show_window()
    assert asked == [5]


def test_the_x11_icon_is_prepared_for_clicks_when_it_is_made(monkeypatch):
    from app.widgets import tray_linux

    prepared: list = []
    monkeypatch.setattr(tray_linux, "x11_accept_clicks", prepared.append)
    controller, _app, _created, _calls = _linux_controller(monkeypatch, watcher=False)
    assert prepared == [controller._icon]


@pytest.mark.parametrize("known", [True, False])
def test_the_window_manager_is_asked_for_the_window_it_knows(monkeypatch, known):
    """Tk's own window sits in a wrapper, and the request must name the wrapper."""
    from app.widgets import tray_linux

    sent: list = []

    class _Window:
        def __init__(self, number, parent=None, managed=False):
            self.id, self.parent, self.managed = number, parent, managed

        def get_full_property(self, _atom, _kind):
            return object() if self.managed else None

        def query_tree(self):
            return types.SimpleNamespace(parent=self.parent)

        def send_event(self, event, event_mask):
            sent.append((self.id, event.window.id, event.data))

    screen = _Window(1)
    inner = _Window(5, _Window(4, screen, managed=known))
    _fake_xlib(monkeypatch, owner=0)
    x, display = sys.modules["Xlib.X"], sys.modules["Xlib.display"].Display
    for name in ("AnyPropertyType", "CurrentTime", "SubstructureRedirectMask", "SubstructureNotifyMask"):
        monkeypatch.setattr(x, name, 0, raising=False)
    monkeypatch.setattr(display, "screen", lambda self: types.SimpleNamespace(root=screen), raising=False)
    monkeypatch.setattr(display, "create_resource_object", lambda self, kind, number: inner, raising=False)
    monkeypatch.setattr(display, "sync", lambda self: None, raising=False)
    protocol = types.ModuleType("Xlib.protocol")
    protocol.event = types.SimpleNamespace(ClientMessage=types.SimpleNamespace)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "Xlib.protocol", protocol)
    tray_linux.activate_window(5)
    assert sent == ([(1, 4, (32, [2, 0, 0, 0, 0]))] if known else [])


def test_the_option_says_why_it_is_off_on_a_desktop_without_a_tray(monkeypatch):
    from app.widgets import tray, tray_linux

    monkeypatch.setattr(tray_linux, "x11_icon_shown", lambda icon: True)
    _controller_, app, _created, _calls = _linux_controller(monkeypatch, watcher=False)
    assert tray.desktop_reason(app) == ""
    _controller_, app, _created, _calls = _linux_controller(monkeypatch, watcher=False, legacy_tray=False)
    assert tray.desktop_reason(app) == "This desktop shows no tray icons."
    app.tray = None
    assert tray.desktop_reason(app) == "This desktop shows no tray icons."
    monkeypatch.setattr(sys, "platform", "win32")
    assert tray.desktop_reason(app) == ""
