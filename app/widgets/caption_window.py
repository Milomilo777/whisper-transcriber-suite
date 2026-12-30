"""The caption window of the Live tab: the newest live lines, large, above every other window.

It holds no text of its own. ``read_lines`` hands it the lines of the Live tab, so both always show
the same words, and closing it cannot touch the session.

The window is override-redirect: Tk shows such a window without giving it the keyboard, on Windows
(no-activate), macOS and X11 alike. It takes the keyboard only when the person clicks it or
presses the tab's button a second time. The frame is therefore ours too: the body moves the
window, its edges resize it.

Lines are wrapped here instead of by Tk, because a direction mark reaches only to the end of a
drawn line: each wrapped piece of a right-to-left line needs its own.
"""
from __future__ import annotations

import ctypes
import logging
import re
import sys
import tkinter as tk
import tkinter.font as tkfont
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app import dpi, i18n, rtl_layout, rtl_shaping
from app.theme import bidi_display, script_fonts, tokens
from core.writers.base import is_rtl_text

logger = logging.getLogger(__name__)

GEOMETRY_KEY = "caption_window_geometry"
FONT_SIZE_KEY = "caption_window_font_size"

LINES = 3                # newest transcript lines shown
FONT_SIZES = (16, 20, 24, 28, 34, 40, 48, 58, 70)
DEFAULT_FONT_SIZE = 28
# Pixels at 96 dpi, like the sizes in FONT_SIZES.
_DEFAULT_WIDTH = 760
_MIN_WIDTH = 260
_PAD = 14
_BAR = 28                # strip above the text; A-, A+ and close appear in it
_EDGE = 8                # this close to the border a drag resizes
_BAR_SHOWN_MS = 4000     # the buttons show this long after opening, so they are found
_LEAVE_MS = 400

_GEOMETRY_RE = re.compile(r"(\d{1,5})x(\d{1,5})\+(-?\d{1,6})\+(-?\d{1,6})")
_NOT_AT_START = frozenset("、。，．,.!?！？：；:;）】」』》〉)]}”’…ー々ぁぃぅぇぉっゃゅょァィゥェォッャュョ")
_NOT_AT_END = frozenset("（【「『《〈([{“‘")
_CURSORS = {
    "n": "sb_v_double_arrow", "s": "sb_v_double_arrow",
    "e": "sb_h_double_arrow", "w": "sb_h_double_arrow",
    "nw": "top_left_corner", "se": "bottom_right_corner",
    "ne": "top_right_corner", "sw": "bottom_left_corner", "": "fleur",
}

Rect = tuple[int, int, int, int]  # x, y, width, height


# ------------------------------------------------------------------ text

def display_line(line: str, rtl: bool) -> str:
    """One drawn line with the base direction of the transcript line it belongs to."""
    if rtl_shaping.applies():
        return rtl_shaping.visual(line, base="R" if rtl else "L", logical_input=True)
    if rtl:
        return f"{i18n.RLE}{line}{i18n.PDF}"
    return bidi_display.ltr_base(line)


def _may_break(text: str, i: int) -> bool:
    """True when a line may end before ``text[i]``: after a space, or beside a Chinese or Japanese
    character unless that strands a punctuation mark."""
    prev, nxt = text[i - 1], text[i]
    if prev.isspace():
        return True
    if script_fonts.script_of(prev) not in ("han", "kana") and script_fonts.script_of(nxt) not in ("han", "kana"):
        return prev in _NOT_AT_START and script_fonts.script_of(text[i - 2:i - 1] or " ") in ("han", "kana")
    return nxt not in _NOT_AT_START and prev not in _NOT_AT_END and not nxt.isspace()


def wrap(text: str, fits: Callable[[str], bool]) -> list[str]:
    """``text`` cut into lines that ``fits`` accepts; a longer word is cut between characters."""
    lines: list[str] = []
    rest = " ".join(text.split())
    while rest:
        if len(rest) == 1 or fits(rest):
            lines.append(rest)
            break
        low, high = 1, len(rest)  # rest[:low] fits (or is one character), rest[:high] does not
        while high - low > 1:
            middle = (low + high) // 2
            if fits(rest[:middle].rstrip()):
                low = middle
            else:
                high = middle
        cut = next((i for i in range(low, 0, -1) if _may_break(rest, i)), 0)
        if not cut:
            cut = next((i for i in range(low, 0, -1) if script_fonts._cluster_boundary(rest, i)), low)
        lines.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return lines


# ----------------------------------------------------------- place on screen

@dataclass(frozen=True)
class Screen:
    """The monitor nearest to a point. ``dpi`` is relative to the scale Tk started with."""

    full: Rect
    work: Rect
    dpi: float = 1.0


def fit_into(rect: Rect, area: Rect) -> Rect:
    """``rect`` moved, and shrunk only when it must be, so that all of it lies in ``area``."""
    width, height = min(rect[2], area[2]), min(rect[3], area[3])
    x = min(max(rect[0], area[0]), area[0] + area[2] - width)
    y = min(max(rect[1], area[1]), area[1] + area[3] - height)
    return x, y, width, height


def parse_geometry(value: object) -> Rect | None:
    """A saved ``WxH+X+Y``, or None for anything else (an edited or damaged config file)."""
    match = _GEOMETRY_RE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        return None
    width, height, x, y = (int(part) for part in match.groups())
    return (x, y, width, height) if width and height else None


def parse_font_size(value: object) -> int:
    """The offered size nearest to a saved one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_FONT_SIZE
    return min(FONT_SIZES, key=lambda size: abs(size - value))


def _windows_screen(x: int, y: int) -> Screen | None:
    try:
        # Own library objects: ctypes.windll shares argtypes with the rest of the app.
        user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
        user32.MonitorFromPoint.argtypes = [dpi._Point, ctypes.c_ulong]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(dpi._MonitorInfo)]
        monitor = user32.MonitorFromPoint(dpi._Point(x, y), dpi._MONITOR_DEFAULTTONEAREST)
        info = dpi._MonitorInfo()
        info.cbSize = ctypes.sizeof(dpi._MonitorInfo)
        if not monitor or not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None
        full, work = ((r.left, r.top, r.right - r.left, r.bottom - r.top) for r in (info.rcMonitor, info.rcWork))
    except (AttributeError, OSError):
        logger.debug("Could not read the monitor", exc_info=True)
        return None
    ratio = 1.0
    try:
        shcore = ctypes.WinDLL("shcore")  # type: ignore[attr-defined]
        shcore.GetDpiForMonitor.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
        dpi_x, dpi_y = ctypes.c_uint(), ctypes.c_uint()
        if shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
            ratio = dpi_x.value / (user32.GetDpiForSystem() or 96)
    except (AttributeError, OSError):  # before Windows 10 1607: one scale for all monitors
        logger.debug("Could not read the monitor's scale", exc_info=True)
    return Screen(full, work, ratio)


def screen_at(widget: tk.Misc, x: int, y: int) -> Screen:
    """The monitor nearest to the point; off Windows, the whole desktop of all monitors."""
    if sys.platform == "win32":
        screen = _windows_screen(x, y)
        if screen is not None:
            return screen
    area = (widget.winfo_vrootx(), widget.winfo_vrooty(), widget.winfo_vrootwidth(), widget.winfo_vrootheight())
    return Screen(area, area)


# ---------------------------------------------------------------- the window

class CaptionWindow:
    """Shows the last lines ``read_lines`` returns, or ``read_hint`` while there are none."""

    def __init__(self, parent: tk.Misc, config: dict[str, Any], *,
                 read_lines: Callable[[], Sequence[str]], read_hint: Callable[[], str],
                 read_language: Callable[[], str | None], on_close: Callable[[], None],
                 read_draft: Callable[[], str] = lambda: "") -> None:
        self._config = config
        self._read_lines, self._read_hint, self._read_language = read_lines, read_hint, read_language
        self._on_close = on_close
        self._read_draft = read_draft
        self._fonts: dict[tuple[str, int], tkfont.Font] = {}
        self._redraw_id = self._bar_id = ""
        self._drag: tuple[str, int, int, Rect] | None = None
        self.escape_pending = False
        self.font_size = parse_font_size(config.get(FONT_SIZE_KEY))

        self.window = window = tk.Toplevel(parent, background=tokens.CAPTION_BG)
        window.withdraw()  # not seen, and not given the keyboard, before it is finished
        window.overrideredirect(True)
        if sys.platform == "darwin":
            try:
                # As IDLE's call tips do: without it the window takes the keyboard.
                window.tk.call("::tk::unsupported::MacWindowStyle", "style", str(window), "help", "noActivates")
            except tk.TclError:
                logger.debug("No help window style", exc_info=True)
        try:
            window.attributes("-topmost", True)
        except tk.TclError:
            logger.debug("The window manager has no always-on-top", exc_info=True)
        rtl_layout.keep_ltr(window)
        self.canvas = tk.Canvas(
            window, background=tokens.CAPTION_BG, highlightthickness=1,
            highlightbackground=tokens.CAPTION_BORDER, highlightcolor=tokens.CAPTION_BORDER, borderwidth=0,
        )
        self.canvas.pack(fill="both", expand=True)
        self.bar = tk.Frame(window, background=tokens.CAPTION_BG)
        self.buttons = [self._button("A−", lambda: self.change_font(-1)),
                        self._button("A+", lambda: self.change_font(1)),
                        self._button("✕", self.close)]

        self.scale = 1.0
        self._place(self._start_rect(parent))
        self.canvas.bind("<Configure>", lambda _e: self.refresh())
        self.canvas.bind("<Motion>", self._show_cursor)
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._move)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        window.bind("<Escape>", lambda _e: self.close())
        if sys.platform == "darwin":
            window.bind("<ButtonRelease-1>", lambda _e: self._give_back(), add="+")
        window.bind("<Enter>", lambda _e: self._show_bar())
        window.bind("<Leave>", lambda _e: self._hide_bar_after(_LEAVE_MS))
        window.bind("<FocusIn>", lambda _e: self._show_bar())
        window.bind("<FocusOut>", lambda _e: self._hide_bar_after(_LEAVE_MS))
        window.bind("<Destroy>", self._destroyed)
        window.protocol("WM_DELETE_WINDOW", self.close)
        self._show_bar()
        self._draw()
        window.deiconify()
        if sys.platform == "darwin":  # it forgets this while the window is hidden
            window.attributes("-topmost", True)
        self._hide_bar_after(_BAR_SHOWN_MS)

    # -- buttons

    def _button(self, text: str, command: Callable[[], object]) -> tk.Label:
        # A Label: a tk.Button ignores its colours on macOS and a ttk one follows the app's theme.
        button = tk.Label(
            self.bar, text=text, background=tokens.CAPTION_BG, foreground=tokens.CAPTION_FG, takefocus=1,
            highlightthickness=1, highlightbackground=tokens.CAPTION_BG, highlightcolor=tokens.CAPTION_FG,
            cursor="hand2",
        )

        def run(_event: object) -> str:
            command()
            return "break"

        def release(event: tk.Event[Any]) -> None:
            if 0 <= event.x < button.winfo_width() and 0 <= event.y < button.winfo_height():
                command()  # letting go elsewhere takes the press back, as with a real button

        button.bind("<ButtonRelease-1>", release)
        for sequence in ("<Return>", "<KP_Enter>", "<space>"):
            button.bind(sequence, run)
        button.bind("<Enter>", lambda _e: button.configure(background=tokens.CAPTION_BORDER))
        button.bind("<Leave>", lambda _e: button.configure(background=tokens.CAPTION_BG))
        button.pack(side="left", padx=1)
        return button

    def _cancel_bar_timer(self) -> None:
        if self._bar_id:
            self.window.after_cancel(self._bar_id)
            self._bar_id = ""

    def _show_bar(self) -> None:
        self._cancel_bar_timer()
        self.bar.place(relx=1.0, x=-self._px(_EDGE // 2), y=self._px(_EDGE // 2), anchor="ne")

    def _hide_bar_after(self, delay: int) -> None:
        self._cancel_bar_timer()
        self._bar_id = self.window.after(delay, self._hide_bar)

    def _hide_bar(self) -> None:
        self._bar_id = ""
        x, y = self.window.winfo_pointerxy()
        left, top, width, height = self.rect()
        hovered = left <= x < left + width and top <= y < top + height
        if not hovered and not self._has_focus():
            self.bar.place_forget()

    def _has_focus(self) -> bool:
        focus = str(self.window.tk.call("focus"))  # not focus_get(): it raises KeyError for a ttk popdown
        return focus == str(self.window) or focus.startswith(f"{self.window}.")

    def change_font(self, step: int) -> None:
        index = min(max(FONT_SIZES.index(self.font_size) + step, 0), len(FONT_SIZES) - 1)
        self.font_size = FONT_SIZES[index]
        self._config[FONT_SIZE_KEY] = self.font_size
        x, y, width, height = self.rect()
        needed = self._height_for(2)
        if height < needed:  # grow upwards: captions sit at the bottom of the screen
            self._place((x, y + height - needed, width, needed))
            self._remember()
        self.refresh()

    # -- place and size

    def _px(self, pixels: float) -> int:
        return int(round(pixels * self.scale))

    def rect(self) -> Rect:
        parsed = parse_geometry(self.window.geometry())
        return parsed if parsed is not None else (0, 0, 1, 1)

    def _screen(self, rect: Rect) -> Screen:
        return screen_at(self.window, rect[0] + rect[2] // 2, rect[1] + rect[3] // 2)

    def _use_scale_of(self, screen: Screen) -> None:
        """Tk keeps the scale it started with; this window follows the monitor it is on."""
        self.scale = dpi.scale_factor(self.window) * screen.dpi

    def _height_for(self, lines: int) -> int:
        return lines * self._font(self._base_family()).metrics("linespace") + self._px(_BAR + _PAD)

    def _start_rect(self, parent: tk.Misc) -> Rect:
        top = parent.winfo_toplevel()
        middle = top.winfo_rootx() + top.winfo_width() // 2
        saved = parse_geometry(self._config.get(GEOMETRY_KEY))
        if saved is not None:  # its size is saved at 96 dpi, its place in screen pixels
            x, y, width, height = saved
            screen = screen_at(self.window, x + width // 2, y + height // 2)
            self._use_scale_of(screen)
            return fit_into((x, y, max(self._px(width), self._px(_MIN_WIDTH)),
                             max(self._px(height), self._height_for(1))), screen.full)
        screen = screen_at(self.window, middle, top.winfo_rooty() + top.winfo_height() // 2)
        self._use_scale_of(screen)
        width, height = self._px(_DEFAULT_WIDTH), self._height_for(LINES)
        bottom = screen.work[1] + screen.work[3] - self._px(2 * _BAR)
        if sys.platform != "win32":  # the single monitors are unknown there: stay by the app
            bottom = top.winfo_rooty() + top.winfo_height()
        return fit_into((middle - width // 2, bottom - height, width, height), screen.work)

    def _place(self, rect: Rect) -> None:
        # A literal "+" before a negative number: "-5" alone counts from the right edge.
        self.window.geometry(f"{rect[2]}x{rect[3]}+{rect[0]}+{rect[1]}")
        self.window.update_idletasks()

    def _remember(self) -> None:
        x, y, width, height = self.rect()
        self._config[GEOMETRY_KEY] = f"{round(width / self.scale)}x{round(height / self.scale)}+{x}+{y}"

    def _stay_on_screen(self) -> None:
        """Back to a monitor that exists (one was unplugged while the window was open)."""
        rect = self.rect()
        x, y = rect[0] + rect[2] // 2, rect[1] + rect[3] // 2
        full = self._screen(rect).full
        if not (full[0] <= x < full[0] + full[2] and full[1] <= y < full[1] + full[3]):
            self._place(fit_into(rect, full))

    def _zone(self, event: tk.Event[Any]) -> str:
        edge = self._px(_EDGE)
        if sys.platform == "darwin":
            # Aqua can consume presses along the outer border. Leave a
            # reachable strip in Tk coordinates even at small UI scales.
            edge = max(edge, 14)
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        vertical = "n" if event.y < edge else "s" if event.y >= height - edge else ""
        return vertical + ("w" if event.x < edge else "e" if event.x >= width - edge else "")

    def _show_cursor(self, event: tk.Event[Any]) -> None:
        if self._drag is None:
            self.canvas.configure(cursor=_CURSORS[self._zone(event)])

    def _press(self, event: tk.Event[Any]) -> None:
        self._drag = (self._zone(event), event.x_root, event.y_root, self.rect())
        self.escape_pending = sys.platform == "darwin"
        if sys.platform != "darwin":
            self.canvas.focus_force()  # the person chose this window: Escape and Tab work now

    def _move(self, event: tk.Event[Any]) -> None:
        if self._drag is None:
            return
        zone, from_x, from_y, (x, y, width, height) = self._drag
        dx, dy = event.x_root - from_x, event.y_root - from_y
        if not zone:
            self._place((x + dx, y + dy, width, height))
            return
        new_width = width + (dx if "e" in zone else -dx if "w" in zone else 0)
        new_height = height + (dy if "s" in zone else -dy if "n" in zone else 0)
        new_width = max(new_width, self._px(_MIN_WIDTH))
        new_height = max(new_height, self._height_for(1))
        self._place((x + width - new_width if "w" in zone else x,
                     y + height - new_height if "n" in zone else y, new_width, new_height))

    def _release(self, event: tk.Event[Any] | None) -> None:
        if self._drag is None:
            return
        # A quick drag can end before Tk sends the last motion event.
        if event is not None:
            self._move(event)
        self._drag = None
        before = self.scale
        rect = self.rect()
        self._use_scale_of(self._screen(rect))
        if self.scale != before:  # dropped on a monitor with another scale
            ratio = self.scale / before
            self._place((rect[0], rect[1], round(rect[2] * ratio), round(rect[3] * ratio)))
            self.refresh()
        self._stay_on_screen()
        self._remember()

    # -- text

    def _base_family(self) -> str:
        installed = script_fonts.installed_families(self.window)
        ui = tokens.FONT_FAMILIES_WINDOWS["ui"]
        if sys.platform == "win32" and ui in installed:
            return ui
        return str(tkfont.nametofont("TkDefaultFont", root=self.window).actual("family"))

    def _font(self, family: str, size: float | None = None) -> tkfont.Font:
        key = (family, -max(self._px(self.font_size if size is None else size), 1))  # negative: pixels
        if key not in self._fonts:
            self._fonts[key] = tkfont.Font(root=self.window, family=family, size=key[1])
        return self._fonts[key]

    def refresh(self) -> None:
        """Draw again soon; many lines at once cost one drawing."""
        if not self._redraw_id:
            self._redraw_id = self.window.after_idle(self._draw)

    def _draw(self) -> None:
        self._redraw_id = ""
        self._stay_on_screen()
        base = self._base_family()
        for button in self.buttons:
            button.configure(font=self._font(base, 14), padx=self._px(6))
        installed = script_fonts.installed_families(self.window)
        lines = [part for line in list(self._read_lines())[-LINES:] for part in line.splitlines() if part.strip()]
        colour, size = tokens.CAPTION_FG, float(self.font_size)
        draft = self._read_draft()
        if not lines and not draft:
            lines, colour = [i18n.plain(self._read_hint())], tokens.CAPTION_HINT
            size = max(self.font_size * 0.6, FONT_SIZES[0])
        _x, _y, width, height = self.rect()
        pad = self._px(_PAD)
        room = width - 2 * pad
        self.canvas.delete("all")
        bottom, top = height - pad // 2, self._px(_BAR)
        if draft:
            # One row at most. In a very short window the final takes precedence.
            font = self._font(script_fonts.family_for(draft, self._read_language(), installed=installed)
                              or base, max(size * .7, FONT_SIZES[0]))
            label = i18n.plain(i18n._("Draft"))
            available = room - font.measure(label) - pad
            height_needed = font.metrics("linespace")
            if lines:
                family = script_fonts.family_for(lines[-1], self._read_language(), installed=installed)
                height_needed += self._font(family or base, size).metrics("linespace")
            if available > pad and bottom - top >= height_needed:
                rtl = is_rtl_text(draft)
                pieces = wrap(draft, lambda s: font.measure(display_line(s, rtl)) <= available)
                if pieces:
                    self.canvas.create_text(pad, bottom, anchor="sw", text=label,
                                            font=font, fill=tokens.CAPTION_HINT)
                    self.canvas.create_text(width - pad if rtl else width - pad - available, bottom,
                                            anchor="se" if rtl else "sw", text=display_line(pieces[0], rtl),
                                            font=font, fill=tokens.CAPTION_HINT)
                    bottom -= font.metrics("linespace")
        for line in reversed(lines):
            rtl = is_rtl_text(line)
            font = self._font(script_fonts.family_for(line, self._read_language(), installed=installed) or base, size)

            def fits(piece: str) -> bool:
                # Tk draws a longer string in several runs, and a direction mark ends with its run.
                if sum(map(script_fonts._tk_bytes, piece)) > script_fonts.ROW_BYTES - 6:
                    return False
                return font.measure(display_line(piece, rtl)) <= room

            line_height = font.metrics("linespace")
            for piece in reversed(wrap(line, fits)):
                if bottom - line_height < top and self.canvas.find_all():
                    return  # only whole lines, and always the newest one
                self.canvas.create_text(
                    width - pad if rtl else pad, bottom, anchor="se" if rtl else "sw",
                    text=display_line(piece, rtl), font=font, fill=colour,
                )
                bottom -= line_height
        if sys.platform not in ("win32", "darwin"):
            self.window.lift()  # X11 has no always-on-top for a window without a manager

    # -- open and close

    def bring_forward(self) -> None:
        """The button was pressed again: show where the window is and let the keyboard reach it."""
        self._stay_on_screen()
        self.window.lift()
        self.canvas.focus_force()
        self._show_bar()

    def _give_back(self) -> None:
        """Tk on a Mac sends every later click to a frameless window that was clicked, until another
        has the focus. In front of another program nothing is done: the click that comes back does it."""
        master = self.window.master
        try:  # asked now: close() takes the window that has the focus away
            ours = master.focus_displayof() is not None
        except KeyError:  # a window of Tk itself, such as an open list
            ours = True
        if ours:
            master.after(1, lambda: (master.focus_lastfor() or master).focus_force())

    def close(self) -> None:
        if sys.platform == "darwin":
            self._give_back()
        self.window.destroy()

    def _destroyed(self, event: tk.Event[Any]) -> None:
        if event.widget is not self.window:
            return
        for timer in (self._redraw_id, self._bar_id):
            if timer:
                self.window.after_cancel(timer)
        self._redraw_id = self._bar_id = ""
        self._on_close()
