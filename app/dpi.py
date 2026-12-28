"""Windows display-scaling helpers.

Without a DPI-awareness declaration Windows renders the whole app at 96 dpi and
stretches the bitmap to the display's scale (125 %, 150 %, ...), which makes
every window blurry. ``enable_dpi_awareness`` declares the process DPI aware
before the Tk root exists, so Tk draws at the real resolution. Pixel values
written in code (window sizes, canvas heights) were chosen at 96 dpi; once the
process is aware they must be multiplied by ``scale_factor``.

macOS and Linux are untouched: the awareness call is Windows-only and
``scale_factor`` is 1.0 elsewhere. Window sizes are kept inside the usable area of the
monitor at every scale (``scaled_size``); on Windows that is the work area, which leaves out
the taskbar.
"""
from __future__ import annotations

import ctypes
import logging
import sys
from functools import lru_cache
from typing import Any

logger = logging.getLogger(__name__)

# DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 (Windows 10 1703+).
_CONTEXT_PER_MONITOR_V2 = -4
# PROCESS_PER_MONITOR_DPI_AWARE (shcore, Windows 8.1+).
_PROCESS_PER_MONITOR = 2
# HRESULT E_ACCESSDENIED: the awareness was already fixed (manifest or an
# earlier call); it cannot be changed again and is not an error for us.
_E_ACCESSDENIED = -2147024891

_BASE_DPI = 96.0

_awareness_result: str | None = None


def _declare(windll: Any) -> str:
    """Try the awareness APIs from newest to oldest; return which one worked."""
    user32 = windll.user32
    try:
        set_context = user32.SetProcessDpiAwarenessContext
        # The argument is a HANDLE: without argtypes ctypes would pass a
        # 32-bit int and the call would fail on 64-bit Windows.
        set_context.argtypes = [ctypes.c_void_p]
        if set_context(ctypes.c_void_p(_CONTEXT_PER_MONITOR_V2)):
            return "per-monitor-v2"
    except (AttributeError, OSError):
        pass  # Windows older than 10 1703

    try:
        hresult = windll.shcore.SetProcessDpiAwareness(_PROCESS_PER_MONITOR)
        if hresult == 0:
            return "per-monitor"
        if hresult == _E_ACCESSDENIED:
            return "already-set"
    except (AttributeError, OSError):
        pass  # Windows older than 8.1

    try:
        if user32.SetProcessDPIAware():
            return "system"
    except (AttributeError, OSError):
        pass
    return "unavailable"


def enable_dpi_awareness(
    platform: str | None = None, windll: Any = None
) -> str:
    """Declare the process DPI aware (Windows only); call before creating Tk.

    Runs the Windows call at most once per process; later calls return the
    first result. Returns ``"skipped"`` off Windows, otherwise the API that
    succeeded (``per-monitor-v2``, ``per-monitor``, ``system``,
    ``already-set``) or ``"unavailable"``. ``platform`` and ``windll`` exist
    for tests.
    """
    global _awareness_result
    if _awareness_result is not None:
        return _awareness_result
    if (platform or sys.platform) != "win32":
        return "skipped"
    try:
        if windll is None:
            windll = ctypes.windll  # type: ignore[attr-defined]
        _awareness_result = _declare(windll)
    except Exception as exc:  # noqa: BLE001 - never block start-up on this
        logger.info("Could not set DPI awareness: %s", exc)
        _awareness_result = "unavailable"
    logger.info("DPI awareness: %s", _awareness_result)
    return _awareness_result


def scale_factor(widget: Any) -> float:
    """Display scale relative to 96 dpi (1.0, 1.25, 1.5, ...); 1.0 off Windows."""
    if sys.platform != "win32":
        return 1.0
    try:
        factor = float(widget.winfo_fpixels("1i")) / _BASE_DPI
    except Exception:  # noqa: BLE001
        return 1.0
    return min(max(round(factor, 2), 1.0), 4.0)


def scaled(widget: Any, pixels: int) -> int:
    """``pixels`` (designed at 96 dpi) converted to the current display scale."""
    return int(round(pixels * scale_factor(widget)))


_process_factor = 1.0


def remember_scale(widget: Any) -> float:
    """Store the display scale for ``px``; call once when the main window exists.

    The process keeps the scale it started with (Tk does not follow a move to a monitor with
    another scale, WM_DPICHANGED), so one factor serves every widget built later.
    """
    global _process_factor
    _process_factor = scale_factor(widget)
    return _process_factor


def px(pixels: int) -> int:
    """``pixels`` (designed at 96 dpi) at the scale ``remember_scale`` stored (1.0 before)."""
    return int(round(pixels * _process_factor))


class _Rect(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", _Rect),
                ("rcWork", _Rect), ("dwFlags", ctypes.c_ulong)]


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


_MONITOR_DEFAULTTONEAREST = 2


def _monitor_work_area(monitor: int | None) -> tuple[int, int, int, int] | None:
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MonitorInfo)]
    info = _MonitorInfo()
    info.cbSize = ctypes.sizeof(_MonitorInfo)
    if not monitor or not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return None
    work = info.rcWork
    width, height = work.right - work.left, work.bottom - work.top
    return (work.left, work.top, width, height) if width > 0 and height > 0 else None


def _windows_work_area(widget: Any) -> tuple[int, int, int, int] | None:
    """Work area (without the taskbar) of the monitor that holds ``widget``'s window.

    A dialog that is not shown yet sits on the primary monitor, so it asks about the window
    that opened it: the dialog is meant for that monitor.
    """
    try:
        master = getattr(widget, "master", None)
        if master is not None and not widget.winfo_ismapped():
            widget = master.winfo_toplevel()
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        top = widget.winfo_toplevel()
        if top.state() == "iconic":
            # A minimised window sits at (-32000, -32000), nearest to whichever monitor is
            # leftmost; its restored place is still in geometry().
            size, _sep, pos = top.wm_geometry().partition("+")
            width, height = (int(n) for n in size.split("x"))
            left, top_y = (int(n) for n in pos.split("+"))
            user32.MonitorFromPoint.argtypes = [_Point, ctypes.c_ulong]
            user32.MonitorFromPoint.restype = ctypes.c_void_p
            monitor = user32.MonitorFromPoint(
                _Point(left + width // 2, top_y + height // 2), _MONITOR_DEFAULTTONEAREST,
            )
        else:
            hwnd = int(widget.winfo_id())
            user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            user32.MonitorFromWindow.restype = ctypes.c_void_p
            monitor = user32.MonitorFromWindow(ctypes.c_void_p(hwnd), _MONITOR_DEFAULTTONEAREST)
        return _monitor_work_area(monitor)
    except Exception:  # noqa: BLE001 - no window yet, a test stand-in, no user32
        return None


def work_area_at(x: int, y: int) -> tuple[int, int, int, int] | None:
    """Work area of the monitor nearest to the point; None off Windows, or when it cannot say."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        user32.MonitorFromPoint.argtypes = [_Point, ctypes.c_ulong]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        return _monitor_work_area(user32.MonitorFromPoint(_Point(x, y), _MONITOR_DEFAULTTONEAREST))
    except Exception:  # noqa: BLE001 - as _windows_work_area
        return None


def work_area(widget: Any) -> tuple[int, int, int, int, bool]:
    """``(x, y, width, height, exact)`` of the screen area a window of ``widget`` may use.

    On Windows this is the work area of the widget's monitor (the taskbar excluded) and
    ``exact`` is True; elsewhere, or when Windows cannot say, the whole screen at (0, 0)
    with ``exact`` False (macOS menu bar and Dock, Linux panels are not known).
    """
    if sys.platform == "win32":
        area = _windows_work_area(widget)
        if area is not None:
            return (*area, True)
    try:
        width, height = int(widget.winfo_screenwidth()), int(widget.winfo_screenheight())
    except Exception:  # noqa: BLE001
        width, height = 0, 0
    return 0, 0, width, height, False


# Room around a window inside the usable area, in pixels at 96 dpi: the title bar and the
# frame when the work area is known, plus the taskbar / menu bar / Dock when only the screen is.
_MARGIN_EXACT = (16, 48)
_MARGIN_SCREEN = (40, 90)
# macOS: Tk's screen height still holds the menu bar (28) and the Dock (about 84 when it is
# not hidden), and the title bar (28) comes on top of a window's height.
_MARGIN_SCREEN_MAC = (40, 140)
_MIN_SIZE = (320, 240)   # a fitted window never shrinks below this (if the request was larger)


def _is_mac() -> bool:
    return sys.platform == "darwin"


def fit_size(
    widget: Any, width: int, height: int, *, menu: int = 0,
    area: tuple[int, int, int, int, bool] | None = None,
) -> tuple[int, int]:
    """Pixel size ``width`` x ``height`` (already scaled) kept inside the usable area: ``area``, or
    the one of ``widget``'s monitor. ``menu`` is the height of the window's menu bar at 96 dpi, for
    which Tk makes the window taller; only used where the area is exact."""
    _x, _y, area_w, area_h, exact = area or work_area(widget)
    if area_w <= 0 or area_h <= 0:
        return width, height
    factor = scale_factor(widget)
    if exact:
        margin_w, margin_h = _MARGIN_EXACT
        margin_h += menu
    elif _is_mac():
        margin_w, margin_h = _MARGIN_SCREEN_MAC
    else:
        margin_w, margin_h = _MARGIN_SCREEN
    room_w = max(area_w - int(round(margin_w * factor)), 1)
    room_h = max(area_h - int(round(margin_h * factor)), 1)
    floor_w = min(width, int(round(_MIN_SIZE[0] * factor)))
    floor_h = min(height, int(round(_MIN_SIZE[1] * factor)))
    return max(min(width, room_w), floor_w), max(min(height, room_h), floor_h)


@lru_cache(maxsize=1)
def _xft_dpi() -> float:
    """The text resolution the desktop sets (Xft.dpi), read as the font library itself reads it; 0 without one."""
    try:
        x11 = ctypes.CDLL("libX11.so.6")
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XGetDefault.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        x11.XGetDefault.restype = ctypes.c_char_p
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        display = x11.XOpenDisplay(None)
        if not display:
            return 0.0
        try:
            return float(x11.XGetDefault(display, b"Xft", b"dpi") or 0)
        finally:
            x11.XCloseDisplay(display)
    except (OSError, AttributeError, ValueError):
        return 0.0


def _linux_text_factor(widget: Any) -> float:
    """How much larger than at 96 dpi Linux draws text of a point size.

    Ubuntu 22.04 at 200 % (X11 and XWayland) doubles the text and leaves pixel sizes alone, so a
    window needs that much more room for the same words. Where the desktop enlarges the finished
    picture instead, this stays 1.0; so do the few percent of a screen that reports 100 dpi.
    """
    if not sys.platform.startswith("linux"):
        return 1.0
    try:
        # With Xft.dpi set, Tk enlarges sizes in pixels as well, so measuring text shows nothing.
        factor = _xft_dpi() / 96
        if not factor:
            points, pixels = (int(widget.tk.call("font", "measure", ("sans", size), "m" * 20)) for size in (72, -96))
            factor = points / pixels
    except Exception:  # noqa: BLE001 - as scale_factor: never block a window on this
        return 1.0
    return min(round(factor, 2), 4.0) if factor >= 1.15 else 1.0


def text_px(widget: Any, pixels: int) -> int:
    """``pixels`` (designed at 96 dpi) for a width that holds text, also where Linux enlarges only the text."""
    return int(round(pixels * max(scale_factor(widget), _linux_text_factor(widget))))


def scaled_size(
    widget: Any, width: int, height: int, *, menu: int = 0,
    area: tuple[int, int, int, int, bool] | None = None,
) -> tuple[int, int]:
    """Window size designed at 96 dpi, scaled and kept inside the usable screen area.

    Clamped at every scale, 100 % included: a 1180x720 window does not fit a 1366x768 laptop
    once the taskbar and the title bar take their share. The margins scale with the display.
    """
    factor = max(scale_factor(widget), _linux_text_factor(widget))
    return fit_size(widget, int(round(width * factor)), int(round(height * factor)), menu=menu, area=area)


# Height of a Windows title bar at 96 dpi; geometry() places the frame, the size is the client's.
_TITLE_BAR = 32


def centred_position(
    parent: tuple[int, int, int, int] | None,
    size: tuple[int, int],
    area: tuple[int, int, int, int],
    title: int = 0,
) -> tuple[int, int]:
    """Top-left corner for a window of ``size`` over the middle of ``parent``, kept in ``area``.

    ``parent`` and ``area`` are ``(x, y, width, height)``; with no parent the window goes in the
    middle of ``area``. ``title`` is the title bar's height, which comes on top of ``size``.
    A window larger than ``area`` keeps its top-left corner in it, so the title bar stays
    reachable. Coordinates may be negative (a monitor left of or above the primary one).
    """
    width, height = size[0], size[1] + title
    area_x, area_y, area_w, area_h = area
    box_x, box_y, box_w, box_h = parent if parent is not None else area
    x = box_x + (box_w - width) // 2
    y = box_y + (box_h - height) // 2
    x = max(area_x, min(x, area_x + area_w - width))
    y = max(area_y, min(y, area_y + area_h - height))
    return x, y


def place_over(
    window: Any, master: Any, width: int | None = None, height: int | None = None,
) -> None:
    """Windows: show the new Toplevel ``window`` over the middle of ``master``'s window.

    Tk on Windows opens a Toplevel that was made transient() before it is shown at (0, 0),
    where a taskbar docked at the top of the screen covers its title bar. Call this once the
    window's content is built, or pass the size it was given. Without a size the window is
    hidden while Tk works out the size its content asks for, so it never flashes at (0, 0).
    The window is kept inside the work area of ``master``'s monitor. Elsewhere the window
    manager places new windows itself (macOS: ``app.mac_native.centre_over``).
    """
    if sys.platform != "win32":
        return
    import tkinter as tk

    from app import mac_native

    if mac_native.is_aqua(window):  # placed by mac_native.centre_over
        return
    hidden = False
    try:
        if width is None or height is None:
            if not window.winfo_ismapped() and window.state() == "normal":
                window.withdraw()
                hidden = True
            window.update_idletasks()
        size = (
            width if width is not None else max(window.winfo_width(), window.winfo_reqwidth()),
            height if height is not None else max(window.winfo_height(), window.winfo_reqheight()),
        )
        parent = None
        top = master.winfo_toplevel()
        if top.winfo_viewable() and top.state() != "iconic":
            parent = (top.winfo_rootx(), top.winfo_rooty(), top.winfo_width(), top.winfo_height())
        area_x, area_y, area_w, area_h, _exact = work_area(window)
        if area_w <= 0 or area_h <= 0:
            area_x, area_y = 0, 0
            area_w, area_h = window.winfo_screenwidth(), window.winfo_screenheight()
        x, y = centred_position(
            parent, size, (area_x, area_y, area_w, area_h),
            scaled(window, _TITLE_BAR),
        )
        # "+-800" is a left edge at -800; "-800" would mean 800 px from the right edge.
        window.geometry(f"+{x}+{y}")
    except tk.TclError:
        logger.debug("Window not placed over its parent", exc_info=True)
    finally:
        if hidden:
            try:
                window.deiconify()
            except tk.TclError:
                logger.debug("Window not shown again after placing it", exc_info=True)
