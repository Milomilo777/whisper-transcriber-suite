"""System-tray controller backed by pystray + Pillow.

When ``config["minimise_to_tray"]`` is enabled, WM_DELETE_WINDOW
hides the main window instead of exiting; the tray icon's right-
click menu offers Show / Hide / Exit. The icon colour changes
to indicate idle vs. active work so the user can glance at the
notification area and see whether a long job is still running.

pystray + Pillow are listed in requirements.txt; if either fails
to import (e.g. headless CI machine without Pillow's pre-built
binary), the module silently degrades to a no-op controller so
the rest of the App keeps booting.
"""
from __future__ import annotations

import logging
import sys
import threading
import time
from typing import TYPE_CHECKING, Any

from app import desktop_alert, shortcuts
from app.i18n import _, pgettext
from app.rtl_shaping import to_logical as logical
from app.widgets import tray_linux

if TYPE_CHECKING:
    from app.app import App

logger = logging.getLogger(__name__)

#: Linux: how long a hidden window waits for its lost icon (a panel that restarts takes a moment).
ICON_GONE_S = 3.0


def _try_load_pystray() -> tuple[Any, Any]:
    """Return (pystray_module, PIL_module). Either may be None."""
    try:
        import pystray  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001
        return None, None
    try:
        from PIL import Image  # type: ignore[import-not-found] # noqa: F401
        import PIL  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001
        return pystray, None
    return pystray, PIL


def is_available() -> bool:
    ps, pil = _try_load_pystray()
    return ps is not None and pil is not None


def availability_reason() -> str:
    ps, pil = _try_load_pystray()
    if ps is None:
        return _("pystray Python package not installed")
    if pil is None:
        return _("Pillow Python package not installed")
    return ""


def unavailable_reason() -> str:
    """Short user-facing reason the tray cannot work here; "" when it can.

    Mirrors ``TrayController._libs_available``: macOS never gets a tray
    (pystray's AppKit loop needs the main thread that Tk owns), and every
    platform needs pystray + Pillow.
    """
    if sys.platform == "darwin":
        return _("Not available on macOS: the app stays in the Dock instead.")
    if not is_available():
        return availability_reason() or _("The tray icon libraries are missing.")
    return ""


def desktop_reason(app: Any) -> str:
    """Linux: why the option is of no use on this desktop; "" while the icon of ``app`` is on
    screen. Some desktops (plain GNOME) have no place for one."""
    if not sys.platform.startswith("linux") or not hasattr(app, "tray"):
        return ""
    if app.tray is not None and app.tray.is_supported():
        return ""
    return _("This desktop shows no tray icons.")


def _build_icon_image(active: bool, size: int = 64) -> Any:
    """Render a flat-colour circle for the tray icon.

    Blue ring = idle; red dot in the middle = a job is running.
    Pillow only — no asset files to ship.
    """
    from PIL import Image, ImageDraw  # type: ignore[import-not-found]

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Xorg trays can put the blue ring directly on black. Give it a
    # light backing and enough weight to survive scaling to panel size.
    linux = sys.platform.startswith("linux")
    draw.ellipse((4, 4, size - 4, size - 4), outline=(40, 90, 200),
                 fill=(255, 255, 255) if linux else None, width=6 if linux else 4)
    if active:
        # Filled red dot
        margin = size // 4
        draw.ellipse((margin, margin, size - margin, size - margin),
                     fill=(200, 40, 40))
    else:
        # Hollow blue circle
        margin = size // 3
        draw.ellipse((margin, margin, size - margin, size - margin),
                     outline=(40, 90, 200), width=3)
    return img


class TrayController:
    """Wraps a pystray ``Icon`` running on a daemon thread.

    The Tk main loop owns all widget calls; tray-thread events (menu
    clicks) are bounced back to the Tk thread via ``app.post_to_main``
    so we don't touch widgets from a foreign thread. ``after(0, ...)``
    used to work here on CPython 3.13 but raises ``RuntimeError`` on
    Python 3.14 — the queue hop is the portable fix.
    """

    def __init__(self, app: "App") -> None:
        self.app = app
        self._pystray, self._pil = _try_load_pystray()
        self._icon: Any = None
        self._thread: threading.Thread | None = None
        self._active = False
        # Set by stop() so the runner's finally can tell a deliberate
        # teardown (on_exit) from an unexpected tray crash. On a crash we
        # must un-strand a window that was minimised-to-tray; on a clean
        # stop the app is exiting anyway, so we leave the window alone.
        self._stopping = False
        # Set when start() could not build/spawn the icon. The App keeps
        # this controller (``self.tray``) after a failed start, and
        # minimise-to-tray only checks ``is_supported()`` -- so without
        # this flag a failed icon would still let the X button withdraw
        # the window with no tray icon to bring it back.
        self._start_failed = False
        self._icon_gone_since: float | None = None

    def _libs_available(self) -> bool:
        # Platform + dependency support, IGNORING a previous failed start.
        # start() uses this (not is_supported()) so a transient failure
        # (notification area not ready at boot) stays retryable; a
        # successful retry clears _start_failed and reports supported again.
        if sys.platform == "darwin":
            return False
        return self._pystray is not None and self._pil is not None

    def is_supported(self) -> bool:
        # macOS: pystray's AppKit backend must run its event loop on the
        # MAIN thread, but Tk already owns it. Running the tray off-thread
        # (as start() does) silently no-ops there — worse, it would let
        # minimise-to-tray hide the window with no tray to restore it. So
        # the tray is disabled on macOS; the app lives in the Dock instead.
        if getattr(self, "_start_failed", False) or (self._thread is not None and self._icon is None):
            # Platform/libs support the tray, but bringing THIS icon up
            # failed; a dead controller must not count as usable.
            return False
        if not self._libs_available():
            return False
        # Linux: an icon can be accepted and still never appear, and a panel can go away.
        if isinstance(self._icon, tray_linux.StatusIcon):
            return self._icon.visible
        if self._icon is not None and self._is_xorg():
            return tray_linux.x11_icon_shown(self._icon)
        return True

    # -- icon lifecycle --------------------------------------------------

    def _is_xorg(self) -> bool:
        icon_cls = getattr(self._pystray, "Icon", None)
        return str(getattr(icon_cls, "__module__", "")).endswith("._xorg")

    def _no_x11_system_tray(self) -> bool:
        """True when pystray would use its Xorg backend and X has no system tray.

        Without a ``_NET_SYSTEM_TRAY_S<n>`` selection owner (Xvfb, an X11
        desktop without a panel tray) the icon can never dock, and its loop
        thread was seen leaving the X server unresponsive, which hung Tk's own
        ``destroy()`` on Linux CI. Asked on a short-lived connection of our own.
        Any error while asking keeps the old behaviour (start the icon).
        """
        if not self._is_xorg():
            return False
        try:
            import Xlib.X  # type: ignore[import-not-found]
            import Xlib.display  # type: ignore[import-not-found]

            display = Xlib.display.Display()
            try:
                atom = display.intern_atom(f"_NET_SYSTEM_TRAY_S{display.get_default_screen()}")
                return display.get_selection_owner(atom) == Xlib.X.NONE
            finally:
                display.close()
        except Exception as e:  # noqa: BLE001
            logger.info("Could not ask X for a system tray (%s); starting the tray icon anyway", e)
            return False

    def start(self) -> None:
        if self._icon is not None:
            return
        if not self._libs_available():
            return
        status_icon = sys.platform.startswith("linux") and tray_linux.has_watcher()
        if not status_icon and self._no_x11_system_tray():
            # Counted as a failed start: minimise-to-tray stays off, and a
            # later start() asks again (a panel that appears after login).
            logger.info("No system tray on this X11 desktop; the tray icon stays off")
            self._start_failed = True
            return
        try:
            # The desktop draws the tray menu itself: logical text, not Tk's shaped text.
            show = logical(pgettext("tray menu", "Show"))
            hide = logical(pgettext("tray menu", "Hide"))
            leave = logical(shortcuts.quit_label())
            name, title = "WhisperTranscriberSuite", "Whisper Transcriber Suite"
            if status_icon:
                self._icon = tray_linux.StatusIcon(name, _build_icon_image(active=False), title, [
                    (show, lambda: self._post(self._show_window)),
                    (hide, lambda: self._post(self._hide_window)),
                    None,
                    (leave, lambda: self._post(self._exit_app)),
                ])
            else:
                menu = self._pystray.Menu(
                    self._pystray.MenuItem(show, lambda _i, _e: self._post(self._show_window), default=True),
                    self._pystray.MenuItem(hide, lambda _i, _e: self._post(self._hide_window)),
                    self._pystray.Menu.SEPARATOR,
                    self._pystray.MenuItem(leave, lambda _i, _e: self._post(self._exit_app)),
                )
                self._icon = self._pystray.Icon(name, _build_icon_image(active=False), title, menu)
                if self._is_xorg():
                    tray_linux.x11_accept_clicks(self._icon)

            def _runner() -> None:
                try:
                    self._icon.run()
                except Exception as e:  # noqa: BLE001
                    logger.warning("Tray icon thread crashed: %s", e)
                finally:
                    # Mark the controller dead so later set_active /
                    # notify calls don't operate on a corpse. Bounce
                    # back to the Tk thread to null out app.tray (so the
                    # rest of the app stops dispatching to us) and, on an
                    # unexpected death, restore the window if it was
                    # minimised-to-tray.
                    self._icon = None
                    try:
                        self.app.post_to_main(self._on_runner_exit)
                    except Exception:  # noqa: BLE001
                        pass

            from core._threads import safe_thread
            self._thread = safe_thread(_runner, name="tray-loop")
            self._start_failed = False
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not start tray icon: %s", e)
            self._icon = None
            self._start_failed = True

    def _on_runner_exit(self) -> None:
        """Runs on the Tk main thread when the tray runner thread exits.

        Always nulls ``app.tray`` so nothing else dispatches to a dead
        controller. On an UNEXPECTED exit (not a deliberate ``stop()``),
        also restore a window that was minimised to the tray: the tray
        icon was the only way back, so leaving it withdrawn would strand
        the app as an invisible background process the user can only kill
        from Task Manager.
        """
        if self.app.tray is not self or self._icon is not None:
            return
        try:
            setattr(self.app, "tray", None)
        except Exception:  # noqa: BLE001
            pass
        if self._stopping:
            return
        # Un-strand a withdrawn (minimised-to-tray) window.
        try:
            state = self.app.state()
        except Exception:  # noqa: BLE001
            state = ""
        if state == "withdrawn":
            try:
                self.app.deiconify()
                self.app.lift()
            except Exception:  # noqa: BLE001
                pass

    def stop(self, wait: bool = True) -> None:
        """Stop the icon. ``wait=False`` only asks the loop to end (used
        by App.destroy(), which must not stall); on_exit keeps waiting so
        an in-flight menu callback finishes first."""
        # Deliberate teardown: tell the runner's finally NOT to re-show
        # the window (the app is exiting).
        self._stopping = True
        if self._icon is None:
            return
        # pystray's Xorg backend can block inside icon.stop() while its
        # loop thread holds the X display (no system tray, so docking
        # never finishes). stop() runs on every App.destroy(), so call it
        # on a helper thread and bound the wait: closing must never hang.
        icon = self._icon

        def _stop_icon() -> None:
            try:
                icon.stop()
            except Exception:  # noqa: BLE001
                pass

        stopper = threading.Thread(target=_stop_icon, name="tray-stop", daemon=True)
        stopper.start()
        if not wait:
            self._icon = None
            self._thread = None
            return
        stopper.join(timeout=2.0)
        # Wait briefly for the daemon thread to exit so any in-flight
        # menu-callback bounce to Tk completes BEFORE on_exit's
        # destroy(). Without this join, a tray click that landed
        # right as the user clicked exit could push its callback
        # into the main-thread queue on a destroyed Tcl interpreter.
        thread = self._thread
        if thread is not None and thread.is_alive():
            try:
                thread.join(timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
        self._icon = None
        self._thread = None

    # -- state updates ---------------------------------------------------

    def set_active(self, active: bool) -> None:
        """Flip the icon colour between idle (hollow blue) and active
        (red dot). Safe to call from the Tk thread."""
        if self._icon is None:
            # The periodic Tk refresh also covers a dropped tray exit callback.
            if self._thread is not None and not self._stopping:
                self._on_runner_exit()
            return
        self._keep_window_reachable()
        if active == self._active:
            return
        try:
            self._icon.icon = _build_icon_image(active=active)
            self._active = active
        except Exception:  # noqa: BLE001
            pass

    def _keep_window_reachable(self) -> None:
        """Linux: bring a hidden window back once its icon is no longer on screen (the panel ended,
        the tray extension was switched off). Runs with the app's regular refresh."""
        if not sys.platform.startswith("linux"):
            return
        try:
            if (self.app.state() != "withdrawn" or self.is_supported()
                    or getattr(self._icon, "locked", False)):
                self._icon_gone_since = None
                return
            now = time.monotonic()
            if self._icon_gone_since is None:
                self._icon_gone_since = now
            if now - self._icon_gone_since >= ICON_GONE_S:
                logger.info("The tray icon is gone; showing the window again")
                self.app.deiconify()
        except Exception:  # noqa: BLE001
            pass

    def notify(self, title: str, body: str) -> None:
        """Native toast via pystray. On Linux the desktop is asked directly when there is no icon
        (GNOME alone shows none) or its backend has no notifications (pystray's Xorg one)."""
        text, heading = logical(body), logical(title)  # drawn by the desktop, not by Tk
        icon = self._icon
        notify_fn = getattr(icon, "notify", None)
        if callable(notify_fn) and getattr(icon, "HAS_NOTIFICATION", True) is not False:
            try:
                notify_fn(text, title=heading)
                return
            except Exception as e:  # noqa: BLE001
                logger.info("Tray notify failed: %s: %s", type(e).__name__, e)
        if sys.platform.startswith("linux") and not self._stopping:
            desktop_alert.post_linux(text, heading)

    # -- menu actions (run on Tk thread) ---------------------------------

    def _post(self, fn: Any) -> None:
        # pystray fires menu callbacks from its own daemon thread;
        # post_to_main hops back to the Tk main thread via the App's
        # main-thread queue. Calling self.app.after(0, fn) here used
        # to silently no-op on older 3.x and now raises RuntimeError
        # on Python 3.14 — both modes meant every tray click did
        # nothing for the user.
        try:
            self.app.post_to_main(fn)
        except Exception:  # noqa: BLE001
            pass

    def _show_window(self) -> None:
        try:
            self.app.deiconify()
            self.app.lift()
            self.app.focus_force()
            if sys.platform.startswith("linux"):
                self.app.update_idletasks()
                tray_linux.activate_window(self.app.winfo_id())
        except Exception:  # noqa: BLE001
            pass

    def _hide_window(self) -> None:
        # The tray's Hide must not take an open exit question away with its window.
        if getattr(self.app, "_exit_prompt_open", False) or getattr(self.app, "tray", self) is not self:
            return
        try:
            self.app.withdraw()
        except Exception:  # noqa: BLE001
            pass

    def _exit_app(self) -> None:
        # Treat tray "Exit" as a true exit (skip the minimise-to-tray
        # redirect in on_exit).
        try:
            setattr(self.app, "_exit_from_tray", True)
            self.app.on_exit()
        except Exception:  # noqa: BLE001
            pass
