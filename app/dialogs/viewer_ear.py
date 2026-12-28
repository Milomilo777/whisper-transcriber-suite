"""Keyboard correction in the viewer's transcript pane."""
from __future__ import annotations

import sys
from time import monotonic
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

from app import rtl_layout, shortcuts
from app.dialogs.media_audio import pause_transcript_audio, playback_requested
from app.i18n import _
from app.theme import script_fonts
from app.widgets.notice import notify
from app.widgets.platform import bind_context_menu
from app.widgets.reading_text import EditView, select_all
from app.widgets.tooltip import bind_tooltip


def composing(box: tk.Text) -> bool:
    """Tk normally consumes IME Return. Check Windows composition buffers as well."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    imm = ctypes.WinDLL("imm32")
    imm.ImmGetContext.argtypes = [wintypes.HWND]
    imm.ImmGetContext.restype = wintypes.HANDLE
    imm.ImmReleaseContext.argtypes = [wintypes.HWND, wintypes.HANDLE]
    imm.ImmGetCompositionStringW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
    ]
    hwnd = box.winfo_id()
    context = imm.ImmGetContext(hwnd)
    if not context:
        return False
    try:
        return imm.ImmGetCompositionStringW(context, 8, None, 0) > 0  # GCS_COMPSTR
    finally:
        imm.ImmReleaseContext(hwnd, context)


def bounds(lines: list[dict[str, Any]], index: int) -> tuple[float, float] | None:
    from app.dialogs.transcript_viewer import _cue_seek_seconds, _seg_float

    start = _cue_seek_seconds(lines[index])
    end = _seg_float(lines[index], "end")
    if start is None or end <= start:
        return None
    following = _cue_seek_seconds(lines[index + 1]) if index + 1 < len(lines) else None
    limit = end + .15
    if following is not None and following >= end:
        limit = min(limit, following + .05)
    return max(0, start - .15), limit


class Ear(ttk.Frame):
    generation = 0
    observed = False
    timer: str | None = None
    committing = False
    asking = False
    preedit = False

    def __init__(self, viewer: Any, index: int, typing: str | None = None):
        super().__init__(viewer.tree.master)
        self.viewer = v = viewer
        v._ear = self
        v._cue_drafts.add(self)
        v._show_cue_list()
        v._line_text.grid_remove()
        v._line_panel.grid_remove()
        self.grid(row=7, column=0, columnspan=2, sticky="ew")
        buttons = ttk.Frame(self)
        buttons.pack(fill="x")
        next_key = "Return" if sys.platform == "darwin" else "Enter"
        pause_key = "Command-Return" if sys.platform == "darwin" else "Ctrl+Space"
        for name, command, help_text in (
            (_("Close"), self.close, "Esc"),
            (_("Next"), lambda: self.step(1), next_key),
            (_("Back"), lambda: self.step(-1), "Shift+" + next_key),
            (_("Pause"), self.toggle, pause_key),
            (_("Play again"), self.replay, "Tab"),
        ):
            button = ttk.Button(buttons, text=name, width=-1, command=command)
            button.pack(side="right", padx=2)
            bind_tooltip(button, help_text)
        self.repeat = tk.BooleanVar(self, False)
        ttk.Checkbutton(self, text=_("Repeat this line"), variable=self.repeat,
                        command=lambda: self.box.focus_set()).pack(anchor="w")
        self.box = box = tk.Text(self, height=3, width=1, wrap="word", undo=True)
        script_fonts.use_text_font(box)
        box.pack(fill="x")
        self.view = EditView(box)
        menu = tk.Menu(box, tearoff=False)
        for label, action in ((_("Cut"), "<<Cut>>"), (_("Copy"), "<<Copy>>"), (_("Paste"), "<<Paste>>")):
            menu.add_command(label=label, command=lambda a=action: box.event_generate(a))
        menu.add_command(label=_("Select all"), command=lambda: select_all(box))
        menu.add_separator()
        mac = sys.platform == "darwin"
        for key, delta, label in (("j", -5, _("Back 5 seconds")), ("l", 5, _("Forward 5 seconds"))):
            # Caps Lock changes the keysym even with Alt held. skip rejects Shift and AltGr.
            for letter in (key, key.upper()):
                sequence = f"<Command-Option-{letter}>" if mac else f"<Alt-{letter}>"
                if not any(box.tk.call("bind", tag, sequence) for tag in box.bindtags()):
                    box.bind(sequence, lambda e, d=delta: self.skip(d, e))
            menu.add_command(label=label, accelerator=("⌘⌥" if mac else "Alt+") + key.upper(),
                             command=lambda d=delta: self.skip(d))
        if sys.platform == "win32":
            box.bind("<Alt-KeyPress>", self.skip_by_place, add="+")

        def popup(event: tk.Event) -> str:
            box.focus_set()
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
            return "break"

        bind_context_menu(box, popup)
        footer = ttk.Frame(self)
        footer.pack(fill="x")
        self.counter = ttk.Label(footer)
        self.counter.pack(side="right")
        ttk.Label(footer, text=_("{key}: next · Tab: replay · Esc: close", key=next_key)).pack(side="left")
        box.bind("<<StartComposition>>", lambda e: setattr(self, "preedit", True))
        box.bind("<<EndComposition>>", lambda e: setattr(self, "preedit", False))
        box.bind("<Return>", lambda e: self.enter(e, 1))
        box.bind("<Shift-Return>", lambda e: self.enter(e, -1))
        box.bind("<Tab>", lambda e: self.replay())
        box.bind("<Escape>", lambda e: self.close())
        box.bind("<Command-Return>" if sys.platform == "darwin" else "<Control-space>",
                 lambda e: self.toggle())
        for key, operation in (("z", box.edit_undo), ("y", box.edit_redo)):
            shortcuts.bind_shortcut(box, key, lambda op=operation: self.undo_typing(op))
        if rtl_layout.mirrored(self.master):
            rtl_layout.mirror_tree(self)
        self.show(index, typing)

    @staticmethod
    def undo_typing(operation: Any) -> str:
        try:
            operation()
        except tk.TclError:
            pass
        return "break"

    def enter(self, event: tk.Event, delta: int) -> str:
        if self.preedit or event.char not in ("", "\r", "\n") or composing(self.box):
            return "break"
        return self.step(delta)

    def show(self, index: int, typing: str | None = None, *, follow: bool = False) -> None:
        from app.dialogs.transcript_viewer import _seg_text

        v = self.viewer
        self.index = index
        self.anchor = v.segments[index]
        self.original = _seg_text(self.anchor, subtitle=True)
        self.box.delete("1.0", "end")
        self.box.insert("1.0", self.original if typing is None else typing)
        self.box.edit_reset()
        self.counter.configure(text=f"{index + 1} / {len(v.segments)}")
        if follow:
            return  # A single click only moves the playhead. Leave keyboard focus in the list.
        self.box.focus_set()
        item = str(index)
        if v.tree.exists(item):
            v._reselected = item
            v.tree.focus(item)
            v.tree.selection_set(item)
            v.tree.see(item)
        if typing is None:
            self.replay()

    def refresh_row(self) -> None:
        """Only a text replacement, with no search filter. Times, speaker and mark stay put."""
        from app.dialogs.transcript_viewer import _cue_row_text, _seg_text

        v, index = self.viewer, self.index
        item = str(index)
        tags = v._tags_for(index)
        if index in v._flagged_indices:
            v._flagged_indices.remove(index)
        if any(t in tags for t in ("suspect", "ts_warn", "conf_low", "conf_med")):
            from bisect import insort
            insort(v._flagged_indices, index)
        if v._active_segment_idx == index:
            tags = ("active",) + tags
        v.tree.item(item, tags=tags)
        v.tree.set(item, "text", _cue_row_text(_seg_text(v.segments[index])))
        v._align_columns(text_only=True)
        v._cut_rows.discard(index)
        v._cut_visible_rows()
        v._flag_item = ""
        v._hover_y = None
        v._next_flag_btn.state(["!disabled" if v._flagged_indices else "disabled"])
        v._refresh_caption()
        if len(v.segments) >= 1000 and not v._qc_tree.winfo_ismapped():
            # Rebuild before the panel or a cue suggestion is next used.
            v._qc_pending = True
        else:
            v._refresh_quality()
        v._show_line_text(item)

    def changed(self) -> None:
        if self.committing:
            return
        lines = self.viewer.segments
        for index, cue in enumerate(lines):
            if cue is self.anchor:
                self.index = index
                self.counter.configure(text=f"{index + 1} / {len(lines)}")
                return
        self.stop()
        if not self.has_changes():
            if lines:
                self.show(min(self.index, len(lines)-1))
            else:
                self.close()

    def current(self) -> bool:
        lines = self.viewer.segments
        return self.index < len(lines) and lines[self.index] is self.anchor

    def has_changes(self) -> bool:
        return self.box.get("1.0", "end-1c") != self.original

    def draft(self) -> tuple[int, str] | None:
        if self.has_changes() and self.current():
            return self.index, self.box.get("1.0", "end-1c")
        return None

    def commit(self) -> bool:
        v = self.viewer
        if not self.current():
            notify(v, _("This line changed. Copy your correction before closing."), "warning")
            return False
        text = self.box.get("1.0", "end-1c")
        if not text.strip() and self.has_changes():
            notify(v, _("Enter some text first."), "warning")
            return False
        self.committing = True
        try:
            if not v._commit_cue_text(self.index, text):
                return False
        finally:
            self.committing = False
        self.original = text
        self.anchor = v.segments[self.index]
        return True

    def resolve(self) -> bool:
        """Keep, drop or cancel before another editor or line takes this one's place."""
        if self.asking:
            return False
        if not self.has_changes():
            return True
        self.asking = True
        try:
            answer = messagebox.askyesnocancel(
                _("Correct by ear"),
                _("Keep your correction to line {n}?\n\n"
                  "Yes keeps it in the transcript.\nNo discards it.\nCancel lets you keep editing.",
                  n=self.index + 1),
                parent=self.viewer, default="cancel",
            )
        finally:
            self.asking = False
        if answer is None or (answer and not self.commit()):
            self.box.focus_set()
            return False
        return True

    def follow(self, index: int) -> bool:
        """Move with the selected line without implicitly playing it."""
        if self.index == index:
            return True
        if not self.resolve():
            v = self.viewer
            item = str(self.index)
            if v.tree.exists(item):
                v._reselected = item
                v.tree.focus(item)
                v.tree.selection_set(item)
                v.tree.see(item)
            else:
                v.tree.focus("")
                v.tree.selection_set(())
            return False
        self.stop()
        self.show(index, follow=True)
        return True

    def leave(self, seconds: float | None = None) -> bool:
        """Let the transport move within the current cue without ending the edit."""
        if seconds is not None and self.current():
            from app.dialogs.transcript_viewer import _seg_float

            if _seg_float(self.anchor, "start") <= seconds < _seg_float(self.anchor, "end"):
                return True
        if not self.resolve():
            return False
        self.finish()
        return True

    def step(self, delta: int) -> str:
        v = self.viewer
        if not self.commit():
            return "break"
        targets = v.filtered_indices if delta > 0 else reversed(v.filtered_indices)
        target = next((i for i in targets if (i-self.index)*delta > 0), None)
        if target is None:
            self.close()
        else:
            self.show(target)
        return "break"

    def cancel_timer(self) -> None:
        self.generation += 1
        if self.timer:
            self.after_cancel(self.timer)
            self.timer = None

    def stop(self) -> None:
        self.cancel_timer()
        v = self.viewer
        if v.vlc_player and playback_requested(v):
            pause_transcript_audio(v)

    def watch(self) -> None:
        self.cancel_timer()
        self.player = self.viewer.vlc_player
        self.observed = False
        self.last_ms = None
        self.deadline = monotonic() + 1
        self.schedule()

    def schedule(self) -> None:
        generation = self.generation
        self.timer = self.after(40, lambda: self.check() if generation == self.generation else None)

    def skip_by_place(self, event: tk.Event) -> str | None:
        """The J and L keys while a Persian, Russian or other layout names them differently."""
        if len(event.keysym) == 1 and event.keysym.isascii() and event.keysym.isalpha():
            return None  # Respect a Latin layout.
        delta = {ord("J"): -5, ord("L"): 5}.get(event.keycode)
        return self.skip(delta, event) if delta else None

    def skip(self, seconds: int, event: tk.Event | None = None) -> str | None:
        # Shift, Control (including Windows AltGr), or X11's level-three shift.
        if self.preedit or composing(self.box) or (event and int(event.state) & 0x85):
            return None
        v = self.viewer
        span = bounds(v.segments, self.index) if self.current() else None
        if span and v.vlc_player and not v._vlc_bind_pending:
            target = min(span[1], max(span[0], v._playhead_ms() / 1000 + seconds))
            if v._seek_to(target) is False:
                self.stop()
            elif self.timer and target != span[1]:
                self.watch()
        return "break"

    def replay(self) -> str:
        v = self.viewer
        self.box.focus_set()
        self.stop()
        span = bounds(v.segments, self.index) if self.current() else None
        if span and v.vlc_player and not v._vlc_bind_pending:
            if v._seek_to(span[0]) is not False:
                v._toggle_play()
                self.watch()
        return "break"

    def toggle(self) -> str:
        v = self.viewer
        self.box.focus_set()
        if self.current() and v.vlc_player:
            if playback_requested(v):
                self.stop()
            elif v._player_state() == "Paused":
                v._toggle_play()
                self.watch()
            else:
                self.replay()
        return "break"

    def check(self) -> None:
        self.timer = None
        v = self.viewer
        if not v.vlc_player or v.vlc_player is not self.player or v._closing:
            return
        span = bounds(v.segments, self.index) if self.current() else None
        state = v._player_state()
        # Preparing audio and selecting a stream happen before the clock runs.
        selecting = state == "Paused" and getattr(v, "_audio_track_pending", False)
        if span and not self.observed and (state in ("Opening", "Buffering") or selecting):
            self.deadline = monotonic() + 1
            self.schedule()
            return
        if state in ("Paused", "Ended", "Error"):
            return
        now = monotonic()
        if not span or now >= self.deadline:
            self.stop()
            return
        # A pending seek and the interpolated display clock are not playback evidence.
        ms = self.player.get_time()
        if self.player.is_playing() and state in ("", "Playing") and ms is not None:
            if round(span[0]*1000) <= ms < round(span[1]*1000):
                self.observed = True
                if ms != self.last_ms:
                    self.deadline = now + 1
                    self.last_ms = ms
            elif ms >= round(span[1]*1000):
                if not self.repeat.get():
                    self.stop()
                    return
                if self.observed:
                    if v._seek_to(span[0]) is False:
                        self.stop()
                    else:
                        self.watch()
                    return
        self.schedule()

    def close(self) -> str:
        if self.has_changes() and not messagebox.askyesno(
            _("Unsaved transcript edits"), _("Discard your changes to this line?"), parent=self.viewer, default="no",
        ):
            self.box.focus_set()
            return "break"
        self.finish()
        return "break"

    def finish(self) -> None:
        self.stop()
        v = self.viewer
        if not v._reading_enabled.get():
            v._line_text.grid()
            v._fit_line_preview()
            v.tree.focus_set()
        else:
            v._reading_text.focus_set()
        self.destroy()

    def destroy(self) -> None:
        self.cancel_timer()
        self.viewer._cue_drafts.discard(self)
        self.viewer._ear = None
        super().destroy()
