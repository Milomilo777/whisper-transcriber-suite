"""The quiet update bars and the new-version bar's two small windows.

The bars sit between the menu and the tabs. They never take focus, never grab
input and never open a window by themselves: the user reads them when they like.

* ``UpdateBar``: a new app version (What's new / Download / Later / Skip this
  version). The rules for when it may appear live in ``core.updates`` (pure,
  tested without Tk); the app glue is ``App._on_update_result`` and the
  ``App._update_*`` handlers.
* ``DownloaderUpdateBar``: the video downloader (yt-dlp) may be out of date
  (Update it / Not now). The update itself is ``core.yt_dlp_update``; the app
  glue is ``App.offer_yt_dlp_update`` and the ``App._yt_dlp_*`` handlers.
* ``StarBar``: the gentle GitHub star invitation (Open GitHub page / Not now /
  Don't ask again). The rules are ``core.star_invite``; the app glue is the
  ``App._star_*`` methods.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, Literal

from app.dpi import place_over, px
from app import rtl_layout
from app.i18n import N_, _, translate
from app.theme import fonts
from app.widgets.wrap_row import WrapRow, flow_rows

_WRAP_MIN = 220
_WINDOW_WRAP = 460


class _QuietBar(ttk.Frame):
    """A one-line notice with buttons on the right, packed in and out above
    the tabs. Subclasses fill ``self._button_row``."""

    #: "bottom": under the tabs, for a bar that comes and goes while the person clicks tabs.
    _SIDE: Literal["top", "bottom"] = "top"

    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master, padding=(10, 6, 10, 0))
        self.text_var = tk.StringVar(master=self, value="")
        row = ttk.Frame(self)
        row.pack(fill="x")
        self.label = ttk.Label(row, textvariable=self.text_var, anchor="w", justify="left")
        self.label.pack(side="left", fill="x", expand=True)
        self._button_row = ttk.Frame(row)
        self._button_row.pack(side="right")
        edge = ttk.Separator(self, orient="horizontal")
        if self._SIDE == "top":
            edge.pack(fill="x", pady=(6, 0))
        else:
            edge.pack(fill="x", pady=(0, 6), before=row)
        self.bind("<Configure>", self._rewrap, add="+")

    def _rewrap(self, event: "tk.Event[tk.Misc]") -> None:
        room = int(event.width) - self._button_row.winfo_reqwidth() - 40
        self.label.configure(wraplength=rtl_layout.wrap_width(max(_WRAP_MIN, room)))

    @property
    def visible(self) -> bool:
        return bool(self.winfo_manager())

    def show(self, text: str, *, before: tk.Misc) -> None:
        """Show ``text`` above ``before`` (the tabs; under them with ``_SIDE``). Never moves the focus."""
        self.text_var.set(text)
        if not self.visible:
            self.pack(side=self._SIDE, fill="x", before=before)

    def hide(self) -> None:
        if self.visible:
            self.pack_forget()


class _UpdateActions(WrapRow):
    """Keep the four update actions within the shared grid's width."""

    def reflow(self, available: int | None = None) -> None:
        if available is None:
            available = self.winfo_width()
        widths = [cell.winfo_reqwidth() for cell in self._cells]
        lines = flow_rows(widths, self._gap, available)
        # Only two pairs can inflate each other's columns. A single action
        # spans the whole grid, so splitting the second pair removes the conflict.
        if lines == [[0, 1], [2, 3]]:
            a, b, c, d = widths
            if max(a, c) + self._gap + max(b, d) > available:
                lines = [[0, 1], [2], [3]]
        if lines != self._lines:
            self._lines = lines
            self._apply()


class UpdateBar(_QuietBar):
    """A version notice with four actions that can move below the label."""

    #: (key, English label); the label is translated where the button is made.
    BUTTONS = (
        ("whats_new", N_("What's new")),
        ("download", N_("Download")),
        ("later", N_("Later")),
        ("skip", N_("Skip this version")),
    )

    def __init__(
        self,
        master: tk.Misc,
        *,
        on_whats_new: Callable[[], None],
        on_download: Callable[[], None],
        on_later: Callable[[], None],
        on_skip: Callable[[], None],
    ) -> None:
        super().__init__(master)
        commands = {
            "whats_new": on_whats_new,
            "download": on_download,
            "later": on_later,
            "skip": on_skip,
        }
        self._summary = ""
        self._headline = ""
        self.buttons: dict[str, ttk.Button] = {}
        actions = _UpdateActions(self._button_row, gap=6)
        actions.grid(row=0, column=0, sticky="ew")
        for key, text in self.BUTTONS:
            button = ttk.Button(actions, text=translate(text), command=commands[key])
            actions.add(button)
            self.buttons[key] = button

    def show(self, text: str, *, before: tk.Misc, headline: str = "") -> None:
        self._summary = text
        self._headline = headline
        super().show(text, before=before)
        # A visible bar can refresh without another Configure event.
        if self.winfo_width() > 1:
            self._fit_notice(self.winfo_width())

    def _rewrap(self, event: "tk.Event[tk.Misc]") -> None:
        self._fit_notice(int(event.width))

    def _fit_notice(self, width: int) -> None:
        # Reserve the full action row first. On narrow windows let it wrap
        # independently below the text, keeping the same keyboard order.
        available = max(1, width - 40)
        buttons = sum(b.winfo_reqwidth() for b in self.buttons.values()) + 6 * (len(self.buttons) - 1)
        self._button_row.columnconfigure(0, minsize=min(buttons, available))
        stacked = available - buttons < _WRAP_MIN
        side = "top" if stacked else "left"
        self.label.pack_configure(**rtl_layout.pack_kw(self.label, side=side))
        room = available if stacked else available - buttons
        self.label.configure(wraplength=rtl_layout.wrap_width(room))
        text = self._summary
        if self._headline and not stacked:
            full = f"{text} · {self._headline}"
            font = self.label.cget("font") or ttk.Style(self).lookup("TLabel", "font") or "TkDefaultFont"
            if int(self.tk.call("font", "measure", font, full)) <= room:
                text = full
        if self.text_var.get() != text:
            self.text_var.set(text)


class DownloaderUpdateBar(_QuietBar):
    """"The video downloader may be out of date": Update it / Not now.

    One bar for the whole round trip: the offer, "Updating…" (both buttons
    off), then the result with the dismiss button reading "Close" (and
    "Update it" back only when another try makes sense).
    """

    def __init__(
        self,
        master: tk.Misc,
        *,
        on_update: Callable[[], None],
        on_dismiss: Callable[[], None],
    ) -> None:
        super().__init__(master)
        self.update_button = ttk.Button(self._button_row, text=_("Update it"), command=on_update)
        self.update_button.pack(side="left", padx=(6, 0))
        self.dismiss_button = ttk.Button(self._button_row, text=_("Not now"),
                                         command=on_dismiss)
        self.dismiss_button.pack(side="left", padx=(6, 0))

    def _set_buttons(self, *, update: str, dismiss: str, dismiss_enabled: bool = True) -> None:
        """``update``: "enabled", "disabled" or "hidden"."""
        if update == "hidden":
            self.update_button.pack_forget()
        else:
            if not self.update_button.winfo_manager():
                self.update_button.pack(**rtl_layout.pack_kw(
                    self.update_button, side="left", padx=(6, 0), before=self.dismiss_button))
            self.update_button.state(["!disabled"] if update == "enabled" else ["disabled"])
        self.dismiss_button.configure(text=dismiss)
        self.dismiss_button.state(["!disabled"] if dismiss_enabled else ["disabled"])

    def show_offer(self, text: str, *, before: tk.Misc) -> None:
        self._set_buttons(update="enabled", dismiss=_("Not now"))
        self.show(text, before=before)

    def show_progress(self, text: str, *, before: tk.Misc) -> None:
        self._set_buttons(update="disabled", dismiss=_("Not now"), dismiss_enabled=False)
        self.show(text, before=before)

    def show_result(self, text: str, *, before: tk.Misc, can_retry: bool) -> None:
        self._set_buttons(update="enabled" if can_retry else "hidden", dismiss=_("Close"))
        self.show(text, before=before)


class StarBar(_QuietBar):
    """The gentle star invitation: Open GitHub page / Not now / Don't ask again.

    The rules for when it may appear live in ``core.star_invite``; the app glue
    is ``App._star_*``.
    """

    #: (key, English label); the label is translated where the button is made.
    BUTTONS = (
        ("open", N_("Open GitHub page")),
        ("not_now", N_("Not now")),
        ("never", N_("Don't ask again")),
    )

    def __init__(
        self,
        master: tk.Misc,
        *,
        on_open: Callable[[], None],
        on_not_now: Callable[[], None],
        on_never: Callable[[], None],
    ) -> None:
        super().__init__(master)
        commands = {"open": on_open, "not_now": on_not_now, "never": on_never}
        self.buttons: dict[str, ttk.Button] = {}
        for key, text in self.BUTTONS:
            button = ttk.Button(self._button_row, text=translate(text), command=commands[key])
            button.pack(side="left", padx=(6, 0))
            self.buttons[key] = button


def _window(parent: tk.Misc, title: str) -> tuple[tk.Toplevel, ttk.Frame]:
    top = tk.Toplevel(parent)
    top.title(title)
    if isinstance(parent, (tk.Tk, tk.Toplevel)):
        top.transient(parent)
    top.resizable(False, False)
    frame = ttk.Frame(top, padding=14)
    frame.pack(fill="both", expand=True)
    top.bind("<Escape>", lambda _e: top.destroy())
    return top, frame


def show_whats_new(
    parent: tk.Misc,
    *,
    version: str,
    headline: str,
    highlights: tuple[str, ...],
    on_full_notes: Callable[[], object],
) -> tk.Toplevel:
    """A small, non-modal window with the release's headline and highlights."""
    top, frame = _window(parent, _("What's new in {version}", version=version))
    if headline:
        ttk.Label(
            frame, text=headline, wraplength=px(_WINDOW_WRAP), justify="left",
            font=fonts.font(frame, "strong"),
        ).pack(anchor="w")
    for line in highlights:
        ttk.Label(
            frame, text="• " + line, wraplength=px(_WINDOW_WRAP), justify="left",
        ).pack(anchor="w", pady=(8, 0))
    if not headline and not highlights:
        ttk.Label(
            frame, text=_("This release has no short summary. The full notes have the details."),
            wraplength=px(_WINDOW_WRAP), justify="left",
        ).pack(anchor="w")
    buttons = ttk.Frame(frame)
    buttons.pack(fill="x", pady=(14, 0))
    ttk.Button(buttons, text=_("Full release notes"), command=on_full_notes).pack(side="left")
    ttk.Button(buttons, text=_("Close"), command=top.destroy).pack(side="right")
    place_over(top, parent)
    return top


def show_update_command(parent: tk.Misc, *, version: str, command: str) -> tk.Toplevel:
    """A small window with the command that updates a source checkout."""
    top, frame = _window(parent, _("Update to {version}", version=version))
    ttk.Label(
        frame,
        text=_(
            "Version {version} is available. This copy runs from the source code; "
            "to update it, close the app and run this command in a terminal:",
            version=version,
        ),
        wraplength=px(_WINDOW_WRAP), justify="left",
    ).pack(anchor="w")
    # The text is inserted, not bound to a StringVar: a variable owned only by
    # this function is garbage-collected on return and the field goes blank.
    entry = ttk.Entry(frame, width=64)
    entry.insert(0, command)
    entry.configure(state="readonly")
    entry.pack(fill="x", pady=(8, 0))
    status = tk.StringVar(master=top, value="")

    def _copy() -> None:
        top.clipboard_clear()
        top.clipboard_append(command)
        status.set(_("Copied."))

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x", pady=(10, 0))
    ttk.Button(buttons, text=_("Copy"), command=_copy).pack(side="left")
    ttk.Label(buttons, textvariable=status).pack(side="left", padx=(8, 0))
    ttk.Button(buttons, text=_("Close"), command=top.destroy).pack(side="right")
    place_over(top, parent)
    return top


class DiagnosticBar(_QuietBar):
    """The offer to send technical details of a failure: Show details / Send / Not now / Don't ask again.

    The rules for when it may appear live in ``app.services.diagnostic_offer``; what is sent is built by
    ``core.diagnostic`` and ``core.problem_report``. Nothing is sent before the person presses Send.
    """

    BUTTONS = (
        ("details", N_("Show details")),
        ("send", N_("Send")),
        ("not_now", N_("Not now")),
        ("never", N_("Don't ask again")),
    )

    def __init__(self, master: tk.Misc, *, commands: dict[str, Callable[[], None]]) -> None:
        super().__init__(master)
        self.buttons: dict[str, ttk.Button] = {}
        for key, text in self.BUTTONS:
            button = ttk.Button(self._button_row, text=translate(text), command=commands[key])
            button.pack(side="left", padx=(6, 0))
            self.buttons[key] = button


class FirstFileBar(_QuietBar):
    """One-time first-file guidance bar after Quick start.

    Starts with a "Transcribe your first file" action; once the user's first
    real job finishes, switches to an "Open result" action. It follows the open tab, so above
    the tabs it moved them down just as the next click came and that click hit another tab.
    """

    _SIDE = "bottom"

    def __init__(
        self,
        master: tk.Misc,
        *,
        on_pick: Callable[[], None],
        on_open_result: Callable[[], None],
        on_dismiss: Callable[[], None],
    ) -> None:
        super().__init__(master)
        self._on_pick = on_pick
        self._on_open_result = on_open_result
        self.action_button = ttk.Button(
            self._button_row,
            text=_("Transcribe your first file"),
            command=on_pick,
            style="Accent.TButton",
        )
        self.action_button.pack(side="left", padx=(6, 0))
        self.dismiss_button = ttk.Button(
            self._button_row,
            text=_("Dismiss"),
            command=on_dismiss,
        )
        self.dismiss_button.pack(side="left", padx=(6, 0))

    def show_pick(self, text: str, *, before: tk.Misc) -> None:
        self.action_button.configure(text=_("Transcribe your first file"), command=self._on_pick)
        self.dismiss_button.configure(text=_("Dismiss"))
        self.show(text, before=before)

    def show_result(self, text: str, *, before: tk.Misc) -> None:
        self.action_button.configure(text=_("Open result"), command=self._on_open_result)
        self.dismiss_button.configure(text=_("Close"))
        self.show(text, before=before)
