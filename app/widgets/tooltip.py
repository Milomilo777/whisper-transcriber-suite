"""Shared hover-tooltip helper + the small help sign that explains a control.

Every tab and dialog in the app builds its own ttk widgets; before this
module existed each place that wanted a hover explanation (only the R3
device badge did) re-implemented the same borderless-Toplevel popup from
scratch. This module is the single implementation everyone else should
use, so every section can get a small hover explanation without repeating
the popup plumbing.
"""
from __future__ import annotations

import sys
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any, Callable, Union
from app import rtl_layout
from app.i18n import with_mark
from app.dpi import px
from app.theme import fonts, tokens

TextOrGetter = Union[str, Callable[[], str]]

_WRAP = 340
# Standard tooltip grace period (Windows uses ~400-500 ms): sweeping the
# mouse across the UI shouldn't flash a popup at every widget it crosses.
_DELAY_MS = 450
# "question_arrow" is one of Tk's cross-platform standard cursor names
# (X11 cursor font, mapped by Tk on Windows/macOS too); guarded anyway
# since not every Tk build ships every named cursor.
_CURSOR = "question_arrow"


class _Tip:
    """The popup of one widget: shown on hover, or pinned by a click or a key (a help sign)."""

    def __init__(self, widget: tk.Widget, text: TextOrGetter, wraplength: int, delay_ms: int) -> None:
        self.widget = widget
        self.pinned = False
        self._text = text
        self._wraplength = wraplength
        self._delay_ms = delay_ms
        self._tip: tk.Toplevel | None = None
        self._after: str | None = None

    @property
    def shown(self) -> bool:
        return self._tip is not None

    def _resolve(self) -> str:
        try:
            return self._text() if callable(self._text) else self._text
        except Exception:  # noqa: BLE001
            return ""

    def _position(self, tip: tk.Toplevel) -> tuple[int, int]:
        widget = self.widget
        x = widget.winfo_rootx() + 12
        if rtl_layout.active():
            # Mirrored: hangs from the widget's right edge, growing leftwards.
            x = widget.winfo_rootx() + widget.winfo_width() - 12 - tip.winfo_reqwidth()
        y = widget.winfo_rooty() + widget.winfo_height() + 4
        # Keep the popup on-screen near the right/bottom edges — but only
        # when the widget itself is on the primary monitor:
        # winfo_screenwidth/height describe the primary display only, so
        # "clamping" a tooltip for a window sitting on a secondary monitor
        # would fling it onto the wrong screen.
        screen_w = widget.winfo_screenwidth()
        screen_h = widget.winfo_screenheight()
        if 0 <= widget.winfo_rootx() < screen_w and 0 <= widget.winfo_rooty() < screen_h:
            x = max(x, 0)
            if x + tip.winfo_reqwidth() > screen_w:
                x = max(screen_w - tip.winfo_reqwidth() - 4, 0)
            if y + tip.winfo_reqheight() > screen_h:
                # Flip above the widget rather than run off the bottom.
                y = max(widget.winfo_rooty() - tip.winfo_reqheight() - 4, 0)
        return x, y

    def show(self) -> None:
        self._after = None
        if self._tip is not None:
            return
        msg = self._resolve()
        if not msg:
            return
        try:
            tip = tk.Toplevel(self.widget)
            # Withdraw until sized + positioned, so it can't flash at the
            # window manager's default spot before wm_geometry lands.
            tip.wm_withdraw()
            tip.wm_overrideredirect(True)
            if sys.platform == "darwin":
                # Showing the popup must not take the focus: losing it closes a pinned text.
                # Adapted from CPython's IDLE (https://github.com/python/cpython,
                # Lib/idlelib/tooltip.py) — the "help noActivates" window style.
                try:
                    tip.tk.call("::tk::unsupported::MacWindowStyle", "style", str(tip), "help", "noActivates")
                except tk.TclError:
                    pass
            try:
                tip.wm_attributes("-topmost", True)
            except tk.TclError:
                pass
            bg, fg = tokens.tooltip_colours()
            tk.Label(
                tip, text=msg, justify="left",
                background=bg, foreground=fg,
                relief="solid", borderwidth=1, wraplength=px(self._wraplength),
                padx=6, pady=4,
            ).pack()
            rtl_layout.mirror_window(tip)  # right-justified text; the map hook then skips it
            tip.update_idletasks()
            x, y = self._position(tip)
            # Always a literal "+": Tk reads "+-500" as a left edge at -500
            # (a monitor left of the primary, where winfo_rootx() is
            # negative), while "-500" means 500 px from the right edge.
            tip.wm_geometry(f"+{x}+{y}")
            tip.wm_deiconify()
            self._tip = tip
        except Exception:  # noqa: BLE001
            self._tip = None

    def hide(self) -> None:
        self.pinned = False
        after_id, self._after = self._after, None
        if after_id is not None:
            try:
                self.widget.after_cancel(after_id)
            except tk.TclError:
                pass
        tip, self._tip = self._tip, None
        if tip is not None:
            try:
                tip.destroy()
            except Exception:  # noqa: BLE001
                pass

    def on_enter(self, _event: Any) -> None:
        if self._tip is not None or self._after is not None:
            return
        try:
            self._after = self.widget.after(self._delay_ms, self.show)
        except tk.TclError:
            self._after = None

    def on_leave(self, _event: Any) -> None:
        if not self.pinned:
            self.hide()


def bind_tooltip(
    widget: tk.Widget, text: TextOrGetter, *,
    wraplength: int = _WRAP, delay_ms: int = _DELAY_MS,
) -> None:
    """Show a classic yellow tooltip near *widget* on hover.

    *text* may be a plain string or a zero-arg callable returning the
    current text, for tooltips whose content changes at runtime (e.g. a
    status badge). *wraplength* is in pixels at 96 dpi; it grows with the
    display scale. The popup is a borderless Toplevel, shown after a
    short grace delay, destroyed on <Leave> or on any click so it never
    lingers.
    """
    _bind_tip(widget, text, wraplength, delay_ms)


def _bind_tip(widget: tk.Widget, text: TextOrGetter, wraplength: int, delay_ms: int,
              *, hide_on_press: bool = True) -> _Tip:
    tip = _Tip(widget, text, wraplength, delay_ms)
    widget.bind("<Enter>", tip.on_enter, add="+")
    widget.bind("<Leave>", tip.on_leave, add="+")
    if hide_on_press:
        widget.bind("<ButtonPress>", lambda _e: tip.hide(), add="+")
    widget.bind("<Destroy>", lambda _e: tip.hide(), add="+")
    return tip


# The one help text held open by a click or a key; opening another closes it.
_pinned: list[_Tip] = []
_WINDOW_BOUND = "_wts_help_dismiss_bound"
_FOLLOW_MS = 150


def _dismiss_pinned(event: Any = None) -> None:
    """Close the help text held open, unless the click is on its own sign (that toggles)."""
    for tip in list(_pinned):
        if event is not None and getattr(event, "widget", None) is tip.widget:
            continue
        _pinned.remove(tip)
        tip.hide()


def _pin(tip: _Tip) -> None:
    _dismiss_pinned()
    tip.show()
    if not tip.shown:
        return
    tip.pinned = True
    _pinned.append(tip)
    window = tip.widget.winfo_toplevel()
    if not getattr(window, _WINDOW_BOUND, False):
        setattr(window, _WINDOW_BOUND, True)
        window.bind("<ButtonPress>", _dismiss_pinned, add="+")
    icon = tip.widget
    place = (icon.winfo_rootx(), icon.winfo_rooty())

    def _follow() -> None:
        # The popup is a window of its own: close it when its sign moves away
        # (scrolled, window moved) or is hidden (another tab), or it would hang alone.
        if tip not in _pinned:
            return
        try:
            if icon.winfo_viewable() and (icon.winfo_rootx(), icon.winfo_rooty()) == place:
                icon.after(_FOLLOW_MS, _follow)
                return
        except tk.TclError:
            pass  # the window is closing
        _dismiss_pinned()

    icon.after(_FOLLOW_MS, _follow)


#: Smallest side of a help sign, in pixels at 100 % (WCAG 2.2, target size).
HELP_TARGET = 24


def _glyph_metrics(parent: tk.Misc, char: str) -> tuple[str, int]:
    family = parent.tk.call("font", "actual", "TkDefaultFont", "-family", "--", char)
    width = parent.tk.call("font", "measure", "TkDefaultFont", char)
    return str(family), int(width)


def readable_symbols(parent: tk.Misc, text: str) -> str:
    """Use simpler marks if Tk renders a symbol like the missing-glyph box."""
    if sys.platform.startswith("linux"):
        for mark, plain in (("ⓘ", "?"), ("⏮", "|◀"), ("⏸", "||"), ("⏪", "◀◀"), ("⏩", "▶▶")):
            if mark not in text:
                continue
            try:
                # U+0378 is unassigned. The default font need not contain the
                # requested mark if Tk has found it in a fallback family.
                if _glyph_metrics(parent, mark) != _glyph_metrics(parent, "\u0378"):
                    continue
            except (AttributeError, tk.TclError):
                continue
            text = text.replace(mark, plain)
    return text


def help_icon(parent: tk.Misc, text: TextOrGetter, *, wraplength: int = _WRAP) -> ttk.Label:
    """A small "ⓘ" sign that explains the control beside it.

    Hovering shows *text*; a click, or Enter / Space while the sign has the keyboard focus,
    keeps it open until the same again, Escape, a click elsewhere or moving on with Tab.
    Pack/grid the returned Label next to a control or a section's title.
    """
    # Minimal Linux desktops can lack a font with the circled information sign.
    mark = readable_symbols(parent, "ⓘ")
    icon = ttk.Label(parent, text=mark, foreground=tokens.themed(tokens.LINK), anchor="center",
                     takefocus=True, borderwidth=1, relief="flat")
    # Bumped size + bold (2026-08-15): at the default label font size the
    # icon was the same weight as surrounding body text and easy to miss
    # entirely in a dense settings dialog -- confirmed by a real-mouse
    # hover test where the popup worked perfectly once found, but the
    # glyph itself blended in. A fresh, unnamed Font clone (not a Tk
    # *named* font) avoids leaking a global font that a second, unrelated
    # Tk interpreter (e.g. a later test's own tk.Tk()) wouldn't have.
    try:
        base = tkfont.nametofont("TkDefaultFont")
        base_size = base.cget("size")
        icon_font = tkfont.Font(
            family=base.cget("family"),
            size=base_size + (3 if base_size >= 0 else -3),
            weight="bold",
        )
        side = px(HELP_TARGET)
        icon.configure(font=icon_font, padding=(
            max(0, side - icon_font.measure(mark) + 1) // 2, max(0, side - icon_font.metrics("linespace") + 1) // 2))
        # Keep the Font object alive for as long as the widget is; Tk
        # drops an unnamed font's backing resource once nothing
        # references the Python object anymore.
        icon._help_icon_font_ref = icon_font  # type: ignore[attr-defined]
    except tk.TclError:
        pass
    icon.help_text = text  # type: ignore[attr-defined]  # read by the search in Advanced settings
    try:
        icon.configure(cursor=_CURSOR)
    except tk.TclError:
        pass
    tip = _bind_tip(icon, text, wraplength, _DELAY_MS, hide_on_press=False)

    def _toggle(_event: Any) -> str:
        if tip.pinned:
            _dismiss_pinned()
        else:
            icon.focus_set()
            _pin(tip)
        return "break"  # not a click on whatever holds the sign

    def _escape(_event: Any) -> str | None:
        if not tip.shown:
            return None  # let the window handle the key as before
        _dismiss_pinned()
        tip.hide()
        return "break"

    def _focus_out(_event: Any) -> None:
        icon.configure(relief="flat")
        if tip.pinned:
            _dismiss_pinned()

    for sequence in ("<Button-1>", "<Return>", "<KP_Enter>", "<space>"):
        icon.bind(sequence, _toggle)
    icon.bind("<Escape>", _escape)
    # A ttk.Label draws no focus ring: its border does, in the space it always keeps.
    icon.bind("<FocusIn>", lambda _e: icon.configure(relief="solid"))
    icon.bind("<FocusOut>", _focus_out)
    return icon


def section_labelframe(
    parent: tk.Misc, title: str, help_text: TextOrGetter, *, wraplength: int = _WRAP,
    **kwargs: object,
) -> ttk.LabelFrame:
    """Build a ``ttk.LabelFrame`` whose title bar itself carries the hover
    help, via ``labelwidget=`` instead of the plain ``text=`` option.

    Tk renders a labelwidget in its own reserved spot, structurally
    separate from whatever grid/pack content the frame holds — so unlike
    a place()-based corner badge, there is no coordinate guessing and no
    way for it to ever overlap real content, regardless of what that
    section's first row looks like.
    """
    frame = ttk.LabelFrame(parent, **kwargs)  # type: ignore[arg-type]
    header = ttk.Frame(frame)
    ttk.Label(header, text=title).pack(side="left")
    help_icon(header, help_text, wraplength=wraplength).pack(side="left", padx=(4, 0))
    frame.configure(labelwidget=header)
    return frame


def collapsible_section(
    parent: tk.Misc, title: str, *, expanded: bool = False, muted: bool = True,
) -> tuple[ttk.Frame, ttk.Frame]:
    """A one-line clickable header ("▸ title") that shows/hides a body.

    Returns ``(outer, holder)``: lay ``outer`` out like any section and build
    the content with ``holder`` as its parent; ``holder`` is packed only while
    expanded. ``muted`` draws the header in the secondary grey so a rarely used,
    optional section stays out of the way (owner request for the Google
    Cloud / Gemini setup in Settings). The header takes the keyboard focus
    (underlined then) and toggles on Enter and Space as well as on a click.
    """
    outer = ttk.Frame(parent)
    header = ttk.Label(
        outer,
        foreground=tokens.themed(tokens.TEXT_MUTED) if muted else tokens.themed(tokens.LINK),
        cursor="hand2",
        takefocus=True,
    )
    fonts.link_font(header, "caption")
    header.pack(anchor="w")
    holder = ttk.Frame(outer)
    state = {"open": expanded}

    def _render() -> None:
        header.configure(text=with_mark("▾" if state["open"] else "▸", title))
        if state["open"]:
            holder.pack(fill="x", pady=(4, 0))
        else:
            holder.pack_forget()

    def _toggle(_event: object = None) -> None:
        state["open"] = not state["open"]
        _render()

    for sequence in ("<Button-1>", "<Return>", "<KP_Enter>", "<space>"):
        header.bind(sequence, _toggle)
    _render()
    outer.toggle = _toggle  # type: ignore[attr-defined]
    outer.is_open = lambda: state["open"]  # type: ignore[attr-defined]
    outer.muted = muted  # type: ignore[attr-defined]
    outer.header = header  # type: ignore[attr-defined]
    return outer, holder
