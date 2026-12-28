"""Fixtures shared by every test subdirectory (``tests/core``, ``tests/app``,
``tests/smoke``, ...).

Autouse isolation guard: several tests call the REAL transcriber load
functions (``load_existing_model``, ``_load_whisper_model_self_healing``,
``_load_alt_backend``), which mutate ``core.transcriber`` module globals via
``global`` statements. ``monkeypatch`` cannot undo those (it only reverts
attributes it set itself), so without this guard a test that activates a fake
model or an alternate backend leaks that state into later test files — which
produces order-dependent failures whose set shifts with machine state (for
example whether a bundled Google Cloud key flips the default engine to cloud
STT).

This snapshots + restores (NOT resets) the globals around every test, so a
module-scoped model fixture (e.g. ``tests/smoke/test_v08_real_file_e2e.py``'s
``transcribed_clip``) is preserved within its own module while cross-file
leakage is contained at the source. Lives at the ``tests/`` root (not just
``tests/core/``) so it also covers ``tests/smoke/``, which needed it after
``test_v08_real_file_e2e.py`` moved there 2026-08-15 (see
``docs/DECISIONS.md`` ADR 0008 — that move
was to stop it running concurrently with the rest of the ~700-test hermetic
suite, which was implicated in a real, hard-to-pin-down native crash).
"""
from __future__ import annotations

import gc
import os
import sys
from contextlib import nullcontext
from pathlib import Path

import platformdirs
import pytest

from tests import tk_init_retry as _tk_init_retry

from tests.timing import HANG_TIMEOUT

# Several test files put an empty stand-in into sys.modules when the engine is not imported yet, and it
# stays for the whole run. With the real one there first, the result does not depend on which files run together.
try:
    import faster_whisper  # noqa: F401
except ImportError:
    pass


@pytest.fixture(autouse=True)
def _every_symbol_has_a_glyph(request, monkeypatch):
    """Expected texts must not depend on the fonts of the computer that runs the tests.
    tests/app/test_linux_marks.py covers the plain marks for a system without these symbols."""
    tooltip = sys.modules.get("app.widgets.tooltip")
    if tooltip is None and request.path.parent.name == "app":
        from app.widgets import tooltip
    if tooltip is not None and request.path.name != "test_linux_marks.py":
        monkeypatch.setattr(tooltip, "_glyph_metrics", lambda _parent, char: (char, 1))


@pytest.fixture(autouse=True)
def _isolate_sleep_requests(monkeypatch):
    """Keep unrelated jobs from changing host power state or using a pip/media Popen fake.

    The sleep tests override this fixture and exercise the platform code.
    """
    from core import keep_awake

    monkeypatch.setattr(keep_awake, "_request", lambda platform: nullcontext(False))


@pytest.fixture(autouse=True)
def _accept_placeholder_media(request, monkeypatch):
    """Most queue tests add a few placeholder bytes as "media"; do not look inside them.

    tests/app/test_silent_file_at_add.py puts the real check back, and tests/smoke keeps it.
    """
    if "smoke" not in request.node.path.parts:
        monkeypatch.setattr("core.media_audio.check_added_files", lambda tasks: None)


@pytest.fixture
def run_batch_checks_inline():
    """Run input callbacks on a windowless stand-in with real path checks."""
    from app.app import App

    def bind(app):
        app._closing = False
        if "app_config" not in vars(app):
            app.app_config = {}
        app._run_input_check = lambda work, done: done(work())
        for method in (App._prepare_batch, App._check_task_destinations,
                       App._enqueue_checked_batch, App._enqueue_checked_file):
            setattr(app, method.__name__, method.__get__(app))
        return app

    return bind

# The real platformdirs functions, captured before any fixture patches them.
# ``tests/test_user_dir_isolation.py`` uses them to learn where the real
# per-user folders are, so it can prove no test path points there.
REAL_PLATFORMDIRS = {
    name: getattr(platformdirs, name)
    for name in (
        "user_config_dir",
        "user_cache_dir",
        "user_log_dir",
        "user_data_dir",
        "user_state_dir",
    )
}


@pytest.fixture(autouse=True)
def _isolate_user_dirs(tmp_path_factory, monkeypatch):
    """Point every platformdirs per-user folder at a throwaway directory.

    ``core.config.user_config_dir()`` / ``user_log_dir()`` / ``user_data_dir()`` /
    ``user_cache_dir()`` all resolve through ``platformdirs``. Without this a test
    that does not patch them writes into the developer's real app folders: log
    lines in ``Logs/``, rows in ``history.db``, job folders in ``Cache/`` and even
    a ``save_config()`` call against the real ``config.json``. Each test gets its
    own empty tree; a test that needs a specific path still patches
    ``core.config.user_*_dir`` itself, which takes precedence.
    """
    root = tmp_path_factory.mktemp("userdirs")

    def _fake(kind: str):
        def user_dir(appname=None, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
            return str(Path(root) / kind / str(appname or "app"))

        return user_dir

    for name in REAL_PLATFORMDIRS:
        monkeypatch.setattr(platformdirs, name, _fake(name))
    yield
    # Opt-out cleanup owns captured paths, but must finish before a later test
    # reloads its module globals or restores monkeypatched file operations.
    stats_module = sys.modules.get("core.stats")
    erased = getattr(stats_module, "_ERASURE_DONE", None)
    if erased is not None:
        assert erased.wait(HANG_TIMEOUT), "Telemetry erasure did not drain before profile teardown"

# core.transcriber module globals that the real load paths mutate in place.
_TRANSCRIBER_GLOBALS = (
    "MODEL",
    "PIPELINE",
    "MODEL_READY",
    "MODEL_ERROR",
    "_MODEL_FAILURE_CLUE",
    "_ALT_BACKEND",
    "_ALT_BACKEND_NAME",
    "device",
    "compute_type",
    "_DEVICE_DOWNGRADED",
    "_REQUESTED_DEVICE",
    "_EFFECTIVE_DEVICE",
    "_EFFECTIVE_COMPUTE_TYPE",
    "_DEVICE_FALLBACK_REASON",
    "_CUDA_BATCH_SIZE",
)


@pytest.fixture(autouse=True)
def _reset_config_missing_logged():
    """Forget the config paths already logged as missing (logged once per process)."""
    from core import config as _cfg

    _cfg._forget_missing_logged()
    yield
    _cfg._forget_missing_logged()


@pytest.fixture(autouse=True)
def _reset_burn_process_state():
    """Forget the subtitle burns of an earlier test.

    core.burn_subs keeps process-wide state: the one-way "the app is closing"
    flag (set by App.on_exit), the reserved and produced output records and
    the list of running burns. A test that closes the app would otherwise
    make every later burn in the same pytest process raise BurnCancelled.
    """
    from core import burn_subs

    def _reset() -> None:
        burn_subs._closing.clear()
        burn_subs._reserved.clear()
        burn_subs._produced.clear()
        burn_subs._published.clear()
        burn_subs._encoding.clear()
        burn_subs._active.clear()

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def _reset_viewer_export_registry():
    """Forget the transcript viewers whose export rebuild an earlier test started.

    ``finish_exports_before_exit`` waits for every viewer in this process-wide list; a
    viewer left over from another test must not make the next exit test wait for it.
    """
    yield
    import sys

    module = sys.modules.get("app.dialogs.transcript_viewer")
    if module is not None:
        module._EXPORTING.clear()


@pytest.fixture(autouse=True)
def _isolate_transcriber_globals(_isolate_user_dirs):
    """Snapshot core.transcriber module globals; restore them after the test."""
    try:
        import core.transcriber as _t
    except Exception:  # noqa: BLE001 — an import failure here is unrelated
        yield
        return
    sentinel = object()
    saved = {name: getattr(_t, name, sentinel) for name in _TRANSCRIBER_GLOBALS}
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is not sentinel:
                setattr(_t, name, value)


@pytest.fixture(autouse=True)
def _reset_native_window_theme_state():
    """Forget the process-wide state of the Windows frame theme and the system-theme logger.

    app.theme.win_chrome keeps the kill-switch value, the theme new windows get, the loaded
    native functions and the failures already logged; app.theme.system_appearance keeps the
    warnings already logged. A test that switches the kill switch or fakes the native layer
    would otherwise leak that into later tests in the same pytest process.

    app.theme.win_taskbar (taskbar progress, badge, flash) keeps its kill switch, its live COM
    controller and the "closed" flag; its reset also blocks the real COM layer, so no other test
    can reach the real taskbar by accident.
    """
    from app.theme import mac_appearance, system_appearance, win_chrome, win_taskbar

    def _reset() -> None:
        win_chrome.reset_for_tests()
        mac_appearance.reset_for_tests()
        win_taskbar.reset_for_tests()
        system_appearance._warned.clear()

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def _reset_desktop_alert_state():
    """Forget the queue count and the "osascript missing" note of app.desktop_alert.

    The module keeps the finished-jobs count of the current queue run (for the one-per-queue
    summary) and its notification threads; a test that finishes jobs would otherwise leak them.
    """
    from app import desktop_alert

    desktop_alert.reset_for_tests()
    yield
    desktop_alert.join_pending_for_tests()
    desktop_alert.reset_for_tests()


_tk_touched = False
_last_module: object = None
_collect = gc.collect  # a test may have replaced it


def _mark_tk_touched(cls, attr):
    original = getattr(cls, attr)

    def wrapper(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        global _tk_touched
        _tk_touched = True
        return original(self, *args, **kwargs)

    setattr(cls, attr, wrapper)


try:
    import tkinter as _tkinter

    for _cls, _attr in (
        (_tkinter.Tk, "__init__"),
        (_tkinter.BaseWidget, "_setup"),
        (_tkinter.Variable, "__init__"),
        (_tkinter.Image, "__init__"),
    ):
        _mark_tk_touched(_cls, _attr)
    # Retry the one transient "cannot read init.tcl" start-up fault (see tk_init_retry).
    _tkinter.Tk.__init__ = _tk_init_retry.wrap_init(_tkinter.Tk.__init__)  # type: ignore[method-assign]
    try:
        import sv_ttk as _sv_ttk

        _sv_ttk._load_theme = _tk_init_retry.wrap_sv_ttk_load(_sv_ttk._load_theme)
    except ImportError:
        pass
except Exception:  # noqa: BLE001 — no Tk on this interpreter
    pass


def _cancel_pending_after_on_destroy() -> None:
    """Cancel every pending after() of a root when the root is destroyed.

    Tcl runs timers of ALL interpreters in a thread, so a call left pending by a destroyed
    root fires during the next test's ``update()``, fails with "invalid command name", and on
    Tk 8.6.16 / macOS the error dialog of the dead interpreter then hangs that ``update()``.
    The app's own loops cancel on destroy; this net keeps one test's loose timer (a loop of a
    test stand-in, a library timer) from hanging the next test.
    """
    original = _tkinter.Tk.destroy

    def destroy(self):  # type: ignore[no-untyped-def]
        try:
            for ident in self.tk.splitlist(self.tk.call("after", "info")):
                self.tk.call("after", "cancel", ident)
        except _tkinter.TclError:
            pass
        original(self)

    _tkinter.Tk.destroy = destroy  # type: ignore[method-assign]


try:
    _cancel_pending_after_on_destroy()
except Exception:  # noqa: BLE001 — no Tk on this interpreter
    pass


def pytest_terminal_summary(terminalreporter):  # type: ignore[no-untyped-def]
    """Report how many times tk.Tk() needed the init.tcl retry (never silent)."""
    if _tk_init_retry.retries:
        terminalreporter.write_sep(
            "-", f"tk.Tk() init.tcl retries: {len(_tk_init_retry.retries)}"
        )
        for line in _tk_init_retry.retries:
            terminalreporter.write_line(f"  {line}")


@pytest.fixture(autouse=True)
def _collect_tk_garbage_on_main_thread(request):
    """Free unreachable Tk objects on the main thread after GUI tests.

    Tk objects left behind by a GUI test (widgets, images, variables) sit in
    reference cycles until the cyclic GC runs. If that GC pass happens to
    fire on a worker thread of a later test (e.g. test_fixpack_F's
    HistoryDB reader threads), their __del__ calls into Tcl from the wrong
    thread and Tcl aborts the whole process (exit 134, "Garbage-collecting"
    in the faulthandler dump). Collecting here keeps that on the main thread.
    Only tests that created a Tk object pay for the collection, plus one
    pass at each new test module, which catches module-scoped Tk roots torn
    down after the previous module's last test.

    The automatic collector is off during tests, as app/tk_gc.py does in the app:
    a worker that outlives its test can keep a dead window alive until after this
    pass, and the next collection then ran on that worker and aborted a Linux run.
    """
    global _tk_touched, _last_module
    gc.disable()
    module = getattr(request.node, "module", None)
    if module is not _last_module:
        _last_module = module
        if "tkinter" in sys.modules:
            gc.collect()
    _tk_touched = False
    yield
    if _tk_touched:
        _tk_touched = False
        _collect()
    else:
        _collect(1)


@pytest.fixture(autouse=True)
def _no_legacy_app_data_migration(monkeypatch):
    """Keep load_config() from touching the real pre-rebrand profile.

    ``migrate_legacy_app_data`` copies files and MOVES cache folders out of
    the developer's actual ``WhisperProject`` profile; tests that exercise
    it patch ``_legacy_app_dirs`` back to a tmp_path layout themselves.
    """
    try:
        import core.config as _cfg
    except Exception:  # noqa: BLE001
        return
    monkeypatch.setattr(_cfg, "_legacy_app_dirs", lambda: None)


@pytest.fixture(autouse=True)
def _no_live_stats_server(monkeypatch):
    """No test may reach the project's live usage-statistics server.

    Usage stats and problem reports post through ``urlopen_https_only``; a test
    that builds a real config with telemetry on would otherwise send a real row
    (one 2.5.1 row dated before the release looked like that). Requests to that
    host fail like an offline network; every other URL (local test servers,
    fakes) is untouched, and a test that patches the opener itself still wins.
    """
    try:
        import urllib.error
        import urllib.parse

        import core.problem_report as _problem_report
        import core.stats as _stats
        from core.config import DEFAULT_CONFIG
    except Exception:  # noqa: BLE001
        yield
        return
    live_host = urllib.parse.urlsplit(str(DEFAULT_CONFIG.get("stats_url") or "")).hostname

    def guard(real):
        def opener(req, *args, **kwargs):
            url = getattr(req, "full_url", req)
            if live_host and urllib.parse.urlsplit(str(url)).hostname == live_host:
                raise urllib.error.URLError("the live stats server is blocked in tests")
            return real(req, *args, **kwargs)
        return opener

    for module in (_stats, _problem_report):
        monkeypatch.setattr(module, "urlopen_https_only", guard(module.urlopen_https_only))
    yield


@pytest.fixture(autouse=True)
def _work_offline_off(monkeypatch):
    """Work offline is off in every test unless the test turns it on.

    ``core.offline.is_offline`` otherwise reads the developer's real
    config.json, where the switch may be on. Tests of that file read set the
    in-memory switch back to None themselves. A backstop a test installed is
    removed after it.
    """
    try:
        import core.offline as _offline
    except Exception:  # noqa: BLE001
        yield
        return
    monkeypatch.setattr(_offline, "_override", False)
    # The switch's file cache (stat key) must not leak between tests.
    monkeypatch.setattr(_offline, "_cache_key", None)
    # Tests that run a real entry point (worker.main, gui.main) install the
    # socket backstop; remove it again so it never outlives that test.
    guard_was_installed = _offline.network_guard_installed()
    yield
    if not guard_was_installed:
        _offline.uninstall_network_guard()


class _NoOsTrayIcon:
    """Stand-in for ``pystray.Icon`` that never touches the notification area.

    Every test that builds a real ``App`` starts its tray icon. A real icon
    whose process ends without removing it stays behind as a dead icon in the
    Windows notification area, so a full suite left hundreds of them there.
    """

    no_os_tray = True

    def __init__(self, name, icon=None, title=None, menu=None, **_kwargs):
        import threading

        self.name, self.icon, self.title, self.menu = name, icon, title, menu
        self.visible = False
        self._stopped = threading.Event()

    def run(self, setup=None):
        self.visible = True
        if setup is not None:
            setup(self)
        self._stopped.wait()
        self.visible = False

    def stop(self):
        self._stopped.set()

    def notify(self, message, title=None):
        pass

    def remove_notification(self):
        pass

    def update_menu(self):
        pass


@pytest.fixture(autouse=True)
def _no_os_tray_icon(monkeypatch):
    """Keep tests from adding real icons to the system tray.

    Tests that need another pystray (a fake module, or none at all) patch
    ``app.widgets.tray._try_load_pystray`` or ``sys.modules`` themselves.
    """
    try:
        import pystray  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - no pystray, no real icons either
        return
    monkeypatch.setattr(pystray, "Icon", _NoOsTrayIcon)


@pytest.fixture(autouse=True)
def _no_linux_notifications(monkeypatch):
    """No test shows a notification on the desktop of a person who runs the suite on Linux."""
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "disabled:")


#: Tests that tried to create a REAL pystray icon (see _forbid_real_tray_icons).
REAL_TRAY_ICON_ATTEMPTS: list[str] = []


@pytest.fixture(scope="session", autouse=True)
def _forbid_real_tray_icons():
    """Second line of defence behind ``_no_os_tray_icon``: any path that still reaches the real
    pystray icon class (a module that kept the real ``Icon``, a patch undone too early) is refused
    before an OS icon exists. A real icon whose process ends stays in the Windows notification
    area as a dead icon; full GUI runs once left dozens there. ``_no_real_tray_icon_attempt``
    then fails the test that tried."""
    try:
        from pystray import _base  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - no pystray, no real icons either
        yield
        return
    original = _base.Icon.__init__

    def _refuse(self, *args, **kwargs):
        REAL_TRAY_ICON_ATTEMPTS.append(os.environ.get("PYTEST_CURRENT_TEST", "?"))
        raise RuntimeError("a test tried to create a real system-tray icon")

    _base.Icon.__init__ = _refuse
    yield
    _base.Icon.__init__ = original


@pytest.fixture(autouse=True)
def _no_real_tray_icon_attempt():
    before = len(REAL_TRAY_ICON_ATTEMPTS)
    yield
    tried = REAL_TRAY_ICON_ATTEMPTS[before:]
    del REAL_TRAY_ICON_ATTEMPTS[before:]
    assert not tried, (
        "this test reached the real pystray Icon (refused before an OS icon was made); "
        "use the conftest stand-in: " + ", ".join(tried))


@pytest.fixture(autouse=True)
def _no_real_outdated_packages(monkeypatch):
    """The developer's own transformers (any version) must not make a backend test start a
    real pip upgrade: ``optional_deps.outdated`` reports nothing unless a test says otherwise.
    Tests of ``outdated`` itself import the function directly (bound before this patch)."""
    try:
        import core.optional_deps as _od
    except Exception:  # noqa: BLE001 - an import failure here is unrelated
        return
    monkeypatch.setattr(_od, "outdated", lambda feature: [])


@pytest.fixture(autouse=True)
def _reset_install_stop_flag():
    """``App.on_exit`` asks every package install to stop for good (process-wide).

    A test that runs the real exit path must not make the next test's install() cancel.
    """
    yield
    try:
        import core.optional_deps as _od
    except Exception:  # noqa: BLE001 - an import failure here is unrelated
        return
    _od._stop_requested.clear()
