"""Offer a small spelling correction on other lines, only after an explicit edit."""
from __future__ import annotations

import logging
import threading
import tkinter as tk
import unicodedata
from difflib import SequenceMatcher
from tkinter import font as tkfont, ttk
from typing import TYPE_CHECKING, Any

from app.dpi import px
from app.i18n import _, ngettext, reading_order
from app.widgets.notice import notify
from app.widgets.reading_text import begins_rtl
from app.widgets.wrap_row import wrap_to_width
from core import corrections
from core.writers.base import unwrapped_text

if TYPE_CHECKING:
    from app.dialogs.transcript_viewer import TranscriptViewer

Fix = tuple[str, str]
Segments = list[dict[str, Any]]
Preview = tuple[Segments, int]
_COMMON = frozenset((
    "am an and are as at be been but by do does for from had has have he her hers him his how "
    "if in is it its me mine my no of on or our ours she so that the their theirs them then there "
    "these they this those to us was we were what when where which who will with you your yours "
    "der die das den dem ein eine ich du er sie es wir ihr und oder ist sind auf im mit"
).split())


def _words(text: str) -> list[tuple[int, int]]:
    """Original spans, keeping marks and internal hyphens with their letters."""
    folded = corrections._fold(text)
    words = []
    start = None
    for i, unit in enumerate(folded.units):
        if corrections._is_word(unit):
            if start is None:
                start = i
        elif start is not None:
            if corrections.internal_joiner(folded.units, i):
                continue
            words.append((folded.starts[start], folded.ends[i - 1]))
            start = None
    if start is not None:
        words.append((folded.starts[start], folded.ends[-1]))
    return words


def _uncased(text: str) -> bool:
    return text.lower() == text.upper()


def suggest(old: str, new: str) -> Fix | None:
    """Find one changed span. Never learn a deletion, rewrite or punctuation edit."""
    if max(len(old), len(new)) > 4096:
        return None
    old, new = " ".join(old.split()), " ".join(new.split())
    a, b = _words(old), _words(new)
    size = max(len(a), len(b))
    left = 0
    while left < min(len(a), len(b)) and old[slice(*a[left])] == new[slice(*b[left])]:
        left += 1
    right = 0
    while (left + right < min(len(a), len(b))
           and old[slice(*a[-1-right])] == new[slice(*b[-1-right])]):
        right += 1
    same = left + right
    if min(len(a), len(b)) <= same or size - same > 3 or (size >= 5 and same < size * .6):
        return None
    begin, end = a[left][0], a[-1-right][1]
    start, stop = b[left][0], b[-1-right][1]
    if old[:begin] != new[:start] or old[end:] != new[stop:]:
        return None
    wrong, correct = old[begin:end], new[start:stop]
    # No punctuation between words, or invisible formatting controls in the offer.
    if (max(len(wrong), len(correct)) > 64
            or any(ch not in " -‐‑־'’\u200c\u200d" and not ch.isalnum()
                   and not unicodedata.category(ch).startswith("M") for ch in wrong + correct)):
        return None
    source, target = ("".join(u for u in corrections._fold(s).units if u[0].isalnum() or u == " ")
                      for s in (wrong, correct))
    if (source == target or min(len(source), len(target)) < 2
            or not all(any(ch.isalpha() for ch in side) for side in (source, target))):
        return None
    if (not left or old[:begin].rstrip().endswith((".", "!", "?", "。", "؟"))) and (
            source[0].casefold() == target[0].casefold() and source[1:] == target[1:]):
        return None
    if source.casefold() in _COMMON or target.casefold() in _COMMON:
        return None
    # A shared word inside the span indicates two separate corrections.
    if set(source.split()).intersection(target.split()):
        return None
    close = SequenceMatcher(None, source.casefold(), target.casefold(), autojunk=False).ratio()
    if (not same or size - same > 1) and close < .6:
        return None
    pair = source + target
    if any(corrections._is_spaceless(ch) for ch in pair) and min(
            sum(ch.isalpha() for ch in s) for s in (source, target)) < 4:
        return None
    if not any(ch.isupper() or ch.istitle() or ch.isdigit() for ch in pair):
        minimum = 4 if _uncased(pair) else 6
        if close < .72 or min(sum(ch.isalpha() for ch in s) for s in (source, target)) < minimum:
            return None
    rule = corrections.add_rule("", wrong, correct, whole_run=True)
    if rule and (begin, end, correct) in corrections.find_edits(old, corrections.parse(rule).rules):
        return wrong, correct
    return None


def preview(segments: Segments, index: int, fix: Fix) -> Preview | None:
    """Prepare the exact revision for this offer. Count lines, not occurrences."""
    wrong, correct = fix
    rules = corrections.parse(corrections.add_rule("", wrong, correct, whole_run=True)).rules
    # A generated break may divide a word. Match on the logical line so
    # "Ann\na" never becomes an accidental hit for "Ann".
    logical = segments.copy()
    for i, cue in enumerate(segments):
        if "unspaced_break" in cue and isinstance(cue.get("text"), str):
            text = unwrapped_text(cue)
            if text != cue["text"]:
                logical[i] = {**cue, "text": text}
    changed, hits = corrections.correct_segments(logical, rules)
    if (_uncased(wrong + correct) or any(corrections._is_spaceless(ch) for ch in wrong + correct)):
        if hits + 1 > max(5, .03 * len(segments)):
            return None
    count = 0
    for i, (old, new) in enumerate(zip(segments, changed)):
        if i == index or logical[i] is new:
            changed[i] = old  # preserve the typed line and share untouched cues with Undo
            continue
        count += 1
        if corrections.RECOGNIZED_KEY not in old:
            new.pop(corrections.RECOGNIZED_KEY, None)
        if logical[i] is not old:
            new.pop("unspaced_break", None)
            at = old["text"].index("\n")
            edits = corrections.find_edits(logical[i]["text"], rules)
            if not any(start < at < end for start, end, _ in edits):
                at += sum(len(word) - (end - start) for start, end, word in edits if end <= at)
                left, right = new["text"][:at], new["text"][at:]
                new["text"] = left + "\n" + right
                new["unspaced_break"] = {"offset": len(left.lstrip()), "edge": left[-1] + right[0]}
    return changed, count


class FixStrip:
    """One optional action below the text. No grab, focus change or automatic rule."""

    def __init__(self, viewer: TranscriptViewer, parent: tk.Misc, row: int):
        self.viewer = viewer
        self.parent = parent
        self.frame = frame = ttk.Frame(parent)
        frame.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        frame.grid_remove()
        self.future = tk.BooleanVar(frame, False)
        self.tick = ttk.Checkbutton(frame, variable=self.future, command=self._enable)
        self.tick.pack(fill="x")
        self.apply = ttk.Button(frame, command=self._accept)
        self.apply.pack(side="right")
        dismiss = ttk.Button(frame, text=_("Dismiss"), command=self.dismiss)
        dismiss.pack(side="right", padx=4)
        self.count = wrap_to_width(ttk.Label(frame, width=1))
        self.count.pack(side="left", fill="x", expand=True)
        for button in (self.tick, self.apply, dismiss):
            for key in ("<Return>", "<space>"):
                button.bind(key, lambda event: (event.widget.invoke(), "break")[1])
        self._generation = 0
        self._busy = False
        self._pending: tuple[int, Fix] | None = None
        self._shown: tuple[Segments, Fix, Preview] | None = None
        self.tick.bind("<Configure>", lambda event: self._fit(event.width))

    def dismiss(self) -> None:
        self._generation += 1
        self._shown = self._pending = None
        self.frame.grid_remove()
        self.future.set(False)

    def offer(self, index: int, old: str, new: str) -> None:
        self.dismiss()
        if fix := suggest(old, new):
            generation = self._generation

            def begin() -> None:
                if generation == self._generation:
                    self._pending = index, fix
                    self._start()

            # A scan competes for the GIL on every Tk call, particularly on
            # Windows. Give the next line and its playback a chance to start.
            self.frame.after(100, begin)

    def _start(self) -> None:
        """Only one scan at a time, even when several edits arrive in quick succession."""
        if self._busy or self._pending is None:
            return
        index, fix = self._pending
        self._pending = None
        segments, generation = self.viewer.segments, self._generation
        result: Preview | None = None
        finished = threading.Event()

        def scan() -> None:
            nonlocal result
            try:
                result = preview(segments, index, fix)
            except Exception:
                logging.getLogger(__name__).exception("Could not preview a correction")
            finally:
                finished.set()

        def poll() -> None:
            if not finished.is_set():
                self.frame.after(40, poll)
                return
            self._busy = False
            if result and self._generation == generation and self.viewer.segments is segments:
                self._shown = segments, fix, result
                n = result[1]
                self.count.configure(text=ngettext("{n} more line", "{n} more lines", n) if n else "")
                self.apply.configure(text=_("Apply to other lines") if n else _("Apply"))
                self._enable()
                self._fit(self.parent.winfo_width())
                self.frame.grid()
            self._start()

        try:
            threading.Thread(target=scan, name="preview-correction", daemon=True).start()
        except (RuntimeError, OSError):
            return  # The original edit is complete.
        self._busy = True
        self.frame.after(40, poll)

    def _fit(self, width: int) -> None:
        if not self._shown:
            return
        wrong, right = (reading_order(s, begins_rtl(s)) for s in self._shown[1])
        pair = _("“{wrong}” → “{right}”", wrong=wrong, right=right)
        label = _("Also fix this in new transcripts")
        # A themed checkbutton has no wraplength. Keep the pair visible at high zoom.
        measure = tkfont.nametofont("TkDefaultFont", root=self.tick).measure
        width = max(px(120), width - px(56))
        lines = []
        line = ""
        for word in (label + "  " + pair).split(" "):
            if line and measure(line + " " + word) > width:
                lines.append(line)
                line = ""
            for ch in (" " if line else "") + word:
                if line and measure(line + ch) > width:
                    lines.append(line)
                    line = ""
                line += ch
        self.tick.configure(text="\n".join([*lines, line]))

    def _enable(self) -> None:
        if self._shown:
            enabled = self._shown[2][1] or self.future.get()
            self.apply.configure(state="normal" if enabled else "disabled")

    def _accept(self) -> None:
        if not self._shown or self.viewer.segments is not self._shown[0]:
            self.dismiss()
            return
        _revision, (wrong, right), (changed, count) = self._shown
        ear = self.viewer.__dict__.get("_ear")
        if ear and ear.has_changes() and changed[ear.index] is not ear.anchor:
            self.viewer._keep_open_for_cue_draft()
            return
        future = self.future.get()
        self.dismiss()
        if count:
            self.viewer._apply_edit(changed, _("Replace all"))
        if future:
            self._remember(wrong, right)

    def _remember(self, wrong: str, right: str) -> None:
        config = self.viewer._app_config()
        failure: OSError | None = None

        def save() -> None:
            nonlocal failure
            try:
                corrections.remember(config, [wrong], right, whole_run=True)
            except OSError as exc:
                failure = exc

        def done() -> None:
            if failure:
                notify(self.viewer.master, _("Save failed") + f": {failure}", "warning")

        self.viewer._run_file_job(save, "remember-correction", done)
