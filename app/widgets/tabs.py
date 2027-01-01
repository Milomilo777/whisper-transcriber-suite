"""Tab construction extracted from App.

Each ``build_*_tab`` function attaches widgets onto the App and returns
nothing. The App class stays slim while the widget code lives next to its
sibling components.
"""
from __future__ import annotations

import errno
import logging
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Any, Callable

from app.domain.cookies import cookie_browser_choices, cookie_browser_label
from app.domain.languages import SUBTITLE_LANGUAGES, caption_language_name, subtitle_language_label
from app.domain.log_line import about_file
from app import rtl_layout, shortcuts
from app.dpi import px
from app.i18n import N_, _, display, ngettext, pgettext, translate, with_mark
from app.theme import fonts, tokens
from app.widgets import WidgetResult
from app.widgets.accuracy_choice import AccuracyChoice
from app.widgets.disclosure import Disclosure
from app.widgets.platform import bind_context_menu
from app.widgets.tooltip import bind_tooltip, help_icon, section_labelframe
from app.widgets.wheel import WheelSteps
from app.widgets.wrap_row import WrapRow, wrap_to_width
from core import distribution
from core.config import effective_word_timestamps
from core.language_models import startup_language
from core.paths import too_long_for_windows

if TYPE_CHECKING:
    from app.app import App
    from app.domain.tasks import TranscriptionTask, VideoDownloadTask

logger = logging.getLogger(__name__)


# --- shared UX helpers -----------------------------------------------------


class _AutoScrollbar(ttk.Scrollbar):
    """A scrollbar that hides itself when the whole view already fits.

    Gives the queue lists a vertical scrollbar that appears only when the
    list grows past the visible area. Must be managed by grid — it
    grid_remove()s itself when not needed and grid()s back when it is.
    """

    def set(self, first: float | str, last: float | str) -> None:
        try:
            if float(first) <= 0.0 and float(last) >= 1.0:
                self.grid_remove()
            else:
                self.grid()
        except (ValueError, tk.TclError):
            pass
        super().set(first, last)


def translated_choice_var(
    master: tk.Misc, stored: tk.StringVar, labels: dict[str, str]
) -> tk.StringVar:
    """A variable for a combobox that shows translated labels while ``stored`` keeps the value.

    ``labels`` maps a stored (English) value to the text shown for it; values without an
    entry are shown as they are (language names, numbers). Code that reads or sets ``stored``
    keeps working with the English values, and choosing a label in the combobox writes its
    value to ``stored``. The two variables follow each other through write traces; the
    returned variable stays alive through the trace callback that ``stored`` holds.
    """
    values = {label: value for value, label in labels.items()}
    shown = tk.StringVar(master=master, value=labels.get(stored.get(), stored.get()))
    busy: list[bool] = []

    def _copy(source: tk.StringVar, target: tk.StringVar, table: dict[str, str]) -> None:
        if busy:
            return
        busy.append(True)
        try:
            text = source.get()
            new = table.get(text, text)
            if target.get() != new:
                target.set(new)
        finally:
            busy.clear()

    stored.trace_add("write", lambda *_args: _copy(stored, shown, labels))
    shown.trace_add("write", lambda *_args: _copy(shown, stored, values))
    return shown


# Widget classes that scroll themselves: the wheel over one of them must keep
# scrolling it, not the page around it.
_SELF_SCROLLING = frozenset({
    "Treeview", "Text", "Listbox", "Canvas", "TCombobox", "TSpinbox", "TScale",
})


def _redraw_embedded_window(canvas: tk.Canvas, window: int) -> None:
    """Make the canvas paint its embedded window again (macOS only needs this).

    After its tab was hidden and shown again, an aqua canvas draws blank until something
    moves its embedded window: a repeated ``itemconfigure``, a background re-set, ``update()``
    or re-gridding all leave it blank, but moving the item by one pixel and back repaints it
    (measured in the macOS 13 VM). Both moves happen before Tk draws, so nothing flickers.
    """
    try:
        x, y = canvas.coords(window)
        canvas.coords(window, x, y + 1)
        canvas.update_idletasks()
        canvas.coords(window, x, y)
    except tk.TclError:
        pass  # the page is being destroyed


class _ScrollPage(ttk.Frame):
    """The content of a :func:`fit_or_scroll` page; ``refit`` measures it now."""

    refit: Callable[[], None]


def fit_or_scroll(page: tk.Misc) -> ttk.Frame:
    """Give ``page`` a vertical scroller that only appears when needed.

    Returns the frame to build the tab into. That frame always spans the
    page's full width and at least its full height, so lists that expand
    still fill a big window; only when the content is taller than the
    window does a scrollbar appear. On a 1366x768 laptop the Download tab's
    list and Pause/Cancel buttons, the end of the Live tab and the Web / LAN
    options were simply cut off with no way to reach them.
    """
    canvas = tk.Canvas(page, highlightthickness=0, borderwidth=0)
    vsb = _AutoScrollbar(page, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vsb.set)
    page.rowconfigure(0, weight=1)  # type: ignore[attr-defined]
    page.columnconfigure(0, weight=1)  # type: ignore[attr-defined]
    canvas.grid(row=0, column=0, sticky="nsew")
    vsb.grid(row=0, column=1, sticky="ns")
    inner = _ScrollPage(canvas)
    window = canvas.create_window((0, 0), window=inner, anchor="nw")
    last: dict[str, tuple[int, int, int]] = {}
    # Pending after()/after_idle() calls. Destroying the page deletes the Tcl commands they
    # point at, so a call left pending fails later with 'invalid command name'.
    timers: set[str] = set()
    closed: list[bool] = []

    def _after(ms: int | None, func: Callable[[], None]) -> None:
        if closed:
            return
        ident = ""

        def _fit_or_scroll_timer() -> None:
            timers.discard(ident)
            func()

        ident = canvas.after_idle(_fit_or_scroll_timer) if ms is None else canvas.after(ms, _fit_or_scroll_timer)
        timers.add(ident)

    def _cancel_timers(event: tk.Event) -> None:
        if event.widget is not canvas:
            return
        closed.append(True)
        for ident in list(timers):
            try:
                canvas.after_cancel(ident)
            except tk.TclError:
                pass
        timers.clear()

    def _layout() -> None:
        try:
            cw, ch = canvas.winfo_width(), canvas.winfo_height()
            req = inner.winfo_reqheight()
        except tk.TclError:
            return
        if cw <= 1:
            return
        key = (cw, ch, req)
        if last.get("k") == key:
            return
        last["k"] = key
        height = max(ch, req)
        canvas.itemconfigure(window, width=cw, height=height)
        canvas.configure(scrollregion=(0, 0, cw, height))

    def _poll() -> None:
        # Tk has no "requested size changed" event: rows that appear later
        # (the SMTV toggle, the caption shortcut, the YouTube helper) change
        # the content height without a <Configure>, so re-check cheaply.
        try:
            if not canvas.winfo_exists():
                return
        except tk.TclError:
            return
        _layout()
        _after(400, _poll)

    canvas.bind("<Configure>", lambda _e: _layout())
    canvas.bind("<Destroy>", _cancel_timers, add="+")
    _after(50, _poll)
    if sys.platform == "darwin":
        # The notebook maps this page again when its tab is selected (the canvas itself gets
        # no <Map>): repaint the embedded content once per switch, not on a timer, so an
        # idle window stays idle.
        def _on_map(event: tk.Event) -> None:
            # A toplevel page receives its children's <Map> events too; only repaint for the page itself.
            if event.widget is not page:
                return
            _after(None, lambda: _redraw_embedded_window(canvas, window))

        page.bind("<Map>", _on_map, add="+")

    def _scrollable() -> bool:
        first, last_frac = canvas.yview()
        return not (first <= 0.0 and last_frac >= 1.0)

    canvas_path = str(canvas)
    steps = WheelSteps()

    def _on_wheel(event: tk.Event) -> None:
        widget = event.widget
        if not isinstance(widget, tk.Misc):
            return
        # Only for the pointer over THIS tab's content, only when it overflows,
        # and never over a widget that scrolls (or cycles values) itself.
        path = str(widget)
        inside = path == canvas_path or path.startswith(canvas_path + ".")
        if not inside or not _scrollable():
            return
        if widget is not canvas and widget.winfo_class() in _SELF_SCROLLING:
            return
        canvas.yview_scroll(steps(event), "units")

    # Bound on the main window (every widget's event reaches it through its
    # bindtags), NOT bind_all: the Settings dialog unbind_all()s the wheel on
    # <Leave>, which would silently remove a global binding.
    root = page.winfo_toplevel()
    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        root.bind(seq, _on_wheel, add="+")
    inner.refit = _layout  # for scroll_into_view
    return inner


def scroll_into_view(widget: tk.Misc) -> None:
    """Scroll the :func:`fit_or_scroll` page around ``widget`` until all of it is in sight (its
    top when it is taller than the page); nothing when it already is."""
    inner: tk.Misc | None = widget
    while inner is not None and not isinstance(inner, _ScrollPage):
        inner = inner.master
    if inner is None:
        return
    canvas = inner.master
    if not isinstance(canvas, tk.Canvas):
        return
    canvas.update_idletasks()
    inner.refit()  # rows just added: the page's own check runs every 400 ms
    canvas.update_idletasks()
    top = widget.winfo_rooty() - inner.winfo_rooty()
    bottom = top + widget.winfo_height()
    shown, first = canvas.winfo_height(), canvas.canvasy(0)
    if bottom > first + shown:
        first = min(top, bottom - shown)
    elif top < first:
        first = top
    else:
        return
    canvas.yview_moveto(first / max(1, inner.winfo_height()))


# Rows of the Last result file list shown before the list scrolls: a run with many
# output formats must not push the drop zone and the log off the window.
LAST_RESULT_MAX_ROWS = 4


def capped_rows(
    parent: ttk.Frame,
    count: int,
    fill_rows: "Callable[[ttk.Frame], None]",
    max_rows: int = LAST_RESULT_MAX_ROWS,
) -> None:
    """Fill ``parent`` with ``count`` equal rows, scrolling after ``max_rows`` of them.

    ``fill_rows(frame)`` packs the rows into ``frame``. Up to ``max_rows`` rows they go
    straight into ``parent`` (nothing changes); beyond that they sit in a scrolled area
    exactly ``max_rows`` rows high, so the block's height stays the same for 5 files or 500.
    The wheel over the list scrolls the list; Tab to a button inside scrolls it into view.
    """
    if count <= max_rows:
        fill_rows(parent)
        return
    canvas = tk.Canvas(parent, highlightthickness=0, borderwidth=0)
    vsb = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vsb.set)
    vsb.pack(side="right", fill="y")
    canvas.pack(side="left", fill="x", expand=True)
    inner = ttk.Frame(canvas)
    window = canvas.create_window((0, 0), window=inner, anchor="nw")
    fill_rows(inner)
    inner.update_idletasks()
    row_h = max(1, inner.winfo_reqheight() // count)
    canvas.configure(
        height=row_h * max_rows, yscrollincrement=row_h,
        scrollregion=(0, 0, 1, inner.winfo_reqheight()),
    )
    canvas.bind(
        "<Configure>", lambda e: canvas.itemconfigure(window, width=e.width), add="+"
    )

    steps = WheelSteps()

    def _wheel(event: tk.Event) -> str:
        canvas.yview_scroll(steps(event), "units")
        return "break"  # the page around the card must not scroll as well

    def _see(widget: tk.Misc) -> None:
        try:
            top = widget.winfo_rooty() - inner.winfo_rooty()
            bottom = top + widget.winfo_height()
            total = max(1, inner.winfo_height())
            shown = canvas.winfo_height()
            first = canvas.canvasy(0)
            if top < first:
                canvas.yview_moveto(top / total)
            elif bottom > first + shown:
                canvas.yview_moveto((bottom - shown) / total)
        except tk.TclError:
            pass

    def _wire(widget: tk.Misc) -> None:
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            widget.bind(seq, _wheel, add="+")
        widget.bind("<FocusIn>", lambda _e, w=widget: _see(w), add="+")
        for child in widget.winfo_children():
            _wire(child)

    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        canvas.bind(seq, _wheel, add="+")
    _wire(inner)


# Glanceable status icons for both Treeviews. Plain Unicode so they
# render without an embedded image set, and so they survive the
# packaging mode that ships no icon assets.
STATUS_ICON = {
    "waiting":      "⋯ ",
    "running":      "▶ ",
    "paused":       "⏸ ",
    "transcribing": "✍ ",
    "burning":      "♨ ",
    "finished":     "✓ ",
    "error":        "✗ ",
    "cancelled":    "⊘ ",
}


def _fmt_bytes(n: int) -> str:
    """Compact filesize formatter for the Last Result card."""
    if n < 1024:
        return f"{n} B"
    kb = n / 1024
    if kb < 1023.95:  # below what :.1f rounds up to "1024.0 KB"
        return f"{kb:.1f} KB"
    mb = kb / 1024
    if mb < 1023.95:
        return f"{mb:.1f} MB"
    return f"{mb / 1024:.2f} GB"


def _status_text(status: str) -> str:
    """The shown word for a task status; the status value itself stays English."""
    texts = {
        "waiting": pgettext("task status", "waiting"),
        "running": pgettext("task status", "running"),
        "paused": pgettext("task status", "paused"),
        "transcribing": pgettext("task status", "transcribing"),
        "burning": pgettext("task status", "adding subtitles"),
        "finished": pgettext("task status", "finished"),
        "error": pgettext("task status", "error"),
        "cancelled": pgettext("task status", "cancelled"),
    }
    return texts.get(status, status)


def status_label(status: str) -> str:
    """Friendly status text for the Treeview's status column."""
    icon = STATUS_ICON.get(status)
    return with_mark(icon.strip(), _status_text(status)) if icon else _status_text(status)


def missing_parts_text(count: int) -> str:
    """What the site did not deliver of a downloaded stream."""
    return ngettext("{n} part missing", "{n} parts missing", count)


def download_status_label(status: str) -> str:
    """Name the active download stage in the Download tab."""
    if status == "running":
        return with_mark(STATUS_ICON[status].strip(), _("Downloading…"))
    return status_label(status)


def task_status_label(task: object) -> str:
    """The Queue row's status: ``status_label``, except that a finished job that found no
    speech says so instead of a plain "✓ finished" (round-2 screenshot critics, 2026-10-21)."""
    status = str(getattr(task, "status", "") or "")
    if status == "cancelling":
        return _("Cancelling…")
    if status == "paused" and getattr(task, "waiting_model", ""):
        return _("Waiting for model")
    if status == "finished" and getattr(task, "no_speech", False):
        return with_mark("⚠", pgettext("task status", "no speech found"))
    if status == "finished" and (getattr(task, "speaker_labels_failed", False)
                                 or getattr(task, "speaker_labels_missing", False)
                                 or getattr(task, "speaker_shortfall", None)
                                 or getattr(task, "missing_parts", 0)):
        return with_mark("⚠", _status_text(status))
    return status_label(status)


# Whisper codes the subtitle language list spells differently, and the Whisper languages it
# lacks: without them the Language cell showed a bare "he" or "yue".
_WHISPER_CODE_ALIASES = {"he": "iw", "jw": "jv", "nn": "no"}
_WHISPER_ONLY_NAMES = {
    "as": N_("Assamese"), "ba": N_("Bashkir"), "bo": N_("Tibetan"), "br": N_("Breton"),
    "fo": N_("Faroese"), "ln": N_("Lingala"), "oc": N_("Occitan"), "sa": N_("Sanskrit"),
    "tk": N_("Turkmen"), "tt": N_("Tatar"), "yue": N_("Cantonese"),
}


def queue_language_cell(code: str, probability: object = None) -> str:
    """The Queue's Language cell: the detected language by name, "Chinese" rather than
    "zh (88%)" (screenshot review, 2026-10-21); "(not sure)" when the detection was
    below even odds. 0 means no detection ran (some engines report it for a chosen
    language). An unknown code stays as it is. No Tk."""
    if not code:
        return ""
    if code in _WHISPER_ONLY_NAMES:
        name = translate(_WHISPER_ONLY_NAMES[code])
    else:
        # Whisper reports bare codes ("zh", "pt") where the list has "zh-Hans,zh-CN".
        bare = _WHISPER_CODE_ALIASES.get(code, code).lower()
        english = next(
            (name.split(" (")[0] for name, codes in SUBTITLE_LANGUAGES
             if codes and codes.split(",")[0].strip().split("-")[0].lower() == bare),
            "",
        )
        name = subtitle_language_label(english or caption_language_name(code))
    if isinstance(probability, (int, float)) and not isinstance(probability, bool) and 0 < probability < 0.5:
        return _("{language} (not sure)", language=name)
    return name


def speaker_shortfall_text(counts: tuple[int, int]) -> str:
    return with_mark("⚠", f"{_('Speakers:')} {counts[0]}/{counts[1]} → {pgettext('language choice', 'Auto')}")


def empty_result_detail(task: Any) -> str:
    hint = getattr(task, "empty_hint", "")
    if hint == "silent_audio":
        return _("Audio is silent. Check the volume.")
    if hint == "no_speech_detected":
        return _("No speech detected. Check the audio track.")
    if hint == "no_text":
        return _("No words recognized. Check the language.")
    return ""


def queue_failure_line(selected: list[Any]) -> str:
    """Explain a warning or failure for one selected Queue row.

    A Treeview cell has no room
    for a reason, so the row says only "error" (click-through test, 2026-10-21). No Tk.
    """
    if len(selected) == 1 and getattr(selected[0], "status", "") == "finished":
        task = selected[0]
        notes = []
        if getattr(task, "no_speech", False) and (detail := empty_result_detail(task)):
            notes.append(detail)
        if missing := getattr(task, "missing_parts", 0):
            notes.append(with_mark("⚠", missing_parts_text(missing)))
        if not getattr(task, "no_speech", False) and (
            getattr(task, "speaker_labels_failed", False) or getattr(task, "speaker_labels_missing", False)
        ):
            notes.append(_("Speaker detection failed — the transcript was saved without speaker labels."))
        elif not getattr(task, "no_speech", False) and (counts := getattr(task, "speaker_shortfall", None)):
            notes.append(speaker_shortfall_text(counts))
        return "\n".join(notes)
    from app.services.transcription_service import display_resume_refusal

    if (len(selected) == 1 and getattr(selected[0], "status", "") == "cancelled"
            and (getattr(selected[0], "resume", False) or getattr(selected[0], "partial_model", ""))):
        return display_resume_refusal(getattr(selected[0], "error_reason", "") or "")
    if len(selected) != 1 or getattr(selected[0], "status", "") != "error":
        return ""
    reason = str(getattr(selected[0], "error_reason", "") or "")
    return display_resume_refusal(reason) or _("This job failed and no reason was recorded; try Re-run.")


def queue_result_task(selected: list[Any]) -> Any | None:
    """The task whose result the Queue's "Open transcript" / "Open output folder" buttons
    open: one finished row or a cancelled row with saved files. Before these buttons a
    finished row offered its result only by right-click or double-click (screenshot
    review, 2026-10-21). No Tk."""
    if len(selected) == 1 and (getattr(selected[0], "status", "") == "finished" or (
            getattr(selected[0], "status", "") == "cancelled" and getattr(selected[0], "output_paths", None))):
        return selected[0]
    return None


def _opening_stage(task: object) -> str:
    if getattr(task, "draft_cues", None):
        return ""
    stage = getattr(task, "opening_stage", "")
    if stage == "other":  # Includes model loading.
        return _("Preparing...")
    if stage in ("decode", "vad"):
        return _("Preparing audio…")
    if stage == "language" and not getattr(task, "language", None):
        return _("Finding the language")
    if stage in ("language", "transcribe"):
        return _("Listening for the first words")
    return ""


def queue_status_cell(task: object) -> str:
    """The Queue row's one status cell: "▶ 35% · 2 min left", "⏸ paused · 35%", "✓ finished".
    Status, progress and speed were three columns to read together. No Tk."""
    import math

    from app.domain.speed_text import time_left_text

    status = str(getattr(task, "status", "") or "")
    progress = getattr(task, "progress", 0)
    try:
        percent = max(0, min(100, int(float(progress or 0))))
    except (TypeError, ValueError, OverflowError):
        percent = 0
    if status in ("waiting", "running") and getattr(task, "waiting_scribe", False) is True:
        return _("Waiting for your answer")
    if status == "running" and (host := getattr(task, "lan_host", "")):
        if getattr(task, "lan_waiting", False) or percent == 100:
            return _("Waiting for {host}", host=host)
        return _("Uploading {percent}%", percent=percent)
    if status == "running":
        if percent <= 0:
            return _opening_stage(task) or status_label("transcribing")
        eta = None if getattr(task, "stall_text", "") else getattr(task, "live_eta_s", None)
        left = time_left_text(eta) if isinstance(eta, (int, float)) and math.isfinite(eta) and eta > 0 else ""
        return with_mark(STATUS_ICON["running"].strip(), display(f"{percent}%" + (" · " + left if left else "")))
    if status == "finished" and (missing := getattr(task, "missing_parts", 0)) and not getattr(
            task, "no_speech", False):
        return with_mark("⚠", missing_parts_text(missing))
    if percent and (status in ("paused", "cancelled") or (status == "error" and getattr(task, "resume", False))):
        return with_mark(STATUS_ICON[status].strip(), display(_status_text(status) + f" · {percent}%"))
    return task_status_label(task)


def queue_detail_line(selected: list[Any], workers: "list[dict[str, Any]] | None" = None) -> str:
    """The quiet line under the list: how fast the one selected job runs, or ran, and why it is
    slow without the graphics card (the job of a download is shown here only). No Tk."""
    from app.domain.speed_text import speed_cell_text, task_summary_text

    if len(selected) != 1:
        return ""
    task = selected[0]
    status = getattr(task, "status", "")
    if status in ("running", "paused"):
        speed = speed_cell_text(task) if status == "running" else ""
        why = with_mark("⚠", _("The graphics card could not be used, so this takes much longer.")) if (
            runs_without_wanted_gpu(task, workers or [])) else ""
        return "\n".join(filter(None, (speed, why)))
    return task_summary_text(task) if status == "finished" else ""


_PROGRESS_SEGMENTS = 10


def progress_cell(percent: float | int) -> str:
    """Render progress as a text bar + number for a Treeview cell.

    A Treeview cell can't host a real ttk.Progressbar, so we draw a
    fixed-width block bar (█ filled / ░ empty) and append the exact
    percentage — a glanceable graphical trend *and* the number in one
    column.
    """
    try:
        pct = int(round(float(percent)))
    except (TypeError, ValueError, OverflowError):
        # OverflowError: int(round(inf)) on a non-finite percent.
        pct = 0
    pct = max(0, min(100, pct))
    filled = (pct * _PROGRESS_SEGMENTS + 50) // 100
    bar = "█" * filled + "░" * (_PROGRESS_SEGMENTS - filled)
    return f"{bar} {pct:>3d}%"


def marquee_cell(frame: int, percent: float | int = 0) -> str:
    """An indeterminate "working" bar that STILL shows the percentage.

    A 3-cell shaded window slides across the track so the user sees that
    something is happening (e.g. while the model loads, before the first
    segment), while the real number is still appended — so the percentage
    is never hidden, just animated until determinate progress takes over.
    """
    track = ["░"] * _PROGRESS_SEGMENTS
    head = frame % _PROGRESS_SEGMENTS
    for i in range(3):
        track[(head + i) % _PROGRESS_SEGMENTS] = "▓"
    try:
        pct = max(0, min(100, int(round(float(percent)))))
    except (TypeError, ValueError, OverflowError):
        # OverflowError: int(round(inf)) on a non-finite percent.
        pct = 0
    return "".join(track) + f" {pct:>3d}%"


def progress_column_width(measure: Callable[[str], int]) -> int:
    """Width of a Treeview progress column that shows every progress cell whole.

    ``measure`` = the row font's ``measure``. A fixed px(150) cut "100%" to "10(" on
    Windows 10, where the block glyphs come from a wider fallback font (screenshot
    review, 2026-10-21). No Tk.
    """
    # Every shape a cell takes: the shade glyphs of an empty or animated bar need not be as
    # wide as the full block in a fallback font.
    widest = max(measure(progress_cell(0)), measure(progress_cell(100)), measure(marquee_cell(0, 100)))
    return max(px(150), widest + px(20))


def fit_progress_column(tree: ttk.Treeview, column: str = "progress") -> None:
    """Size ``column`` to its widest cell in the tree's own row font, now and after
    every <<ThemeChanged>> (a theme switch or a script font changes that font)."""

    def _fit() -> None:
        try:
            style_name = str(tree.cget("style")) or "Treeview"
            font_name = str(ttk.Style(tree).lookup(style_name, "font")) or "TkDefaultFont"
            try:
                font = tkfont.nametofont(font_name, root=tree)
            except tk.TclError:
                font = tkfont.Font(root=tree, font=font_name)
            width = progress_column_width(font.measure)
            tree.column(column, width=width, minwidth=width, stretch=False)
        except tk.TclError:
            pass  # the tree was destroyed before an after_idle refit ran

    def _on_theme_changed(_event: tk.Event) -> None:
        tree.after_idle(_fit)

    _fit()
    tree.bind("<<ThemeChanged>>", _on_theme_changed, add="+")


# Transcription action keys surfaced by the per-row action bar AND the
# right-click context menu. Keep this list in sync with the buttons built
# in build_queue_tab so a status with no valid action disables them all.
QUEUE_ACTION_KEYS = ("pause", "resume", "cancel", "rerun", "remove")


def button_states_for_status(
    status: str, has_checkpoint: bool = False
) -> dict[str, bool]:
    """Which transcription actions are valid for a task in ``status``.

    The single source of truth shared by the Queue action bar and the
    right-click ``menu_row`` so the two can never drift. Returns a dict
    mapping each key in :data:`QUEUE_ACTION_KEYS` to whether that action
    should be ENABLED for a task in this state. Pure (no Tk), so it is
    unit-testable without a Tk root.

    Mirrors ``App.menu_row``:
      * waiting  -> Cancel, Remove
      * running  -> Pause, Cancel
      * paused   -> Resume, Cancel
      * terminal (finished / cancelled / error) -> Re-run, Remove
      * error or cancelled with a resumable checkpoint -> Resume as well
    """
    states = {k: False for k in QUEUE_ACTION_KEYS}
    if status == "waiting":
        # Remove too: a job that has not started yet just leaves the list (it was greyed out
        # with no reason: code review, 2026-10-21). Dispatch runs on the Tk thread as well.
        states["cancel"] = True
        states["remove"] = True
    elif status == "running":
        states["pause"] = True
        states["cancel"] = True
    elif status == "paused":
        states["resume"] = True
        states["cancel"] = True
    elif status in ("finished", "cancelled", "error"):
        states["rerun"] = True
        states["remove"] = True
        states["resume"] = status in ("error", "cancelled") and has_checkpoint
    return states


def should_offer_locate(status: str, input_exists: bool) -> bool:
    """True when a failed task's input file is missing, so 'Locate file…' is offered. No Tk."""
    return status == "error" and not input_exists


def format_locate_confirmation(file_path: str, duration: float | None) -> str:
    """Confirmation text for 'Locate file…', naming the file and its duration. No Tk."""
    import math
    import os

    name = os.path.basename(file_path) or file_path
    if (
        isinstance(duration, (int, float))
        and not isinstance(duration, bool)
        and math.isfinite(duration)
        and duration > 0
    ):
        return _("Start a new transcription for {name} ({length})?", name=name, length=clock_length(duration))
    return _("Start a new transcription for {name} (duration unknown)?", name=name)


# Download action keys for the per-row Download action bar.
DOWNLOAD_ACTION_KEYS = ("pause", "resume", "cancel", "rerun", "remove", "open", "transcript")


def download_button_states_for_status(
    status: str, *, is_smtv: bool = False, has_saved_file: bool = False,
    has_transcript: bool = False,
) -> dict[str, bool]:
    """Which download actions are valid for a task in ``status``.

    Single source of truth for the Download action bar (Phase 2). Pure (no
    Tk) so it is unit-testable without a Tk root. Mirrors download_menu_row:
      * waiting / running / transcribing / burning -> Cancel  (and Pause for a running
        non-SMTV download — yt-dlp can stop-and-continue; SMTV cannot)
      * running paused                   -> Resume, Cancel
      * terminal (finished/cancelled/error) -> Re-run, Remove (and Open when
        a saved file exists on disk)

    ``is_smtv`` disables Pause (SMTV CDN has no HTTP Range resume point).
    ``has_saved_file`` gates Open to a finished download with a real file.
    ``has_transcript`` gates Transcript to a finished row whose transcription wrote a file that still exists.
    """
    states = {k: False for k in DOWNLOAD_ACTION_KEYS}
    if status in ("waiting", "running", "transcribing", "burning"):
        states["cancel"] = True
        if status == "running" and not is_smtv:
            states["pause"] = True
    elif status == "paused":
        states["resume"] = True
        states["cancel"] = True
    elif status in ("finished", "cancelled", "error"):
        states["rerun"] = True
        states["remove"] = True
        if status == "finished" and has_saved_file:
            states["open"] = True
        if status == "finished" and has_transcript:
            states["transcript"] = True
    return states


EMPTY_STATE_FORMATS = N_(
    "Works with MP3, WAV, M4A, FLAC, OGG, MP4, MKV, MOV, WebM and most other "
    "audio and video formats."
)


def once_per(seconds: float, action: Callable[[], object],
             clock: Callable[[], float] | None = None) -> Callable[..., None]:
    """An event handler that runs ``action`` at most once per ``seconds``: a held Enter
    (keyboard auto-repeat) or a double tap must not queue the same file twice (review,
    2026-10-21). No Tk."""
    import time

    now = clock or time.monotonic
    last = [float("-inf")]

    def handler(*_args: object) -> None:
        t = now()
        if t - last[0] < seconds:
            return
        last[0] = t
        action()

    return handler


def _start_with_enter(entry: ttk.Entry, action: Callable[[], object]) -> None:
    """Enter in *entry* runs *action*. Ctrl+Enter is left to the window's own shortcut, or both would."""
    start = once_per(1.5, action)
    for key in ("<Return>", "<KP_Enter>"):
        entry.bind(key, start)
    for key in shortcuts.bind_sequences("Return"):
        entry.bind(key, lambda _e: None)


def combo_width(values: list[str], floor: int = 44, cap: int = 72) -> int:
    """Width in characters for a read-only Combobox: its longest entry, kept within
    floor..cap. A Combobox's list is as wide as the box, so a fixed 44 cut entries such
    as "Google Cloud Speech-to-Text ... ⚠" (click-through test, 2026-10-21);
    the cap keeps the row inside the 960-px minimum window. No Tk."""
    longest = max((len(str(v)) for v in values), default=0)
    return max(floor, min(cap, longest + 2))


def time_range_hint(start: str, end: str) -> tuple[str, bool]:
    """The note beside the Transcribe tab's time range and whether it is an error.

    "(whole recording)" while both sides are empty or zero; a red "not a valid time" line
    when a side holds text that is not a time ("5 min", "5;00"): App.add reads such text
    as unset, so the whole recording would be transcribed while the user meant a part
    (code review, 2026-10-21); else nothing. No Tk.
    """
    from app.services.download_service import _parse_timecode

    sides = [text for text in (start, end) if text.strip()]
    if any(_parse_timecode(text) is None for text in sides):
        return _("Not a time: use H:MM:SS"), True
    if not any(_parse_timecode(text) for text in sides):
        return _("(whole recording)"), False
    return "", False


def popdown_extra_px(wanted_px: int, box_px: int) -> int:
    """How much wider than its box a Combobox's drop-down list must be to show
    ``wanted_px`` of text: 0 when the box is already that wide. No Tk."""
    return max(0, wanted_px - box_px)


def widen_popdown(combo: ttk.Combobox, chars: int) -> None:
    """Let a Combobox's drop-down list be wider than its box, ``chars`` characters wide.

    A format entry such as "251 | webm | medium | 130k | a:opus" is longer than the box
    the Download tab's Quality row has room for; the list is the place to read it whole.
    Tk sizes the drop-down from the box on every post (``ttk::combobox::PlacePopdown``),
    so a width set on the list itself is overridden; what it does honour is the style's
    ``-postoffset`` (x, y, width, height deltas). The combo gets a derived style of its own
    ("Wide48.TCombobox": inherits everything else, so other comboboxes are untouched) and
    the delta is computed right before each post (``postcommand``) from the box's current
    width and font, which also covers a theme switch (sv_ttk styles are per theme) and a
    resized window. Returns the style name through ``combo.cget("style")``."""
    base = str(combo.cget("style") or "TCombobox")
    name = f"Wide{chars}.{base}"
    style = ttk.Style(combo)

    def _before_post() -> None:
        try:
            font = tkfont.nametofont(str(combo.cget("font") or "TkTextFont"))
            wanted = font.measure("0" * chars) + px(28)  # the text plus the list's scrollbar
            extra = popdown_extra_px(wanted, combo.winfo_width())
            style.configure(name, postoffset=(0, 0, extra, 0))
        except tk.TclError:
            pass

    combo.configure(style=name, postcommand=_before_post)


def download_range_is_set(start: str, end: str) -> bool:
    """Whether the Download tab's time range holds a bound other than zero or blank, so
    the "More options" disclosure that keeps it must show it. Text that is not a time
    ("garbage") counts as unset, as the download service reads it. No Tk."""
    from app.services.download_service import _parse_timecode

    return any(bool(_parse_timecode(text)) for text in (start, end))


READY_NAME_MAX = 48


def elide_middle(name: str, limit: int = READY_NAME_MAX) -> str:
    """``name`` cut in the middle to ``limit`` characters ("Interview with the … 1 of 3).mp4"),
    keeping its end (the extension). A long file name on the ready line pushed "Advanced
    settings..." and the processor note out of the window (click-through test, 2026-10-21).
    No Tk."""
    if len(name) <= limit:
        return name
    # Half the room for the end: it holds what tells parts apart ("part 1 of 3") and the extension.
    tail = max(8, limit // 2)
    return name[: limit - tail - 1] + "…" + name[-tail:]


def path_too_long_text(path: str = "") -> str:
    """Why Windows cannot open a file or folder that exists; ``path`` is named after the reason. No Tk."""
    import os

    text = _("The path is too long. Move the file or folder, or shorten its name.")
    return display(f"{text} {elide_middle(os.path.basename(path))}") if path else text


def elide_to_width(name: str, fits: Callable[[str], bool]) -> str:
    """The longest ``elide_middle`` cut of ``name`` that ``fits`` accepts (``name`` itself when
    it fits; the 12-character cut when nothing does). No Tk."""
    if fits(name):
        return name
    lo, hi = 12, len(name) - 1
    best = elide_middle(name, lo)
    while lo <= hi:
        mid = (lo + hi) // 2
        cut = elide_middle(name, mid)
        if fits(cut):
            best, lo = cut, mid + 1
        else:
            hi = mid - 1
    return best


def fit_tree_cell(tree: Any, column: str, text: str, tags: tuple[str, ...] = ()) -> str:
    """``text`` cut in the middle so it fits ``column`` of a Treeview. ttk cuts a long cell at
    its right edge with no ellipsis, which hid the end and the extension of a long file name in
    the Queue (round-2 real-click test, 2026-10-21). A row tag's font wins over the tree's.
    ``text`` comes back unchanged from a tree without columns (test doubles)."""
    if not callable(getattr(tree, "column", None)):
        return text
    try:
        width = int(tree.column(column, "width")) - px(14)  # the cell's own padding
        if width <= 0:
            return text
        spec = ""
        for tag in tags:
            spec = str(tree.tag_configure(tag, "font")) or spec
        if not spec:
            style = str(tree.cget("style")) or "Treeview"
            spec = str(ttk.Style(tree).lookup(style, "font")) or "TkDefaultFont"
        # refresh() runs every 500 ms: one Font per description per tree, not one per call.
        fonts = tree.__dict__.setdefault("_fit_fonts", {})
        font = fonts.get(spec)
        if font is None:
            if spec in tkfont.names(root=tree):
                font = tkfont.nametofont(spec, root=tree)  # live: follows a later size change
            else:
                font = tkfont.Font(root=tree, font=spec)
            fonts[spec] = font
        return elide_to_width(text, lambda cut: font.measure(cut) <= width)
    except tk.TclError:
        return text


def clock_length(seconds: float) -> str:
    """A recording length as a clock: ``0:07``, ``3:05``, ``1:46:12``. No Tk."""
    s = max(0, int(round(seconds)))
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def _touch(path: str) -> bool:
    """Whether ``path`` is there. On a share that went away the answer can take minutes."""
    try:
        Path(path).stat()
    except (OSError, ValueError):
        return False
    return True


# The window waits this long for an ordinary file, so its line is drawn at once.
_TOUCH_SECONDS = 0.4
_MAX_TOUCHES = 4


class _FileTouch:
    """Ask for the box file on a thread: a share that went away must not hold the window."""

    def __init__(self) -> None:
        self._path = ""
        self._answer: list[bool] = []
        self._slow = False
        self._threads: list[threading.Thread] = []

    @property
    def waiting(self) -> bool:
        """A late answer is due or has come and was not read yet."""
        return bool(self._path)

    @property
    def came(self) -> bool:
        self._threads = [thread for thread in self._threads if thread.is_alive()]
        # A question that found every thread stuck is asked again when one is free.
        return self.waiting and (bool(self._answer) or not self._slow and len(self._threads) < _MAX_TOUCHES)

    def state(self, path: str) -> str:
        """``ready`` to look at the file now, ``wait``, or ``gone`` after a slow failure."""
        if path != self._path or (not self._answer and not self._slow):
            self._path, self._answer, self._slow = path, [], False
            self._threads = [thread for thread in self._threads if thread.is_alive()]
            if len(self._threads) >= _MAX_TOUCHES:
                return "wait"
            answer = self._answer
            thread = threading.Thread(target=lambda: answer.append(_touch(path)), daemon=True,
                                      name="ready-file-touch")
            try:
                thread.start()
            except RuntimeError:
                logger.warning("Could not start the file check", exc_info=True)
                return "wait"
            self._threads.append(thread)
            thread.join(_TOUCH_SECONDS)
            self._slow = not answer
        if not self._answer:
            return "wait"
        found, slow = self._answer[0], self._slow
        self.forget()
        return "gone" if slow and not found else "ready"

    def forget(self) -> None:
        self._path, self._answer, self._slow = "", [], False


def file_ready_state(text: str, duration: float | None = None, *, probe: bool = True) -> tuple[str, str]:
    """What the File or video link box holds, for the line next to the Transcribe button.

    ``("empty" | "link" | "file" | "missing" | "not_media", line)``: an audio or video file
    that exists or a link makes the button the blue primary action; nothing, a path that is
    not a file, or a file that is not audio or video (a README picked by mistake) keeps it
    plain, so the user can see whether the app has something to transcribe. ``duration``
    (seconds, from ffprobe) adds the recording's length to a file's line, so the user knows
    which recording it is and roughly how long the job takes. With ``probe=False``,
    uncached files that need ffprobe return ``("checking", "")``. No Tk.
    """
    import os

    from app.app import _clean_pasted_path, _cloud_advice, _cloud_placeholder
    from core.watcher import cached_transcribable, is_transcribable

    path = _clean_pasted_path(text or "")
    if not path:
        return "empty", ""
    if path.startswith(("http://", "https://")) and not distribution.is_store_build():
        return "link", _("Link: it downloads first, then transcribes.")
    if not os.path.isfile(path):
        if too_long_for_windows(path):
            return "missing", path_too_long_text()
        return "missing", _("File not found: check the path, or click Browse files...")
    if _cloud_placeholder(path):
        return "missing", _cloud_advice()
    transcribable = is_transcribable(path) if probe else cached_transcribable(path)
    if transcribable is None:
        return "checking", ""
    if not transcribable:
        return "not_media", _("{name} is not an audio or video file.", name=elide_middle(os.path.basename(path)))
    try:
        size = _fmt_bytes(os.path.getsize(path))
    except OSError:
        size = "?"
    name = elide_middle(os.path.basename(path))
    if duration:
        return "file", _("Ready: {name} ({length}, {size})", name=name, length=clock_length(duration),
                         size=size)
    return "file", _("Ready: {name} ({size})", name=name, size=size)


def running_job_line(box_text: str, queue: "list[Any]") -> "tuple[Any, str]":
    """The running job the Transcribe tab shows in place of its Ready line, and that line.

    After Transcribe the line kept saying "Ready: talk.mp3" while talk.mp3 was being
    transcribed, so a user back on the tab saw no sign of the job (deep review, 2026-10-21).
    A running or paused job counts when the box holds its file, or when the box is empty
    (several files picked with Browse never enter it); a new file in the box keeps its own
    Ready line. Jobs a finished download started belong to the Download tab. ``(None, "")``
    when nothing applies. No Tk.
    """
    import math
    import os

    from app.app import _clean_pasted_path
    from app.domain.speed_text import time_left_text

    if not isinstance(queue, (list, tuple)):
        return None, ""  # a stand-in without a queue (window tests that stub the App)
    jobs = [t for t in queue
            if getattr(t, "status", "") in ("running", "paused") and getattr(t, "source_download", None) is None]
    for job in jobs:
        if job.status == "running" and not getattr(job, "paused", False) and getattr(job, "stall_text", ""):
            return job, job.stall_text
    if not jobs:
        return None, ""
    path = _clean_pasted_path(box_text or "")
    if path:
        key = os.path.normcase(os.path.abspath(path))
        jobs = [t for t in jobs if os.path.normcase(os.path.abspath(t.file_path)) == key]
        if not jobs:
            return None, ""
    # A running job before a paused one: it is the one moving.
    job = next((t for t in jobs if t.status == "running" and not getattr(t, "paused", False)), jobs[0])
    name = elide_middle(os.path.basename(job.file_path))
    percent = int(getattr(job, "progress", 0) or 0)
    if job.status == "paused" or getattr(job, "paused", False):
        return job, _("Paused: {name} — {percent}%", name=name, percent=percent)
    if percent == 0 and (stage := _opening_stage(job)):
        import time
        started = getattr(job, "start_time", None)
        clock = f" · {clock_length(int(time.time() - started))}" if started else ""
        return job, display(f"{stage}{clock} — {name}")
    eta = getattr(job, "live_eta_s", None)
    if eta is None or not math.isfinite(eta) or eta <= 0:
        return job, _("Transcribing {name} — {percent}%", name=name, percent=percent)
    if eta < 60:
        return job, _("Transcribing {name} — {percent}%, under 1 min left", name=name, percent=percent)
    return job, _("Transcribing {name} — {percent}%, about {time_left}", name=name, percent=percent,
                  time_left=time_left_text(eta))


def _same_path(a: str, b: str) -> bool:
    """Whether two paths name the same file, as far as their text tells. No Tk."""
    import os

    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def can_resume(task: Any) -> bool:
    """Whether an ended job left saved work behind: the worker names it once it has stopped."""
    return getattr(task, "status", "") in ("error", "cancelled") and bool(
        getattr(task, "resume_checkpoint_id", "") or getattr(task, "resume_legacy_digest", "")
        or (getattr(task, "separate_channels", False) and getattr(task, "channel_saved", False)))


def show_transcribe_resume(task: Any) -> bool:
    return getattr(task, "status", "") == "cancelled" or (
        getattr(task, "status", "") == "error" and getattr(task, "resume", False) and can_resume(task))


def resume_pending(task: Any, workers: "list[dict[str, Any]]") -> bool:
    """Whether a cancelled job is still on its worker, which is saving what Resume continues from."""
    return (getattr(task, "status", "") == "cancelled" and not can_resume(task)
            and any(worker.get("task") is task for worker in workers))


def runs_without_wanted_gpu(task: Any, workers: "list[dict[str, Any]]") -> bool:
    """Whether the worker of this job wanted the graphics card and ended on the processor. No Tk."""
    return task is not None and any(
        worker.get("task") is task and bool(worker.get("downgraded"))
        and str(worker.get("device") or "").lower() == "cpu"
        and str(worker.get("requested_device") or "").lower() != "cpu" for worker in workers)


def transcribe_job(box_text: str, queue: "list[Any]",
                   workers: "list[dict[str, Any]] | None" = None) -> "tuple[Any, str, bool]":
    """The job the Transcribe tab shows below its button, its line, and whether it failed.

    The running or paused job of :func:`running_job_line`; else one that waits for its turn; else,
    with a new file in the box, whatever job this tab started that still runs, so it never looks
    as if nothing were going on. A failed job counts only while the box still holds its file, and
    so does a cancelled one that can be resumed, now or once one of ``workers`` has saved it: a new
    start would begin at 0 again.
    ``(None, "", False)`` when there is none. No Tk.
    """
    import os

    from app.app import _clean_pasted_path

    job, line = running_job_line(box_text, queue)
    if job is not None:
        return job, line, False
    if not isinstance(queue, (list, tuple)):
        return None, "", False
    mine = [t for t in queue if getattr(t, "source_download", None) is None]
    path = _clean_pasted_path(box_text or "")
    key = os.path.normcase(os.path.abspath(path)) if path else ""
    same = [t for t in mine if key and os.path.normcase(os.path.abspath(t.file_path)) == key]
    waiting = next((t for t in (same or ([] if key else mine)) if getattr(t, "status", "") == "waiting"), None)
    if waiting is not None:
        name = elide_middle(os.path.basename(waiting.file_path))
        return waiting, display(name + ": " + _status_text("waiting")), False
    if same and getattr(same[-1], "status", "") == "error":
        task = same[-1]
        reason = queue_failure_line([task])
        if getattr(task, "resume", False) and getattr(task, "progress", 0):
            reason = f"{queue_status_cell(task)} · {reason}"
        return task, about_file(task.file_path, reason), True
    if same and getattr(same[-1], "status", "") == "cancelled" and (
            can_resume(same[-1]) or resume_pending(same[-1], workers or [])):
        return same[-1], _("{name}: cancelled at {percent}%",
                           name=elide_middle(os.path.basename(same[-1].file_path)),
                           percent=int(getattr(same[-1], "progress", 0) or 0)), False
    job, line = running_job_line("", queue)
    return job, line, False


def empty_state_headline(dnd_ready: bool, has_sample: bool) -> str:
    """The empty Transcribe tab's headline; it names only what this install can do.

    Drag-and-drop needs the optional tkinterdnd2 package and the sample clip needs
    its bundled file, so each phrase appears only when it works. Pure (no Tk).
    One whole sentence per case, so a translation can order it freely.
    """
    if distribution.is_store_build():
        return _("Choose an audio or video file.")
    if dnd_ready:
        if has_sample:
            return _("Drop a file here, paste a link, or try the sample")
        return _("Drop a file here or paste a link")
    if has_sample:
        return _("Pick a file, paste a link, or try the sample")
    return _("Pick a file or paste a link")


def sync_transcribe_empty_state(app: "App") -> None:
    """The drop area: its hints while the queue is empty, only its headline and Browse later."""
    frame = getattr(app, "transcribe_empty_state", None)
    if frame is None:
        return
    # A finished sample opens its result automatically. Keep the button
    # available for another run without bringing back the hints.
    show_sample = bool(app.transcribe_has_sample) and all(
        getattr(task, "open_when_done", False) and task.status == "finished"
        for task in app.queue
    )
    headline = empty_state_headline(bool(getattr(app, "_dnd_ready", False)), show_sample)
    # App.refresh() calls this every 500 ms. Writing the unchanged text still fires the
    # label's variable trace and redraws it, which kept an idle window busy on macOS (about
    # 38% of a core, measured). Write on change only.
    if app.transcribe_empty_headline_var.get() != headline:
        app.transcribe_empty_headline_var.set(headline)
    sample_row = getattr(app, "transcribe_sample_row", None)
    if app.queue:
        if frame.winfo_manager():
            frame.pack_forget()
    elif not frame.winfo_manager():
        frame.pack(fill="x", before=app.transcribe_browse_row)
    if sample_row is not None:
        if show_sample and not sample_row.winfo_manager():
            sample_row.pack(**rtl_layout.pack_kw(sample_row, side="left", padx=(8, 0)))
        elif not show_sample and sample_row.winfo_manager():
            sample_row.pack_forget()


def _check_diarization_availability(app: "App", check: ttk.Checkbutton) -> None:
    """Resolve the optional native component without holding up tab setup."""
    delivery = WidgetResult(check, app.post_to_main)

    def apply(available: bool, reason: str | None) -> None:
        # The checkbutton is the ticket for this particular tab build.
        if (getattr(app, "_closing", False) is True
                or app.diarization_check is not check or not check.winfo_exists()):
            return
        if available:
            check.state(["!disabled"])
        else:
            check.state(["disabled"])
            app.diarization_var.set(False)
            check.configure(text=_("Identify speakers (unavailable)"))
            if reason is None:
                reason = _("speaker identification is not installed (the optional sherpa-onnx part)")
            # A long model path belongs in the tooltip rather than the row.
            bind_tooltip(check, _("Unavailable: {reason}", reason=reason))
        app._sync_diarization_speakers_option()

    def worker() -> None:
        try:
            from core import diarization

            available = diarization.is_available()
            reason = "" if available else diarization.availability_reason()
        except Exception:  # noqa: BLE001
            available, reason = False, None
        delivery.post(lambda: apply(available, reason))

    try:
        threading.Thread(target=worker, name="diarization-availability", daemon=True).start()
    except RuntimeError:
        delivery.cancel()
        logger.exception("Could not start the diarization availability check")
        apply(False, None)


def _build_speaker_controls(
    app: "App", opts_toggles: ttk.Frame, opts_line2: ttk.Frame, auto_label: str,
) -> None:
    # Feature toggles — friendly phrasing instead of "diarization" /
    # "Word timestamps". The research's vocabulary mapping: Aiko ships
    # "Produce timestamps" and "Skip silent parts"; speaker-detection
    # is universally framed as "Identify / detect speakers".
    def _on_diar_check_changed() -> None:
        app._save_transcribe_prefs()
        app._sync_diarization_speakers_option()

    app.diarization_check = ttk.Checkbutton(
        opts_toggles,
        text=_("Identify speakers"),
        variable=app.diarization_var,
        command=_on_diar_check_changed,
    )
    app.diarization_check.state(["disabled"])
    app.diarization_check.pack(side="left", padx=(0, 4))

    app.diarization_help_icon = help_icon(
        opts_toggles,
        _("Splits the transcript by who is speaking (SPEAKER_00, SPEAKER_01, "
          "...). Adds processing time and needs the optional sherpa-onnx "
          "component to be installed."),
    )
    app.diarization_help_icon.pack(side="left", padx=(0, 20))

    app.diarization_speakers_label = ttk.Label(opts_line2, text=_("Speakers:"))
    app.diarization_speakers_label.pack(side="left")
    # diarization_speakers_var keeps "Auto" or a number (App saves it as -1 or the count).
    speaker_values = [auto_label] + [str(i) for i in range(2, 11)]
    app.diarization_speakers_combo = ttk.Combobox(
        opts_line2,
        textvariable=translated_choice_var(
            opts_line2, app.diarization_speakers_var, {"Auto": auto_label}),
        values=speaker_values,
        state="readonly",
        width=5,
    )
    app.diarization_speakers_combo.pack(side="left", padx=(6, 2))
    app.diarization_speakers_combo.bind(
        "<<ComboboxSelected>>", lambda _e: app._save_transcribe_prefs()
    )
    bind_tooltip(
        app.diarization_speakers_combo,
        _("Force the detector to find exactly this many people, or leave on Auto.")
    )

    app._sync_diarization_speakers_option()


def _pair_work(app: Any, work: Callable[[], Any], done: Callable[[Any], None],
               failed: Callable[[Exception], None]) -> None:
    def run() -> None:
        try:
            result = work()
        except Exception as error:
            app.post_to_main(lambda reason=error: failed(reason))
        else:
            app.post_to_main(lambda: done(result))

    threading.Thread(target=run, daemon=True).start()


def _build_destination(app: Any, row: ttk.Frame, local: ttk.Frame, options: ttk.Frame) -> None:
    from app.dialogs.ask_text import ask_text
    from core import lan_pair as pair, offline
    from core.backends.lan_speech import Refused

    target = pair.Target()
    label = ttk.Label(row, text=_("Run on"))
    choice = ttk.Combobox(row, state="readonly", width=17)
    pairing = ttk.Frame(options)
    pairing.pack(fill="x", pady=(tokens.SPACE_SM, 0))
    action = ttk.Button(pairing, text=_("Pair computer…"))
    action.pack(side="left")
    forget = ttk.Button(pairing, text=_("Forget"))
    remote = ttk.Label(local.master, text="", anchor="w", wraplength=px(800))

    def show(updated: pair.Target | None = None, *, initial: bool = False) -> None:
        nonlocal target
        target = updated if updated is not None else pair.destination()
        app._lan_selected, app._lan_code = target.selected, target.code
        app._lan_name, app._lan_model = target.name, target.model
        values = [_("This computer")]
        if target.name:
            values.append(target.name)
            label.pack(**rtl_layout.pack_kw(label, side="left", padx=(tokens.SPACE_MD, tokens.SPACE_SM)))
            choice.pack(**rtl_layout.pack_kw(choice, side="left"))
            forget.pack(**rtl_layout.pack_kw(forget, side="left", padx=tokens.SPACE_SM))
        else:
            label.pack_forget()
            choice.pack_forget()
            forget.pack_forget()
        choice.configure(values=values)
        choice.current(int(target.selected))
        # A running job may refresh its destination while a pairing request is pending.
        if updated is None:
            choice.configure(state="readonly")
            action.configure(state="normal")
            forget.configure(state="normal")
        if target.selected:
            local.pack_forget()
            remote.configure(text=_("Transcribe sends audio to {host} (Faster-Whisper · {model}). Results are saved here.", host=target.name, model=target.model))
            remote.pack(fill="x", after=row, pady=(8, 0))
        else:
            remote.pack_forget()
            local.pack(fill="x", after=row, pady=(8, 0))
        if not initial or target.selected:
            app.sync_transcribe_languages()
        if not initial:
            app._sync_translate_option()
            app._refresh_language_model_hint()

    def lock() -> None:
        for widget in (choice, action, forget):
            widget.configure(state="disabled")

    def invalidate() -> None:
        app._lan_epoch = vars(app).get("_lan_epoch", 0) + 1
        app._lan_code = ""
        for task in list(app.queue):
            if getattr(task, "lan_host", ""):
                task.lan_code = ""
                if task.status in ("running", "waiting"):
                    app.cancel(task)

    def error(exc: Exception) -> None:
        show()
        reason = str(exc) if isinstance(exc, Refused) else _("Check the private code.")
        if offline.is_offline() or isinstance(exc, offline.OfflineModeError):
            reason = _("Offline mode is on")
        elif isinstance(exc, OSError):
            reason = _("Could not connect. Check that both computers are on the same network and the firewall allows the connection.")
        messagebox.showerror(_("Speech server"), reason, parent=app)

    def choose(event: Any) -> None:
        try:
            pair.save_target(target, choice.current() == 1)
        except OSError:
            messagebox.showerror(_("Speech server"), _("Could not save your choice."), parent=app)
        show()

    def enter() -> None:
        invite = ask_text(app, _("Pair computer…"),
                          _("On the faster computer, open Phone access and choose Let my other computer use this one. Paste its private code here."), private=True)
        if not invite:
            return
        lock()

        def confirm(identity: tuple[str, str]) -> None:
            host, model = identity
            if not messagebox.askyesno(
                    _("Speech server"), _("Send audio to {host}?", host=host),
                    detail=_("Faster-Whisper · {model}\nNew files will go there until you choose This computer.",
                             model=model), default="no", parent=app):
                show()
                return
            invalidate()
            _pair_work(app, lambda: pair.connect(invite.strip(), host, model), lambda result: show(), error)

        _pair_work(app, lambda: pair.preview(invite.strip()), confirm, error)

    def remove() -> None:
        lock()
        invalidate()

        def warn(exc: Exception) -> None:
            show()
            if target.code:
                app._lan_selected = False
                app._lan_code = ""
                choice.current(0)
                reason = _("Could not forget this pairing. Check file permissions and try again.")
            else:
                reason = _("Also choose Forget on the other computer.")
            messagebox.showerror(_("Speech server"), reason, parent=app)

        _pair_work(app, lambda: pair.disconnect(target), lambda result: show(), warn)

    choice.bind("<<ComboboxSelected>>", choose)
    action.configure(command=enter)
    forget.configure(command=remove)
    app._lan_refresh = show
    show(initial=True)


def local_queue_busy(app: Any) -> bool:
    return any(t.status in ("waiting", "running", "paused", "cancelling")
               for t in list(vars(app).get("queue", ())) if not getattr(t, "lan_host", ""))


def _build_sharing(app: Any, parent: ttk.Frame) -> None:
    from core import lan_pair as pair, offline

    def busy() -> bool:
        web = vars(app).get("_server_handle")
        return bool(web and web.active_jobs()) or local_queue_busy(app)

    sharing = app._lan_sharing = pair.Sharing(
        busy, lambda: bool((web := vars(app).get("_server_handle")) and web.is_running()))
    notice = ""
    changing = False
    retry_at = 0.0
    ttk.Label(parent, text=_("Computer pairing"), font=fonts.font(parent, "title")).pack(anchor="w")
    row = ttk.Frame(parent)
    row.pack(fill="x", pady=(4, 0))
    start = _("Let my other computer use this one")
    toggle = ttk.Button(row, text=start, command=lambda: change(
        (lambda: sharing.close(disable=True)) if sharing.enabled else sharing.start))
    toggle.pack(side="left")
    status = ttk.Label(row)
    status.pack(side="left", padx=8)
    stop = ttk.Button(row, text=_("Stop incoming transcription"),
                      command=lambda: sharing.server and sharing.server.manager.cancel_lan())
    forget = ttk.Button(row, text=_("Forget"), command=lambda: change(sharing.forget))
    new = ttk.Button(row, text=_("New code"), command=sharing.new_code)
    ttk.Label(parent, text=_("If your system asks to allow the connection, click Allow."),
              wraplength=px(800), justify="left").pack(anchor="w", pady=(tokens.SPACE_XS, 0))
    note = ttk.Label(parent, wraplength=px(800), justify="left")
    note.pack(anchor="w", pady=4)
    code = ttk.Frame(parent)
    value = tk.StringVar(value="")
    ttk.Label(code, textvariable=value, wraplength=px(580), justify="left").pack(side="left")

    def copy() -> None:
        if sharing.invite:
            app.clipboard_clear()
            app.clipboard_append(sharing.invite)

    ttk.Button(code, text=_("Copy private code"), command=copy).pack(side="left", padx=8)

    def show() -> None:
        running = sharing.server is not None
        toggle.configure(text=_("Stop sharing this computer") if sharing.enabled else start)
        status.configure(text=sharing.name)
        for button, visible in ((stop, sharing.active()), (forget, bool(sharing.name)),
                                (new, running and not sharing.invite)):
            if visible:
                button.pack(side="left", padx=4)
            else:
                button.pack_forget()
        if sharing.invite:
            note.configure(text=_("Send the code privately to your laptop. Paste it in Transcribe → More options → Pair computer…"))
            if value.get() != sharing.invite:
                value.set(sharing.invite)
            code.pack(fill="x", after=note, pady=(0, 8))
        else:
            if value.get():
                value.set("")
            code.pack_forget()
            note.configure(text=notice or (_("Your paired computer can send audio here over an encrypted connection without starting web access.")
                           if not running or sharing.name else _("Choose New code to pair a computer.")))

    def tick() -> None:
        if vars(app).get("_closing"):
            return
        if (sharing.enabled and not sharing.server and not changing
                and time.monotonic() >= retry_at and not offline.is_offline()):
            change(sharing.start, automatic=True)
        show()
        row.after(750, tick)

    def change(work: Callable[[], Any], *, automatic: bool = False) -> None:
        nonlocal changing
        changing = True
        toggle.configure(state="disabled")
        forget.configure(state="disabled")
        new.configure(state="disabled")

        def finish(result: Any) -> None:
            nonlocal changing, notice
            changing = False
            notice = ""
            for button in (toggle, forget, new):
                button.configure(state="normal")
            show()

        def fail(error: Exception) -> None:
            nonlocal notice, retry_at
            finish(None)
            reason = _("Connect to your home network and select an installed Faster-Whisper model.")
            if offline.is_offline():
                reason = _("Offline mode is on")
            elif isinstance(error, pair.ModelSelectionError):
                reason = _("Choose a downloaded Whisper model in More options.")
            elif isinstance(error, OSError) and (
                    error.errno in (errno.EADDRINUSE, 10048) or getattr(error, "winerror", None) == 10013):
                reason = _("The sharing port is busy. Close the other app using it.")
            elif isinstance(error, OSError):
                reason = _("Check your network and free disk space.")
            if automatic:
                notice = reason
                retry_at = time.monotonic() + 15
                show()
                return
            messagebox.showerror(_("Speech server"), reason, parent=app)

        _pair_work(app, work, finish, fail)

    tick()


def build_transcribe_tab(app: "App", parent: ttk.Frame) -> None:
    """Beginner-friendly Transcribe tab.

    Layout philosophy comes from researching MacWhisper / Aiko / Vibe /
    OpenWhispr / Buzz / WhisperUI in May 2026. The pattern
    every well-loved offline app converges on is:

      1. A *hero drop-zone* takes the visual centre of the tab — it's
         both the empty state and the primary affordance.
      2. *Two* visible controls beneath: the language picker and the
         Accuracy level (Fast / Balanced / Best, ``core/accuracy.py``).
      3. *One* prominent primary CTA — sv_ttk's ``Accent.TButton``
         style + ``ipady`` so it's ~2× the visual weight of Browse.
      4. *Everything else hidden*: the feature toggles (identify
         speakers, per-word timestamps, English translation, time
         range, mixed languages) behind a closed "More options"
         disclosure, and the expert settings (VAD knobs, device /
         compute backend, hotwords, output formats, watched folder,
         telemetry, engine and model pickers) behind the "Advanced
         settings…" button. None of these strings (``VAD``,
         ``compute``, ``device``, ``hotwords``) appear on the main
         canvas — the research's #1 anti-pattern.

    Note for maintainers: every ``*_var`` that lived in the old layout
    is still created here so the config save path + the hermetic test
    suite don't need to know the UI was rebuilt. Vars without a
    matching widget are simply not packed.
    """
    from app.domain.languages import WHISPER_LANGUAGES, transcribe_language_names

    # ── all vars created up-front (some have no UI surface; they're
    #     still referenced by config save + test suite + Advanced
    #     dialog, so we initialise them either way) ───────────────────
    store = distribution.is_store_build()
    app.fv = tk.StringVar()
    app.vad_enabled_var = tk.BooleanVar(
        value=bool(app.app_config.get("vad_enabled", True))
    )
    app.word_timestamps_var = tk.BooleanVar(
        value=effective_word_timestamps(app.app_config)
    )
    app.translate_var = tk.BooleanVar(
        value=bool(app.app_config.get("translate_to_english", False))
    )
    # Keep the preference available to saves and presets while the checkbox
    # is disabled. Applying a preset during the probe may update this value.
    app.diarization_var = tk.BooleanVar(
        value=bool(app.app_config.get("diarization_enabled", False))
    )
    _speakers_val = app.app_config.get("diarization_num_speakers", -1)
    if type(_speakers_val) is not int or (_speakers_val not in range(2, 11) and _speakers_val != -1):
        logger.warning("Invalid speaker count %r; defaulting to Auto", _speakers_val)
        _speakers_val = -1
    app.diarization_speakers_var = tk.StringVar(
        value="Auto" if _speakers_val == -1 else str(_speakers_val)
    )
    # Always start at "Auto" — the language is deliberately NOT restored
    # from config (user request: every launch defaults to auto-detect).
    # An engine with one language refuses "Auto", so watched folders would fail after a restart.
    app.transcribe_lang_var = tk.StringVar(value=startup_language(app.app_config))
    # Mixed-language audio (experimental): off on every launch, like the language.
    app.mixed_lang_var = tk.BooleanVar(value=False)
    app.transcribe_lang2_var = tk.StringVar(value="English")
    app.hotwords_var = tk.StringVar(value=str(app.app_config.get("hotwords", "")))

    # ── Row 0: hero drop zone ─────────────────────────────────────────
    drop_zone = ttk.Frame(parent, style="Card.TFrame", padding=tokens.SPACE_LG, cursor="hand2")
    app.transcribe_drop_zone = drop_zone
    drop_zone.grid(
        row=0, column=0, columnspan=3, sticky="ew",
        padx=15, pady=(tokens.SPACE_SM, tokens.SPACE_SM),
    )
    # The headline and Browse stay as long as the tab does; the hint under the headline and the
    # sample are for a new user only (sync_transcribe_empty_state, called from App.refresh).
    from core.sample_clip import bundled_clip_path

    app.transcribe_has_sample = bool(bundled_clip_path())
    app.transcribe_empty_headline_var = tk.StringVar(
        value=empty_state_headline(False, app.transcribe_has_sample)
    )
    headline = ttk.Label(
        drop_zone,
        textvariable=app.transcribe_empty_headline_var,
        font=fonts.font(drop_zone, "title"),
        anchor="center",
        justify="center",
    )
    headline.pack(fill="x", pady=(0, tokens.SPACE_SM))
    empty_state = ttk.Frame(drop_zone)
    app.transcribe_empty_state = empty_state
    formats = ttk.Label(
        empty_state,
        text=translate(EMPTY_STATE_FORMATS),
        foreground=tokens.themed(tokens.TEXT_MUTED),
        anchor="center",
        justify="center",
    )
    formats.pack(fill="x", pady=(0, tokens.SPACE_MD))
    empty_state.pack(fill="x")
    browse_row = ttk.Frame(drop_zone)
    app.transcribe_browse_row = browse_row
    browse_row.pack()
    browse_btn = ttk.Button(browse_row, text=_("Browse files..."), command=app.browse)
    browse_btn.pack(side="left")
    app.transcribe_browse_btn = browse_btn
    ttk.Button(browse_row, text=_("Add a folder"), command=lambda: app.browse_folder()).pack(
        side="left", padx=(tokens.SPACE_SM, 0))
    # The whole area is the target, not only its button.
    def pressed(event: "tk.Event[Any]") -> None:
        if sys.platform == "darwin" and getattr(getattr(app, "_live_captions", None), "_drag", None):
            return  # Aqua can also report the same press inside the covered drop zone.
        # On a Mac, Tk hands a drag that begins in the corner of the caption window to this area, as a press far outside it.
        if 0 <= event.x < event.widget.winfo_width() and 0 <= event.y < event.widget.winfo_height():
            app.browse()

    for surface in (drop_zone, headline, empty_state, formats, browse_row):
        surface.bind("<Button-1>", pressed, add="+")
    if not store:
        help_icon(
            browse_row,
            _("Pick an audio or video file to transcribe locally (mp3, wav, mp4, "
              "mkv, and most other common formats). The file is processed on "
              "this machine and never leaves it unless you pick a cloud engine "
              "in Advanced settings."),
        ).pack(side="left", padx=(6, 0))
    # The sample comes second: picking your own file is the main action (it sat above
    # Browse: screenshot review, 2026-10-21). Shown and hidden with the empty state.
    sample_row: ttk.Frame | None = None
    if app.transcribe_has_sample:
        sample_row = ttk.Frame(browse_row)
        ttk.Button(sample_row, text=_("Try it now (sample clip)"), command=app.try_sample_clip).pack()
        sample_row.pack(side="left", padx=(8, 0))
    app.transcribe_sample_row = sample_row

    # ── Row 1: file path display (always visible — shows what's selected) ─
    file_row = ttk.Frame(parent)
    file_row.grid(
        row=1, column=0, columnspan=3, sticky="ew",
        padx=15, pady=(2, 8),
    )
    # "Selected file" hid that a link works here too (screenshot review, 2026-10-21).
    ttk.Label(file_row, text=_("Input") if store else _("File or video link:")).pack(side="left")
    file_entry = ttk.Entry(file_row, textvariable=app.fv)
    file_entry.pack(side="left", fill="x", expand=True, padx=(8, 0))
    app.file_entry = file_entry  # App._show_file scrolls it to the end of a long path
    # Enter after pasting a path or link starts it, as the Transcribe button does (it did
    # nothing: code review, 2026-10-21).
    _start_with_enter(file_entry, app.add)

    # ── Engine + model pickers: built as before, never shown. The Accuracy
    #     row below (Fast / Balanced / Best) is the plain way to pick a model
    #     and Advanced settings has both pickers; a dropdown of engine names
    #     and one of model sizes read as expert knobs on the first tab
    #     (screenshot review, 2026-10-21). Their vars, combos and status
    #     lines keep existing: App's refresh/sync methods, the Advanced
    #     dialog and the tests read them (a later cleanup removes them).
    #     An engine that can't run until the user sets it up (missing key,
    #     missing package) is marked "⚠" in the dropdown itself —
    #     ttk.Combobox can't grey one entry, so the marker + the status line
    #     + the hover help carry the reason instead. ─────────────────────
    from core.backends import availability as _eng
    from core.model_manager import DEFAULT_MODEL_SLUG, catalog_models

    engine_frame = ttk.Frame(parent)
    app.transcribe_expert_frame = engine_frame  # not gridded on purpose
    engine_row = ttk.Frame(engine_frame)
    engine_row.pack(fill="x")
    model_row = ttk.Frame(engine_frame)
    model_row.pack(fill="x", pady=(6, 0))

    ttk.Label(engine_row, text=_("Engine:")).pack(side="left")
    # Cheap readiness only (no heavy backend imports on the UI thread); a
    # deep probe of the current pick refines this shortly after startup.
    _engine_options = _eng.engine_options(app.app_config, deep=False)
    _current_engine_value = _eng.normalise_engine(
        app.app_config.get("transcribe_backend")
    )
    _current_engine_label = next(
        (
            opt.display_label
            for opt in _engine_options
            if opt.value == _current_engine_value
        ),
        _engine_options[0].display_label,
    )
    app.transcribe_engine_var = tk.StringVar(value=_current_engine_label)
    engine_combo = ttk.Combobox(
        engine_row,
        textvariable=app.transcribe_engine_var,
        values=[opt.display_label for opt in _engine_options],
        state="readonly",
        width=combo_width([opt.display_label for opt in _engine_options]),
    )
    engine_combo.pack(side="left", padx=(6, 8))
    app.transcribe_engine_combo = engine_combo
    if not any(opt.ready for opt in _engine_options):
        # No engine has any usable path — the documented fallback for a
        # combobox whose entries can't be disabled individually.
        engine_combo.configure(state="disabled")
    help_icon(
        engine_row,
        lambda: _(
            "Which transcription engine to use. Offline engines "
            "(Faster-Whisper, whisper.cpp, NVIDIA Parakeet) run entirely on "
            "this machine; the two cloud engines upload your audio to "
            "Google. Set up keys/models for each in Advanced settings.\n\n{summary}",
            summary=_eng.engine_status_summary(
                app.app_config,
                deep=False,
                statuses=getattr(app, "_engine_deep_statuses", None),
            ),
        ),
    ).pack(side="left", padx=(0, 8))
    engine_combo.bind("<<ComboboxSelected>>", lambda _e: app._on_engine_selected())
    app.engine_status_var = tk.StringVar(value="")
    app.engine_status_label = ttk.Label(
        engine_row, textvariable=app.engine_status_var, foreground=tokens.themed(tokens.TEXT_MUTED),
    )
    app.engine_status_label.pack(side="left")
    # Cheap readiness probe for the initial selection (no heavy import).
    app._refresh_engine_status()

    # Model picker — which Whisper model size the Faster-Whisper engine
    # above loads (tiny/base/.../large-v3/turbo/...). Same catalog + slug
    # as Advanced settings' "Whisper model" picker; either one can change
    # it and both stay in sync (see App._refresh_model_selector).
    ttk.Label(model_row, text=_("Model:")).pack(side="left")
    _model_labeled = catalog_models(app.app_config)
    app._transcribe_model_label_to_slug = {slug_lbl[1]: slug_lbl[0] for slug_lbl in _model_labeled}
    _model_slug_to_label = {slug: lbl for slug, lbl in _model_labeled}
    _current_model_slug = str(
        app.app_config.get("whisper_model") or DEFAULT_MODEL_SLUG
    )
    app.transcribe_model_var = tk.StringVar(
        value=_model_slug_to_label.get(
            _current_model_slug, _model_labeled[0][1] if _model_labeled else ""
        )
    )
    model_combo = ttk.Combobox(
        model_row,
        textvariable=app.transcribe_model_var,
        values=[lbl for _slug, lbl in _model_labeled],
        state="readonly",
        width=combo_width([lbl for _slug, lbl in _model_labeled]),
    )
    model_combo.pack(side="left", padx=(6, 8))
    app.transcribe_model_combo = model_combo
    # Owner idea (2026-09-23): recommend a model for this computer's GPU /
    # CPU / memory instead of leaving the size choice to guesswork.
    app.transcribe_model_advisor_btn = ttk.Button(
        model_row, text=_("Best for this PC…"), command=app.open_model_advisor,
    )
    app.transcribe_model_advisor_btn.pack(side="left", padx=(0, 8))
    bind_tooltip(
        app.transcribe_model_advisor_btn,
        _("Checks this computer's NVIDIA GPU (and its memory) or CPU and RAM "
          "and suggests the fastest and the most accurate model that fit."),
    )
    # A disabled combobox still fires Enter/Leave, so this hover text is the
    # reason the picker is greyed out whenever the engine doesn't use it.
    bind_tooltip(model_combo, app._model_picker_disabled_reason)
    help_icon(
        model_row,
        _("Which Whisper model size the Faster-Whisper engine loads — bigger "
          "models are more accurate but slower and use more RAM/VRAM. Not "
          "used by the cloud engines or NVIDIA Parakeet, which have their "
          "own model. Same picker as 'Whisper model' in Advanced settings."),
    ).pack(side="left", padx=(0, 8))
    model_combo.bind("<<ComboboxSelected>>", lambda _e: app._on_model_selected())
    app.model_status_var = tk.StringVar(value="")
    app.model_status_label = ttk.Label(
        model_row, textvariable=app.model_status_var, foreground=tokens.themed(tokens.TEXT_MUTED),
    )
    app.model_status_label.pack(side="left")
    # Cheap on-disk existence check only (no heavy import) — safe to run
    # synchronously, unlike _refresh_engine_status's background probe.
    app._refresh_model_status()
    # Grey the picker out entirely while a non-Faster-Whisper engine is
    # picked (those engines use their own model).
    app._sync_model_picker_for_engine()

    # ── Row 3: quick options. Line 1: Language + Accuracy, with the model's
    #     size note under it. Everything else sits behind a closed "More
    #     options" disclosure (speakers, per-word times, English translation,
    #     time range, mixed languages): a first-time user sees three choices
    #     and the Transcribe button (screenshot review, 2026-10-21). Inside
    #     it the options stay split across lines so a full row of help icons
    #     doesn't overflow the app's default 960px width (pack(side="left")
    #     never wraps — it silently clips instead).
    quick_opts = ttk.Frame(parent)
    quick_opts.grid(
        row=3, column=0, columnspan=3, sticky="ew",
        padx=15, pady=(0, 8),
    )
    opts_line1 = ttk.Frame(quick_opts)
    opts_line1.pack(fill="x")

    ttk.Label(opts_line1, text=_("Language:")).pack(side="left")
    # transcribe_lang_var keeps the English "Auto" or language name (App compares it and
    # looks the code up by name); only the shown labels are translated.
    auto_label = pgettext("language choice", "Auto")
    lang_labels = {"Auto": auto_label}
    # Not the list's own "Automatic" row: it meant the same as "Auto", and the two stood one
    # above the other (click-through test, 2026-10-21).
    lang_labels.update((name, subtitle_language_label(name)) for name, code in SUBTITLE_LANGUAGES if code)
    lang_combo = ttk.Combobox(
        opts_line1,
        textvariable=translated_choice_var(opts_line1, app.transcribe_lang_var, lang_labels),
        state="readonly",
        width=14,
    )

    def sync_languages() -> None:
        names = ["Auto", *transcribe_language_names("faster_whisper" if vars(app).get("_lan_selected") else app.app_config.get("transcribe_backend"))]
        lang_combo.configure(values=[lang_labels[name] for name in names])
        previous = app.transcribe_lang_var.get()
        if previous not in names:
            old_label = lang_labels.get(previous, previous)
            messagebox.showwarning(
                _("Unavailable: {reason}", reason=old_label),
                f"{_('Language:')} {old_label} → {auto_label}", parent=lang_combo.winfo_toplevel(),
            )
            app.transcribe_lang_var.set("Auto")

    app.sync_transcribe_languages = sync_languages
    sync_languages()
    lang_combo.pack(side="left", padx=(6, 4))
    help_icon(
        opts_line1,
        _("Spoken language in the file. Auto detects it from the first few "
          "seconds of audio; picking it explicitly is faster and can be more "
          "accurate for short or noisy clips."),
    ).pack(side="left", padx=(0, 20))
    lang_combo.bind("<<ComboboxSelected>>", lambda _e: app._on_transcribe_language_changed())

    # Accuracy — Fast / Balanced / Best (core/accuracy.py), each a model sized to this
    # computer's memory and the picked language. Picking one changes the model the way
    # the hidden Model picker does (App._on_accuracy_selected); a model that matches no
    # level (picked in Advanced settings, or trained for one language) shows as Custom
    # and is left alone. Another engine shows its name in the note line instead.
    from core import hardware as _hw

    app._accuracy_ram_gb = _hw.system_ram_gb()
    app._accuracy_cores = _hw.physical_cpu_cores()
    app._accuracy_choice = None
    accuracy_frame = ttk.Frame(quick_opts)
    accuracy_frame.pack(fill="x", pady=(tokens.SPACE_SM, 0))
    app.transcribe_accuracy_pick = ttk.Frame(accuracy_frame)
    ttk.Label(app.transcribe_accuracy_pick, text=_("Accuracy:")).pack(side="left", anchor="n", pady=(4, 0))
    app._transcribe_accuracy_label_to_level = {
        _("Fast"): "fast", _("Balanced"): "balanced", _("Best"): "best",
    }
    app.transcribe_accuracy_var = tk.StringVar(master=opts_line1, value="")
    app.transcribe_accuracy_choice = AccuracyChoice(
        app.transcribe_accuracy_pick, app.transcribe_accuracy_var, app._on_accuracy_selected)
    app.transcribe_accuracy_choice.pack(side="left", padx=(8, 0))
    help_icon(
        app.transcribe_accuracy_pick,
        _("How accurate the transcription is, against time and download size. Fast: the "
          "Small model (about 0.5 GB), quick on any computer. Balanced: Large v3 Turbo "
          "(about 1.6 GB), nearly as accurate as Best in a fraction of the time. Best: the "
          "most accurate model measured for the picked language (up to about 3 GB), the "
          "slowest. The picks follow the language and this computer's memory; a model "
          "picked in Advanced settings shows as Custom."),
    ).pack(side="left", anchor="n")
    # In place of the choice while another engine is picked: its model is not Whisper's.
    app.transcribe_engine_note_var = tk.StringVar(master=accuracy_frame, value="")
    app.transcribe_engine_note = ttk.Label(
        accuracy_frame, textvariable=app.transcribe_engine_note_var,
        foreground=tokens.themed(tokens.TEXT_MUTED),
    )

    # "More options": closed on a new install, remembered across restarts
    # (transcribe_more_options_open). Line 1 of the body: the two feature
    # toggles. Line 2: the speaker count, the time range and the English
    # translation. Line 3: mixed-language audio. Line 4: the model behind the
    # accuracy, the presets and the advanced settings.
    more = Disclosure(
        quick_opts, _("More options"), config=lambda: app.app_config,
        key="transcribe_more_options_open", on_toggle=app._save_transcribe_prefs,
    )
    app.transcribe_more_options = more
    opts_toggles = ttk.Frame(more.body)
    opts_toggles.pack(fill="x")
    opts_line2 = ttk.Frame(more.body)
    opts_line2.pack(fill="x", pady=(6, 0))
    opts_line3 = ttk.Frame(more.body)
    opts_line3.pack(fill="x", pady=(6, 0))
    note_row = ttk.Frame(more.body)
    note_row.pack(fill="x", pady=(6, 0))
    if not store:
        _build_destination(app, opts_line1, accuracy_frame, more.body)
    app.transcribe_accuracy_note_var = tk.StringVar(master=note_row, value="")
    accuracy_note = ttk.Label(
        note_row, textvariable=app.transcribe_accuracy_note_var,
        foreground=tokens.themed(tokens.TEXT_MUTED), width=1, anchor="w", justify="left",
    )
    # width=1 and fill: it wraps in the room the link and the buttons leave, so a long model name
    # does not push them out of the row.
    accuracy_note.pack(side="left", fill="x", expand=True)
    accuracy_note.bind("<Configure>", lambda e: accuracy_note.configure(
        wraplength=rtl_layout.wrap_width(e.width)), add="+")
    # The model advisor ("Best for this PC…" before) as a small link: same action.
    app.transcribe_accuracy_check_link = ttk.Label(
        note_row, text=_("Check this computer"), foreground=tokens.themed(tokens.LINK),
        cursor="hand2", takefocus=True,
    )
    for key in ("<Button-1>", "<Return>", "<KP_Enter>", "<space>"):
        app.transcribe_accuracy_check_link.bind(key, lambda _e: app.open_model_advisor())
    bind_tooltip(
        app.transcribe_accuracy_check_link,
        _("Best model for this computer") if store else
        _("Checks this computer's NVIDIA GPU (and its memory) or CPU and RAM "
          "and suggests the fastest and the most accurate model that fit."),
    )
    app._refresh_accuracy_row()

    # Each choice keeps its own button, including when that button becomes Back to Whisper.
    app.language_model_dismiss_buttons = []

    def model_offer(slot: int) -> tuple[ttk.Frame, tk.StringVar, ttk.Button]:
        row = ttk.Frame(quick_opts)
        hint = tk.StringVar(value="")
        ttk.Label(
            row, textvariable=hint, foreground=tokens.themed(tokens.TEXT_MUTED),
            wraplength=640, justify="left",
        ).pack(side="left", padx=(0, 8))
        button = ttk.Button(row, text=_("Use it"), command=lambda: app._on_language_model_button(slot))
        button.pack(side="left")
        app.language_model_dismiss_buttons.append(  # shown with an offer only
            ttk.Button(row, text=_("Dismiss"), command=lambda: app._dismiss_language_model(slot)))
        return row, hint, button

    app.language_model_anchor = accuracy_frame
    app.language_model_row, app.language_model_hint_var, app.language_model_button = model_offer(0)
    app.language_model_alternative = model_offer(1)  # a second choice, or the way back beside an offer
    app._refresh_language_model_hint()  # a language model may already be active from an earlier session

    more.pack(fill="x", pady=(8, 0))

    if not store:
        _build_speaker_controls(app, opts_toggles, opts_line2, auto_label)

    ttk.Checkbutton(
        opts_toggles,
        text=_("Per-word timestamps"),
        variable=app.word_timestamps_var,
        command=app._save_transcribe_prefs,
    ).pack(side="left")
    help_icon(
        opts_toggles,
        _("Stores a start/end time for every individual word instead of only "
          "per sentence. Useful for karaoke-style captions or precise "
          "editing; makes the output file larger."),
    ).pack(side="left", padx=(4, 0))

    # Optional time-slice — transcribe only a portion of a long file
    # (e.g. 5 minutes out of a 10-hour recording). 0:00:00 on a side means
    # "unset"; leaving both at 0:00:00 transcribes the whole file.
    app.transcribe_time_range_label = ttk.Label(opts_line2, text=_("Time range:"))
    app.transcribe_time_range_label.pack(side="left")
    app.transcribe_start_time_var = tk.StringVar(value="0:00:00")
    ttk.Entry(opts_line2, textvariable=app.transcribe_start_time_var, width=9).pack(
        side="left", padx=(6, 2)
    )
    ttk.Label(opts_line2, text=pgettext("time range", "to")).pack(side="left")
    app.transcribe_end_time_var = tk.StringVar(value="0:00:00")
    ttk.Entry(opts_line2, textvariable=app.transcribe_end_time_var, width=9).pack(
        side="left", padx=(2, 0)
    )
    # "0:00:00 to 0:00:00" read as an empty range (screenshot review, 2026-10-21): say
    # what it means, and say so in red when a side is not a time at all.
    range_hint_var = tk.StringVar(master=opts_line2, value="")
    range_hint = ttk.Label(opts_line2, textvariable=range_hint_var, foreground=tokens.themed(tokens.TEXT_MUTED))
    range_hint.pack(side="left", padx=(6, 0))

    def _sync_range_hint(*_args: object) -> None:
        line, wrong = time_range_hint(app.transcribe_start_time_var.get(), app.transcribe_end_time_var.get())
        if range_hint_var.get() != line:
            range_hint_var.set(line)
        range_hint.configure(
            foreground=tokens.themed(tokens.DANGER_TEXT) if wrong else tokens.themed(tokens.TEXT_MUTED))

    app.transcribe_start_time_var.trace_add("write", _sync_range_hint)
    app.transcribe_end_time_var.trace_add("write", _sync_range_hint)
    _sync_range_hint()

    # Mixed-language audio (experimental): a recording that switches between two
    # languages. The Language picker above is the first, this one the second.
    mixed_check = ttk.Checkbutton(
        opts_line3, text=_("Mixed-language audio (experimental)"),
        variable=app.mixed_lang_var,
    )
    mixed_check.pack(side="left")
    app.transcribe_lang2_frame = ttk.Frame(opts_line3)
    ttk.Label(app.transcribe_lang2_frame, text=_("Second language:")).pack(side="left")
    # a real language only: no "Automatic" entry for the second one
    lang2_labels = {name: subtitle_language_label(name) for name in WHISPER_LANGUAGES}
    ttk.Combobox(
        app.transcribe_lang2_frame,
        textvariable=translated_choice_var(app.transcribe_lang2_frame, app.transcribe_lang2_var, lang2_labels),
        values=list(lang2_labels.values()),
        state="readonly",
        width=14,
    ).pack(side="left", padx=(6, 0))

    # Said when it is ticked, not only after Transcribe refused the file.
    mixed_hint = ttk.Label(
        more.body, text=_("Mixed-language audio needs the first language picked in Language (not Auto)."),
        foreground=tokens.themed(tokens.WARNING_TEXT), justify="left",
    )

    def _sync_mixed_hint(*_args: object) -> None:
        wanted = bool(app.mixed_lang_var.get()) and app.transcribe_lang_var.get() == "Auto"
        if wanted and not mixed_hint.winfo_manager():
            mixed_hint.pack(**rtl_layout.pack_kw(mixed_hint, anchor="w", pady=(2, 0), after=opts_line3))
        elif not wanted and mixed_hint.winfo_manager():
            mixed_hint.pack_forget()

    app.mixed_lang_var.trace_add("write", _sync_mixed_hint)
    app.transcribe_lang_var.trace_add("write", _sync_mixed_hint)

    def _on_mixed_changed() -> None:
        if app.mixed_lang_var.get():
            app.transcribe_lang2_frame.pack(
                **rtl_layout.pack_kw(app.transcribe_lang2_frame, side="left", padx=(12, 0), after=mixed_check))
        else:
            app.transcribe_lang2_frame.pack_forget()

    mixed_check.configure(command=_on_mixed_changed)
    help_icon(
        opts_line3,
        _("For a recording that switches between two languages, such as a class or an interview. "
          "Pick the first language in Language above (not Auto) and the second one here: each "
          "stretch is then written in whichever of the two it sounds like, instead of translated "
          "into one of them. Works with the faster-whisper engine, not with English translation."),
    ).pack(side="left", padx=(6, 0))
    help_icon(
        opts_line2,
        _("Transcribe only this portion of the file (format H:MM:SS). Leave "
          "both at 0:00:00 to transcribe the whole file."),
    ).pack(side="left", padx=(4, 0))

    # Output in English: Whisper's own translate task (no AI model needed).
    # Greyed out, with the reason on hover, where it cannot work (other
    # engines, turbo, English-only models); see App._sync_translate_option.
    app.translate_check = ttk.Checkbutton(
        opts_line2,
        text=_("Output: English translation"),
        variable=app.translate_var,
        command=app._save_transcribe_prefs,
    )
    app.translate_check.pack(side="left", padx=(24, 0))
    bind_tooltip(
        app.translate_check,
        lambda: app._transcribe_translation_warning()
        or _(
            "Writes English text straight from the speech in one pass, using "
            "Whisper's own translate task (no extra AI model). Output files "
            "get an .en-translated name. Works with multilingual models only."
        ),
    )
    app._sync_translate_option()

    # ── Row 4: the big accent Transcribe CTA + tiny Advanced link ────
    cta_row = ttk.Frame(parent)
    cta_row.grid(
        row=4, column=0, columnspan=3, sticky="ew",
        padx=15, pady=(4, 4),
    )
    transcribe_btn = ttk.Button(
        cta_row,
        text="▶    " + pgettext("button", "Transcribe"),
        command=app.add,
        style="Accent.TButton",
    )
    # ipady doubles the button height; ipadx widens it. Together they
    # give the primary CTA a clear ~2× visual weight over Browse,
    # matching the hero-CTA pattern across MacWhisper / OpenWhispr /
    # WhisperUI.
    transcribe_btn.pack(side="left", ipadx=24, ipady=8)

    # Ready line + button colour (click-through test, 2026-10-21): the button was blue before
    # any file was chosen, so nothing showed that a file was accepted. It is plain until the
    # File or video link box holds an existing file or a link, then blue, with the file's name and
    # size beside it (or why it cannot start). It stays clickable: with an empty box a click
    # opens Browse.
    app.transcribe_ready_var = tk.StringVar(master=parent, value="")
    ready_label = ttk.Label(cta_row, textvariable=app.transcribe_ready_var)
    ready_label.pack(side="left", padx=(12, 0))

    pending_probe: threading.Thread | None = None
    touch = _FileTouch()

    def _probe_ready(path: str, *, check_audio: bool) -> None:
        """Run one ffprobe at a time and redraw the current selection on completion."""
        nonlocal pending_probe
        if pending_probe is not None:
            return

        def _work() -> None:
            from core.watcher import is_transcribable, media_duration

            if check_audio:
                is_transcribable(path)
            else:
                media_duration(path)

        thread = threading.Thread(target=_work, name="ready-line-probe", daemon=True)
        try:
            thread.start()
        except RuntimeError:
            logger.warning("Could not start the file readiness probe", exc_info=True)
        else:
            pending_probe = thread

    # The job started here, where it was started (transcribe_job): a bar, the words with the time
    # left, and Cancel. It takes the button's place while the box still names that job's file;
    # with a new file in the box both show. App.refresh() calls _tick every 500 ms.
    job_panel = ttk.Frame(parent)
    app.transcribe_job_panel = job_panel
    app.transcribe_job_var = tk.StringVar(master=parent, value="")
    job_row = ttk.Frame(job_panel)
    job_row.pack(fill="x")
    app.transcribe_show_in_queue_btn = ttk.Button(
        job_row, text=_("Show in Queue"),
        command=lambda: app.show_task_in_queue(job_state.get("job")),
    )
    app.transcribe_show_in_queue_btn.pack(side="right", padx=(8, 0))

    def _cancel_job() -> None:
        # The job this row shows: it may have ended since, and the next one is not to be stopped.
        task = job_state.get("job")
        if task is not None:
            app.cancel(task)

    app.transcribe_cancel_btn = ttk.Button(job_row, text=_("Cancel"), command=_cancel_job)
    app.transcribe_cancel_btn.pack(side="right", padx=(8, 0))
    app.transcribe_resume_btn = ttk.Button(  # packed in the place of Cancel by _draw_job
        job_row, text=pgettext("button", "Resume"), command=lambda: app.resume_task(job_state["job"]))
    job_label = ttk.Label(job_row, textvariable=app.transcribe_job_var, anchor="w", justify="left", width=1)
    job_label.pack(side="left", fill="x", expand=True)
    job_label.bind("<Configure>", lambda e: _set_style(
        job_label, wraplength=rtl_layout.wrap_width(e.width)), add="+")
    # Under the words with the time left: why that time is so long.
    slow_label = ttk.Label(
        job_panel, text=_("The graphics card could not be used, so this takes much longer."),
        foreground=tokens.themed(tokens.WARNING_TEXT), anchor="w", justify="left", width=1)
    app.transcribe_slow_label = slow_label
    slow_label.bind("<Configure>", lambda e: _set_style(
        slow_label, wraplength=rtl_layout.wrap_width(e.width)), add="+")
    job_bar = ttk.Progressbar(job_panel, maximum=100)
    app.transcribe_job_bar = job_bar
    job_bar.pack(fill="x", pady=(tokens.SPACE_SM, 0))
    job_state: dict[str, Any] = {}
    from app.widgets.read_along import DraftBox, open_draft
    read_btn = ttk.Button(job_row, text=_("Read along"),
                          command=lambda: open_draft(app, job_state["job"]))
    preview = DraftBox(job_panel, compact=True)

    def _draft(job: Any) -> None:
        ready = bool(getattr(job, "draft_cues", None)) and job.status in ("running", "paused")
        if ready != bool(read_btn.winfo_manager()):
            if ready:
                read_btn.pack(**rtl_layout.pack_kw(read_btn, side="right", before=job_label,
                                                   padx=(tokens.SPACE_SM, 0)))
            else:
                read_btn.pack_forget()
        visible = bool(preview.winfo_manager())
        # Never allocate the last lines of the available height to optional text.
        need = parent.winfo_reqheight() + (0 if visible else preview.winfo_reqheight())
        top = parent.winfo_toplevel()
        room = top.winfo_height() - max(0, parent.winfo_rooty() - top.winfo_rooty()) - tokens.SPACE_XXL
        show = ready and room >= need and bool(job_panel.winfo_viewable())
        if show != visible:
            if show:
                preview.pack(fill="x")
            else:
                preview.pack_forget()
        if show:
            preview.sync(job)
        elif preview.count and not ready:
            preview.sync(None)

    def _set_style(widget: Any, **options: Any) -> None:
        """Configure only what changed: a write every 500 ms redraws the widget (an idle window
        kept a core busy on macOS that way, see sync_transcribe_empty_state)."""
        changed = {k: v for k, v in options.items() if str(widget.cget(k)) != str(v)}
        if changed:
            widget.configure(**changed)

    def _show(widget: tk.Widget, wanted: bool) -> None:
        """Show or hide a row that keeps its place in the grid."""
        if wanted != bool(widget.winfo_manager()):
            widget.grid() if wanted else widget.grid_remove()

    def _draw_job(job: Any, line: str, failed: bool) -> None:
        job_state["job"] = job
        if app.transcribe_job_var.get() != line:
            app.transcribe_job_var.set(line)
        _show(job_panel, job is not None)
        _set_style(job_label, foreground=tokens.themed(tokens.DANGER_TEXT) if failed else "")
        percent = int(getattr(job, "progress", 0) or 0) if job is not None else 0
        moving = job is not None and getattr(job, "status", "") == "running" and percent <= 0
        if job_state.get("moving") != moving:
            job_state["moving"] = moving
            # No percentage yet (the model is loading): the bar only shows that it works.
            job_bar.configure(mode="indeterminate" if moving else "determinate", maximum=25 if moving else 100)
        # The theme draws a wide bar in up to 90 ms, also on a tab that is not shown. A step every 40 ms
        # kept the window busy without a pause until the first percent of a long file.
        if job_state.get("steps") != (steps := bool(moving and job_bar.winfo_viewable())):
            job_state["steps"] = steps
            job_bar.start(250) if steps else job_bar.stop()
        if not moving and job_state.get("percent") != percent:
            job_bar.configure(value=percent)
        job_state["percent"] = None if moving else percent
        slow = getattr(job, "status", "") in ("running", "paused") and runs_without_wanted_gpu(
            job, getattr(app, "workers", None) or [])
        if slow and not slow_label.winfo_manager():
            slow_label.pack(fill="x", pady=(tokens.SPACE_XS, 0), after=job_row)
        elif not slow and slow_label.winfo_manager():
            slow_label.pack_forget()
        if job is not None:
            ended = getattr(job, "status", "") == "cancelled"
            if app.transcribe_resume_btn.instate(["disabled"]) == can_resume(job):
                app.transcribe_resume_btn.state(["!disabled" if can_resume(job) else "disabled"])
            beside = {"side": "right", "padx": (8, 0), "before": job_label}
            for widget, wanted, place in (
                    (app.transcribe_cancel_btn, not failed and not ended, beside),
                    (app.transcribe_resume_btn, show_transcribe_resume(job), beside),
                    (job_bar, not failed and not ended, {"fill": "x", "pady": (tokens.SPACE_SM, 0)})):
                if not wanted and widget.winfo_manager():
                    widget.pack_forget()
                elif wanted and not widget.winfo_manager():
                    widget.pack(**rtl_layout.pack_kw(widget, **place))

        _draft(job)

    def _box_job(path: str) -> Any:
        """The job a click on Transcribe would start for ``path``, as far as the queue tells jobs
        apart; None when its time range cannot be read (the click says so). Reads no file."""
        from app.services.download_service import _parse_time_range
        from core.task import TranscriptionTask

        task = TranscriptionTask(path)
        try:
            task.clip_start, task.clip_end = _parse_time_range(
                app.transcribe_start_time_var.get(), app.transcribe_end_time_var.get())
        except ValueError:
            return None
        if app.app_config.get("translate_to_english") and not app._transcribe_translation_warning():
            task.whisper_task = "translate"
        return task

    def _job_state() -> tuple[Any, str, bool, bool]:
        """The job drawn, its line, whether it failed, and whether it hides the button."""
        from app.app import _clean_pasted_path, job_choices

        box_text, queue = app.fv.get(), getattr(app, "queue", [])
        job, line, failed = transcribe_job(box_text, queue, getattr(app, "workers", None))
        path = _clean_pasted_path(box_text)
        busy = job is not None and not failed and getattr(job, "status", "") != "cancelled"
        if job is not None and busy and path:
            # Only while a click could just say "already in the queue": another time range or a
            # translation of the same file is a new job.
            wanted = _box_job(path) if _same_path(path, job.file_path) else None
            busy = wanted is not None and any(
                getattr(t, "status", "") in ("waiting", "running", "paused")
                and _same_path(t.file_path, path) and job_choices(t) == job_choices(wanted) for t in queue)
        return job, line, failed, busy

    def _job_key(job: Any, failed: bool, busy: bool) -> tuple[object, ...]:
        """What the button and its line depend on, except the file and the job's progress."""
        return id(job), failed, busy, getattr(app, "_last_result_source", None)

    def _sync_ready(*_args: object) -> None:
        from app.app import _clean_pasted_path
        from core.watcher import UNKNOWN_DURATION, cached_media_duration

        box_text = app.fv.get()
        path = _clean_pasted_path(box_text)
        job, job_line, failed, busy = _job_state()
        job_state["key"] = _job_key(job, failed, busy)
        _draw_job(job, job_line, failed)
        source = getattr(app, "_last_result_source", None)  # the file of the result card
        box_done = bool(path and source and _same_path(path, source))
        _show(cta_row, not busy)
        # Nobody sees the line of a hidden button: leave the file alone while it is being read.
        if busy:
            touch.forget()
            kind, line = "busy", ""
        else:
            web = path.startswith(("http://", "https://"))
            seen = touch.state(path) if path and not web else "ready"
            if seen == "ready":
                kind, line = file_ready_state(box_text, probe=False)
            elif seen == "wait":
                kind, line = "waiting", ""
            else:
                kind, line = "missing", _("File not found: check the path, or click Browse files...")
        if kind == "checking":
            _probe_ready(path, check_audio=True)
        elif kind == "file":
            known = cached_media_duration(path)
            if known is UNKNOWN_DURATION:
                _probe_ready(path, check_audio=False)
            elif isinstance(known, float):
                line = file_ready_state(box_text, duration=known, probe=False)[1]
        # The file in the box is the one that just failed: the red line under the button is what
        # counts; no green "Ready", and no blue button for the same attempt.
        failed_here = failed and job is not None and bool(path) and _same_path(path, job.file_path)
        if failed_here:
            line = ""
        if app.transcribe_ready_var.get() != line:
            app.transcribe_ready_var.set(line)
        # At most one blue button: what a person does next.
        start = kind in ("file", "link") and not box_done and not busy and not failed_here
        _set_style(transcribe_btn, style="Accent.TButton" if start else "TButton")
        opened = getattr(app, "last_result_open_btn", None)
        if isinstance(opened, ttk.Button) and opened.winfo_exists():
            # A result of an earlier session (no source) is there to be found, not the next step.
            _set_style(opened, style="TButton" if start or failed_here or not source else "Accent.TButton")
        browse_first = not start and not busy and not failed_here and not source and kind not in ("checking", "waiting")
        _set_style(browse_btn, style="Accent.TButton" if browse_first else "TButton")
        if kind in ("missing", "not_media"):
            colour = tokens.themed(tokens.DANGER_TEXT)
        elif kind == "file":
            colour = tokens.themed(tokens.SUCCESS_TEXT)
        else:
            colour = tokens.themed(tokens.TEXT_MUTED)
        _set_style(ready_label, foreground=colour)

    def _tick() -> None:
        """Redraw changed jobs and finished probes without repeatedly statting an idle file."""
        nonlocal pending_probe
        job, line, failed, busy = _job_state()
        if pending_probe is not None and not pending_probe.is_alive():
            pending_probe = None
        elif not touch.came and job_state.get("key") == _job_key(job, failed, busy):
            _draw_job(job, line, failed)  # a step of the job says nothing new about the file
            return
        _sync_ready()

    app.fv.trace_add("write", _sync_ready)
    app.sync_transcribe_ready = _tick
    job_panel.grid(row=5, column=0, columnspan=3, sticky="ew", padx=15, pady=(4, 4))
    _sync_ready()

    # Expert items: under "More options", with the model behind the accuracy.
    ttk.Button(
        note_row, text=_("Advanced settings…"),
        command=app.open_advanced_dialog,
    ).pack(side="right")
    ttk.Button(
        note_row, text=_("Presets…"), command=app.open_presets_dialog,
    ).pack(side="right", padx=(0, 8))

    # R3: GPU/CPU device badge. Driven by app.device_badge_var (set in
    # TranscriptionService.update_model_state). Registers with the App so
    # apply_device_badge can recolour it + attach the hover tooltip.
    device_badge = ttk.Label(
        note_row, textvariable=app.device_badge_var, anchor="center",
    )
    device_badge.pack(side="right", padx=(0, 16))
    app.register_device_badge_label(
        device_badge, tier_label="" if store else _("Open the Hardware wizard for accelerator details.")
    )

    parent.columnconfigure(0, weight=1)
    parent.columnconfigure(1, weight=1)
    parent.columnconfigure(2, weight=1)

    # ── Last Result card: gridded by App.show_last_result, so an empty one never shows ─
    app.last_result_frame = ttk.LabelFrame(parent, text=_("Last result"), padding=10)
    app.last_result_frame.grid(
        row=6, column=0, columnspan=3, sticky="ew",
        padx=15, pady=(8, 12),
    )
    # The card sizes to its content instead of greedily filling the whole
    # lower half of the tab (it previously expanded via rowconfigure
    # weight=1, which dominated the window).
    app.last_result_frame.grid_remove()
    app.last_result_body = ttk.Frame(app.last_result_frame)
    if not store:
        _check_diarization_availability(app, app.diarization_check)


def show_in_slot(widget: Any, wanted: bool, **pack: Any) -> None:
    """Pack ``widget``, alone in its parent, or take it away with the room it took: a frame
    keeps its height when its last child goes. Writes nothing while it is right already."""
    if wanted == bool(widget.winfo_manager()):
        return
    if wanted:
        widget.pack(**rtl_layout.pack_kw(widget, **pack))
        return
    widget.pack_forget()
    widget.master.configure(height=1)


def show_in_order(buttons: "list[tuple[Any, bool]]") -> None:
    """Pack exactly the wanted buttons, in the given order from the left; nothing is touched
    while the same ones are shown (App.refresh calls this every 500 ms)."""
    shown = [button for button, _wanted in buttons if button.winfo_manager()]
    wanted = [button for button, show in buttons if show]
    if shown == wanted:
        return
    for button in shown:
        button.pack_forget()
    for button in wanted:
        button.pack(**rtl_layout.pack_kw(button, side="left", padx=(0, 6)))


def sync_queue_empty_state(app: "App") -> None:
    """The Queue without a job is one sentence and an Add files button, not an empty table."""
    empty = getattr(app, "queue_empty_state", None)
    if empty is None:
        return
    shown = bool(empty.winfo_manager())
    if app.queue and shown:
        empty.pack_forget()
        app.queue_filled.pack(fill="both", expand=True)
    elif not app.queue and not shown:
        app.queue_filled.pack_forget()
        empty.pack(fill="both", expand=True)


def build_queue_tab(app: "App", parent: ttk.Frame) -> None:
    empty = ttk.Frame(parent)
    app.queue_empty_state = empty
    middle = ttk.Frame(empty)
    middle.pack(expand=True)
    ttk.Label(middle, text=_("Choose an audio or video file."), font=fonts.font(empty, "title"),
              justify="center").pack(pady=(0, tokens.SPACE_LG))
    ttk.Button(middle, text=_("Add files"), command=app.add_files_from_queue,
               style="Accent.TButton").pack(ipadx=16, ipady=4)
    ttk.Button(middle, text=_("Add a folder"), command=lambda: app.browse_folder()).pack(pady=tokens.SPACE_SM)

    filled = ttk.Frame(parent)
    app.queue_filled = filled
    filled.pack(fill="both", expand=True)
    top_row = ttk.Frame(filled)
    top_row.pack(fill="x", padx=10, pady=6)
    help_icon(
        top_row,
        _("Every transcription job you start is tracked here. Use the "
          "buttons above the list (or right-click a row) to pause, resume, "
          "cancel, re-run, or remove it; double-click a finished row to "
          "open its transcript. Speed: 4.8x means 4.8 seconds of audio "
          "were transcribed per second of work; below 1x is slower than the "
          "recording plays. The time left is a rough estimate."),
    ).pack(side="left")
    # The (i) stood alone in the corner (screenshot review, 2026-10-21): say what the list is.
    heading = _("Your transcription jobs")
    title = ttk.Label(top_row, text=heading, width=1, foreground=tokens.themed(tokens.TEXT_MUTED))
    ttk.Button(top_row, text=_("Add files"), command=app.add_files_from_queue).pack(side="right")
    ttk.Button(top_row, text=_("Add a folder"), command=lambda: app.browse_folder()).pack(
        side="right", padx=tokens.SPACE_SM)
    # "Clear completed" also took failed and cancelled jobs off the list, and did not say
    # whether files go too (screenshot review, 2026-10-21). Shown while there is one to remove.
    clear_slot = ttk.Frame(top_row)
    clear_slot.pack(side="right", padx=(0, 6))
    app.queue_clear_btn = ttk.Button(clear_slot, text=_("Remove ended jobs"), command=app.clear_completed)
    bind_tooltip(app.queue_clear_btn, _("Takes every finished, failed or cancelled job off this list. "
                                        "No file is deleted."))

    # Reserve the actions first, including the slot that appears on completion.
    def fit_heading(event: tk.Event) -> None:
        font = ttk.Style(title).lookup("TLabel", "font") or "TkDefaultFont"
        needed = int(title.tk.call("font", "measure", font, "-displayof", str(title), heading))
        text = heading if event.width >= needed + 4 else _("Queue")
        if str(title.cget("text")) != text:
            title.configure(text=text)

    title.bind("<Configure>", fit_heading, add="+")
    title.pack(side="left", fill="x", expand=True, padx=6)

    cols = ("file", "status", "language", "time")
    # Everything below the list is packed first, from the bottom: in a short window the list
    # gives way, not the reason of a failure and its button.
    below = ttk.Frame(filled)
    below.pack(side="bottom", fill="x", padx=10, pady=(0, 6))
    tree_frame = ttk.Frame(filled)
    tree_frame.pack(fill="both", expand=True, padx=10)
    tree_frame.rowconfigure(0, weight=1)
    tree_frame.columnconfigure(0, weight=1)
    app.tree = ttk.Treeview(tree_frame, columns=cols, show="headings", height=4)
    headings = {
        "file": pgettext("column", "File"),
        "status": pgettext("column", "Status"),
        "language": pgettext("column", "Language"),
        "time": pgettext("column", "Elapsed"),
    }
    for c in cols:
        app.tree.heading(c, text=headings[c])
    # The filename and status share the spare room.
    # Tk can keep the initial widths on a narrow first map, hiding the last
    # column (the filename in a mirrored table). Grow from the minimum.
    app.tree.column("file", width=px(120), minwidth=px(120))
    app.tree.column("status", width=px(200), minwidth=px(200))
    app.tree.column("language", width=px(106), minwidth=px(90), stretch=False)
    app.tree.column("time", width=px(90), minwidth=px(80), anchor="center", stretch=False)
    _vsb = _AutoScrollbar(tree_frame, orient="vertical", command=app.tree.yview)
    app.tree.configure(yscrollcommand=_vsb.set)
    app.tree.grid(row=0, column=0, sticky="nsew")
    _vsb.grid(row=0, column=1, sticky="ns")

    # Directly below the list: why the selected job failed and what repairs it
    # (queue_failure_line; App._sync_queue_failure_line), else how fast it runs or ran.
    failure_slot = ttk.Frame(below)
    failure_slot.pack(fill="x")
    app.queue_failure_var = tk.StringVar(master=parent, value="")
    app.queue_failure_label = ttk.Label(
        failure_slot, textvariable=app.queue_failure_var,
        foreground=tokens.themed(tokens.DANGER_TEXT), wraplength=px(760), justify="left",
    )
    app.queue_repair_row = ttk.Frame(failure_slot)
    app.queue_repair_button = ttk.Button(
        app.queue_repair_row, text=_("Make a repaired audio copy and try again"),
        command=app._repair_selected_task,
    )
    app.queue_smaller_model_button = ttk.Button(
        app.queue_repair_row, text=_("Retry with a smaller model"),
        command=app._retry_with_smaller_model_selected,
    )
    detail_slot = ttk.Frame(below)
    detail_slot.pack(fill="x")
    app.queue_detail_var = tk.StringVar(master=parent, value="")
    app.queue_detail_label = ttk.Label(
        detail_slot, textvariable=app.queue_detail_var, foreground=tokens.themed(tokens.TEXT_MUTED))

    # The overall bar, labelled, only while two or more jobs run (App.update_overall_progress):
    # always shown, it repeated the single job's row bar as an unlabelled sliver (round-2
    # screenshot critics, 2026-10-21). The slot keeps its place between the list and the status.
    overall_slot = ttk.Frame(below)
    overall_slot.pack(fill="x")
    app.overall_row = ttk.Frame(overall_slot)
    app.overall_var = tk.StringVar(value="")
    ttk.Label(app.overall_row, textvariable=app.overall_var).pack(side="left", padx=(0, 8))
    app.pb = ttk.Progressbar(app.overall_row, length=px(400))
    app.pb.pack(side="left", fill="x", expand=True)
    estimate_slot = ttk.Frame(below)
    estimate_slot.pack(fill="x")
    app.queue_estimate_var = tk.StringVar(master=parent)
    app.queue_estimate_label = ttk.Label(estimate_slot, textvariable=app.queue_estimate_var,
                                         foreground=tokens.themed(tokens.TEXT_MUTED))

    wrap_to_width(app.queue_estimate_label)

    # What the running job writes just now, and the processor: only while one runs.
    status_slot = ttk.Frame(below)
    status_slot.pack(fill="x")
    status_line = ttk.Frame(status_slot)
    app.queue_status_line = status_line
    # R3: mirror the GPU/CPU device badge next to the queue status line.
    queue_device_badge = ttk.Label(
        status_line, textvariable=app.device_badge_var,
    )
    queue_device_badge.pack(side="right", padx=(12, 0))
    ttk.Label(status_line, textvariable=app.status_var, width=1).pack(side="left", fill="x", expand=True)
    app.register_device_badge_label(queue_device_badge)
    bind_context_menu(app.tree, app.menu_row)
    # Double-click on a finished row -> its transcript (App.queue_row_double_click).
    app.tree.bind("<Double-Button-1>", app.queue_row_double_click)
    app.tree.bind("<Alt-Up>", lambda event: app.move_waiting(-1))
    app.tree.bind("<Alt-Down>", lambda event: app.move_waiting(1))
    app.row_map = {}

    # R2 — the per-task action bar. The right-click context menu is not discoverable for a
    # non-technical operator, so mirror its actions as plain buttons that operate on the
    # selected row(s): only those that apply to it are shown (button_states_for_status, the
    # logic menu_row uses), recomputed on every selection change AND inside App.refresh.
    # Above the list, as on the Download tab: below it the bar fell out of sight in a small
    # window, and the two tabs placed the same bar differently (deep review, 2026-10-21).
    action_bar = ttk.Frame(filled)
    action_bar.pack(fill="x", padx=10, pady=(0, 6), before=tree_frame)
    app.queue_action_bar = action_bar
    app.continue_model_btn = ttk.Button(
        action_bar, text=_("Continue model download"), command=lambda: app._continue_model_waits(),
        style="Accent.TButton",
    )
    app.queue_next_btn = ttk.Button(action_bar, text=_("Do next"), command=lambda: app.move_waiting(0))
    # The finished job's result (queue_result_task) first: it is what the list is for.
    app.queue_result_buttons = {
        "view": ttk.Button(action_bar, text=_("Open transcript"), command=app._action_bar_view_transcript,
                           style="Accent.TButton"),
        "folder": ttk.Button(action_bar, text=_("Open output folder"), command=app._action_bar_open_folder),
    }
    app.queue_action_buttons = {
        "pause": ttk.Button(
            action_bar, text=pgettext("button", "Pause"),
            command=lambda: app._action_bar_apply(app.pause, active_only=True),
        ),
        "resume": ttk.Button(
            action_bar, text=pgettext("button", "Resume"),
            command=app._action_bar_resume,
        ),
        "cancel": ttk.Button(
            action_bar, text=_("Cancel"),
            command=lambda: app._action_bar_apply(app.cancel, active_only=True),
        ),
        "rerun": ttk.Button(
            action_bar, text=_("Re-run"),
            command=app._action_bar_rerun,
        ),
        "remove": ttk.Button(
            action_bar, text=_("Remove"),
            command=lambda: app._action_bar_apply(app.remove_task, active_only=False, also_waiting=True),
        ),
    }
    # In place of the buttons while no row is selected (App._update_queue_action_bar). The bar
    # keeps a button's height, so the list does not move when they come and go.
    app.queue_select_hint = ttk.Label(
        action_bar, text=_("Select a job in the list to use these buttons"),
        foreground=tokens.themed(tokens.TEXT_MUTED),
    )
    action_bar.pack_propagate(False)
    action_bar.configure(height=app.queue_action_buttons["cancel"].winfo_reqheight())
    app.queue_select_hint.pack(side="left")
    bind_tooltip(app.queue_result_buttons["view"],
                 _("Opens the selected finished job in the transcript viewer. It needs the Whisper JSON "
                   "output format, which is on by default."))
    # No click-to-pause on the Status cell: a user picking a row to read it paused the job
    # without noticing (deep review, 2026-10-21). Pause and Resume are on the buttons and menu.
    app.tree.bind("<<TreeviewSelect>>", lambda _e: app._update_queue_action_bar())


def _model_folder_unavailable(storage: str, hub: str, model: str) -> bool:
    """Check the selected storage, not whether the first model was downloaded."""
    try:
        folder = Path(model).parent if model else Path(hub or storage)
        if storage and folder.is_relative_to(Path(storage)):
            return not Path(storage).is_dir()
        # The installer may still need to create the models directory.
        if not (model or hub):
            return False
        try:
            folder.stat()
        except FileNotFoundError:
            return not folder.parent.is_dir()
        return not folder.is_dir()
    except (OSError, ValueError):
        return True


def _download_actions(app: "App", top: ttk.Frame, url_entry: ttk.Entry) -> None:
    """Both buttons act on the link. Enter follows the saved choice."""
    from app.services.transcription_service import output_formats_for
    from core.writers import extension_for

    actions = ttk.Frame(top, name="actions")
    actions.grid(row=7, column=0, columnspan=4, sticky="ew", pady=(10, 0))
    actions.columnconfigure(1, weight=1)
    formats = ttk.Label(actions, name="formats", foreground=tokens.themed(tokens.TEXT_MUTED))
    formats.grid(row=0, column=0, sticky="w")
    destination = tk.StringVar(master=actions)
    folder = ttk.Entry(actions, name="folder", state="readonly", width=8, textvariable=destination)
    folder.grid(row=0, column=1, sticky="ew", padx=8)
    warning = ttk.Label(actions, name="warning", foreground=tokens.themed(tokens.WARNING_STRONG))
    generation = 0
    preview = 0

    def _locations() -> tuple[str, str, str]:
        cfg = app.app_config
        return (str(cfg.get("storage_folder") or ""), str(cfg.get("hub_folder") or ""),
                str(cfg.get("model_path") or ""))

    def _clear_warning(*_args: object) -> None:
        nonlocal generation
        generation += 1
        warning.grid_remove()

    def _check_model() -> None:
        request, locations = generation, _locations()

        def _show() -> None:
            if request != generation or not warning.winfo_exists():
                return
            if locations != _locations() or app.model_ready or not app._engine_uses_whisper_model():
                _clear_warning()
                return
            warning.configure(text=_("Model folder not available"))
            warning.grid(**rtl_layout.grid_kw(actions, row=1, column=0, columnspan=4, sticky="e"))
            # A model dialog may repair the location while the download runs.
            app.after(1000, _show)

        def _probe() -> None:
            if _model_folder_unavailable(*locations):
                app.post_to_main(_show)

        threading.Thread(target=_probe, daemon=True, name="download-model-folder").start()

    def _submit(speech: bool) -> None:
        _clear_warning()
        app.auto_transcribe_var.set(speech)
        app._save_auto_transcribe_pref()
        if ((speech or app.make_subbed_video_var.get()) and app.download_url_var.get().strip()
                and not app.model_ready and app._engine_uses_whisper_model()):
            _check_model()
        app.add_download()

    download = ttk.Button(actions, name="download", text="⬇    " + pgettext("button", "Download"),
                          command=lambda: _submit(False))
    transcribe = ttk.Button(actions, name="transcribe", text=_("Download and transcribe"),
                            command=lambda: _submit(True))
    download.grid(row=0, column=2, ipady=5, padx=(0, 6))
    transcribe.grid(row=0, column=3, ipady=5)

    def _show_result_line(directory: str, transcript: bool) -> None:
        # The Folder box above already names the folder: say more only when a transcript is
        # written (its types), and its folder only when that is a different one.
        for widget, wanted in ((formats, transcript), (folder, destination.get() != directory)):
            if wanted:
                widget.grid()
            else:
                widget.grid_remove()

    def _refresh(*_args: object) -> None:
        nonlocal preview
        preview += 1
        revision = preview
        directory = app.download_folder_var.get().strip()
        destination.set(directory)
        speech = app.auto_transcribe_var.get()
        download.configure(style="TButton" if speech else "Accent.TButton")
        transcribe.configure(style="Accent.TButton" if speech else "TButton")
        text = pgettext("download form", "Output")
        burn = app.make_subbed_video_var.get()
        if speech or burn:
            selected = output_formats_for(None, app.app_config.get("output_formats"), project={})
            if burn:
                selected.append("srt")
            extensions = dict.fromkeys(extension_for(fmt).upper() for fmt in selected)
            text += " · " + ", ".join(extensions)
            template = str(app.app_config.get("output_filename_template") or "{base}.{ext}")
            if directory and template != "{base}.{ext}":
                # The writer's traversal check resolves links, potentially on a slow share.
                # Debounce folder edits and never apply a result to a later choice.
                def _resolve() -> None:
                    from app.domain.task_outputs import output_folders_for_paths
                    paths = output_folders_for_paths(
                        [str(Path(directory) / "….mp4")], template, formats=selected,
                    )

                    def _show_preview() -> None:
                        if revision == preview and actions.winfo_exists():
                            destination.set(" · ".join(paths))
                            _show_result_line(directory, True)

                    app.post_to_main(_show_preview)

                def _start_preview() -> None:
                    if revision == preview and actions.winfo_exists():
                        threading.Thread(target=_resolve, daemon=True, name="download-preview").start()

                app.after(180, _start_preview)
        formats.configure(text=text, wraplength=px(240))
        _show_result_line(directory, speech or burn)

    _refresh()
    app.download_url_var.trace_add("write", _clear_warning)
    for var in (app.auto_transcribe_var, app.make_subbed_video_var, app.download_folder_var):
        var.trace_add("write", _refresh)
    actions.bind("<Map>", _refresh)
    start = once_per(1.5, lambda: _submit(app.auto_transcribe_var.get()))
    for key in ("<Return>", "<KP_Enter>"):
        url_entry.bind(key, start)


def build_download_tab(app: "App", parent: ttk.Frame) -> None:
    top = ttk.Frame(parent, padding=10)
    top.pack(fill="x")

    # What every download needs, then "More options": row 0 the link, row 1 the folder with
    # the mode, row 2 the disclosure (quality, subtitled video, subtitles, cookies, speed
    # limit, time range), row 5 the video-site toggle, row 6 the "Use the subtitles" offer,
    # row 7 the two buttons. Every widget keeps its App attribute and its variable.

    # A Store build without the link downloader takes its links from the video-site tab only, and
    # the options that belong to the downloader (subtitles, log-in, speed, time range) are left out.
    site_only = not distribution.media_download_enabled()

    # Top-aligned with its box: the lines under the box (Found, subtitles) made the cell taller and
    # a centred label sat below the box (round-3 screenshot critique, 2026-10-21).
    ttk.Label(top, text=pgettext("download form", "Video link")).grid(
        row=0, column=0, sticky="nw", pady=(px(4), 0))
    app.download_url_var = tk.StringVar()
    app.download_url_var.trace_add("write", lambda *_args: app.format_service.schedule_lookup())
    url_cell = ttk.Frame(top)
    url_cell.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(6, 0))
    url_entry = ttk.Entry(url_cell, textvariable=app.download_url_var, width=80,
                          state="readonly" if site_only else "normal")
    url_entry.pack(fill="x")
    # Which subtitles the looked-up video already has; packed only when there
    # are some (App.update_caption_bar), so it takes no room otherwise.
    app.caption_bar_var = tk.StringVar(value="")
    app.caption_bar_label = ttk.Label(
        url_cell, textvariable=app.caption_bar_var,
        foreground=tokens.themed(tokens.SUCCESS_TEXT), wraplength=px(760), justify="left",
    )
    if not site_only:
        help_icon(
            top,
            _("Paste a link from YouTube or any other yt-dlp-supported site. "
              "Available formats and subtitles are looked up automatically as "
              "soon as you paste it."),
        ).grid(row=0, column=3, sticky="nw", padx=(6, 0), pady=(px(4), 0))

    ttk.Label(top, text=pgettext("download form", "Folder")).grid(row=1, column=0, sticky="w", pady=(8, 0))
    # No saved folder (a fresh install whose Quick start was skipped): the user's Downloads
    # folder, as the Quick start offers, instead of an empty box and a "Missing folder"
    # warning on the first Download (click-through test, 2026-10-21). Saved on the first use.
    from app.dialogs.quick_start import default_output_folder

    app.download_folder_var = tk.StringVar(value=default_output_folder(app.app_config))
    ttk.Entry(top, textvariable=app.download_folder_var, width=40).grid(
        row=1, column=1, sticky="ew", padx=(6, 0), pady=(8, 0)
    )
    # Browse, its help and the Mode share the rest of the folder row: a mode is a one-word
    # choice and does not need a row of its own. Natural widths (a stretched Browse was
    # ~700 px wide, screenshot review, 2026-10-21).
    folder_side = ttk.Frame(top)
    folder_side.grid(row=1, column=2, columnspan=2, sticky="w", padx=(6, 0), pady=(8, 0))
    ttk.Button(folder_side, text=_("Browse"), command=app.browse_download_folder).pack(side="left")
    help_icon(
        folder_side,
        _("Where the downloaded file is saved. Defaults to the folder "
          "you last used; Browse to change it."),
    ).pack(side="left", padx=(6, 0))
    ttk.Label(folder_side, text=pgettext("download form", "Mode")).pack(side="left", padx=(18, 0))
    # download_mode_var keeps the English mode (App, the download service and the
    # video-site tab compare and set it); the combobox shows the translated labels.
    app.download_mode_var = tk.StringVar(value="Audio and video")
    mode_labels = {
        "Audio and video": pgettext("download mode", "Audio and video"),
        "Audio": pgettext("download mode", "Audio"),
    }
    app.download_mode_combo = ttk.Combobox(
        folder_side,
        textvariable=translated_choice_var(folder_side, app.download_mode_var, mode_labels),
        state="readonly",
        values=tuple(mode_labels.values()),
        width=18,
    )
    app.download_mode_combo.pack(side="left", padx=(6, 0))
    app.download_mode_combo.bind("<<ComboboxSelected>>", lambda _e: app.update_download_mode())
    help_icon(
        folder_side,
        _("'Audio and video' downloads a normal video file. 'Audio' "
          "extracts just the audio track — smaller and faster if you only "
          "need the sound or plan to transcribe it."),
    ).pack(side="left", padx=(6, 0))

    # "More options": closed on a new install, remembered across restarts
    # (download_more_options_open). Quality, subtitles, cookies, speed limit, time range.
    more = Disclosure(
        top, _("More options"), config=lambda: app.app_config,
        key="download_more_options_open", on_toggle=app._save_download_prefs,
    )
    more.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(12, 0))
    app.download_more_options = more

    # Quality: the audio format, the video format and the output container on one line,
    # each a cell of a WrapRow that flows onto a second line when the window, the scaling or
    # the language leaves no room (app.widgets.wrap_row).
    quality_line = ttk.Frame(more.body)
    quality_line.pack(fill="x")
    ttk.Label(quality_line, text=pgettext("download form", "Quality")).pack(
        side="left", anchor="n", pady=(px(6), 0))
    quality = WrapRow(quality_line)
    quality.pack(side="left", fill="x", expand=True, padx=(12, 0))
    app.download_quality_row = quality

    audio_cell = ttk.Frame(quality)
    ttk.Label(audio_cell, text=pgettext("download form", "Audio")).pack(side="left")
    app.audio_format_var = tk.StringVar()
    app.audio_format_combo = ttk.Combobox(
        audio_cell, textvariable=app.audio_format_var, state="readonly", width=24
    )
    app.audio_format_combo.pack(side="left", padx=(6, 0))
    widen_popdown(app.audio_format_combo, 48)
    help_icon(
        audio_cell,
        _("Audio-only quality/codec choice, filled in once the URL is "
          "looked up. Higher bitrate means a larger file and better "
          "quality."),
    ).pack(side="left", padx=(6, 0))
    quality.add(audio_cell)

    video_cell = ttk.Frame(quality)
    ttk.Label(video_cell, text=pgettext("download form", "Video")).pack(side="left")
    app.video_format_var = tk.StringVar()
    app.video_format_combo = ttk.Combobox(
        video_cell, textvariable=app.video_format_var, state="readonly", width=28
    )
    app.video_format_combo.pack(side="left", padx=(6, 0))
    widen_popdown(app.video_format_combo, 56)
    help_icon(
        video_cell,
        _("Video quality/resolution choice, filled in once the URL is "
          "looked up. Only used in 'Audio and video' mode."),
    ).pack(side="left", padx=(6, 0))
    quality.add(video_cell)

    output_cell = ttk.Frame(quality)
    ttk.Label(output_cell, text=pgettext("download form", "Output")).pack(side="left")
    app.output_format_var = tk.StringVar(value="mp4")
    app.output_format_combo = ttk.Combobox(
        output_cell, textvariable=app.output_format_var, state="readonly", width=8
    )
    app.output_format_combo.pack(side="left", padx=(6, 0))
    help_icon(
        output_cell,
        _("Container format for the saved file (e.g. mp4). Changing it may "
          "re-encode the file instead of just repackaging it, which takes "
          "longer."),
    ).pack(side="left", padx=(6, 0))
    quality.add(output_cell)

    # After the download: make a subtitled video, fetch the subtitles. One
    # WrapRow, so a long language flows onto a second line instead of leaving the window.
    after_row = WrapRow(more.body)
    after_row.pack(fill="x", pady=(10, 0))
    app.download_after_row = after_row
    app.auto_transcribe_var = tk.BooleanVar(
        value=bool(app.app_config.get("auto_transcribe_after_download", False))
    )

    # "Make subtitled video": per job, not saved (a re-encode can take as
    # long as the video), see app/services/subbed_video.py.
    app.make_subbed_video_var = tk.BooleanVar(value=False)
    subbed_cell = ttk.Frame(after_row)
    ttk.Checkbutton(
        subbed_cell,
        text=_("Make subtitled video"),
        variable=app.make_subbed_video_var,
    ).pack(side="left")
    help_icon(
        subbed_cell,
        _("Downloads the video, transcribes it with the Transcribe tab's "
          "settings, then burns the subtitles into a new file named "
          "<title>-subbed.mp4 next to the download. The download and the "
          "transcript files are kept. Needs 'Audio and video'."),
    ).pack(side="left", padx=(6, 0))
    after_row.add(subbed_cell)

    # "Subtitles" + the language: the box's hover text says whose subtitles they are
    # (the uploader's, or automatic ones); the long box text did not fit beside the
    # two toggles.
    sub_frame = ttk.Frame(after_row)
    saved_sub_enabled = not site_only and bool(app.app_config.get("download_subtitles_enabled", False))
    app.download_subtitles_var = tk.BooleanVar(value=saved_sub_enabled)
    ttk.Checkbutton(
        sub_frame,
        text=pgettext("download form", "Subtitles"),
        variable=app.download_subtitles_var,
        command=app.update_subtitle_state,
    ).pack(side="left")
    saved_sub_lang = app.app_config.get("download_subtitle_lang") or SUBTITLE_LANGUAGES[0][0]
    if saved_sub_lang not in [name for name, _code in SUBTITLE_LANGUAGES]:
        saved_sub_lang = SUBTITLE_LANGUAGES[0][0]
    # subtitle_lang_var keeps the English name (saved as download_subtitle_lang, looked up
    # in SUBTITLE_LANGUAGES); the combobox shows the translated names.
    app.subtitle_lang_var = tk.StringVar(value=saved_sub_lang)
    sub_labels = {name: subtitle_language_label(name) for name, _code in SUBTITLE_LANGUAGES}
    app.subtitle_lang_combo = ttk.Combobox(
        sub_frame,
        textvariable=translated_choice_var(sub_frame, app.subtitle_lang_var, sub_labels),
        state="disabled",
        values=list(sub_labels.values()),
        width=18,
    )
    app.subtitle_lang_combo.pack(side="left", padx=(6, 0))
    help_icon(
        sub_frame,
        _("Downloads the video's existing subtitles/captions (auto-"
          "generated or manual) in the chosen language, instead of "
          "transcribing the audio yourself. Only available when the site "
          "provides them."),
    ).pack(side="left", padx=(6, 0))
    app.subtitle_status_var = tk.StringVar(value="")
    ttk.Label(sub_frame, textvariable=app.subtitle_status_var, foreground=tokens.themed(tokens.TEXT_MUTED)).pack(
        side="left", padx=(10, 0)
    )
    app.subtitle_lang_combo.bind(
        "<<ComboboxSelected>>", lambda _e: app.update_caption_shortcut_state()
    )
    if not site_only:
        after_row.add(sub_frame)

    # Browser cookies: login-walled sites (Instagram, Facebook, TikTok stories, age-gated
    # YouTube) need them, and the option used to exist only in Advanced settings. Same
    # config key, so the two controls stay in sync (App.sync_cookies_browser_from_config).
    cookies_row = ttk.Frame(more.body)
    if not site_only:
        cookies_row.pack(fill="x", pady=(10, 0))
    ttk.Label(cookies_row, text=_("Log-in cookies")).pack(side="left")
    current_cookies = str(app.app_config.get("cookies_from_browser") or "")
    app.download_cookies_var = tk.StringVar(value=cookie_browser_label(current_cookies))
    app.download_cookies_combo = ttk.Combobox(
        cookies_row,
        textvariable=app.download_cookies_var,
        state="readonly",
        values=cookie_browser_choices(current_cookies, with_file_entry=True),
        width=22,
    )
    app.download_cookies_combo.pack(side="left", padx=(6, 0))
    app.download_cookies_combo.bind(
        "<<ComboboxSelected>>", lambda _e: app._on_download_cookies_selected()
    )
    help_icon(
        cookies_row,
        _("Pick the browser you are signed in with, so videos that need an account "
          "(Instagram, Facebook, TikTok stories, age-restricted YouTube) can be "
          "downloaded. The sign-in is used on this computer only; nothing is uploaded.\n\n"
          "On Windows, Chrome, Edge and Brave lock their cookies: sign in to the site in "
          "Firefox and pick Firefox here.\n\n"
          "\"cookies.txt file…\" is for people who already have such a file. Never share it: "
          "it holds your log-ins."),
    ).pack(side="left", padx=(6, 0))
    wrap_to_width(ttk.Label(
        cookies_row,
        text=_("use my browser's log-in — for Instagram, Facebook, TikTok stories, age-gated videos"),
        foreground=tokens.themed(tokens.TEXT_MUTED),
    )).pack(side="left", fill="x", expand=True, padx=(10, 0))

    rate_row = ttk.Frame(more.body)
    if not site_only:
        rate_row.pack(fill="x", pady=(8, 0))
    ttk.Label(rate_row, text=_("Speed limit (KiB/s)")).pack(side="left")
    saved_rate = 0 if site_only else app.app_config.get("download_rate_limit_kib", 0)
    app.download_rate_limit_var = tk.StringVar(value=str(saved_rate) if saved_rate else "")
    ttk.Entry(rate_row, textvariable=app.download_rate_limit_var, width=12).pack(side="left", padx=(6, 0))
    ttk.Button(rate_row, text=_("Apply"), command=app._save_download_rate_limit).pack(side="left", padx=(6, 0))
    if not site_only:
        wrap_to_width(ttk.Label(
            more.body, text=_("Blank = unlimited; 1024 KiB/s = 1 MiB/s. Time ranges and some live streams cannot be limited."),
            foreground=tokens.themed(tokens.TEXT_MUTED),
        )).pack(fill="x", pady=(2, 0))

    # --- Optional time-range slice (v1.0.3) -------------------------------
    # Two short Entry widgets inside a LabelFrame, plus a tiny hint label
    # below. Pre-filled with "0:00:00" so the user edits a real value
    # instead of an empty box (per request). The download service treats a
    # zero/blank bound as "unset", so leaving both = the full video.
    app.download_start_time_var = tk.StringVar(value="0:00:00")
    app.download_end_time_var = tk.StringVar(value="0:00:00")
    trim_frame = section_labelframe(
        more.body, _("Time range (optional)"),
        _("Download (and optionally transcribe) only this portion of the "
          "video instead of the whole thing. Leave both at 0:00:00 for the "
          "full length."),
        padding=(8, 4),
    )
    if not site_only:
        trim_frame.pack(fill="x", pady=(8, 0))
    ttk.Label(trim_frame, text=pgettext("time range", "Start")).grid(row=0, column=0, sticky="w")
    start_entry = ttk.Entry(
        trim_frame, textvariable=app.download_start_time_var, width=12
    )
    start_entry.grid(row=0, column=1, sticky="w", padx=(4, 8))
    ttk.Label(trim_frame, text=pgettext("time range", "End")).grid(row=1, column=0, sticky="w", pady=(2, 0))
    end_entry = ttk.Entry(
        trim_frame, textvariable=app.download_end_time_var, width=12
    )
    end_entry.grid(row=1, column=1, sticky="w", padx=(4, 8), pady=(2, 0))
    # Keep the position sliders in sync when Start/End is typed directly
    # instead of dragged -- see App._sync_download_scale_from_text for why
    # this matters (a stale slider position silently overwrites a typed
    # value the next time either knob moves).
    app.download_start_time_var.trace_add(
        "write", lambda *_a: app._sync_download_scale_from_text("start")
    )
    app.download_end_time_var.trace_add(
        "write", lambda *_a: app._sync_download_scale_from_text("end")
    )

    # A choice that changes the download must never sit hidden behind a closed "More options":
    # subtitles, a subtitled video, a speed limit or a time range (ticked, typed, dragged, or
    # set by another tab) opens it for this session, without writing the preference.
    def _reveal_active(*_args: object) -> None:
        if (app.download_subtitles_var.get() or app.make_subbed_video_var.get()
                or download_range_is_set(app.download_start_time_var.get(), app.download_end_time_var.get())):
            more.set_open(True, remember=False)

    for active in (app.download_subtitles_var, app.make_subbed_video_var,
                   app.download_start_time_var, app.download_end_time_var):
        active.trace_add("write", _reveal_active)
    if saved_rate or saved_sub_enabled:
        more.set_open(True, remember=False)
    # Position sliders (0 .. video length) that fill the Start/End fields by
    # dragging. Shown only while the video's length is known — the format probe
    # calls app.set_download_duration() with it (0 = live/unknown).
    trim_frame.columnconfigure(2, weight=1)
    app.download_start_scale = ttk.Scale(
        trim_frame, from_=0.0, to=1.0, orient="horizontal", length=px(180),
        command=lambda v: app._on_download_scale("start", v),
    )
    app.download_start_scale.state(["disabled"])
    app.download_start_scale.grid(row=0, column=2, sticky="ew", padx=(8, 0))
    app.download_end_scale = ttk.Scale(
        trim_frame, from_=0.0, to=1.0, orient="horizontal", length=px(180),
        command=lambda v: app._on_download_scale("end", v),
    )
    app.download_end_scale.state(["disabled"])
    app.download_end_scale.grid(row=1, column=2, sticky="ew", padx=(8, 0), pady=(2, 0))
    app.download_start_scale.grid_remove()
    app.download_end_scale.grid_remove()
    wrap_to_width(ttk.Label(
        trim_frame,
        text=_("Times as H:MM:SS, e.g. 0:00:51 to 0:01:25; 0:00:00 = the whole video."),
        foreground=tokens.themed(tokens.TEXT_MUTED),
    )).grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 0))
    app.download_duration_var = tk.StringVar(value="")
    ttk.Label(trim_frame, textvariable=app.download_duration_var, foreground=tokens.themed(tokens.TEXT_MUTED)).grid(
        row=3, column=0, columnspan=3, sticky="w"
    )

    # SMTV "all parts" toggle. Built always, shown only when an SMTV
    # episode with >=1 sibling parts is detected. format_service sets
    # visibility via app._smtv_series_toggle().
    app.smtv_download_all_parts_var = tk.BooleanVar(value=True)
    smtv_frame = ttk.Frame(top)
    smtv_check = ttk.Checkbutton(
        smtv_frame,
        text="Download all parts of this series (SMTV)",
        variable=app.smtv_download_all_parts_var,
    )
    smtv_check.pack(side="left")
    help_icon(
        smtv_frame,
        "This episode has multiple parts on the source site. Checking "
        "this queues every part, not just the one you pasted.",
    ).pack(side="left", padx=(6, 0))

    def _toggle(*, visible: bool) -> None:
        if visible:
            smtv_frame.grid(**rtl_layout.grid_kw(
                top, row=5, column=1, columnspan=2, sticky="w", padx=(6, 0), pady=(4, 0)))
        else:
            smtv_frame.grid_remove()

    _toggle(visible=False)
    app._smtv_series_toggle = _toggle  # type: ignore[attr-defined]

    # "Use the subtitles" shortcut — a distinct action from the
    # "Subtitles" checkbox above (which fetches subtitles ALONGSIDE
    # the media). This one skips the media download and transcription
    # entirely. Hidden by default; App.update_caption_shortcut_state shows
    # it only once a format lookup finds a caption track in the resolved
    # language (see app/services/format_service.py::caption_lang_map).
    caption_shortcut_frame = ttk.Frame(top)
    caption_shortcut_frame.grid(
        row=6, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=(4, 0)
    )
    app.caption_shortcut_status_var = tk.StringVar(value="")
    ttk.Label(
        caption_shortcut_frame,
        textvariable=app.caption_shortcut_status_var,
        foreground=tokens.themed(tokens.SUCCESS_TEXT), wraplength=px(460), justify="left",
    ).pack(side="left")
    app.caption_shortcut_button = ttk.Button(
        caption_shortcut_frame,
        text=_("Use the subtitles"),
        command=app.download_service.enqueue_caption_only_from_form,
    )
    for var in (app.download_start_time_var, app.download_end_time_var, app.make_subbed_video_var):
        var.trace_add("write", lambda *_args: app.update_caption_shortcut_state())
    # Not packed here — update_caption_shortcut_state packs/unpacks it on
    # demand so it stays invisible for the common case (no captions, or
    # not in the requested language).

    app.format_status_var = tk.StringVar(
        # English like the tab it names (the video-site tab is never translated).
        value=f"Pick a video in the {app.nb.tab(app.t8, 'text')} tab and press Download there."
        if site_only else _("Paste a video link above to load its formats"))
    app.format_lookup_error = ""
    # Right under the link box ("Found: Me at the zoo (0:19)", or why the link cannot be read): it
    # sat ~350 px lower, under the subtitle options, far from the box it is about (round-2
    # screenshot critics, 2026-10-21). The subtitles line (App.update_caption_bar) packs after it.
    status_frame = ttk.Frame(url_cell)
    status_frame.pack(anchor="w", pady=(2, 0))
    # wraplength: a yt-dlp error is often one very long line; unwrapped it
    # widened the whole form and squeezed out the helper button below.
    app.format_status_label = ttk.Label(
        status_frame, textvariable=app.format_status_var,
        wraplength=px(820), justify="left",
    )
    app.format_status_label.pack(side="left")
    # One-click install of Deno, the JavaScript runtime yt-dlp needs for
    # YouTube (core.js_runtime). Packed only while a YouTube link is loaded
    # and no Deno exists (App.update_js_runtime_prompt).
    app.js_runtime_button = ttk.Button(
        status_frame,
        text=_("Install YouTube helper"),
        command=app.install_js_runtime,
    )
    bind_tooltip(
        app.js_runtime_button,
        _("YouTube downloads need a small JavaScript engine (Deno, one-time "
          "download of about 40 MB from its official GitHub page, checked "
          "against its published checksum). Without it some or all YouTube "
          "formats are missing and downloads can fail."),
    )

    _download_actions(app, top, url_entry)

    top.columnconfigure(1, weight=1)

    bottom = ttk.Frame(parent, padding=(10, 0, 10, 10))
    bottom.pack(fill="both", expand=True)

    cols = ("name", "url", "format", "status", "progress", "time")
    bottom.rowconfigure(0, weight=1)
    bottom.columnconfigure(0, weight=1)
    app.download_tree = ttk.Treeview(bottom, columns=cols, show="headings", height=5)
    # Column ids stay English (App reads rows by id); the headings show plain words.
    download_headings = {
        "name": pgettext("column", "Title"),
        "url": pgettext("column", "Link"),
        "format": pgettext("column", "Format"),
        "status": pgettext("column", "Status"),
        "progress": pgettext("column", "Progress"),
        "time": pgettext("column", "Time"),
    }
    for c in cols:
        app.download_tree.heading(c, text=download_headings[c])
    app.download_tree.column("name", width=px(210))
    # Keep the saved-file and missing-transcript message readable even when
    # the longer translations share a 1366 px display at 150% scaling.
    app.download_tree.column("url", width=px(140))
    app.download_tree.column("format", width=px(190))
    app.download_tree.column("status", width=px(300), minwidth=px(240))
    app.download_tree.column("progress", anchor="w")
    fit_progress_column(app.download_tree)
    app.download_tree.column("time", width=px(90), minwidth=px(76))
    _dvsb = _AutoScrollbar(bottom, orient="vertical", command=app.download_tree.yview)
    app.download_tree.configure(yscrollcommand=_dvsb.set)
    app.download_tree.grid(row=0, column=0, sticky="nsew")
    _dvsb.grid(row=0, column=1, sticky="ns")
    bind_context_menu(app.download_tree, app.download_menu_row)
    # See `app.row_map` above — annotation belongs on the class.
    app.download_row_map = {}

    # R2 — Download action bar mirroring the Queue tab. Pause is the
    # stop-and-continue semantics (tooltip below); SMTV downloads disable it.
    # Packed ABOVE the table: below it the bar sat under the fold of this scrollable tab, so
    # Pause / Cancel / Open were out of sight even in a 1440x1010 window (click-through test
    # and three screenshot reviews, 2026-10-21). A 5-row table keeps the tab shorter too.
    dl_action_bar = ttk.Frame(parent, padding=(10, 6, 10, 4))
    dl_action_bar.pack(fill="x", before=bottom)
    app.download_action_bar = dl_action_bar
    app.download_action_buttons = {
        "pause": ttk.Button(
            dl_action_bar, text=pgettext("button", "Pause"),
            command=lambda: app._download_action_apply(app.pause_download, "pause"),
        ),
        "resume": ttk.Button(
            dl_action_bar, text=pgettext("button", "Resume"),
            command=lambda: app._download_action_apply(app.resume_download, "resume"),
        ),
        "cancel": ttk.Button(
            dl_action_bar, text=_("Cancel"),
            command=lambda: app._download_action_apply(app.cancel_download, "cancel"),
        ),
        "rerun": ttk.Button(
            dl_action_bar, text=_("Re-run"),
            command=lambda: app._download_action_apply(app._rerun_download, "rerun"),
        ),
        "remove": ttk.Button(
            dl_action_bar, text=_("Remove"),
            command=lambda: app._download_action_apply(app.remove_download, "remove"),
        ),
        "open": ttk.Button(
            dl_action_bar, text=pgettext("button", "Open"),
            command=app._download_action_open,
        ),
        "transcript": ttk.Button(
            dl_action_bar, text=_("Open transcript"),
            # Keep the slot stable as a completed transfer changes its action.
            # Negative width is a minimum, so translations can grow.
            width=-max(len(_("Open transcript")), len(pgettext("button", "Transcribe"))),
            command=app._download_action_open_transcript,
        ),
    }
    for key in ("pause", "resume", "cancel", "rerun", "remove", "open", "transcript"):
        app.download_action_buttons[key].pack(side="left", padx=(0, 6))
        app.download_action_buttons[key].state(["disabled"])
    # Global list action (not tied to a selection), so it lives on the
    # right like the Queue tab's own "Remove ended jobs" -- mirrors that
    # button, which this tab was missing.
    dl_clear_btn = ttk.Button(
        dl_action_bar, text=_("Remove ended downloads"), command=app.clear_completed_downloads,
    )
    dl_clear_btn.pack(side="right")
    bind_tooltip(dl_clear_btn, _("Takes every finished, failed or cancelled download off this list. "
                                 "No file is deleted."))
    # A hover text on Pause and Resume, not a sentence always on screen beside them (round-2
    # screenshot critics, 2026-10-21). Same message id (41 translations), without its brackets.
    pause_hint = _("(Pause stops the download but keeps the partial file; "
                   "Resume continues it)").strip(" ()（）")
    for key in ("pause", "resume"):
        bind_tooltip(app.download_action_buttons[key], pause_hint)
    app.download_tree.bind(
        "<<TreeviewSelect>>", lambda _e: app._update_download_action_bar()
    )

    app.update_download_mode()
    app.auto_transcribe_var.trace_add("write", lambda *_args: app.update_subtitle_state())
    app.update_subtitle_state()
    app.after(200, app.format_service.poll)
    app.after(300, app.download_service.poll)


def _server_speech_controls(app: "App", opts: ttk.Frame) -> None:
    """Audio and recording are separate permissions, valid only for this server run."""
    enabled = app.server_speech_var = tk.BooleanVar(value=False)
    keep = app.server_keep_var = tk.BooleanVar(value=False)
    recording = tk.BooleanVar(value=False)
    timer: str | None = None

    def refresh(*_args: object) -> None:
        nonlocal timer
        if timer is not None:
            app.after_cancel(timer)
            timer = None
        allowed = bool(app.server_token_var.get().strip()) and (
            not app.server_share_lan_var.get() or app.server_https_enabled_var.get())
        if not allowed and enabled.get():
            enabled.set(False)
        if not enabled.get() and keep.get():
            keep.set(False)
        busy = app.__dict__.get("_server_busy", False)
        handle = app.__dict__.get("_server_handle")
        listening = enabled.get() and not busy and handle is not None
        active = handle is not None and listening and handle.speech_active()
        # While a client is connected, show the decision of both ends without
        # overwriting the host's permission for the next session.
        if active and handle is not None:
            recording.set(handle.speech_recording())
        record.configure(variable=recording if active else keep)
        accept.state(["!disabled" if allowed and not busy else "disabled"])
        record.state(["!disabled" if enabled.get() and not busy and not active else "disabled"])
        stop.state(["!disabled" if listening else "disabled"])
        if active:
            hint.config(text=_("Recording audio") if recording.get() else _("Receiving audio"))
        elif listening:
            hint.config(text=_("Waiting for audio"))
        else:
            hint.config(text="" if allowed else _("Password required. Sharing requires HTTPS."))
        # A stop confirmation can run a nested Tk loop and be declined.
        if enabled.get() and handle is not None:
            timer = app.after(500, refresh)

    def apply() -> None:
        refresh()
        handle = app.__dict__.get("_server_handle")
        if handle is not None and not app._server_busy:
            handle.configure_speech(enabled.get(), keep.get())

    def disable() -> None:
        enabled.set(False)
        apply()

    row = ttk.Frame(opts)
    row.pack(fill="x")
    accept = app.server_speech_check = ttk.Checkbutton(
        row, text=_("Accept live audio"), variable=enabled, command=apply)
    accept.pack(side="left")
    record = app.server_keep_check = ttk.Checkbutton(
        row, text=_("Save the recording"), variable=keep, command=apply)
    record.pack(side="left", padx=tokens.SPACE_MD)
    stop = app.server_speech_stop = ttk.Button(row, text=_("Stop receiving"), command=disable)
    stop.pack(side="left")
    hint = ttk.Label(opts, wraplength=px(720), justify="left", foreground=tokens.themed(tokens.TEXT_MUTED))
    hint.pack(anchor="w", pady=(tokens.SPACE_XS, tokens.SPACE_SM))
    app.refresh_server_speech = refresh
    for var in (app.server_token_var, app.server_share_lan_var, app.server_https_enabled_var):
        var.trace_add("write", refresh)
    refresh()


def build_server_tab(app: "App", parent: ttk.Frame) -> None:
    """Phone access: a one-click toggle to let a browser transcribe.

    Turning this on starts a small web page (served by this app) so you —
    or other people on your network — can drop a file or paste a link in a
    browser and get subtitles back, without installing anything. One
    obvious Start/Stop button; everything else has a plain-language note.
    """
    cfg = app.app_config
    frame = ttk.Frame(parent, padding=16)
    frame.pack(fill="both", expand=True)

    header = ttk.Frame(frame)
    header.pack(fill="x")
    _build_sharing(app, header)
    ttk.Frame(header).pack(fill="x", pady=8)
    ttk.Label(
        header, text=_("Phone and browser access"), font=fonts.font(frame, "title"),
    ).pack(anchor="w")

    # --- who may use it: this computer only, or phones and other computers too ---
    # Share on local network. First on the page: without it the start button gives an address no
    # phone can open, and the tick is grey once web access runs.
    app.server_share_lan_var = tk.BooleanVar(
        value=bool(cfg.get("server_share_lan", False))
    )
    share_check = ttk.Checkbutton(
        frame, text=_("Share on local network (other devices can use it)"),
        variable=app.server_share_lan_var,
        command=app._save_server_prefs,
    )
    share_check.pack(anchor="w", pady=(8, 0))
    ttk.Label(
        frame,
        text=(
            _("Off: only this computer can use it (no firewall prompt).\n"
              "On: your system may ask to allow it through the firewall — click "
              "Allow. Anyone on your network will be able to use it.")
        ),
        wraplength=px(720), justify="left", foreground=tokens.themed(tokens.TEXT_MUTED),
    ).pack(anchor="w", padx=(22, 0), pady=(0, 8))

    # Optional access password (the --token mechanism).
    pw_row = ttk.Frame(frame)
    pw_row.pack(fill="x")
    ttk.Label(pw_row, text=_("Access password (optional):")).pack(side="left")
    app.server_token_var = tk.StringVar(value=str(cfg.get("server_token", "")))
    pw_entry = ttk.Entry(
        pw_row, textvariable=app.server_token_var, width=24, show="•",
    )
    pw_entry.pack(side="left", padx=(8, 0))
    pw_entry.bind("<FocusOut>", lambda _e: app._save_server_prefs())
    ttk.Label(
        frame,
        text=(
            _("Leave blank for no password. If you set one, share it with the "
              "people you want to let in: they type it into the page's "
              "password box, or open the address with  ?token=YOURPASSWORD  "
              "added (letters and digits only; the page then removes it from "
              "the address bar).")
        ),
        wraplength=px(720), justify="left", foreground=tokens.themed(tokens.TEXT_MUTED),
    ).pack(anchor="w", pady=(4, 12))

    ttk.Label(
        frame,
        text=(
            _("Turn this on to open a simple web page that uses this app to "
              "transcribe. Open it in a browser on this computer, or share it "
              "with phones and other PCs on your network. It stays off until "
              "you start it, and there is nothing to install on the other "
              "devices.")
        ),
        wraplength=px(760), justify="left", foreground=tokens.themed(tokens.TEXT_MUTED),
    ).pack(anchor="w", pady=(0, 8))

    # --- the one obvious control: Start / Stop -------------------------------
    toggle_row = ttk.Frame(frame)
    toggle_row.pack(fill="x", pady=(0, 6))
    app.server_toggle_btn = ttk.Button(
        toggle_row, text=_("Start web access"), command=app.toggle_server, style="Accent.TButton",
    )
    app.server_toggle_btn.pack(side="left")
    app.server_open_btn = ttk.Button(
        toggle_row, text=_("Open in browser"),
        command=app.open_server_in_browser, state="disabled",
    )
    app.server_open_btn.pack(side="left", padx=(8, 0))

    # Status line ("Off" / "Running...").
    app.server_status_var = tk.StringVar(value=pgettext("web access status", "Off"))
    ttk.Label(
        frame, textvariable=app.server_status_var, font=fonts.font(frame, "strong"),
    ).pack(anchor="w", pady=(2, 0))

    # The reachable address(es) — shown so the user can type them on a
    # phone or another PC. Selectable so they can copy it.
    app.server_url_var = tk.StringVar(value="")
    url_label = ttk.Label(
        frame, textvariable=app.server_url_var, foreground=tokens.themed(tokens.LINK),
        justify="left",
    )
    url_label.pack(anchor="w", pady=(2, 12))
    app.server_url_label = url_label

    # Phone: a QR code of the network address, packed under the address only
    # while the server is shared on the network (App._show_phone_link).
    app.server_qr_frame = ttk.Frame(frame)
    app.server_qr_label = ttk.Label(app.server_qr_frame)
    app.server_qr_label.pack(side="left", anchor="n")
    qr_side = ttk.Frame(app.server_qr_frame)
    qr_side.pack(side="left", anchor="n", padx=(12, 0))
    ttk.Label(
        qr_side, text=_("Use it from your phone"), font=fonts.font(qr_side, "strong"),
    ).pack(anchor="w")
    app.server_qr_note_var = tk.StringVar(value="")
    ttk.Label(
        qr_side, textvariable=app.server_qr_note_var,
        wraplength=px(380), justify="left", foreground=tokens.themed(tokens.TEXT_MUTED),
    ).pack(anchor="w", pady=(2, 0))
    ttk.Button(
        qr_side, text=_("Copy phone link"), command=app.copy_phone_link,
    ).pack(anchor="w", pady=(8, 0))

    # --- More options: what a phone or another computer does not need -----------
    more = Disclosure(
        frame, _("More options"), config=lambda: app.app_config,
        key="server_more_options_open", on_toggle=app._save_server_prefs,
    )
    more.pack(fill="x")
    app.server_more_options = more
    opts = more.body
    app.server_https_enabled_var = tk.BooleanVar(
        value=bool(cfg.get("server_https_enabled", False))
    )
    _server_speech_controls(app, opts)

    # Port.
    port_row = ttk.Frame(opts)
    port_row.pack(fill="x", pady=(0, 8))
    ttk.Label(port_row, text=_("Port:")).pack(side="left")
    saved_port = cfg.get("server_port", 8765)
    try:
        saved_port = int(saved_port)
    except (TypeError, ValueError):
        saved_port = 8765
    if not 1 <= saved_port <= 65535:
        saved_port = 8765
    app.server_port_var = tk.StringVar(value=str(saved_port))
    port_spinbox = ttk.Spinbox(
        port_row, from_=1, to=65535, width=8,
        textvariable=app.server_port_var,
        command=app._save_server_port,
    )
    port_spinbox.pack(side="left", padx=(8, 0))
    port_spinbox.bind("<FocusOut>", lambda _e: app._save_server_port())
    port_spinbox.bind("<Return>", lambda _e: app._save_server_port())
    ttk.Label(
        port_row,
        text=_("(the number after the address; leave the default if unsure)"),
        foreground=tokens.themed(tokens.TEXT_MUTED),
    ).pack(side="left", padx=(8, 0))

    # HTTPS (self-signed certificate).
    https_check = ttk.Checkbutton(
        opts, text=_("Use HTTPS (self-signed certificate)"),
        variable=app.server_https_enabled_var,
        command=app._save_server_prefs,
    )
    https_check.pack(anchor="w", pady=(8, 0))
    ttk.Label(
        opts,
        text=(
            _("Off by default. When on, the address starts with https:// and "
              "the browser will warn that the certificate is not trusted the "
              "first time — that is expected; accept it once.")
        ),
        wraplength=px(720), justify="left", foreground=tokens.themed(tokens.TEXT_MUTED),
    ).pack(anchor="w", padx=(22, 0), pady=(0, 8))

    # Completion webhook.
    hook_row = ttk.Frame(opts)
    hook_row.pack(fill="x")
    ttk.Label(hook_row, text=_("Webhook URL (optional):")).pack(side="left")
    app.server_webhook_url_var = tk.StringVar(
        value=str(cfg.get("server_webhook_url", ""))
    )
    hook_entry = ttk.Entry(
        hook_row, textvariable=app.server_webhook_url_var, width=32,
    )
    hook_entry.pack(side="left", padx=(8, 0))
    hook_entry.bind("<FocusOut>", lambda _e: app._save_server_prefs())
    ttk.Label(
        opts,
        text=(
            _("Leave blank for none. When set, the server POSTs a small JSON "
              "summary to this URL each time a job finishes (or fails). "
              "Loopback and private cloud-metadata addresses are refused.")
        ),
        wraplength=px(720), justify="left", foreground=tokens.themed(tokens.TEXT_MUTED),
    ).pack(anchor="w", padx=(0, 0), pady=(4, 0))

    # Optional secret sent as a header with every webhook POST.
    hook_secret_row = ttk.Frame(opts)
    hook_secret_row.pack(fill="x", pady=(6, 0))
    ttk.Label(hook_secret_row, text=_("Webhook secret (optional):")).pack(side="left")
    app.server_webhook_secret_var = tk.StringVar(
        value=str(cfg.get("server_webhook_secret", ""))
    )
    hook_secret_entry = ttk.Entry(
        hook_secret_row, textvariable=app.server_webhook_secret_var,
        width=24, show="•",
    )
    hook_secret_entry.pack(side="left", padx=(8, 0))
    hook_secret_entry.bind("<FocusOut>", lambda _e: app._save_server_prefs())
    ttk.Label(
        opts,
        text=_("Sent in plain text when the URL starts with http://"),
        wraplength=px(720), justify="left", foreground=tokens.themed(tokens.TEXT_MUTED),
    ).pack(anchor="w", padx=(0, 0), pady=(4, 0))
    # The server reads these once, when it starts: App._lock_server_settings greys them meanwhile.
    app.server_setting_widgets = (
        share_check, pw_entry, port_spinbox, https_check, hook_entry, hook_secret_entry)

    if not distribution.is_store_build():
        # For AI assistants: the `claude mcp add` command for this app's MCP
        # endpoint, with the live port filled in (the password stays a
        # placeholder — the clipboard never carries the real one).
        ttk.Button(opts, text=_("Copy MCP setup"), command=app.copy_mcp_setup).pack(anchor="w", pady=(8, 0))

    # A setting in use must not sit hidden: it opens the disclosure for this session.
    if (saved_port != 8765 or app.server_https_enabled_var.get()
            or app.server_webhook_url_var.get() or app.server_webhook_secret_var.get()):
        more.set_open(True, remember=False)

    # --- safety note ---------------------------------------------------------
    ttk.Label(
        frame,
        text=(
            _("Use this only on a network you trust (your home or office "
              "Wi-Fi). It has no accounts, and unless you turn on HTTPS above "
              "it is not encrypted — anyone who can reach the address (and "
              "knows the password, if you set one) can use it. The first time "
              "you turn it on it may need to download the speech model; jobs "
              "will wait for that.")
        ),
        wraplength=px(760), justify="left", foreground=tokens.themed(tokens.WARNING_TEXT),
    ).pack(anchor="w", pady=(10, 0))
