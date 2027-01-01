"""TranscriptViewer — modal Toplevel that shows a saved JSON transcript.

  - Left side: scrollable segment list. Each row carries the
    timestamp, optional speaker label, and the segment text.
  - Right side: a media player (when python-vlc + libvlc are
    available on the system), or a fallback "Open in system
    player" button when VLC isn't installed.
  - Single-click on a segment → seek the media to that segment's
    start time (when VLC is up).
  - Search box at the top filters the segment list.
  - Ctrl+F opens the Find-and-replace dialog operating on segment
    text in memory; "Save Changes" writes back via the JSON writer.
  - Right-click on a speaker cell → "Rename speaker..." rewrites
    every segment with the same speaker label.
  - Right-click on a segment → "Edit timestamp..." hand-edits that
    segment's start/end time (HH:MM:SS.mmm). Only that one segment
    changes — nothing downstream re-flows. A segment that now overlaps
    the previous one, or is under 1s long, gets a light-orange row
    background as a warning (purely visual; never blocks saving).
  - Word-confidence colour coding when a segment carries ``words``
    with probabilities.
  - Filler-word remove tool (one-click button) strips ``uh``, ``um``,
    ``er``, … from every segment text.
  - Karaoke-style word highlight follows the VLC playhead through
    the active segment's ``words`` list.

The viewer reads the ``.json`` output that core/writers/json_writer
produces. The matching media file is found next to the JSON by
checking the configured ``output_formats`` of the run — falls back
to any common audio/video extension that lives next to the JSON.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import logging
import math
import os
import re
import sqlite3
import sys
import threading
import time
import tkinter as tk
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from tkinter import font as tkfont
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import TYPE_CHECKING, Any, Callable, Collection, Literal, NamedTuple, Optional

from app.dialogs import share_page, viewer_ear, viewer_exports, viewer_fixes, viewer_recovery, viewer_sound
from app.dialogs.ask_text import ask_text
from app.dialogs.media_audio import pause_transcript_audio, play_transcript_audio, playback_requested
from app.dialogs import short_subtitles, timed_words, viewer_markers
from app import mac_native, rtl_layout, rtl_shaping, shortcuts
from app.i18n import (
    N_, NBSP, SHAPED_PLATFORMS, _, display, embed_rtl, lazy, longest_row, ngettext, one_row, pgettext, plain,
    reading_order, translate,
)
from app.dpi import place_over, px, scaled_size
from app.theme import fonts, script_fonts, tokens
from app.widgets.error_dialog import show_error
from app.widgets import subtitle_edit as subtitle_edit_ui
from app.widgets.notice import Kind, dock_notices, notify
from app.widgets.reading_text import EditView, ReadingText, begins_rtl
from app.widgets.shaped_rows import for_label
from app.widgets.status_bar import clip_to_width
from app.widgets.platform import (
    bind_context_menu, is_darwin, open_async, open_file, open_folder, reveal_label,
)
from app.widgets.tooltip import bind_tooltip, help_icon, readable_symbols
from app.widgets.wheel import WheelSteps
from app.widgets.wrap_row import WrapRow
from core import burn_subs, clip_export, corrections, distribution, paths as core_paths, segment_ops, subtitle_edit, subtitle_hold, subtitle_qc
from core.config import save_config
from core.media_types import MEDIA_EXTENSIONS
from core.paths import path_key
from core.search import SearchHit, find_folded_span, folded_contains
from core.writers import extension_for, supported_formats
from core.writers.base import MAX_SECONDS, coerce_seconds, karaoke_tokens_with_breaks, unwrapped_text, words_match_text

if TYPE_CHECKING:
    from app.dialogs.picture_review import PictureReview
    from core.picture_subtitles import Result as PictureResult
    from core.history import HistoryDB
    from core.writers.bilingual_srt import SavedBilingual


logger = logging.getLogger(__name__)


_MEDIA_EXTENSIONS = MEDIA_EXTENSIONS
_UNDO_BUDGET = 32 * 1024**2

# " (1)" that a re-run adds to every output name (core.transcriber._indexed_path).
_RERUN_INDEX_RE = re.compile(r" \(\d+\)$")

# Words the one-click cleanup removes, per transcript language. A filler in
# one language is a real word in another (English "er" is German "he",
# Dutch "there", Danish "is"), so a language without a list gets no
# cleanup at all. Conservative: no "like" / "you know", which often carry
# meaning, and no "mhm" / "mm-hmm", which mean "yes".
_FILLERS_BY_LANGUAGE: dict[str, tuple[str, ...]] = {
    "en": ("uh", "um", "uhm", "umm", "er", "erm", "eh", "ah", "mm", "mmm", "hm", "hmm"),
    "de": ("äh", "ähm", "öh", "öhm", "hm", "hmm"),
    "nl": ("eh", "ehm", "uh", "uhm", "hm", "hmm"),
    "fr": ("euh", "heu", "hum", "hm", "hmm"),
    "es": ("eh", "ehm", "em", "mmm", "hmm"),
    "it": ("eh", "ehm", "uhm", "mmm", "hmm"),
    "pt": ("hum", "hmm", "ahn", "hã"),
    "sv": ("eh", "öh", "öhm", "hmm"),
    "da": ("øh", "øhm", "æh", "hmm"),
    "no": ("eh", "øh", "øhm", "hmm"),
    "pl": ("yyy", "eee", "hmm"),
}
_FILLERS_BY_LANGUAGE["nb"] = _FILLERS_BY_LANGUAGE["nn"] = _FILLERS_BY_LANGUAGE["no"]
_FILLER_WORDS = _FILLERS_BY_LANGUAGE["en"]

# Language names some callers carry instead of the ISO code.
_LANGUAGE_NAMES = {
    "english": "en", "german": "de", "dutch": "nl", "french": "fr", "spanish": "es",
    "italian": "it", "portuguese": "pt", "swedish": "sv", "danish": "da",
    "norwegian": "no", "polish": "pl",
    "chinese": "zh", "japanese": "ja", "korean": "ko", "cantonese": "yue",
}


def _with_trim_note(runner: Any, result: str) -> str:
    """Tell the user when the model only saw a shortened transcript."""
    if result and getattr(runner, "last_trimmed", False) is True:
        return result + "\n\n" + _("(Shortened to fit the AI provider's size limit.)")
    return result


def _language_code(language: str | None) -> str:
    """``"en"`` from ``"en"``, ``"en-US"``, ``"en_GB"`` or ``"English"``; "" when unknown."""
    if not isinstance(language, str):
        return ""
    value = language.strip().lower().replace("_", "-")
    if not value or value == "auto":
        return ""
    return _LANGUAGE_NAMES.get(value, value.split("-")[0])


def _filler_words_for(language: str | None) -> tuple[str, ...]:
    """The filler list for ``language``; empty when unknown or not covered."""
    return _FILLERS_BY_LANGUAGE.get(_language_code(language), ())


def _seg_text(seg: dict[str, Any], key: str = "text", *, subtitle: bool = False) -> str:
    """``seg[key]`` as a string for display and editing.

    Transcript JSON can be hand-edited: a number there becomes its digits, and
    anything else that is not a string (a list, a dict, ``null``) reads as "".
    """
    value = seg.get(key)
    if isinstance(value, str):
        return unwrapped_text(seg) if key == "text" and not subtitle else value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return ""


def _cue_row_text(text: str) -> str:
    """One displayed space per line break, including in pasted search text."""
    return text.strip().replace("\r\n", " ").replace("\r", " ").replace("\n", " ")


def _in_reading_order(text: str, spoken: str = "") -> str:
    """*text* for the screen: marked right to left when *spoken* (by default *text*) begins so."""
    if not begins_rtl(spoken or text):
        return reading_order(text, rtl=False)
    if spoken and text.endswith(spoken) and sys.platform not in SHAPED_PLATFORMS:
        # The speaker before it is one name: "Speaker 1", not "1 Speaker".
        head = text[:-len(spoken)].rstrip(" ")
        text = head.replace(" ", NBSP) + text[len(head):]
    return reading_order(text, rtl=True)


def _version_text(text: str) -> tuple[str, bool]:
    """A text of the comparison for the screen, and whether it stands at the right: any line with a
    right-to-left letter, but where Tk cannot order the text only one that begins with it."""
    if sys.platform in SHAPED_PLATFORMS:
        rtl = begins_rtl(text)
        return reading_order(text, rtl), rtl
    shown = embed_rtl(display(text, logical=True))
    return shown, shown != text


def _caption_text(label: ttk.Label, text: str) -> str:
    """*text* for the caption under the player, which wraps."""
    rtl = begins_rtl(text)
    if isinstance(label, ttk.Label):
        label.configure(anchor="e" if rtl else "w", justify="right" if rtl else "left")
    if rtl_shaping.applies():
        return for_label(label, text, rtl)
    return _in_reading_order(text)


class _CaptionBox(ttk.Frame):
    """The caption under the player. A long one gets a scrollbar and a part of the pane's height;
    with all of it, the play and skip buttons under the picture had no room left."""

    def __init__(self, pane: ttk.Frame, canvas: tk.Frame) -> None:
        super().__init__(pane, name="caption")
        self._canvas = canvas
        self._audio_only = False
        self._pane = pane
        self._view = ttk.Frame(self)
        self._view.pack(side="left", fill="both", expand=True)
        self.label = ttk.Label(self._view, text="\n", justify="left", wraplength=px(380), padding=(2, 4))
        # Two lines at least: the player does not jump when a caption needs the second one.
        self._least = self.label.winfo_reqheight()
        self.label.configure(text="")
        rtl_layout.keep_ltr(self.label)
        self.label.place(x=0, y=0, relwidth=1)
        self._view.configure(height=self._least)
        self._ruler = ttk.Label(self._view, justify="left", padding=(2, 4))  # never shown
        self._bar = ttk.Scrollbar(self, orient="vertical", command=self._on_bar)
        self._top = 0
        self._steps = WheelSteps()
        for widget in (self._view, self.label):
            for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                widget.bind(sequence, self._on_wheel)
        self.label.bind("<Configure>", self._fit)
        pane.bind("<Configure>", self._fit, add="+")
        self.bind("<Configure>", self._fit, add="+")

    def set_audio_only(self, audio: bool) -> None:
        if self._audio_only == audio:
            return
        self._audio_only = audio
        if audio:
            self._canvas.pack_forget()
        else:
            self._canvas.pack(fill="both", expand=True, pady=(4, 6))
        self.pack_configure(fill="both" if audio else "x", expand=audio)
        font = fonts.font(self, "title") if audio else ""
        for label in (self.label, self._ruler):
            label.configure(font=font)
        self._ruler.configure(text="\n")
        self._least = self._ruler.winfo_reqheight()
        self._fit()

    def bind_width(self, changed: "Callable[[tk.Event[tk.Misc]], None]") -> None:
        self._view.bind("<Configure>", changed)

    def _fit(self, _event: object = None) -> None:
        whole = self.label.winfo_reqheight()
        height = min(max(whole, self._least), max(self._least, self._pane.winfo_height() // 3))
        request = self._least if self._audio_only else height
        if request != int(str(self._view.cget("height"))):
            self._view.configure(height=request)
        if self._audio_only:
            height = self.winfo_height()
        if whole <= height:
            self._bar.pack_forget()
        elif not self._bar.winfo_manager():
            self._bar.pack(**rtl_layout.pack_kw(self._bar, side="right", fill="y", before=self._view))
        self.scroll_to(self._top)

    def _visible_height(self) -> int:
        return self.winfo_height() if self._audio_only else int(str(self._view.cget("height")))

    def scroll_to(self, top: float) -> None:
        whole, height = self.label.winfo_reqheight(), self._visible_height()
        self._top = max(0, min(int(top), whole - height))
        self.label.place_configure(y=-self._top)
        self._bar.set(self._top / max(1, whole), min(1.0, (self._top + height) / max(1, whole)))

    def follow(self, spoken: str) -> None:
        """Bring the row where ``spoken``, the text up to and with the current word, ends into view."""
        self.update_idletasks()  # the new text may have another height
        height = self._visible_height()
        if self.label.winfo_reqheight() <= height:
            return
        # Rows hold unlike numbers of characters (short lines, wide letters), so lay the text out.
        self._ruler.configure(wraplength=str(self.label.cget("wraplength")))
        self._ruler.configure(text=_caption_text(self._ruler, spoken))
        end, line = self._ruler.winfo_reqheight(), self._least // 2
        # One row more: letters that follow without a space can move the word to the next row.
        if not self._top + line <= end <= self._top + height - line:
            self.scroll_to(end - line)

    def _on_bar(self, what: str, amount: str, unit: str = "") -> None:
        if what == "moveto":
            self.scroll_to(float(amount) * self.label.winfo_reqheight())
        else:
            step = self._visible_height() if unit == "pages" else self._least // 2
            self.scroll_to(self._top + int(amount) * step)

    def _on_wheel(self, event: "tk.Event[Any]") -> str:
        self.scroll_to(self._top + self._steps(event) * self._least)
        return "break"


def _seg_words(seg: dict[str, Any]) -> list[Any]:
    """``seg["words"]`` when it is a list, else an empty list."""
    words = seg.get("words")
    return words if isinstance(words, list) else []


def _with_speaker(seg: dict[str, Any], current: str, new: str, *,
                  preserve_foreign: bool = False) -> dict[str, Any] | None:
    """Copy matching labels together, leaving mixed speakers and undo history intact."""
    changed = {**seg, "speaker": new}
    words = _seg_words(seg)
    for i, word in enumerate(words):
        if not isinstance(word, dict) or word.get("speaker") in (None, ""):
            continue
        if _seg_text(word, "speaker").strip() != current:
            if preserve_foreign:
                continue
            return None
        if changed["words"] is words:
            changed["words"] = words.copy()
        changed["words"][i] = {**word, "speaker": new}
    return changed


# One viewer per transcript file, keyed by its resolved path: two
# viewers on one JSON would each save their own copy, the last one winning.
_OPEN_VIEWERS: dict[str, "TranscriptViewer"] = {}
# Viewers whose export rebuild is (or was) running, kept even after the window is closed:
# the app's exit waits for them (finish_exports_before_exit).
_EXPORTING: list["TranscriptViewer"] = []
_EXPORT_REVISION = 0


def export_revision() -> int:
    """Count new files and rebuilds queued on the UI thread, including coalesced saves."""
    return _EXPORT_REVISION


class _FileJob(NamedTuple):
    path: str
    finished: threading.Event


# New documents and clips being written, also of closed viewers: the exit waits for them too.
_FILE_JOBS: list[_FileJob] = []


class _SubtitleSave(NamedTuple):
    ready: threading.Event
    published: dict[str, viewer_exports.FileStamp]
    transcript: str
    stamp: viewer_exports.FileStamp | None


# Retain revision information across window closure, without retaining widgets.
_SUBTITLE_SAVES: dict[str, _SubtitleSave] = {}


def _subtitle_state(path: str, raw: bytes | None = None) -> str:
    save = _SUBTITLE_SAVES.get(os.path.abspath(path))
    if save is None:
        return "untracked"
    if not save.ready.is_set():
        return "pending"
    if (path in save.published and save.published[path] == _file_stamp(path, raw)
            and save.stamp == _file_stamp(save.transcript)):
        return "current"
    return "stale"


def can_burn_subtitle(parent: tk.Misc, path: str, raw: bytes | None = None, *,
                      state: str | None = None) -> bool:
    """Never send an older subtitle to the encoder without a decision."""
    state = state or _subtitle_state(path, raw)
    if state == "pending":
        notify(parent, _("Some files were not updated") + "\n" + path, "warning")
        return False
    if state == "stale":
        return messagebox.askyesno(
            _("Some files were not updated"), path + "\n" + _("Save burned-in video as...") + "?",
            parent=parent, default="no",
        )
    return True


def open_result_subtitle(parent: tk.Misc, config: dict[str, Any], outputs: list[str]) -> None:
    """Resolve the task's latest successful subtitle when the button is pressed."""
    candidates = [p for p in outputs if subtitle_edit.pick_subtitle_file([p]) and os.path.isfile(p)]
    states = {p: _subtitle_state(p) for p in candidates}
    if "pending" in states.values():
        notify(parent, _("Some files were not updated"), "warning")
        return
    path = subtitle_edit.pick_subtitle_file(p for p in candidates if states[p] == "current")
    path = path or subtitle_edit.pick_subtitle_file(candidates)
    if path and states[path] == "stale" and not messagebox.askyesno(
        _("Open in Subtitle Edit"), _("Some files were not updated") + "\n" + path
        + "\n" + _("Open in Subtitle Edit") + "?", parent=parent, default="no",
    ):
        return
    subtitle_edit_ui.open_in_subtitle_edit(parent, config, path)


def _bilingual_lang_slug(lang: str) -> str:
    """File-name part for the target language typed in the AI panel.

    Letters (with their vowel signs) and digits of any script are kept (a Persian or Arabic
    name must not collapse to the same slug as another language); every other run of
    characters, path separators and reserved characters included, becomes one
    hyphen. "translated" when nothing is left.
    """
    if not any(ch.isalnum() for ch in lang):
        return "translated"
    kept = "".join(ch if ch.isalnum() or unicodedata.category(ch).startswith("M") else "-" for ch in lang)
    return re.sub("-+", "-", kept).strip("-").lower()


def _viewer_path(json_path: str) -> str:
    """Register the actual spelling even if a later attribute read fails."""
    try:
        return os.path.realpath(json_path)
    except (OSError, ValueError):
        return os.path.abspath(json_path)


def _viewer_key(json_path: str, registered: Collection[str] | None = None) -> str:
    # A volume can distinguish names even if its platform normally folds case.
    # Keep an exact slot, sharing only aliases verified against the live files.
    exact = os.path.abspath(json_path)
    resolved = _viewer_path(json_path)
    keys = _OPEN_VIEWERS.keys() if registered is None else registered
    if resolved in keys:
        return resolved
    if exact in keys:
        return exact
    if not keys and not os.path.isfile(resolved):
        try:
            return path_key(resolved)
        except (OSError, ValueError):
            return resolved
    for key in keys:
        try:
            if core_paths.same_existing_file(resolved, key):
                return key
        except OSError:
            continue
    return resolved


_file_stamp = viewer_exports.file_stamp


def _read_transcript(path: str) -> tuple[bytes, viewer_exports.FileStamp | None]:
    with open(path, "rb") as stream:
        raw = stream.read()
        try:
            return raw, viewer_exports.stamp_for_bytes(os.fstat(stream.fileno()), raw)
        except OSError:
            # Keep readable text available. Without a stamp, Save permits creation only.
            return raw, None


@dataclasses.dataclass(frozen=True)
class PreparedTranscript:
    """A draft's single read. Only these bytes may be paired with the recording."""

    raw: bytes
    stamp: viewer_exports.FileStamp | None
    key: str
    alias: tuple[str, int] | None
    chapters: list[dict[str, Any]]
    linked: bool
    media: str | None
    repair: str | None
    library: bool = False


def prepare_transcript(path: str, task: Any) -> PreparedTranscript:
    """Run off Tk, including checks of aliases, sidecars and playback files."""
    from core.task import task_repair_path
    from app.dialogs.share_page import load_chapters

    raw, stamp = _read_transcript(path)
    linked = stamp is not None and getattr(task, "transcript_stamp", None) == [path, stamp[2].hex()]
    media = task.file_path if linked and os.path.isfile(task.file_path) else None
    repair = task_repair_path(task) if linked else None
    # Only the viewer observed under a verified alias may be reused. Register
    # a new window under the requested file even if that alias has closed.
    viewers = {key: id(viewer) for key, viewer in _OPEN_VIEWERS.copy().items()}
    key = _viewer_path(path)
    match = _viewer_key(path, viewers)
    alias = (match, viewers[match]) if match != key and match in viewers else None
    return PreparedTranscript(raw, stamp, key, alias,
                              load_chapters(path) if linked else [], linked, media, repair)


def _start_export_thread(work: Callable[[], None], name: str, *, daemon: bool = False) -> None:
    try:
        threading.Thread(target=work, name=name, daemon=daemon).start()
    except (RuntimeError, OSError):
        # The scan and update have already reserved their completion events.
        # Finish this pass here so later saves never wait for a missing worker.
        logger.warning("Running %s synchronously after thread start failed", name, exc_info=True)
        work()


def _render_sibling(fmt: str, segments: list[dict[str, Any]]) -> str:
    from core.writers import get_writer

    return get_writer(fmt)(segments, "")


def _write_text_atomically(
    path: str, text: str, expect_stamp: viewer_exports.FileStamp | None = None,
    *, check_missing: bool = False, create_only: bool = False,
    source: tuple[str, viewer_exports.FileStamp] | None = None,
) -> viewer_exports.FileStamp:
    """Write ``text`` to a temp sibling of ``path``, then move it into place."""
    return viewer_exports.write_atomically(
        path, text.encode("utf-8"), expect_stamp=expect_stamp, check_missing=check_missing,
        create_only=create_only, source=source,
    )


def _managed_repair_path(path: str | None) -> str | None:
    if not path:
        return None
    from core._checkpoint import partials_dir
    from core.media_audio import repair_input

    copy = repair_input(partials_dir(), os.path.basename(path))
    if copy is not None and os.path.normcase(os.path.abspath(path)) == os.path.normcase(str(copy)):
        return str(copy)
    return None


def _find_media_next_to(json_path: str) -> str | None:
    """Find a media file that pairs with the JSON next to it.

    Tries ``<json stem>.<ext>`` first, then the stem without a re-run's
    `` (N)`` index and a translate run's ``.en-translated`` suffix, so
    ``talk (1).json`` and ``talk.en-translated.json`` still find
    ``talk.mp4``. Extensions match case-insensitively (``clip.MP4``).
    Callers that know the real source pass it to the viewer instead.
    """
    from core.paths import is_other_form
    from core.translate_task import TRANSLATED_SUFFIX

    folder = os.path.dirname(json_path) or "."
    stem = os.path.splitext(os.path.basename(json_path))[0]
    stems = [stem]
    stripped = _RERUN_INDEX_RE.sub("", stem)
    if stripped.endswith(TRANSLATED_SUFFIX):
        stripped = _RERUN_INDEX_RE.sub("", stripped[: -len(TRANSLATED_SUFFIX)])
    if stripped and stripped != stem:
        stems.append(stripped)
    try:
        names = os.listdir(folder)
    except OSError:
        return None
    for candidate_stem in stems:
        # Compare stems literally. Unicode case folding can merge two
        # different recordings even on a case-insensitive file system.
        matches: dict[str, list[str]] = {}
        aliases: dict[str, list[str]] = {}
        uncertain = False
        for name in names:
            base, suffix = os.path.splitext(name)
            ext = suffix.lower()
            if ext not in _MEDIA_EXTENSIONS:
                continue
            path = os.path.join(folder, name)
            if base == candidate_stem:
                if os.path.isfile(path):
                    matches.setdefault(ext, []).append(path)
            elif (base.lower() == candidate_stem.lower()
                  or is_other_form(base.lower(), candidate_stem.lower())):
                # Let the volume confirm this spelling names the listed file.
                probe = os.path.join(folder, candidate_stem + suffix)
                if os.path.isfile(probe) and core_paths.same_existing_file(path, probe):
                    aliases.setdefault(ext, []).append(path)
                else:
                    uncertain = True
        for group in (matches, aliases):
            for ext in _MEDIA_EXTENSIONS:
                if paths := group.get(ext):
                    return paths[0] if len(paths) == 1 else None
        if uncertain:
            # A possible numbered recording rules out a weaker bare-stem guess.
            return None
    return None


def _fmt_hms(seconds: float) -> str:
    """``HH:MM:SS`` short-form."""
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}"


_STAR = "\u2605"  # before a line the user marked as important
_SPEEDS = ("0.5×", "0.75×", "1×", "1.25×", "1.5×", "2×")

# Resolution of the transport-bar seek slider. The slider runs 0..N and
# we map that to libvlc's 0.0..1.0 fractional position. A higher number
# = finer scrubbing granularity.
_SEEK_SLIDER_MAX = 1000

# Waiting for the video canvas to be mapped before libvlc gets its window: 50 polls of
# 100 ms (about 5 s) besides the canvas <Map> event; then the system-player fallback.
_VLC_BIND_MAX_TRIES = 50
_VLC_BIND_RETRY_MS = 100


def _fmt_mmss(ms: float) -> str:
    """``MM:SS`` (or ``H:MM:SS`` past an hour) from a millisecond count.

    Used by the transport-bar time readout. libvlc returns ``-1`` for an
    unknown time/length (no media loaded yet, or a stream with no
    duration), so anything <= 0 collapses to ``00:00`` rather than a
    bogus negative clock.
    """
    total_s = int(ms // 1000) if ms and ms > 0 else 0
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _slider_to_fraction(value: float) -> float:
    """Map a transport-slider value (0.._SEEK_SLIDER_MAX) → 0.0..1.0.

    Clamped so a stray out-of-range value from the Tk scale can never
    drive libvlc ``set_position`` outside its valid domain.
    """
    frac = value / float(_SEEK_SLIDER_MAX)
    if frac < 0.0:
        return 0.0
    if frac > 1.0:
        return 1.0
    return frac


def _fraction_to_slider(fraction: float) -> float:
    """Map a libvlc position (0.0..1.0) → transport-slider value.

    Inverse of :func:`_slider_to_fraction`; clamped to the slider's
    range so a transient out-of-bounds ``get_position`` (libvlc returns
    values slightly past 1.0 near end-of-media) can't overshoot the
    widget.
    """
    if fraction < 0.0:
        fraction = 0.0
    elif fraction > 1.0:
        fraction = 1.0
    return fraction * _SEEK_SLIDER_MAX


def _clamp_time_ms(current_ms: float, delta_ms: float, total_ms: float) -> int:
    """Skip-button arithmetic: ``current + delta`` clamped to the media.

    Never returns < 0. When ``total_ms`` is known (> 0) the result is
    also capped just below the end (``total - 1``) so a forward skip
    past the end doesn't drive libvlc to a position it rejects; when the
    length is unknown (libvlc ``-1``/``0``) only the lower bound applies.
    """
    target = int(current_ms) + int(delta_ms)
    if target < 0:
        target = 0
    if total_ms and total_ms > 0 and target > total_ms - 1:
        target = int(total_ms) - 1
        if target < 0:
            target = 0
    return target


def _filler_regex(words: tuple[str, ...] = _FILLER_WORDS) -> re.Pattern[str]:
    """One regex for every filler in ``words`` plus the spaces before it.

    Whole words only, case-insensitive: a hyphen or apostrophe counts as
    part of the word, so "Mm-hmm" and "uh-huh" stay whole, and so does a
    dot or "@" inside a name ("user@um.com", "um.mp3"). Punctuation after
    the filler is NOT matched: "Hello um, world" keeps its comma
    ("Hello, world"); ``_strip_fillers`` tidies doubled punctuation.
    Unicode combining marks and hyphens are checked at replacement time.
    """
    alternatives = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
    return re.compile(
        rf"(?i)\s*(?<![\w'’@./\\-])(?:{alternatives})(?![\w'’@/\\-]|\.\w)"
    )


def _seg_float(seg: dict[str, Any], key: str, default: float = 0.0) -> float:
    """Read ``seg[key]`` as a float, coercing defensively to ``default``.

    Transcript JSON is user-supplied (or hand-edited), so a segment's
    ``start`` / ``end`` may carry a non-numeric value — a European
    decimal string like ``"1,5"``, a stray ``"abc"``, or ``None``. A
    bare ``float(seg.get(...))`` on those raises ``ValueError`` /
    ``TypeError`` and crashes the viewer at construction, bypassing the
    friendly "pick the .json" guard in :meth:`_load_segments`. Coercing
    to ``default`` (0.0) keeps the row visible with a sane timestamp
    instead of taking down the whole window.

    ``NaN`` / ``Infinity`` are also rejected: ``float("nan")`` and
    ``float("inf")`` parse cleanly, so they used to pass straight
    through and then blow up one step later in :func:`_fmt_hms`
    (``int(nan)`` → ``ValueError``, ``int(inf)`` → ``OverflowError``)
    — the exact construction crash this helper exists to prevent.
    Python's ``json`` parses the bare ``NaN`` / ``Infinity`` literals
    some tools emit, so this is real input, not just a hand-edit.
    """
    try:
        value = float(seg.get(key, default))
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(value):
        return default
    return value


def _cue_timeline(viewer: TranscriptViewer) -> list[tuple[float, int, float]]:
    """Start, row index and furthest end so far, in playback order."""
    # Timestamp edits replace the list but keep its display order. Build the
    # time index once for each revision without moving rows or word records.
    if getattr(viewer, "_timeline_revision", None) is not viewer.segments:
        timeline: list[tuple[float, int, float]] = []
        furthest = -math.inf
        for start, row in sorted((_seg_float(cue, "start"), i) for i, cue in enumerate(viewer.segments)):
            furthest = max(furthest, _seg_float(viewer.segments[row], "end", start))
            timeline.append((start, row, furthest))
        viewer._timeline = timeline
        viewer._timeline_revision = viewer.segments
    return viewer._timeline


#: More rows than any screen shows at once.
_MOST_ROWS_SHOWN = 150


def _show_all_lines(viewer: Any) -> None:
    """Switch off the filters that hide lines: the star first, then the search redraws the list."""
    marked_only = viewer.__dict__.get("_marked_only")
    if marked_only is not None:
        marked_only.set(False)
    viewer.search_var.set("")


def _choose_gaps(parent: tk.Misc, rows: list[dict], changes: dict[int, float], skipped: int) -> list[int]:
    chosen: list[int] = []

    class Preview(simpledialog.Dialog):
        def body(self, master):
            ttk.Label(master, text=_("Skipped {count} to protect timing or reading speed.",
                                     count=skipped)).pack()
            frame = ttk.Frame(master)
            frame.pack(fill="both", expand=True)
            self.tree = ttk.Treeview(frame, columns=("cue", "old", "new"), show="headings")
            for key, title in zip(("cue", "old", "new"), (_("Cue"), _("End"), _("New end"))):
                self.tree.heading(key, text=title)
                self.tree.column(key, width=px(135))
            scroll = ttk.Scrollbar(frame, command=self.tree.yview)
            self.tree.configure(yscrollcommand=scroll.set)
            scroll.pack(side="right", fill="y")
            self.tree.pack(fill="both", expand=True)
            for i, end in changes.items():
                self.tree.insert("", "end", iid=str(i), values=(
                    i + 1, _fmt_hms_ms(rows[i]["end"]), _fmt_hms_ms(end)))
            self.tree.selection_set(self.tree.get_children())
            return self.tree

        def buttonbox(self):
            bar = ttk.Frame(self)
            bar.pack(pady=6)
            apply = ttk.Button(bar, command=self.ok)
            apply.pack(side="left")
            ttk.Button(bar, text=_("Cancel"), command=self.cancel).pack(side="left")

            def count(event=None):
                n = len(self.tree.selection())
                apply.configure(text=f"{_('Apply')} ({n}/{len(changes)})", state="normal" if n else "disabled")

            self.tree.bind("<<TreeviewSelect>>", count)
            self.bind("<Escape>", self.cancel)
            count()

        def apply(self):
            chosen.extend(map(int, self.tree.selection()))

    Preview(parent, _("Add short gaps between subtitles…"))
    return chosen


def _fit_finding(message: str, font: tkfont.Font, room: int) -> tuple[str, int]:
    """Prefer two complete lines to scrolling when both fit in the pane."""
    width = font.measure(message)
    if room < width <= 2 * room + font.measure(" "):
        raw = plain(message)
        spaces = [i for i, ch in enumerate(raw) if ch == " "]
        last = bisect_right(spaces, room, key=lambda i: font.measure(raw[:i]))
        if last:
            split = spaces[last - 1]
            lines = [_in_reading_order(part) for part in (raw[:split], raw[split + 1:])]
            widest = max(map(font.measure, lines))
            if widest <= room:
                return "\n".join(lines), widest
    return message, width


def _quality_message(issue: subtitle_qc.QcIssue) -> str:
    """Translate the viewer's findings without changing exported diagnostics."""
    value, limit = issue.value, issue.limit
    if issue.code == "punctuation_space":
        return _("Check the space before punctuation.")
    if issue.code == "mismatched_quotes":
        return _("Check the opening and closing quotation marks.")
    if issue.code == "cross_cue_loop":
        return _("A phrase repeats across several cues. Check the audio.")
    if issue.code == "estimated_word":
        return _("Estimated word time")
    if issue.code == "collapsed_tail":
        return _("Check the last word times.")
    if issue.code == "stretched_word":
        return _("Check this unusually long word.")
    if issue.code == "instant_words":
        return _("Most words in this cue have no duration.")
    if issue.code == "bad_timing":
        return _("Segment timing is missing, negative, or invalid.")
    if issue.code == "out_of_order":
        return _("Segment starts before the previous segment.")
    if issue.code == "overlap":
        return _("Segment overlaps with the previous segment.")
    if issue.code == "empty_text":
        return _("Text has no visible characters.")
    if issue.code == "repeated":
        return _("Text is identical to the previous segment.")
    if value is None:
        return issue.message
    if issue.code == "non_positive_duration":
        return _("Duration is non-positive: {seconds}s.", seconds=f"{value:.3f}")
    if issue.code == "reading_speed":
        return _("Reading speed {speed} characters per second (limit {limit}).", speed=f"{value:.1f}", limit=limit)
    if issue.code == "too_short":
        return _("Duration {seconds}s is too short (minimum {limit}s).", seconds=f"{value:.3f}", limit=limit)
    if issue.code == "too_long":
        return _("Duration {seconds}s is too long (maximum {limit}s).", seconds=f"{value:.3f}", limit=limit)
    if issue.code == "gap_too_small":
        return _("Gap between segments {seconds}s is too small (minimum {limit}s).", seconds=f"{value:.3f}", limit=limit)
    if issue.code == "too_many_lines":
        return _("Segment has {count} lines (limit {limit}).", count=value, limit=limit)
    if issue.code == "line_too_long":
        message = _("Line is too long: {count} characters (limit {limit}).", count=value, limit=limit)
        return display(message + " " + _("(a 2-line break fits)")) if issue.suggestion else message
    return issue.message


def _cue_seek_seconds(seg: dict[str, Any]) -> float | None:
    """Only send valid, signed 64-bit millisecond times to the media player."""
    start = _seg_float(seg, "start", math.nan)
    return start if math.isfinite(start) and 0 <= start < (2**63 - 1) / 1000 else None


def _fmt_hms_ms(seconds: float) -> str:
    """``HH:MM:SS.mmm`` — millisecond-precision timestamp for the
    "Edit timestamp" dialog. Separate from :func:`_fmt_hms` (which the
    segment-list Time column uses) because the list only needs
    whole-second granularity, but hand-editing a segment's start/end
    needs sub-second precision to be useful."""
    seconds = max(0.0, coerce_seconds(seconds))
    total_ms = round(seconds * 1000)
    h, rem_ms = divmod(total_ms, 3_600_000)
    m, rem_ms = divmod(rem_ms, 60_000)
    s, ms = divmod(rem_ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def _parse_hms_ms(text: str) -> float | None:
    """Parse ``HH:MM:SS.mmm``, ``MM:SS.mmm``, or bare seconds into a
    float second count. Returns ``None`` on anything unparseable (a
    typo, empty field, negative or non-finite value) so the caller can
    show a friendly inline error instead of crashing on a hand-typed
    value. ``float("inf")`` / ``float("1e400")`` parse successfully but
    are rejected here — stored as a segment timestamp they would later
    crash :func:`_fmt_hms` (``int(inf)`` → ``OverflowError``)."""
    text = (text or "").strip()
    if not text:
        return None
    if ":" not in text:
        try:
            value = float(text)
        except ValueError:
            return None
        if not 0 <= value <= MAX_SECONDS:
            return None
        return value
    raw_parts = text.split(":")
    if len(raw_parts) not in (2, 3):
        return None
    try:
        parts = [float(p) for p in raw_parts]
    except ValueError:
        return None
    if any(p < 0 for p in parts):
        return None
    if len(parts) == 2:
        h = 0.0
        m, s = parts
    else:
        h, m, s = parts
    total = h * 3600 + m * 60 + s
    if not 0 <= total <= MAX_SECONDS:
        return None
    return total


_SUSPECT_REASONS = {
    "hint-echo": N_("Your spelling hints may be repeated here. Listen."),
    "repetition": N_("Repeated words"),
    "repeated-line": N_("Repeated line"),
    "bag-of-hallucinations": N_("Often misheard phrase"),
    "vad-disagreement": N_("No speech detected here"),
    "read again: Whisper had skipped this stretch": N_("Whisper skipped this part on the first pass"),
}


class _CueFlags(NamedTuple):
    """The same checks drive the row colours, navigation and explanation."""

    suspect: str
    overlaps: bool
    short: bool
    confidence: str

    def tags(self) -> tuple[str, ...]:
        tags = []
        if self.suspect:
            tags.append("suspect")
        if self.overlaps or self.short:
            tags.append("ts_warn")
        if self.confidence:
            tags.append(self.confidence)
        return tuple(tags)

    def explanation(self, line: int) -> str:
        reasons = []
        if self.suspect:
            reasons.append(translate(self.suspect))
        if self.overlaps:
            reasons.append(_("Overlaps previous line"))
        if self.short:
            reasons.append(_("under 1 s"))
        if self.confidence in ("conf_low", "conf_med"):
            reasons.append(_("Word confidence below {percent}%",
                             percent=60 if self.confidence == "conf_low" else 85))
        return display(" · ".join([f"#{line}", *reasons])) if reasons else ""


def _cue_flags(segments: list[dict[str, Any]], idx: int) -> _CueFlags:
    seg = segments[idx]
    start = _seg_float(seg, "start")
    end = _seg_float(seg, "end", start)
    overlaps = False
    if idx > 0:
        prev = segments[idx - 1]
        overlaps = start < _seg_float(prev, "end", _seg_float(prev, "start"))
    score = _segment_min_probability(seg)
    confidence = ""
    if score is not None:
        confidence = "conf_high" if score >= 0.85 else "conf_med" if score >= 0.6 else "conf_low"
    suspect = ""
    if seg.get("suspect"):
        reason = seg.get("suspect_reason")
        suspect = _SUSPECT_REASONS.get(reason if isinstance(reason, str) else "", N_("Suspect text"))
    # Subtraction and addition can both round at the one-second boundary.
    # Allow a nanosecond of noise, far below the timestamp resolution.
    return _CueFlags(suspect, overlaps, end - start < 1.0 - 1e-9, confidence)


def _segment_has_timing_issue(segments: list[dict[str, Any]], idx: int) -> bool:
    """Visual warning only. Timing issues never block saving."""
    if not 0 <= idx < len(segments):
        return False
    flags = _cue_flags(segments, idx)
    return flags.overlaps or flags.short


def _segment_min_probability(seg: dict[str, Any]) -> float | None:
    """Min word-confidence in a segment, or None when not available.

    A segment's ``words`` is normally a list of dicts, but a hand-edited
    / unrelated JSON may carry a list of NON-dict elements (e.g.
    ``words: [1, 2]`` or ``["a"]``). Calling ``.get(...)`` on a non-dict
    raises ``AttributeError`` — which the ``(TypeError, ValueError)``
    handler does NOT catch — crashing the viewer at construction and
    bypassing the friendly "pick the .json" guard in
    :meth:`_load_segments`. Skip non-dict entries defensively, mirroring
    the :func:`_seg_float` coercion style.
    """
    words = _seg_words(seg)
    probs: list[float] = []
    for w in words:
        if not isinstance(w, dict):
            continue
        # A word without a confidence value is unknown, not 0 %.
        raw = w.get("probability")
        if raw is None or isinstance(raw, bool):
            continue
        try:
            probability = float(raw)
        except (TypeError, ValueError, OverflowError):
            continue
        if 0 <= probability <= 1:
            probs.append(probability)
    if not probs:
        return None
    return min(probs)


def _os_open(path: str, parent: "tk.Misc | None" = None) -> None:
    """Open a file or folder with the OS default handler (cross-platform).

    Does not make the window wait for the opener; a failure is shown when it comes.
    """
    def done(error: BaseException | None) -> None:
        if error is not None and isinstance(parent, (tk.Tk, tk.Toplevel)):
            show_error(parent, _("Open failed"), _("Could not open that folder."),
                       detail=str(error))

    open_async(path, parent, done)


def _with_ending(path: str, fmt: str) -> str:
    """``path`` as a name of the format ``fmt``: "talk.pdf" chosen for a Word file is "talk.docx".

    Only an ending of another output format is replaced; "talk 10.30" keeps its dot."""
    path = path.rstrip(" .")  # Windows drops them from a name
    base, ending = os.path.splitext(path)
    known = {extension_for(name) for name in supported_formats()} - {fmt}
    if ending[1:].lower() in known:
        path = base
    return path if path.lower().endswith(f".{fmt}") else f"{path}.{fmt}"


def _dir_has_vlc_lib(d: str) -> bool:
    """True if dir ``d`` contains the platform's libvlc shared library."""
    if not d or not os.path.isdir(d):
        return False
    if os.name == "nt":
        return os.path.isfile(os.path.join(d, "libvlc.dll"))
    try:
        for entry in os.listdir(d):
            # libvlc.dylib (mac) / libvlc.so, libvlc.so.5 (linux)
            if entry.startswith("libvlc.") and (".so" in entry or entry.endswith(".dylib")):
                return True
    except OSError:
        return False
    return False


def _locate_vlc_dir() -> str | None:
    """Best-effort path to the dir holding the libvlc shared library.

    python-vlc ctypes-loads libvlc at *import* time; if VLC is installed in
    a standard location that the loader doesn't search, the import fails
    even though VLC is present (the user's "VLC says not installed"
    report). Returning its dir lets _try_load_vlc point python-vlc at it.
    Covers Windows (registry + Program Files), macOS (VLC.app), and Linux
    (the usual library dirs).
    """
    candidates: list[str] = []
    if os.name == "nt":
        try:
            import winreg  # type: ignore[import-not-found]

            for flag in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(
                        winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\VideoLAN\VLC",
                        0, winreg.KEY_READ | flag,
                    ) as key:
                        install_dir, _unused = winreg.QueryValueEx(key, "InstallDir")
                        if install_dir:
                            candidates.append(str(install_dir))
                except OSError:
                    pass
        except ImportError:
            pass
        for env_var in ("PROGRAMW6432", "PROGRAMFILES", "PROGRAMFILES(X86)"):
            base = os.environ.get(env_var)
            if base:
                candidates.append(os.path.join(base, "VideoLAN", "VLC"))
    elif sys.platform == "darwin":
        candidates += [
            "/Applications/VLC.app/Contents/MacOS/lib",
            os.path.expanduser("~/Applications/VLC.app/Contents/MacOS/lib"),
        ]
    else:  # linux / other unix — usual shared-library dirs
        candidates += [
            "/usr/lib", "/usr/lib64", "/usr/local/lib",
            "/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu",
            "/snap/vlc/current/usr/lib",
        ]
    for d in candidates:
        if _dir_has_vlc_lib(d):
            return d
    return None


def _vlc_lib_file(d: str) -> str | None:
    """Absolute path to the libvlc shared library inside dir ``d``."""
    if os.name == "nt":
        p = os.path.join(d, "libvlc.dll")
        return p if os.path.isfile(p) else None
    try:
        for entry in sorted(os.listdir(d)):
            if entry.startswith("libvlc.") and (".so" in entry or entry.endswith(".dylib")):
                return os.path.join(d, entry)
    except OSError:
        return None
    return None


def _vlc_plugins_dir(d: str) -> str | None:
    """Best-effort VLC plugins dir. Layouts: <vlc>/plugins (Windows),
    <...>/MacOS/plugins (sibling of the lib dir on macOS), and
    <libdir>/vlc/plugins (Linux)."""
    for cand in (
        os.path.join(d, "plugins"),
        os.path.join(os.path.dirname(d), "plugins"),
        os.path.join(d, "vlc", "plugins"),
    ):
        if os.path.isdir(cand):
            return cand
    return None


def _vlc_missing_hint(platform: str) -> str:
    """User-facing text for "libvlc could not be loaded".

    Only Windows has the 32-bit/64-bit VLC mix-up (the app is 64-bit there);
    macOS and Linux get platform-neutral wording.
    """
    if platform == "win32":
        return _(
            "VLC media player isn't installed (or is the 32-bit build — "
            "this app is 64-bit and needs the 64-bit VLC). Install the "
            "64-bit VLC to enable embedded playback."
        )
    return _(
        "VLC media player isn't installed (or doesn't match this "
        "computer's architecture). Install VLC to enable embedded "
        "playback."
    )


def _vlc_start_failed_hint(platform: str) -> str:
    """User-facing text for "libvlc loaded but vlc.Instance() failed"."""
    if platform == "win32":
        return _(
            "VLC loaded but could not start (its plugins may be missing or "
            "the architecture doesn't match — this app is 64-bit). "
            "Reinstall the 64-bit VLC to enable embedded playback."
        )
    return _(
        "VLC loaded but could not start (its plugins may be missing or "
        "the architecture doesn't match). Reinstall VLC to enable "
        "embedded playback."
    )


def _try_load_vlc() -> tuple[Any, str]:
    """Return ``(vlc_module_or_None, error_message)``.

    Two ways for VLC to be unavailable: the python-vlc Python
    binding isn't installed, or it is but libvlc.dll can't be
    found on the system. python-vlc raises FileNotFoundError (a
    subclass of OSError) at import time when libvlc.dll is
    missing on Windows — catch both.
    """
    # Point python-vlc at a standard VLC install before importing, so an
    # installed-but-not-on-PATH VLC is still found.
    # The AppImage uses the host's loader and libvlc's own plugin discovery.
    # A Snap library or an unrelated /usr/lib/plugins directory must not
    # override them. Explicit python-vlc environment settings still work.
    appimage = sys.platform == "linux" and getattr(sys, "frozen", False)
    vlc_dir = None if appimage else _locate_vlc_dir()
    if vlc_dir:
        lib_file = _vlc_lib_file(vlc_dir)
        if lib_file:
            os.environ.setdefault("PYTHON_VLC_LIB_PATH", lib_file)
        plugins = _vlc_plugins_dir(vlc_dir)
        if plugins:
            os.environ.setdefault("PYTHON_VLC_MODULE_PATH", plugins)
        if os.name == "nt":
            try:
                os.add_dll_directory(vlc_dir)  # type: ignore[attr-defined]
            except (OSError, AttributeError):
                pass
    try:
        import vlc  # type: ignore[import-not-found]
    except ImportError as e:
        return None, _("python-vlc binding not installed: {error}", error=e)
    except OSError:
        # libvlc.dll not loadable — either VLC isn't installed, or it's the
        # wrong architecture (this app is 64-bit, so it needs 64-bit VLC).
        return None, _vlc_missing_hint(sys.platform)
    except (Exception, SystemExit) as exc:
        # python-vlc can exit on a bad explicit library path or raise
        # NotImplementedError. Frozen ctypes can also wrap a loader error.
        if not appimage:
            raise
        logger.warning("System VLC import failed (%s)", type(exc).__name__)
        return None, _vlc_missing_hint(sys.platform)
    # python-vlc 3.0.21203 passes a failed find_library result to CDLL.
    # CDLL(None) succeeds but refers to this process, not to libvlc.
    if appimage and not hasattr(getattr(vlc, "dll", None), "libvlc_new"):
        logger.info("No system libvlc entry point. Using the system player.")
        sys.modules.pop("vlc", None)  # the next try looks for the library again
        return None, _vlc_missing_hint(sys.platform)
    try:
        inst = vlc.Instance("--no-xlib") if appimage else vlc.Instance()
        if inst is None:
            raise RuntimeError("vlc.Instance() returned None")
        # Release the probe instance immediately. Leaking it (and then
        # creating a SECOND instance in _init_vlc_player) keeps two native
        # libvlc instances alive at once, which worsens the native
        # instability around the HWND bind on Windows.
        try:
            inst.release()
        except Exception:  # noqa: BLE001
            pass
        return vlc, ""
    except Exception as exc:  # noqa: BLE001
        if appimage:
            logger.warning("System VLC instance failed (%s)", type(exc).__name__)
        sys.modules.pop("vlc", None)  # as above: a system Python caches the missing library too
        return None, _vlc_start_failed_hint(sys.platform)


def _set_segment_text(seg: dict[str, Any], text: str, *, keep_wrap: bool = False) -> None:
    """Replace a segment's text and drop a word list it no longer matches.

    The per-word list (karaoke timing, confidence colours) describes the
    words as transcribed. After an edit it would spell the old wording, and
    word-level exports would bring the corrected-away words back, so it is
    removed unless it still spells the new text.
    """
    had_wrap = keep_wrap and _seg_text(seg, subtitle=True) != _seg_text(seg)
    seg.pop("unspaced_break", None)
    if not segment_ops.valid_hangul_continuation(seg.get("hangul_continuation"), text):
        seg.pop("hangul_continuation", None)
    seg["text"] = text
    if had_wrap and text.count("\n") == 1 and "\r" not in text:
        left, right = text.split("\n")
        if left.strip() and right.strip() and not left[-1].isspace() and not right[0].isspace():
            seg["unspaced_break"] = {"offset": len(left.lstrip()), "edge": left[-1] + right[0]}
    if "words" in seg and not words_match_text(seg):
        del seg["words"]


# The texts the AI panel shows while an action runs and when it fails, by the action's
# English name (TranscriptViewer._run_ai_task). Whole sentences, so translators can reorder.
_AI_TASK_TEXTS: dict[str, tuple[str, str]] = {
    "Summarise": (N_("Summarise…"), N_("Summarise failed: {error}")),
    "Action items": (N_("Action items…"), N_("Action items failed: {error}")),
    "Ask": (N_("Ask…"), N_("Ask failed: {error}")),
    "Translate": (N_("Translate…"), N_("Translate failed: {error}")),
}


def _strip_fillers(text: str, pattern: re.Pattern[str]) -> str:
    """Return ``text`` with filler words removed and the punctuation around
    them tidied: "Hello, um, world" -> "Hello, world", "Hello um. Bye" ->
    "Hello. Bye", "Um, so" -> "so". Text without a filler comes back
    unchanged apart from surrounding whitespace."""
    # Keep removal sites until tidying is complete: unrelated punctuation and
    # whitespace elsewhere in the segment must remain byte-for-byte intact.
    marker = "\ue000"
    while marker in text:
        marker += "\ue000"
    def mark_filler(match: re.Match[str]) -> str:
        start = match.start()
        while start < match.end() and text[start].isspace():
            start += 1
        if (match.start() and text[match.start() - 1].isdecimal()
                and text[start:match.end()].lower() == "mm"):
            return match.group()  # A measurement in millimetres.
        neighbours = [text[start - 1] if start else "",
                      text[match.end()] if match.end() < len(text) else ""]
        if any(char and (char == "\u00ad" or unicodedata.category(char).startswith("M")
                         or "HYPHEN" in unicodedata.name(char, "")) for char in neighbours):
            return match.group()  # A real word part, not a standalone filler.
        return marker

    cleaned = pattern.sub(mark_filler, text)
    if cleaned == text:
        return text.strip()
    hole = rf"{re.escape(marker)}(?:\s*{re.escape(marker)})*"
    cleaned = re.sub(rf"\(\s*[,;:]?\s*{hole}[,;:]?\s*\)|\[\s*[,;:]?\s*{hole}[,;:]?\s*\]",
                     marker, cleaned)
    cleaned = re.sub(rf"(^|\s)[\"“]\s*[,;:]?\s*{hole}[,;:]?\s*[\"”](?=[\s,.!?]|$)",
                     lambda m: m.group(1) + marker, cleaned)
    cleaned = re.sub(rf"([,;:])\s*{hole}\s*[,;:]", lambda m: m.group(1) + marker, cleaned)
    cleaned = re.sub(rf"[,;:]\s*{hole}\s*([.!?…])", lambda m: marker + m.group(1), cleaned)
    cleaned = re.sub(rf"([.!?…])\s*{hole}\s*[,;:]", lambda m: m.group(1) + marker, cleaned)
    cleaned = re.sub(rf"([-–—])\s*{hole}\s*[-–—]", lambda m: m.group(1) + marker, cleaned)
    cleaned = re.sub(rf"(^|\s)([\"“«(\[])\s*{hole}\s*[,;:]\s*",
                     lambda m: m.group(1) + m.group(2) + marker, cleaned)
    cleaned = re.sub(rf"^\s*{hole}[,;:.!?\s]*", "", cleaned)

    def remove_site(match: re.Match[str]) -> str:
        spaced = any(char.isspace() for char in match.group())
        return " " if spaced and match.start() > 0 and match.end() < len(cleaned) else ""

    return re.sub(rf"\s*{hole}\s*", remove_site, cleaned).strip()


def focus_cancel(window: tk.Toplevel, cancel: ttk.Button) -> None:
    """An asynchronous result should only take focus from its own parent."""
    # Tk's own popups need not have Python widgets for focus_get().
    prior = window.tk.call("focus")
    if prior and str(window.tk.call("winfo", "toplevel", prior)) == str(window.master):
        _focus_on_open(window, cancel)


def _focus_on_open(window: tk.Toplevel, target: tk.Misc) -> None:
    """Let Tk map the window first. Never force focus back from another app."""
    from app import desktop_alert

    def focused() -> tk.Misc | str | None:
        try:
            return window.focus_displayof()
        except KeyError as unwrapped:  # Tk's own file dialog, message box or list: no Python widget
            return str(unwrapped)

    aqua = mac_native.is_aqua(window)
    origin = focused()

    def foreground() -> bool:
        if aqua:
            return desktop_alert.window_has_focus(window.master)
        current = focused()
        if isinstance(origin, str):  # that dialog closes and hands the focus to another window of the app
            return current is not None
        return current is not None and (current is origin or current is window)

    def activate() -> None:
        if target.winfo_viewable() and foreground():
            target.focus_set()

    def mapped(event: tk.Event) -> None:
        if event.widget is target:
            target.unbind("<Map>", binding)
            window.after_idle(activate)

    if foreground():
        window.deiconify()
        window.lift()
        if target.winfo_viewable():
            window.after_idle(activate)
        else:
            binding = target.bind("<Map>", mapped, add="+")


class TranscriptViewer(tk.Toplevel):
    """Modal viewer for a saved transcript JSON.

    Build it via :func:`open_viewer` from anywhere in the app.
    """

    # The transcript's language, when known (set in __init__; the class default keeps
    # partly built viewers working, as some tests make them).
    language: str | None = None
    # Transient like a dialog, but usable beside the main window: the macOS file
    # queue and the About/Settings items do not treat it as a modal (app/mac_native.py).
    _non_modal = True
    # The JSON revision loaded or last saved here.
    _disk_stamp: viewer_exports.FileStamp | None = None
    # None before the first Save, when a hand-edited subtitle can be opened directly.
    _saved_exports: dict[str, viewer_exports.FileStamp] | None = None
    _output_paths: tuple[str, ...] | None = None
    _confirm_legacy_exports = False
    _registry_key: str | None = None
    _pictures: PictureReview | None = None
    # Defaults for a viewer built without __init__ (tests drive _load_segments that way).
    media_path: str | None = None
    _scan_generation: int = 0
    _timeline_revision: list[dict[str, Any]] | None = None
    _timeline: list[tuple[float, int, float]]
    _reselected: str | None = None  # row selected again by _show_edit_revision
    _file_jobs: int = 0  # exports running in a thread (_run_file_job)
    _speech_cancel: threading.Event | None = None
    _timing_cancel: threading.Event | None = None
    _clip_cancel: threading.Event | None = None  # set while a clip is being saved
    _playback_audio_track: int | None = None
    _speed = 1.0
    _clock: tuple[int, float] | None = None  # (time libvlc reported last, when it was new)
    _sound: viewer_sound.Playback | None = None
    _library_pair: str | None = None
    _ear: viewer_ear.Ear | None = None
    _recovery: viewer_recovery.Watch | None = None
    _vlc_media: Any = None
    # Where Play starts when the player is stopped; None = where the player is.
    _pending_seek_ms: int | None = None
    _ai_poll_id: str | None = None
    _cell_width = 0  # of the text column, for which the right-to-left lines in _cut_rows were cut
    _cells_timer: str | None = None
    _cell_font: tkfont.Font | None = None
    _cut_rows: set[int] = set()  # the lines whose cell was cut since the list was filled; replaced, never changed here

    @property
    def _dirty(self) -> bool:
        """True while the list holds edits that are not saved to the JSON."""
        return bool(self.__dict__.get("_dirty_flag", False))

    @_dirty.setter
    def _dirty(self, value: bool) -> None:
        self.__dict__["_dirty_flag"] = bool(value)
        # macOS: the dot in the close button; a no-op on Windows and Linux.
        mac_native.set_modified(self, bool(value))

    def __init__(
        self,
        master: "tk.Tk | tk.Toplevel",
        json_path: str,
        media_path: str | None = None,
        initial_seek_seconds: float | None = None,
        language: str | None = None,
        *,
        playback_path: str | None = None,
        allow_media_guess: bool = True,
        initial_segment_index: int | None = None,
        output_paths: list[str] | None = None,
        confirm_legacy_exports: bool = False,
        prepared: PreparedTranscript | None = None,
        pictures: PictureResult | None = None,
    ) -> None:
        super().__init__(master)
        self._title = _("Transcript — {name}", name=os.path.basename(json_path))
        self.title(self._title)
        width, height = scaled_size(self, 1180, 720)
        # macOS: end above the Dock; the window may then be dragged shorter (see minsize below).
        height = mac_native.fit_height(self, height)
        self.geometry(f"{width}x{height}")
        # Keep the toolbars visible at the viewer's launch width.
        self.minsize(
            width,
            min(height, mac_native.FITTED_MIN_HEIGHT_PX) if mac_native.is_aqua(self) else height,
        )
        # macOS opens a new window at its own offset, which pushed this one past the right edge
        # of a 1280x800 screen and under the Dock; place it over the main window, on screen.
        mac_native.centre_over(
            self, master, width, height, reserve_bottom=mac_native.DOCK_ROOM_PX,
        )
        self.transient(master)
        place_over(self, master, width, height)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.json_path = json_path
        self._output_paths = tuple(output_paths) if output_paths is not None else None
        self._confirm_legacy_exports = confirm_legacy_exports
        # macOS: the transcript file as the window's proxy icon in the title bar.
        mac_native.set_title_path(self, json_path)
        # Export next to the JSON -> its stamp, for the ones that still
        # match the JSON (see _scan_siblings); Save rewrites only those.
        self._synced_siblings: dict[str, viewer_exports.FileStamp | None] = {}
        # The same files -> (writer key, audio_path) that rebuilds each one exactly.
        self._sibling_plan: dict[str, tuple[str, str]] = {}
        # Exports that could not be read or rebuilt for the comparison.
        self._sibling_unchecked: set[str] = set()
        # The scan and the rebuilds run in worker threads (a Word build of a long
        # transcript takes tens of seconds); the events and the lock are how they hand
        # over. Nothing in a worker touches a widget.
        self._scan_fast_done = threading.Event()  # the quick exports are checked
        self._scan_fast_done.set()
        self._scan_done = threading.Event()  # ... and the Word file too
        self._scan_done.set()
        self._scan_generation = 0
        self._scan_start: Any = None  # starts the scan thread; None once started
        self._export_lock = threading.Lock()
        self._export_pending: str | None = None  # the JSON text of the newest Save
        self._export_running = False
        self._export_idle = threading.Event()
        self._export_idle.set()
        self._export_fast_done = threading.Event()
        self._export_fast_done.set()
        self._export_reports: list[viewer_exports.ExportReport] = []
        self._export_remaining: set[str] = set()  # files of the running job not yet dealt with
        self._export_poll_id: str | None = None
        if prepared is not None:
            self.media_path = prepared.repair or prepared.media
        elif playback_path:
            self.media_path = _managed_repair_path(playback_path)
        else:
            self.media_path = media_path if media_path and os.path.isfile(media_path) else None
            if not self.media_path and allow_media_guess:
                self.media_path = _find_media_next_to(json_path)
        # Playback can use a neighboring copy. A rerun of a known source must
        # fail if that exact file is missing, even when another file matches.
        self._comparison_media_path = media_path or self.media_path
        self._comparison_repair_path = playback_path
        # The transcript's language when the opener knows it (a queue task); the JSON itself has
        # none. Picks the regional font for Han text without kana (app.theme.script_fonts);
        # None (file picker, search results) leaves Han to Tk's default fallback font.
        self.language = language or None

        self.segments: list[dict[str, Any]] = []
        self.filtered_indices: list[int] = []
        self._dirty = False
        self._active_segment_idx: int | None = None
        self._active_word_idx: int | None = None
        # Set on _on_close so any pending after() tick or watcher
        # callback short-circuits before touching destroyed widgets.
        self._closing = False
        # Track find/replace dialog so we can destroy it before the
        # parent viewer closes (otherwise it becomes a zombie that
        # crashes on the next button click).
        self._find_dialog: "FindReplaceDialog | None" = None
        self._cue_drafts: set[EditCueDialog | EditTimestampDialog | viewer_ear.Ear] = set()
        self._row_menu: tk.Menu | None = None

        self.vlc_mod, self.vlc_unavailable_reason = (
            (None, "") if pictures is not None or distribution.is_store_build() else _try_load_vlc()
        )
        self.vlc_instance: Any = None
        self.vlc_player: Any = None
        self.vlc_seek_after: str | None = None
        # True from the player's creation until its window is bound (or given up on):
        # nothing may start playback in between, or libvlc opens a window of its own.
        self._vlc_bind_pending = False
        self._vlc_bind_tries = 0
        self._vlc_binding = False
        self._vlc_bind_id: str | None = None
        # True while the user is dragging the transport seek slider. The
        # position loop checks this and skips updating the slider so its
        # thumb doesn't snap back to the playhead mid-drag (see
        # _update_position / _on_seek_*).
        self._seeking = False

        # AI panel state (see _build_ai_panel). The runner is built lazily
        # on first use and cached for the rest of this viewer's lifetime —
        # a local LLMRunner pays a multi-second model-load cost, so
        # rebuilding it per click would make Summarise-then-Ask-then-
        # Translate needlessly slow.
        self._llm_runner: Any = None
        self._llm_runner_cache_key: tuple[Any, ...] | None = None
        self._ai_busy = False
        self._bilingual_cancel: threading.Event | None = None

        if pictures is not None:
            # Bitmap cues may share times. Keep their exact order and expose
            # only edits that retain the one-to-one link to a source image.
            from app.dialogs.picture_review import PictureReview
            self._pictures = PictureReview(self, pictures)
            self._pictures.refresh()
            shortcuts.bind_shortcut(self, "s", self._save_changes)
            rtl_layout.mirror_window(self)
            self._align_columns()
            self._registry_key = f"picture:{id(self)}"
            _OPEN_VIEWERS[self._registry_key] = self
            return

        self._build_widgets()
        self._load_segments(prepared)
        self._show_speaker_column()
        if not playback_path and self.segments and self.segments[0].get("audio_repaired") is True:
            self.media_path = None if prepared is not None else _managed_repair_path(media_path)
            self._refresh_media_label()
            if self.media_path is None:
                self._disable_embedded_playback()
        self._defer_media = bool(prepared and prepared.library)
        self._export_source = (share_page.export_source(self.media_path, sample=False) if self._defer_media
                               else share_page.export_source(self.media_path))
        self._populate_listbox()
        if prepared is not None:
            self.chapters = prepared.chapters
            self._populate_chapters_list()
        else:
            self._load_chapters()
        if self._disk_stamp:
            self._recovery = viewer_recovery.Watch(self)
        if self._app_config().get("viewer_reading_view", True):
            # A person who opens a transcript wants to read it; the list cuts long lines off.
            self._reading_enabled.set(True)
            self._toggle_reading()
        if self.media_path:
            self._init_vlc_player()
            self._show_correct_hint()
        if initial_seek_seconds is not None:
            self._seek_to(initial_seek_seconds)
            self._select_segment_near(initial_seek_seconds, initial_segment_index)

        # Find-and-replace shortcut.
        shortcuts.bind_shortcut(self, "f", self._open_find_replace)
        shortcuts.bind_shortcut(self, "s", self._save_changes)
        shortcuts.bind_shortcut(self, "z", lambda: self._history_shortcut(self._undo_edit))
        shortcuts.bind_shortcut(self, "y", lambda: self._history_shortcut(self._redo_edit))
        shortcuts.bind_shift_shortcut(self, "z", lambda: self._history_shortcut(self._redo_edit))

        # Transport keyboard niceties — bound to THIS Toplevel only (not
        # bind_all) so they don't leak into the main app window. Left /
        # Right scrub ∓5s; Space toggles play/pause. All call guarded
        # player methods, so they're harmless when there's no embedded
        # player.
        self.bind("<Left>", self._on_key_skip_back)
        self.bind("<Right>", self._on_key_skip_fwd)
        self.bind("<space>", self._on_key_toggle_play)

        # Registered last: a window that failed half-way is never the one
        # open_viewer brings forward.
        rtl_layout.mirror_window(self)  # before it is shown, not while it is looked at
        self._align_columns()
        self._registry_key = prepared.key if prepared is not None else _viewer_path(json_path)
        _OPEN_VIEWERS[self._registry_key] = self

    # -- widgets ---------------------------------------------------------

    def _build_cue_tree(self, left: ttk.Frame) -> ttk.Scrollbar:
        cols = ("time", "speaker", "text")
        # sv_ttk's selected row is nearly the list's own colour on the dark theme, and its text
        # colour would replace the confidence colour: an empty map leaves the row's own.
        ttk.Style(self).map("Transcript.Treeview", foreground=[],
                            background=[("selected", tokens.themed(tokens.ROW_SELECTED))])
        self.tree = ttk.Treeview(left, columns=cols, show="headings", style="Transcript.Treeview")
        self.tree.heading("time", text=pgettext("column", "Time"))
        self.tree.heading("speaker", text=pgettext("column", "Speaker"))
        self.tree.heading("text", text=pgettext("column", "Segment"))
        # Only the text takes the room that is left. Wider columns than the pane are cut at the
        # right, which in a right-to-left window is where the time and the speaker stand.
        self.tree.column("time", width=px(78), anchor="w", stretch=False)
        self.tree.column("speaker", width=px(128), anchor="w", stretch=False)
        # Start narrow. Tk can retain this width when first mapped from reading view.
        self.tree.column("text", width=px(78))
        # Confidence colour tags. The cell text becomes the colour;
        # background stays unchanged so the row's highlight tag
        # (for karaoke) layers cleanly on top.
        self.tree.tag_configure("conf_high", foreground=tokens.themed(tokens.SUCCESS_STRONG))     # green
        self.tree.tag_configure("conf_med", foreground=tokens.themed(tokens.WARNING_STRONG))      # amber
        self.tree.tag_configure("conf_low", foreground=tokens.themed(tokens.DANGER_STRONG))      # red
        self.tree.tag_configure("active", background=tokens.themed(tokens.ROW_ACTIVE))        # karaoke
        # v0.8 — segments the hallucination detector flagged as suspect.
        # Light-red background so the row stands out at a glance; the
        # confidence foreground colour layers on top normally.
        self.tree.tag_configure("suspect", background=tokens.themed(tokens.ROW_SUSPECT))
        # Light-orange background for a segment that overlaps the
        # previous one or is under 1s long — set after a manual
        # "Edit timestamp..." edit produces something odd. "suspect"
        # (hallucination) takes visual priority when both apply, since
        # tags earlier in the applied tuple win ties in ttk.Treeview.
        self.tree.tag_configure("ts_warn", background=tokens.themed(tokens.ROW_WARN))
        vsb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        return vsb

    def _build_widgets(self) -> None:
        outer = ttk.Frame(self, padding=8)
        outer.pack(fill="both", expand=True)

        searchbar = ttk.Frame(outer)
        searchbar.pack(fill="x", pady=(0, 6))
        help_icon(
            searchbar,
            lazy("Segment list colours: green/amber/red text is the model's "
            "confidence (high/medium/low). A red row background "
            "means the hallucination detector flagged that segment as "
            "suspect. An orange row background means its timing "
            "overlaps the previous segment or is under 1s (usually "
            "after a manual 'Edit timestamp...' edit). A yellow "
            "highlight marks the segment now playing."),
        ).pack(side="right")
        guide = ttk.Button(searchbar, text=_("How to edit"), command=self._edit_guide, takefocus=True)
        guide.pack(side="right", padx=4)
        for key in ("<space>", "<Return>"):
            guide.bind(key, lambda e: (guide.invoke(), "break")[1])
        ttk.Label(searchbar, text=_("Search:")).pack(side="left", padx=(0, 4))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._on_search())
        self._search_entry = ttk.Entry(searchbar, textvariable=self.search_var, width=18)
        self._search_entry.pack(side="left")
        self._search_clear = ttk.Button(
            searchbar, text=pgettext("button", "Clear"), command=lambda: self.search_var.set(""),
        )
        self._search_clear.pack(side="left", padx=(4, 0))
        self._flagged_indices: list[int] = []
        self._next_flag_btn = ttk.Button(
            searchbar, text=_("Next flagged line"), command=self._next_flag, takefocus=True,
        )
        self._next_flag_btn.pack(side="left", padx=(4, 0))
        self._marked_only = tk.BooleanVar(self, False)
        star = self._star = ttk.Checkbutton(
            searchbar, text=_STAR, variable=self._marked_only, command=self._on_star, style="Toggle.TButton")
        star.pack(side="left", padx=(4, 0))
        star.bind("<space>", lambda _event: (star.invoke(), "break")[1])
        bind_tooltip(star, lazy("Show only the marked lines. The M key marks a line."))
        # A button press must not also trigger the window's Space-to-play binding.
        self._next_flag_btn.bind("<space>", self._next_flag)
        self._next_flag_btn.bind("<Return>", self._next_flag)
        self.bind("<F8>", self._next_flag)

        # Pack the file name last so a long name yields space to the search controls.
        self._media_label = ttk.Label(searchbar, width=1, anchor="e", foreground=tokens.themed(tokens.TEXT_MUTED))
        self._refresh_media_label()
        self._media_label.pack(side="right", fill="x", expand=True, padx=8)

        toolbar = ttk.Frame(outer)
        toolbar.pack(fill="x", pady=(0, 6))
        edit = ttk.Menubutton(toolbar, text=_("Edit"))
        self._edit_menu = tk.Menu(edit, tearoff=False, postcommand=self._refresh_history_menu)
        edit.configure(menu=self._edit_menu)
        for label, key, command in ((_("Undo"), "z", self._undo_edit),
                                    (_("Redo"), "y", self._redo_edit)):
            self._edit_menu.add_command(label=label, accelerator=shortcuts.menu_accelerator(key),
                                        command=command, state="disabled")
        self._edit_menu.add_command(label=_("Remove fillers"), command=self._remove_fillers)
        from app.dialogs import viewer_missing
        self._edit_menu.add_command(label=_("Check for missing words"), command=lambda: viewer_missing.show(self))
        self._edit_menu.add_separator()
        self._add_line_commands(self._edit_menu, [])
        edit.pack(side="left", padx=(0, 4))
        help_icon(
            toolbar,
            lazy("Deletes standalone filler words of the transcript's language "
            "(English um, uh, er; German äh, ähm; French euh; …) from every "
            "segment's text. Only whole filler words are removed and the "
            "punctuation stays. Languages without a list are left alone. "
            "Review the segment list before saving."),
        ).pack(side="left", padx=(0, 4))
        ttk.Button(toolbar, text=_("Find & Replace  ({shortcut})",
                                   shortcut=shortcuts.accel_text('f')),
                   command=self._open_find_replace).pack(side="left", padx=(0, 4))
        save = ttk.Button(toolbar, text=_("Save"), command=self._save_changes)
        save.pack(side="left", padx=(0, 4))
        bind_tooltip(save, lazy("Save changes  ({shortcut})", shortcut=shortcuts.accel_text("s")))

        ttk.Button(toolbar, text=translate(share_page.BUTTON_TEXT),
                   command=self._save_shareable_page).pack(side="left")
        self._wide_actions(toolbar, ((_("Remove fillers"), self._remove_fillers),
                                     (reveal_label(_("Open folder")), self._open_json_folder)))

        # Body: left = segment list, right = media controls
        body = ttk.PanedWindow(outer, orient="horizontal")
        body.pack(fill="both", expand=True)

        left = ttk.Frame(body)
        body.add(left, weight=3)

        vsb = self._build_cue_tree(left)
        # Reserve the five lines only when there is a selection to read.
        # Keep the existing widget paths of the reading controls stable.
        self._line_panel = ttk.Frame(left, name="line_preview")
        self._line_panel.columnconfigure(0, weight=1)
        self._preview_wait: str | None = None
        self._reveal_selection = False
        self._line_text = ReadingText(
            self._line_panel, lambda text: self._copy_to_clipboard(text), wrap="word", width=1, height=5, padx=6, pady=2,
            relief="flat", state="disabled", takefocus=False,
        )
        script_fonts.use_text_font(self._line_text)
        self._line_text.configure(height=5)
        self._line_text.grid(row=0, column=0, sticky="ew")
        self._hover_y: int | None = None
        self._flag_item = ""
        self._flag_reason = ttk.Label(left, width=1, wraplength=px(400))
        self._flag_reason.grid(row=2, column=0, columnspan=2, sticky="ew")
        self._flag_reason.bind("<Configure>", lambda event: self._flag_reason.configure(
            wraplength=max(1, event.width - 6),
        ))
        # Between the text and the buttons: a notice there covers neither.
        dock_notices(self, "grid", in_=left, row=3, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self._build_reading_controls(left, vsb)
        self._fix_strip = viewer_fixes.FixStrip(self, left, row=6)
        # Shown while a clip is written.
        self._clip_row = ttk.Frame(left)
        self._clip_row.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Button(self._clip_row, text=_("Cancel"), command=self._cancel_clip).pack(side="right")
        self._clip_progress = ttk.Progressbar(self._clip_row, maximum=100)
        self._clip_progress.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._clip_row.grid_remove()
        self.tree.configure(yscrollcommand=self._on_tree_scroll)
        self.tree.bind("<Configure>", self._on_tree_resize)
        self.tree.bind(rtl_layout.COLUMNS_FITTED, self._on_columns_fitted)
        self.tree.bind("<Motion>", self._on_flag_hover)
        self.tree.bind("<Leave>", self._on_flag_leave)
        self.tree.bind("<<TreeviewSelect>>", self._on_segment_select)
        self.tree.bind("<Button-1>", self._press_cue)
        self.tree.bind("<Double-Button-1>", self._on_segment_double_click)
        self.tree.bind("<ButtonRelease-1>", self._listen_to_row, add="+")
        self.tree.bind("<KeyPress>", self._on_mark_key)
        # Right-click menu — currently only the speaker rename entry,
        # extensible later. Track which item was clicked so the menu
        # acts on the right row even when no row is selected.
        bind_context_menu(self.tree, self._on_segment_right_click)

        right = ttk.Frame(body, padding=(8, 0, 0, 0))
        body.add(right, weight=2)
        rtl_layout.mirror_panes(body)  # right-to-left: the transcript pane at the right
        body.bind("<Map>", lambda _event: self._give_transcript_room(body, left))

        self._right_notebook = ttk.Notebook(right)
        self._right_notebook.pack(fill="both", expand=True)
        media_tab = ttk.Frame(self._right_notebook, padding=(4, 6, 0, 0))
        chapters_tab = ttk.Frame(self._right_notebook, padding=(4, 6, 0, 0))
        ai_tab = None
        self._right_notebook.add(media_tab, text=_("Media"))
        self._right_notebook.add(chapters_tab, text=_("Chapters"))
        if not distribution.is_store_build():
            ai_tab = ttk.Frame(self._right_notebook, padding=(4, 6, 0, 0))
            self._right_notebook.add(ai_tab, text=_("AI Tools"))
        quality_tab = ttk.Frame(self._right_notebook, padding=6)
        self._right_notebook.add(quality_tab, text=_("Subtitle Quality"))
        from app.dialogs.translate_subtitles import open_translation

        def seek_translation(seconds: float) -> None:
            self._seek_to(seconds)

        ttk.Button(
            ai_tab if ai_tab is not None else quality_tab, text=_("Translate subtitles…"),
            command=lambda: open_translation(self, self.json_path, self.segments, seek_translation),
        ).pack(anchor="w", pady=(0, 4))
        self._build_quality_panel(quality_tab)
        # Right-to-left interface: first tab at the right (the tabs are never picked by index).
        rtl_layout.mirror_notebook(self._right_notebook)
        self._panel_titles = [(quality_tab, _("Subtitle Quality"), _("Quality"))]
        if ai_tab is not None:
            self._panel_titles.append((ai_tab, _("AI Tools"), _("AI")))
        self._right_notebook.bind("<Configure>", lambda event: self._fit_panel_titles(event.width), add="+")
        self._build_media_panel(media_tab)
        self._build_chapters_panel(chapters_tab)
        if ai_tab is not None:
            self._build_ai_panel(ai_tab)

    def _fit_panel_titles(self, width: int) -> None:
        for tab, full, short in self._panel_titles:
            label = short if width < px(460) else full
            if self._right_notebook.tab(tab, "text") != label:
                self._right_notebook.tab(tab, text=label)

    def _wide_actions(
        self, row: ttk.Frame, actions: tuple[tuple[str, Callable[[], Any]], ...],
        overflow: ttk.Menubutton | None = None,
    ) -> None:
        """Keep compact menus at laptop widths and when translations need extra room."""
        fixed = [w for w in row.pack_slaves() if w is not overflow]
        buttons: list[ttk.Button] = []

        def fit(event: tk.Event) -> None:
            if event.widget is not row and event.widget is not self:
                return
            wide = self.winfo_width() >= 1180
            if wide and not buttons:
                buttons.extend(ttk.Button(row, text=label, command=run, width=-1) for label, run in actions)
            if not buttons:
                return
            needed = sum(w.winfo_reqwidth() + 6 for w in (*fixed, *buttons))
            show = wide and row.winfo_width() >= needed
            if show == bool(buttons[0].winfo_manager()):
                return
            if show:
                if overflow:
                    overflow.pack_forget()
                for button in buttons:
                    button.pack(**rtl_layout.pack_kw(button, side="left", padx=(6, 0)))
            else:
                for button in buttons:
                    button.pack_forget()
                if overflow:
                    overflow.pack(side="right")

        self.bind("<Configure>", fit, add="+")

    def _build_reading_controls(self, parent: ttk.Frame, scroll: ttk.Scrollbar) -> None:
        self._reading_enabled = tk.BooleanVar(master=self)
        self._reading_scroll = scroll
        self._reading_text = ReadingText(
            parent, lambda text: self._copy_to_clipboard(text), wrap="word", state="disabled", width=1,
            padx=10, pady=8,
            cursor="hand2", takefocus=True, height=1,
        )
        self._reading_text.on_scroll = scroll.set
        self._reading_text.bind("<Return>", self._seek_reading_caret)
        script_fonts.use_text_font(self._reading_text)
        hint = self._reading_hint = ttk.Label(
            parent, width=1, wraplength=px(400), foreground=tokens.themed(tokens.TEXT_MUTED))
        hint.bind("<Configure>", lambda event: hint.configure(wraplength=max(1, event.width - 6)))
        # The row of the flag reason and as high: the lines of the list must not move while they change places.
        hint.grid(row=2, column=0, columnspan=2, sticky="ew")
        self._show_correct_hint()
        bar = ttk.Frame(parent)
        bar.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Checkbutton(bar, text=_("Reading view"), variable=self._reading_enabled,
                        command=self._choose_reading).pack(side="left")
        # On Linux a menu that does not fit below its button is drawn over the pointer, and the
        # end of the click then picks an entry. This bar is at the bottom of the window.
        side = "above" if parent.tk.call("tk", "windowingsystem") == "x11" else "below"
        export = ttk.Menubutton(bar, text=_("Export"), direction=side)

        def refresh_copy_commands() -> None:
            if marked_index is not None:
                marked = any(cue.get("marked") is True for cue in self.segments)
                menu.entryconfigure(marked_index, state="normal" if marked else "disabled")
            if copy_index is not None:
                menu.entryconfigure(copy_index, label=self._copy_transcript_label())

        menu = tk.Menu(export, tearoff=False, postcommand=refresh_copy_commands)
        menu.add_command(label=_("Microsoft Word — .docx"), command=lambda: self._export_document("docx"))
        menu.add_command(label=_("PDF — .pdf"), command=lambda: self._export_document("pdf"))
        menu.add_command(label=_("SubRip — .srt"), command=lambda: self._export_document("srt"))
        menu.add_command(label=_("WebVTT — .vtt"), command=lambda: self._export_document("vtt"))
        menu.add_command(label=_("Plain text (.txt)"), command=lambda: self._export_paragraphs("txt"))
        menu.add_command(label=_("Markdown (.md)"), command=lambda: self._export_paragraphs("md"))
        menu.add_separator()
        menu.add_command(label=_("Short subtitles for video (.srt)"),
                         command=lambda: short_subtitles.run(self, _language_code(self.language), export=True))
        menu.add_command(label=_("Export one word per subtitle…"), command=lambda: timed_words.export(self, srt=True))
        menu.add_command(label=_("Export timed words (.tsv)"), command=lambda: timed_words.export(self))
        from app.dialogs import script_timing
        menu.add_command(label=_("Time a script"), command=lambda: script_timing.run(self))
        menu.add_separator()
        from app.dialogs import viewer_cut
        menu.add_command(label=_("Make a rough cut"), command=lambda: viewer_cut.open_cut(self))
        menu.add_command(label=_("Save timeline markers…"), command=lambda: viewer_markers.open_dialog(self))
        menu.add_command(label=_("Review private details"), command=self._review_private)
        menu.add_separator()
        menu.add_command(label=_("Copy all marked lines with times"), command=self._copy_marked_lines)
        marked_index = menu.index("end")
        menu.add_command(label=_("Copy full transcript"), command=self._copy_full_transcript)
        copy_index = menu.index("end")
        menu.add_separator()
        if not distribution.is_store_build() and subtitle_edit.is_supported():
            menu.add_command(label=translate(subtitle_edit_ui.BUTTON_TEXT), command=self._open_in_subtitle_edit)
            bind_tooltip(export, lambda: translate(subtitle_edit_ui.HELP_TEXT))
        menu.add_command(label=reveal_label(_("Open folder")), command=self._open_json_folder)
        export.configure(menu=menu)
        export.pack(side="left", padx=(8, 0))
        if callable(getattr(self.master, "queue_transcript_comparison", None)):
            versions = ttk.Menubutton(bar, text=_("Versions"), direction=side)
            versions_menu = tk.Menu(versions, tearoff=False)
            versions_menu.add_command(label=_("Transcribe again…"), command=self._transcribe_again)
            versions_menu.add_command(label=_("Compare transcripts"), command=self._open_comparison)
            versions.configure(menu=versions_menu)
            versions.pack(side="left", padx=(8, 0))

    def _correct_by_ear(self, index: int | None = None, typing: str | None = None) -> None:
        if index is None:
            if not self.filtered_indices:
                return
            selected = self._selected_lines()
            index = selected[0] if selected else self._active_segment_idx
            if index is None or index not in self.filtered_indices:
                index = self.filtered_indices[0]
        if ear := self._ear:
            if index == ear.index:
                ear.box.focus_set()
            elif ear.resolve():
                ear.stop()
                ear.show(index)
            return
        viewer_ear.Ear(self, index, typing)

    def _edit_guide(self) -> None:
        prior = self.focus_get()
        panel = tk.Toplevel(self)
        panel.title(_("How to edit"))
        panel.transient(self)
        panel.maxsize(panel.winfo_screenwidth(), panel.winfo_screenheight() - px(80))

        def close() -> None:
            panel.destroy()
            if prior and prior.winfo_exists():
                prior.focus_set()

        panel.protocol("WM_DELETE_WINDOW", close)
        panel.bind("<Escape>", lambda e: close())
        ttk.Button(panel, text=_("Close"), command=close).pack(side="bottom", pady=6)
        scroll = ttk.Scrollbar(panel)
        scroll.pack(side="right", fill="y")
        box = ReadingText(panel, wrap="word", width=52, height=17, padx=10, pady=8,
                          takefocus=True)
        script_fonts.use_text_font(box)
        box.on_scroll = scroll.set
        scroll.configure(command=box.yview)
        box.pack(fill="both", expand=True)

        self._show_correct_hint()
        steps = [_("Choose a line to check its timing.") + " " + self._reading_hint.cget("text")]
        playable = self.vlc_player is not None
        if playable:
            steps.append(_("Play the line again while correcting it.") + " " +
                         _("Correct by ear") + " · " + _("Play again") + " (Tab)")
        steps.append(_("Change a speaker from the line menu.") + "\n" +
                     _("If Reading view is on, turn it off. Select a line with a speaker.") + "\n" +
                     _("Edit") + " → " + _("Change speaker on this line…") + " · " + _("Edit timestamp...") +
                     "\n" + _("For several lines, choose the command with the line count."))
        keys = " · ".join((_("Undo") + " (" + shortcuts.accel_text("z") + ")",
                           _("Redo") + " (" + shortcuts.accel_text("y") + ")"))
        if playable:
            enter = "Return" if shortcuts.is_mac() else "Enter"
            pause = shortcuts.accel_text("Return" if shortcuts.is_mac() else "Space")
            keys += "\n" + _("Correct by ear") + " → " + " · ".join((
                _("Next") + f" ({enter})", _("Back") + f" (Shift+{enter})",
                _("Pause") + f" ({pause})", _("Close") + " (Esc)"))
        steps.append(_("Use these keys while typing.") + "\n" + keys)
        steps.append(_("Save your changes or export a copy.") + "\n" +
                     _("Save") + " (" + shortcuts.accel_text("s") + ") · " + _("Export"))
        for step in steps:
            for line in step.splitlines():
                self._insert_reading_text(box, line + "\n", "", line)
            box.add_text("\n", "\n")
        box.configure(state="disabled")
        if rtl_layout.active():
            rtl_layout.mirror_window(panel)
        place_over(panel, self)
        box.focus_set()

    def _show_correct_hint(self) -> None:
        """How to correct a sentence in the view that is open. In the list a double-click plays, and a
        search result opens there. The hint gives way to the reason why a line is flagged."""
        hint = self.__dict__.get("_reading_hint")
        if hint is None:
            return
        reading = self._reading_enabled.get()
        playable = self.__dict__.get("vlc_player") is not None
        hint.configure(text=_("Double-click to edit. {key}+double-click to play.",
                              key="Cmd" if shortcuts.is_mac() else "Ctrl") if reading and playable
                       else _("Double-click a sentence to correct it.") if reading
                       else _("Right-click a line to correct it."))
        if reading or not self._flag_reason.cget("text"):
            hint.grid()
        else:
            hint.grid_remove()

    def _choose_reading(self) -> None:
        """The person's own tick: the next transcript opens the same way."""
        self._toggle_reading()
        config = self._app_config()
        config["viewer_reading_view"] = self._reading_enabled.get()
        if config is not getattr(self.master, "app_config", None):
            return  # no app behind this window
        try:
            save_config(config)
        except Exception:  # noqa: BLE001 - it still holds for this session
            logger.exception("Could not save the reading view choice")

    def _on_search(self) -> None:
        if self.search_var.get():
            self._show_cue_list()  # the matches are lines of the list
        self._refilter()

    def _on_star(self) -> None:
        if self._marked_only.get():
            self._show_cue_list()
        self._refilter()

    def _toggle_reading(self) -> None:
        reading = self._reading_enabled.get()
        if reading and self._ear and not self._ear.leave():
            self._reading_enabled.set(False)
            return
        self._next_flag_btn.state(["disabled" if reading or not self._flagged_indices else "!disabled"])
        if reading:
            self._flag_reason.grid_remove()
            self._show_correct_hint()
            self._line_text.grid_remove()
            self._line_panel.grid_remove()
            self.tree.grid_remove()
            self._reading_text.grid(**rtl_layout.grid_kw(self.tree.master, row=0, column=0, sticky="nsew"))
            self._reading_scroll.configure(command=self._reading_text.yview)
            if self._marked_only.get():  # the running text shows every line
                self._marked_only.set(False)
                self._refilter()  # draws the reading view too
            else:
                self._refresh_reading()
        else:
            self._reading_text.grid_remove()
            self._flag_reason.grid()
            self._show_correct_hint()
            if not self._ear:
                self._line_text.grid()
                self._fit_line_preview()
            self.tree.grid()
            self._reading_scroll.configure(command=self.tree.yview)
            self._reading_scroll.set(*self.tree.yview())
            self._cut_visible_rows()

    def _show_cue_list(self) -> None:
        enabled = self.__dict__.get("_reading_enabled")
        if enabled is not None and enabled.get():
            enabled.set(False)
            self._toggle_reading()

    def _refresh_reading(self) -> None:
        enabled = self.__dict__.get("_reading_enabled")
        if enabled is None or not enabled.get():
            return
        widget = self._reading_text
        fraction = widget.yview()[0]
        widget.configure(state="normal")
        widget.clear_text()
        for tag in widget.tag_names():
            if tag.startswith("paragraph_"):
                widget.tag_delete(tag)
        self._reading_paragraphs = segment_ops.reading_paragraphs(self.segments)
        for index, paragraph in enumerate(self._reading_paragraphs):
            tag = f"paragraph_{index}"
            self._insert_reading_text(widget, paragraph.display_text() + "\n\n", tag, paragraph.text)
            widget.tag_bind(tag, "<Button-1>", lambda event, i=index: self._seek_reading_point(event, i))
            widget.tag_bind(tag, "<Double-Button-1>", lambda event, i=index: self._edit_reading_point(event, i))
            widget.tag_bind(tag, shortcuts.bind_sequences("Double-Button-1")[0],
                            lambda event, i=index: self._play_reading_point(event, i))
        widget.mark_set("insert", "1.0")
        widget.configure(state="disabled")
        widget.yview_moveto(fraction)

    def _line_under(self, event: "tk.Event[Any]", index: int) -> int:
        """The line of the transcript under the pointer in paragraph *index* of the reading view."""
        widget, paragraph = self._reading_text, self._reading_paragraphs[index]
        before = widget.characters_before(f"paragraph_{index}", event.x, event.y)
        at = before - (len(paragraph.display_text()) - len(paragraph.text))
        return paragraph.lines[max(0, bisect_right([offset for offset, _line in paragraph.lines], at) - 1)][1]

    def _seek_reading_point(self, event: "tk.Event[Any]", index: int) -> None:
        """Move to the sentence without changing whether sound is playing."""
        if sys.platform == "darwin" and int(event.state) & 0x4:
            return  # a Control-click asks for the menu there
        start = _cue_seek_seconds(self.segments[self._line_under(event, index)])
        self._seek_to(self._reading_paragraphs[index].start if start is None else start)

    def _edit_reading_point(self, event: "tk.Event[Any]", index: int) -> str:
        if sys.platform == "darwin" and int(event.state) & 0x4:
            return "break"
        return self._correct_line_at(self._line_under(event, index))

    def _play_reading_point(self, event: "tk.Event[Any]", index: int) -> str:
        if self.vlc_player is None or (sys.platform == "darwin" and int(event.state) & 0x4):
            return "break"
        self._seek_reading_point(event, index)
        if not playback_requested(self):
            self._toggle_play()
        return "break"

    def _show_line_at(self, idx: int) -> str:
        """The list at one line: only there can it be corrected."""
        self._show_cue_list()
        if idx not in self.filtered_indices:
            _show_all_lines(self)
        if self.tree.exists(str(idx)):
            self.tree.focus(str(idx))
            self.tree.selection_set(str(idx))
            self.tree.see(str(idx))
            self.tree.focus_set()
        return "break"

    def _correct_line_at(self, idx: int) -> str:
        """The list at one line, with the editor open for it."""
        def edit() -> None:
            if not self._closing and self.tree.selection() == (str(idx),):
                self._edit_cue_text(idx)

        self._show_line_at(idx)
        # Once the click that asked for it has ended. Not after_idle: macOS runs that while it draws the
        # window, and a dialog that waits there stops the program for good.
        self.after(50, edit)
        return "break"

    @staticmethod
    def _insert_reading_text(widget: ReadingText, body: str, tag: str, spoken: str) -> None:
        """Append *body*; at the right and in reading order when *spoken* is right-to-left."""
        text = body.rstrip("\n")
        rtl = begins_rtl(spoken or text)
        if not rtl_shaping.applies():  # there the box makes its rows from the text itself
            shown = _in_reading_order(text, spoken)
            widget.add_text(shown, text, tag, rtl=rtl and shown != text)
        else:
            widget.add_text(text, text, tag, rtl=rtl)
        end = body[len(text):]
        if end:
            widget.add_text(end, end, tag)

    def _press_cue(self, event: tk.Event) -> None:
        self._reselected = None
        # A first click near the bottom must not put the preview under the
        # pointer before the second click reaches the same row.
        if (not self._line_panel.winfo_manager() and self.tree.identify_row(event.y)
                and event.y >= self.tree.winfo_height() - self._line_text.winfo_reqheight() - 6):
            if self._preview_wait:
                self.after_cancel(self._preview_wait)

            def reveal() -> None:
                self._preview_wait = None
                self._fit_line_preview()

            self._preview_wait = self.after(550, reveal)

    def _fit_line_preview(self) -> None:
        if (not self._line_text.winfo_manager() or not self.tree.selection()
                or self._line_text.compare("end-1c", "==", "1.0")):
            self._reveal_selection = False
            self._line_panel.grid_remove()
        elif not self._preview_wait and not self._line_panel.winfo_manager():
            self._reveal_selection = True
            self._line_panel.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 0))

    def _show_line_text(self, item: str) -> None:
        """Show the whole text of the selected row under the list."""
        widget = self.__dict__.get("_line_text")
        if widget is None:
            return
        widget.configure(state="normal")
        widget.clear_text()
        widget.tag_delete("line")
        if item.isdecimal() and int(item) < len(self.segments):
            text = _seg_text(self.segments[int(item)]).strip()
            self._insert_reading_text(widget, text, "line", text)
            script_fonts.tag_script_lines(widget, language=self.language)
        widget.configure(state="disabled")
        self._fit_line_preview()

    def _seek_reading_caret(self, _event: tk.Event) -> str:
        for tag in self._reading_text.tag_names(self._reading_text.caret):
            if tag.startswith("paragraph_"):
                self._seek_to(self._reading_paragraphs[int(tag.split("_", 1)[1])].start)
                break
        return "break"

    def _copy_transcript_label(self) -> str:
        # Count only on menu open. Reading view shows every paragraph even with a saved search.
        if not self._reading_enabled.get() and len(self.filtered_indices) < len(self.segments):
            return _("Copy all paragraphs ({count})", count=len(segment_ops.reading_paragraphs(self.segments)))
        return _("Copy full transcript")

    def _copy_full_transcript(self) -> None:
        # Use the current edits in logical order, before any display-only RTL shaping.
        paragraphs = segment_ops.reading_paragraphs(self.segments)
        if not paragraphs:
            notify(self, _("The transcript is empty."), "info")
            return
        self._copy_transcript_text(segment_ops.render_reading(paragraphs, "txt"))

    def _copy_marked_lines(self) -> None:
        """Use the whole revision, including unsaved and filtered-out lines."""
        lines = []
        for cue in self.segments:
            if cue.get("marked") is not True:
                continue
            start = _seg_float(cue, "start", -1)
            end = _seg_float(cue, "end", -1)
            if (isinstance(cue.get("start"), bool) or isinstance(cue.get("end"), bool)
                    or not 0 <= start < end <= MAX_SECONDS):
                notify(self, _("Invalid time range"), "warning")
                return
            speaker = _seg_text(cue, "speaker")
            prefix = f"{speaker}: " if speaker.strip() else ""
            lines.append(f"[{_fmt_hms(start)}] {prefix}{_seg_text(cue, subtitle=True)}")
        if lines:
            self._copy_transcript_text("\n".join(lines).replace("\r\n", "\n"))

    def _copy_transcript_text(self, text: str) -> None:
        if self._copy_to_clipboard(text, verify=True):
            notify(self, _("Copied."), "success")
        else:
            notify(self, _("Could not copy the transcript."), "warning")

    def _export_paragraphs(self, format_key: str) -> None:
        paragraphs = segment_ops.reading_paragraphs(self.segments)
        if not paragraphs:
            notify(self, _("The transcript is empty."), "info")
            return
        folder, filename = os.path.split(self.json_path)
        stem = os.path.splitext(filename)[0]
        path = filedialog.asksaveasfilename(
            parent=self, title=_("Export paragraphs"), initialdir=folder,
            initialfile=core_paths.save_suggestion(stem, f".paragraphs.{format_key}"),
            defaultextension=f".{format_key}",
            filetypes=[(format_key.upper(), f"*.{format_key}")], confirmoverwrite=False,
        )
        if not path:
            return
        try:
            body = segment_ops.render_reading(paragraphs, format_key)
            viewer_exports.write_atomically(path, body.encode("utf-8"), create_only=True)
        except FileExistsError:
            show_error(self, _("Save failed"), _("That file already exists. Choose another name."))
        except OSError as exc:
            show_error(self, _("Save failed"), _("Could not export paragraphs."), detail=str(exc))
        else:
            notify(self, _("Paragraphs exported."), "success")

    def _export_document(self, fmt: str) -> None:
        """Save what the list shows now as a new file, with the writers the transcription used."""
        if not any(_seg_text(seg).strip() for seg in self.segments):
            notify(self, _("The transcript is empty."), "info")
            return
        folder, filename = os.path.split(self.json_path)
        name = core_paths.save_suggestion(os.path.splitext(filename)[0], f".{fmt}")
        path = filedialog.asksaveasfilename(
            parent=self, title=_("Export"), initialdir=os.path.dirname(self.json_path),
            initialfile=os.path.basename(burn_subs.free_output_path(os.path.join(folder, name))),
            defaultextension=f".{fmt}", filetypes=[(fmt.upper(), f"*.{fmt}")], confirmoverwrite=False,
        )
        if not path:
            return
        path = _with_ending(path, fmt)
        segments = self.segments
        # The file's title. It is also how a later Save recognises and rebuilds the file.
        source = (self._comparison_media_path or self.media_path
                  or os.path.splitext(os.path.basename(self.json_path))[0])
        saved = self.__dict__.get("_saved_segments")
        outcome: list[viewer_exports.FileStamp | Exception] = []
        missing = False

        def work() -> None:
            nonlocal missing
            # A Word file of a long recording takes tens of seconds.
            try:
                with viewer_exports.responsive_threads():
                    body = viewer_exports.render_bytes(fmt, segments, source)
                    outcome.append(viewer_exports.write_atomically(path, body, create_only=True))
                    missing = getattr(body, "missing_glyphs", False)
            except Exception as exc:  # noqa: BLE001 - shown to the user below
                logger.warning("Exporting to %s failed", fmt, exc_info=True)
                outcome.append(exc)

        self._run_file_job(work, "viewer-export-document", lambda: self._document_exported(
            path, fmt, source, outcome[0], segments, saved, missing), path)

    def _run_file_job(
        self, work: Callable[[], None], name: str, done: Callable[[], None], path: str = "",
    ) -> None:
        """Run *work* in a thread, then *done* here; also when this window closed meanwhile.
        The app's exit waits for the file *path* that *work* writes."""
        global _EXPORT_REVISION
        finished = threading.Event()
        job = _FileJob(path, finished)
        root = self.master

        def run() -> None:
            try:
                work()
            finally:
                finished.set()

        def check() -> None:
            if finished.is_set():
                self._file_jobs -= 1
                if path:
                    _FILE_JOBS.remove(job)
                if not self._closing:
                    self._set_busy(self._file_jobs > 0 or not self._export_idle.is_set())
                done()
            else:
                root.after(100, check)

        self._file_jobs += 1
        if path:
            _FILE_JOBS.append(job)
            _EXPORT_REVISION += 1
        self._set_busy(True)
        _start_export_thread(run, name)
        root.after(100, check)

    def _document_exported(
        self, path: str, fmt: str, source: str, result: viewer_exports.FileStamp | Exception,
        exported: list[dict[str, Any]], saved_before: list[dict[str, Any]] | None,
        missing: bool = False,
    ) -> None:
        """*saved_before*: the saved segments when the export of *exported* began."""
        window = self.master if self._closing else self
        if isinstance(result, FileExistsError):
            show_error(window, _("Save failed"), _("That file already exists. Choose another name."),
                       detail=os.path.basename(path))
        elif isinstance(result, Exception):
            show_error(window, _("Export failed"), _("Could not save the file"), detail=str(result))
        else:
            notify(window, _("Saved {name}", name=os.path.basename(path)), "success")
            if missing:
                from app.domain.log_line import font_warning
                notify(window, font_warning(), "warning")
            if os.path.normcase(path) == os.path.normcase(f"{os.path.splitext(self.json_path)[0]}.{fmt}"):
                # It carries the transcript's own name: Save keeps it in step from now on.
                path = os.path.normpath(path)  # as History spells it; the file box returns "C:/..."
                self._synced_siblings[path] = result
                self._sibling_plan[path] = (fmt, source)
                self._remember_output(path)
                saved = self.__dict__.get("_saved_segments")
                if fmt in ("srt", "vtt") and self._saved_exports is not None and saved == exported:
                    self._saved_exports[path] = result  # as new as the last Save: ready for the video
                if saved is not None and saved is not saved_before and saved != exported:
                    # A Save while the file was being built could not reach it: do that now.
                    from core.writers import json_writer
                    self._queue_exports(json_writer.write(
                        saved, audio_path=self.media_path or "", preserve_metadata=True))
                    if self._closing:
                        self._report_after_close(self.master)

    def _remember_output(self, path: str) -> None:
        """Save keeps *path* in step from now on, also after this window was closed."""
        if self._output_paths is None:
            return  # no recorded run: the files beside the transcript are looked up each time
        if path not in self._output_paths:
            self._output_paths += (path,)
        from core.history import HistoryDB

        history = getattr(self.master, "history", None)
        if not isinstance(history, HistoryDB):
            return
        try:
            recorded = os.path.normpath(self.json_path)
            if not history.add_transcript_output(recorded, path) and recorded != self.json_path:
                history.add_transcript_output(self.json_path, path)
        except (sqlite3.Error, ValueError):
            logger.warning("Could not record the export %s", path, exc_info=True)

    def _use_search_source(self, source: str | None) -> None:
        """Correct guessed playback without replacing the open edit session."""
        if self._comparison_repair_path and self._comparison_media_path == source:
            return
        self._comparison_media_path = source
        self._comparison_repair_path = None
        target = source if source and os.path.isfile(source) else None
        if self.segments and self.segments[0].get("audio_repaired") is True:
            target = _managed_repair_path(source)
        if target == self.media_path:
            return
        self.media_path = target
        self._export_source = share_page.export_source(target)
        self._refresh_media_label()
        if target is None:
            self._disable_embedded_playback()
        elif self.vlc_player is None:
            self._init_vlc_player()
        else:
            try:
                self.vlc_player.stop()
                self._pending_seek_ms = None
                self._load_media()
                if not self._vlc_bind_pending:
                    self._fit_recording()
                self.play_btn.configure(text=_("▶ Play"))
            except Exception:
                self._disable_embedded_playback()

    def _refresh_media_label(self) -> None:
        self._media_label.configure(text=(
            _("Media: {name}", name=os.path.basename(self.media_path))
            if self.media_path else _("Media: (none found next to JSON)")
        ))

    def _transcribe_again(self) -> None:
        from core.media_audio import audio_ordinal
        from core.presets import PresetStore

        media = self._comparison_media_path
        if not media or not os.path.isfile(media):
            show_error(self, _("Transcribe again"), _("The original media file could not be found."))
            return
        config = self._app_config()
        try:
            saved = PresetStore().load()
        except (ValueError, OSError) as exc:
            logger.warning("Could not load comparison presets: %s", exc)
            saved = {}
        choices = [
            (_("With word timestamps"), {"word_timestamps": True}),
            (_("Without word timestamps"), {"word_timestamps": False}),
        ]
        choices.extend((name, preset) for name, preset in sorted(saved.items(), key=lambda v: v[0].casefold())
                       if preset.get("whisper_model") in (None, config.get("whisper_model")))
        dialog = ComparisonPresetDialog(self, [name for name, _preset in choices])
        queue = getattr(self.master, "queue_transcript_comparison", None)
        if dialog.result is not None and callable(queue):
            tracks = {audio_ordinal(cue.get("audio_track")) for cue in self.segments}
            tracks.discard(None)
            if not self._comparison_repair_path and any(
                cue.get("audio_repaired") is True for cue in self.segments
            ):
                tracks.clear()
            track = next(iter(tracks)) if len(tracks) == 1 else None
            if not self.segments:
                find_track = getattr(self.master, "comparison_audio_track", None)
                if callable(find_track):
                    track = find_track(media, self.json_path)
            queue(media, self.json_path, choices[dialog.result][1],
                  audio_track=track, repair_path=self._comparison_repair_path)

    def _open_comparison(self) -> None:
        parent = self.master
        history = getattr(parent, "history", None)
        if history is None or not isinstance(parent, (tk.Tk, tk.Toplevel)):
            return
        try:
            pair = history.transcript_comparison_for(self.json_path)
        except sqlite3.Error as exc:
            show_error(self, _("Compare transcripts"), _("Could not read comparison history."), detail=str(exc))
            return
        if pair is None:
            notify(self, _("Transcribe again to create a comparison."), "info")
            return
        original, result, preferred = pair
        show_transcript_comparison(parent, original, result, history, preferred)

    def _build_quality_panel(self, parent: ttk.Frame) -> None:
        """Advisory report only: checking never changes cues or blocks saving."""
        self._qc_pending = False
        parent.bind("<Map>", lambda e: self._ensure_quality(), add="+")
        self._qc_issues: list[subtitle_qc.QcIssue] = []
        self._qc_snapshot: Any = None
        self._qc_profiles = {
            _("Transcript language"): None, _("General"): "en",
            _("Chinese"): "zh", _("Japanese"): "ja", _("Korean"): "ko",
            _("Cantonese"): "yue",
        }
        self._qc_limits_var = tk.StringVar()
        heading = ttk.Frame(parent)
        heading.pack(fill="x")
        ttk.Label(heading, text=_("Reading profile")).pack(side="left")

        def guidance() -> str:
            return (_("Review findings; edit cues with the transcript tools. "
                      "Checks never change or save your transcript.")
                    + "\n\n" + self._qc_limits_var.get() + "\n\n"
                    + _("Select a finding to show its cue and seek media."))

        help_icon(heading, guidance).pack(side="left")
        self._qc_language_var = tk.StringVar(value=_("Transcript language"))
        profile = ttk.Combobox(heading, textvariable=self._qc_language_var, width=1,
                               values=list(self._qc_profiles), state="readonly")
        profile.pack(side="left", fill="x", expand=True, padx=(4, 0))
        profile.bind("<<ComboboxSelected>>", lambda _event: self._refresh_quality())
        self._qc_code: str | None = None
        self._qc_filter = ttk.Combobox(parent, state="readonly", width=1)
        self._qc_filter.bind("<<ComboboxSelected>>", lambda event: self._filter_quality(event))
        self._qc_summary_var = tk.StringVar()
        ttk.Label(parent, textvariable=self._qc_summary_var, wraplength=px(340)).pack(
            fill="x", pady=(6, 0))
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True, pady=6)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self._qc_tree = ttk.Treeview(frame, columns=("cue", "level", "finding"),
                                     show="headings", selectmode="browse", height=9)
        heading_font = tkfont.Font(
            root=self._qc_tree,
            font=ttk.Style(self._qc_tree).lookup("Treeview.Heading", "font") or "TkHeadingFont",
        )
        row_font = tkfont.Font(
            root=self._qc_tree,
            font=ttk.Style(self._qc_tree).lookup("Treeview", "font") or "TkDefaultFont",
        )
        severity_width = max(row_font.measure(_("Error")), row_font.measure(_("Warning"))) + px(16)
        for key, title, width in (("cue", _("Cue"), 45), ("level", _("Severity"), 75),
                                  ("finding", _("Finding"), 240)):
            self._qc_tree.heading(key, text=title)
            heading_width = heading_font.measure(title) + px(16)
            if key == "level":
                heading_width = max(heading_width, severity_width)
            self._qc_tree.column(key, width=max(px(width), heading_width),
                                 minwidth=max(px(40), heading_width),
                                 stretch=key == "finding")
        self._qc_tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self._qc_tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(frame, orient="horizontal", command=self._qc_tree.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        self._qc_tree.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)

        tree = self._qc_tree
        self._qc_heading_min = int(tree.column("finding", "minwidth"))
        self._qc_row_font = row_font

        fitted = False

        def fit_findings(_event: tk.Event) -> None:
            nonlocal fitted
            if fitted or tree.winfo_width() <= 1:
                return
            fitted = True
            # The real pane width is unknown until Tk maps the table.
            if self._qc_issues:
                self._render_quality(self._quality_key())

        tree.bind("<Map>", fit_findings, add="+")
        # The rows under the findings list are packed from the bottom BEFORE the
        # list's frame, so a short window shrinks the list instead of pushing the
        # break preview and its Apply buttons out of view.
        self._qc_detail_var = tk.StringVar()
        detail = ttk.Label(parent, textvariable=self._qc_detail_var, wraplength=px(340))
        detail.bind("<Configure>", lambda e: detail.configure(wraplength=max(1, e.width - 6)))
        detail.pack(fill="x", side="bottom", before=frame)
        self._qc_preview_var = tk.StringVar(value="")
        preview = self._qc_preview_label = ttk.Label(parent, textvariable=self._qc_preview_var, wraplength=px(340),
                            justify="left")
        preview.pack(fill="x", pady=(4, 0), side="bottom", before=detail)
        qc_actions = ttk.Frame(parent)
        qc_actions.pack(fill="x", pady=(6, 0), side="bottom", before=preview)
        self._qc_apply_break_btn = ttk.Button(
            qc_actions, text=_("Apply line break"),
            command=lambda: self._apply_selected_line_break(), state="disabled",
        )
        self._qc_apply_break_btn.pack(side="left")
        more = self._qc_more_btn = ttk.Menubutton(qc_actions, text=_("More"), direction="above")
        bulk = self._qc_bulk = tk.Menu(more, tearoff=False)
        bulk.add_command(label=_("Apply all line breaks"), state="disabled",
                         command=lambda: self._apply_all_line_breaks())
        bulk.add_command(label=_("Split long subtitles"), command=lambda: short_subtitles.run(
            self, self._qc_profiles.get(self._qc_language_var.get()) or _language_code(self.language),
        ))
        bulk.add_command(label=_("Add short gaps between subtitles…"), command=lambda: self._preview_gaps())
        bulk.add_command(label=_("Give fast cues more time…"), command=lambda: self._extend_fast_cues())
        bulk.add_command(label=_("Match timing to another subtitle file…"), command=lambda: self._match_timing())
        self._timing_index = bulk.index("end")
        bulk.add_command(label=_("Repair word timing…"), command=lambda: self._repair_word_timing())
        repair_index = bulk.index("end") or 0
        bulk.configure(postcommand=lambda: bulk.entryconfigure(
            repair_index, state="normal" if self._word_preview() else "disabled"))
        from app.dialogs import viewer_sync
        bulk.add_command(label=_("Sync to recorded speech…"), command=lambda: viewer_sync.run(self, _UNDO_BUDGET))
        self._speech_index = bulk.index("end")
        bulk.add_command(label=_("Save visible findings…"), command=lambda: self._save_quality(), state="disabled")
        save_index = bulk.index("end")
        assert save_index is not None
        self._qc_save_index = save_index
        more.configure(menu=bulk)
        more.pack(side="left", padx=(6, 0))
        self._qc_tree.bind("<<TreeviewSelect>>", self._on_qc_select)

    def _word_preview(self) -> tuple[int, dict] | None:
        lines = self._selected_lines()
        if len(lines) != 1 or lines[0] < 0:
            return None
        index = lines[0]
        fixed = segment_ops.repair_word_times(self.segments[index])
        if fixed is None:
            return None
        for other in self.segments:
            if (other.get("speaker") and other.get("speaker") != fixed.get("speaker")
                    and _seg_float(other, "start") < fixed["end"]
                    and _seg_float(other, "end") > fixed["start"]):
                return None
        return index, fixed

    def _repair_word_timing(self, expected: dict | None = None) -> None:
        revision = self.segments
        preview = self._word_preview()
        if not preview:
            return
        index, fixed = preview
        if expected is not None and revision[index] is not expected:
            return
        title = _("Repair word timing…")

        def times(word: dict) -> str:
            return " – ".join(_fmt_hms_ms(word[k]) if word.get(k) is not None else "?"
                              for k in ("start", "end"))

        changes = [f'{new["word"]}  {times(old)} → {times(new)}'
                   for old, new in zip(revision[index]["words"], fixed["words"]) if old != new]
        prompt = _("Estimated word times. Listen before applying.") + "\n\n" + "\n".join(changes)
        if not messagebox.askyesno(title, prompt, parent=self, default="no"):
            return
        if getattr(self, "_closing", False) or self.segments is not revision or self._word_preview() != preview:
            return
        updated = revision.copy()
        updated[index] = fixed
        if self._apply_edit(updated, title):
            self._refresh_quality()

    def _save_quality(self) -> None:
        self._ensure_quality()
        revision = self.segments
        issues = self._qc_issues
        ids = self._qc_tree.get_children()
        if not ids:
            return
        profile = self._qc_language_var.get()
        limits = self._qc_limits_var.get()
        path = filedialog.asksaveasfilename(parent=self, title=_("Save visible findings…"),
                                            defaultextension=".txt", filetypes=[(_("Text files"), "*.txt")])
        if (not path or self.__dict__.get("_closing") or revision is not self.segments
                or issues is not self._qc_issues or profile != self._qc_language_var.get()
                or ids != self._qc_tree.get_children()):
            return
        if not path.lower().endswith(".txt"):
            path += ".txt"
        lines = [f"{profile} · {limits}", f"{len(ids)}/{len(issues)}"]
        for item in ids:
            issue = issues[int(item)]
            start = _cue_seek_seconds(revision[issue.index])
            stamp = _fmt_hms_ms(start) if start is not None else _("invalid or out of range")
            level = _("Error") if issue.severity == "error" else _("Warning")
            detail = _quality_message(issue)
            if (issue.value is not None and issue.limit is not None
                    and math.isfinite(issue.value) and math.isfinite(issue.limit)):
                detail += f" ({issue.value:g} / {issue.limit:g})"
            lines.append(f"{issue.index + 1}  {stamp}  {level}  {detail}")
        try:
            data = ("\n".join(lines) + "\n").encode("utf-8")
            stamp_written = viewer_exports.write_atomically(path, data, create_only=True)
            if viewer_exports.file_stamp(path) != stamp_written:
                raise viewer_exports.ChangedWhileBuilding(path)
        except FileExistsError:
            show_error(self, _("Save failed"), _("That file already exists. Choose another name."))
            return
        except (OSError, ValueError, viewer_exports.ChangedWhileBuilding):
            show_error(self, _("Save failed"), _("Could not save the file"))
            return
        notify(self, _("Saved {count} findings without transcript text.", count=len(ids)), "success")

    def _preview_gaps(self) -> None:
        revision = self.segments
        profile = self._qc_language_var.get()
        language = self._qc_profiles.get(profile) or _language_code(self.language)
        limits = subtitle_qc.limits_for_language(language)
        changes, skipped = subtitle_qc.gap_repairs(revision, limits)
        if not changes:
            notify(self, _("No gaps can be safely changed."))
            return
        chosen = _choose_gaps(self, revision, changes, skipped)
        if (not chosen or revision is not self.segments or profile != self._qc_language_var.get()
                or language != (self._qc_profiles.get(profile) or _language_code(self.language))
                or changes != subtitle_qc.gap_repairs(revision, limits)[0]):
            return
        updated = revision.copy()
        for index in chosen:
            updated[index] = dict(revision[index], end=changes[index])
        if self._apply_edit(updated, _("Add short gaps between subtitles…")):
            self._refresh_quality()

    def _extend_fast_cues(self) -> None:
        revision = self.segments
        profile = self._qc_language_var.get()
        language = self._qc_profiles.get(profile) or _language_code(self.language)
        limits = subtitle_qc.limits_for_language(language)
        length = self._length_ms() if self.vlc_player else 0
        changes = subtitle_hold.extensions(revision, limits, length / 1000 if length > 0 else None)
        if not changes:
            notify(self, _("No cues have room to extend."))
            return
        title = _("Give fast cues more time…")
        question = ngettext("Extend {count} cue by up to 0.2 seconds?",
                            "Extend {count} cues by up to 0.2 seconds?", len(changes), count=len(changes))
        if not messagebox.askyesno(title, question, parent=self):
            return
        if revision is not self.segments or profile != self._qc_language_var.get():
            return
        current_length = self._length_ms() if self.vlc_player else 0
        if current_length > 0 and max(changes.values()) > current_length / 1000:
            return
        updated = revision.copy()
        for index, end in changes.items():
            updated[index] = dict(revision[index], end=end)
        if self._apply_edit(updated, title):
            self._refresh_quality()

    def _match_timing(self) -> None:
        from core import subtitle_sync

        if self._closing:
            return
        if self._timing_cancel is not None:
            self._timing_cancel.set()
            return
        original = self.segments
        title = _("Match timing to another subtitle file…")
        path = filedialog.askopenfilename(parent=self, title=title, filetypes=[("SRT / VTT", "*.srt *.vtt")])
        if not path or self._closing or self.segments is not original:
            return
        cancel = self._timing_cancel = threading.Event()
        menu = self.__dict__.get("_qc_bulk")
        if menu:
            menu.entryconfigure(self._timing_index, label=_("Cancel"))
        delay: float | None = None
        drift: subtitle_sync.Fit | None = None
        updated: list[dict] | None = None
        invalid = oversized = False

        def work() -> None:
            nonlocal delay, invalid, oversized, drift, updated
            try:
                clocks = subtitle_sync.snapshot(original)
            except ValueError:
                return
            try:
                result = subtitle_sync.fit(clocks, subtitle_sync._read_file(path), cancelled=cancel.is_set)
                if result is None:
                    return
                if result.delay or result.ratio != 1:
                    # shift copies every row and word list but shares immutable text.
                    copies = [{"text": row.get("text")} for row in original]
                    oversized = segment_ops.History._undo_bytes(original, copies) > _UNDO_BUDGET
                if not oversized and result.ratio != 1:
                    try:
                        updated = result.apply(original)
                    except ValueError:
                        return
                    drift = result
                delay = result.delay
            except ValueError:
                invalid = True

        def done() -> None:
            self._timing_cancel = None
            if self._closing:
                return
            if menu:
                menu.entryconfigure(self._timing_index, label=title)
            if cancel.is_set() or self.segments is not original:
                return
            if oversized:
                notify(self, _("This edit is too large to undo."), "warning")
            elif invalid:
                notify(self, _("Choose a smaller, valid SRT or VTT file."), "warning")
            elif delay is None:
                notify(self, _("No reliable timing match. Nothing changed."), "warning")
            elif drift is not None and updated is not None:
                from app.dialogs.viewer_sync import description
                if (messagebox.askyesno(_("Correct timing drift?"), description(drift, original), parent=self)
                        and not self._closing and self.segments is original and not cancel.is_set()):
                    self._apply_edit(updated, title)
            elif not delay:
                notify(self, _("Timing already matches."), "info")
            elif messagebox.askyesno(
                title, ngettext("Shift {count} cue by {seconds} seconds?", "Shift {count} cues by {seconds} seconds?",
                                len(original), count=len(original), seconds=f"{delay:+.3f}"),
                parent=self,
            ) and not self._closing and self.segments is original:
                self._apply_edit(segment_ops.shift(original, delay), title)

        self._run_file_job(work, "subtitle-timing", done)

    def _ensure_quality(self) -> None:
        if self.__dict__.get("_qc_pending"):
            self._refresh_quality()

    def _refresh_quality(self) -> None:
        self._qc_pending = False
        if not hasattr(self, "_qc_tree"):
            return  # lightweight viewer doubles do not build the panel
        profile = self._qc_profiles.get(self._qc_language_var.get())
        language = profile or _language_code(self.language)
        # Match the editor's defensive text display, without changing the original data.
        cues = [{"start": seg.get("start"), "end": seg.get("end"),
                 "text": _seg_text(seg, subtitle=True), "words": seg.get("words"),
                 "hint_echo": bool(seg.get("suspect") and seg.get("suspect_reason") == "hint-echo"),
                 "unspaced_break": seg.get("unspaced_break"),
                 "speaker": seg.get("speaker"), "language": seg.get("language")}
                for seg in self.segments]
        transcript_language = _language_code(self.language)
        snapshot = (language, cues, transcript_language)
        if snapshot == self._qc_snapshot:
            return  # search filtering does not rerun checks or erase the selection
        self._qc_snapshot = snapshot
        # No gap rule: the transcription itself writes lines that follow each other without one.
        limits = dataclasses.replace(subtitle_qc.limits_for_language(language), min_gap=0.0)
        self._qc_limits_var.set(_(
            "{language}: {cps} characters/s, {chars} characters/line, {lines} lines; "
            "duration {minimum}–{maximum}s, gap ≥ {gap}s. Advisory defaults.",
            language=language if re.fullmatch(r"[a-z]{2,3}", language) else _("Unknown language (general)"), cps=limits.max_cps,
            chars=limits.max_line_chars, lines=limits.max_lines, minimum=limits.min_duration,
            maximum=limits.max_duration, gap=limits.min_gap))
        selected = self._quality_key()
        self._qc_issues = sorted(subtitle_qc.check_segments(
            cues, limits=limits, language=transcript_language),
            key=lambda issue: issue.severity != "error")
        self._qc_issues.extend(
            subtitle_qc.QcIssue(i, "hint-echo", "warning", translate(_SUSPECT_REASONS["hint-echo"]), None, None)
            for i, cue in enumerate(cues) if cue["hint_echo"])
        errors = sum(issue.severity == "error" for issue in self._qc_issues)
        if not cues:
            summary = _("No cues to check.")
        elif not self._qc_issues:
            summary = _("No findings with this profile.")
        else:
            summary = f"{_('Error')}: {errors} · {_('Warning')}: {len(self._qc_issues) - errors}"
        self._qc_summary_var.set(summary)
        self._render_quality(selected)

    def _quality_key(self) -> tuple[int, str] | None:
        selection = self._qc_tree.selection()
        if selection:
            issue = self._qc_issues[int(selection[0])]
            return issue.index, issue.code
        return None

    def _filter_quality(self, event: tk.Event) -> None:
        self._qc_code = self._qc_codes[self._qc_filter.current()]
        self._render_quality(self._quality_key())

    def _visible_quality(self) -> list[subtitle_qc.QcIssue]:
        code = self.__dict__.get("_qc_code")
        return [i for i in self._qc_issues if not code or i.code == code]

    def _render_quality(self, selected: tuple[int, str] | None = None) -> None:
        from collections import Counter
        counts = Counter(i.code for i in self._qc_issues)
        self._qc_codes: list[str | None] = [None, *counts]
        if self._qc_code not in counts:
            self._qc_code = None
        if len(counts) > 1:
            labels = {
                "reading_speed": _("Reading speed"), "too_short": _("Too short"),
                "too_long": _("Too long"), "line_too_long": _("Long line"),
                "too_many_lines": _("Too many lines"), "bad_timing": _("Invalid timing"),
                "non_positive_duration": _("Invalid duration"), "overlap": _("Overlap"),
                "out_of_order": _("Out of order"), "repeated": _("Repeated text"),
                "empty_text": _("Empty text"), "instant_words": _("Words without duration"),
                "collapsed_tail": _("Last word times"), "stretched_word": _("Long word"),
                "punctuation_space": _("Space before punctuation"),
                "mismatched_quotes": _("Mismatched quotation marks"),
                "cross_cue_loop": _("Repeated phrase"),
                "hint-echo": translate(_SUSPECT_REASONS["hint-echo"]),
                "estimated_word": _("Estimated word time"), "gap_too_small": _("Short gap"),
            }
            self._qc_filter.configure(values=[_("All findings"), *[
                one_row(display(_("{type} ({count})", type=labels.get(k, k), count=n))) for k, n in counts.items()]])
            self._qc_filter.current(self._qc_codes.index(self._qc_code))
            self._qc_filter.pack(before=self._qc_tree.master, fill="x")
        else:
            self._qc_filter.pack_forget()
        self._qc_restored: str | None = None
        self._qc_tree.delete(*self._qc_tree.get_children())
        self._qc_detail_var.set("")
        self._qc_preview_var.set("")
        self._qc_apply_break_btn.state(["disabled"])
        count = len({i.index for i in self._visible_quality() if i.suggestion})
        self._qc_bulk.entryconfigure(self._qc_save_index, state="normal" if counts else "disabled")
        self._qc_bulk.entryconfigure(0, state="normal" if count else "disabled",
                                     label=f"{_('Apply all line breaks')} ({count})")
        tree = self._qc_tree
        fit = isinstance(tree, ttk.Treeview) and tree.winfo_width() > 1
        room = 0
        if fit:
            fixed = sum(int(tree.column(k, "width")) for k in ("cue", "level"))
            room = tree.winfo_width() - fixed - px(4)
        messages: dict[str, tuple[str, int]] = {}
        for row, issue in enumerate(self._qc_issues):
            if self._qc_code and issue.code != self._qc_code:
                continue
            message = _quality_message(issue)
            if fit:
                if message not in messages:
                    messages[message] = _fit_finding(message, self._qc_row_font, room - px(16))
                message = messages[message][0]
            self._qc_tree.insert("", "end", iid=str(row), values=(
                issue.index + 1, _("Error") if issue.severity == "error" else _("Warning"),
                message))
            if selected == (issue.index, issue.code):
                self._qc_restored = str(row)
                self._qc_tree.selection_set(str(row))
                self._qc_tree.see(str(row))
                self._qc_tree.after_idle(lambda: setattr(self, "_qc_restored", None))

        if fit:
            # Tk clips within each cell before it scrolls the table.
            width = max(self._qc_heading_min, max((w for _, w in messages.values()), default=0) + px(16))
            if any("\n" in text for text, _ in messages.values()):
                height = 2 * self._qc_row_font.metrics("linespace") + px(4)
                style = f"Quality{height}.Treeview"
                ttk.Style(tree).configure(style, rowheight=height)
                tree.configure(style=style)
            else:
                tree.configure(style="")
            tree.column("finding", minwidth=width, width=max(width, room))
            tree.xview_moveto(1.0 if rtl_layout.active() else 0.0)

    def _on_qc_select(self, _event: tk.Event | None) -> None:
        selected = self._qc_tree.selection()
        if not selected:
            self._qc_preview_var.set("")
            self._qc_apply_break_btn.state(["disabled"])
            return
        try:
            issue = self._qc_issues[int(selected[0])]
        except (ValueError, IndexError):
            return
        idx = issue.index
        if not 0 <= idx < len(self.segments):
            return
        restored = selected[0] == self.__dict__.get("_qc_restored")
        if not restored and self._ear and not self._ear.follow(idx):
            return

        start = _cue_seek_seconds(self.segments[idx])
        self._qc_detail_var.set(_("Cue {cue} at {time}: {message}",
                                  cue=idx + 1, time=(_fmt_hms_ms(start) if start is not None else
                                                    _("invalid or out of range")), message=_quality_message(issue)))
        suggestion = issue.suggestion
        if suggestion and (preview := self.__dict__.get("_qc_preview_label")) is not None:
            rtl = begins_rtl(" ".join(suggestion))
            preview.configure(anchor="e" if rtl else "w", justify="right" if rtl else "left")
        self._qc_preview_var.set(
            _("Suggested break:\n{preview}", preview="\n".join(suggestion)) if suggestion else ""
        )
        self._qc_apply_break_btn.state(["!disabled"] if suggestion else ["disabled"])
        if restored:
            return
        self._qc_restored = None
        self._show_cue_list()
        item = str(idx)
        if not self.tree.exists(item):
            _show_all_lines(self)
        self._reselected = item
        self.tree.selection_set(item)
        self.tree.focus(item)
        self.tree.see(item)
        if start is not None:
            self._seek_to(issue.seek if issue.seek is not None else start)
        self._set_active_segment(idx)

    def _qc_suggestion_for_cue(self, idx: int) -> tuple[str, ...] | None:
        self._ensure_quality()
        for issue in getattr(self, "_qc_issues", ()):
            if issue.index == idx and issue.code == "line_too_long" and issue.suggestion:
                return issue.suggestion
        return None

    def _apply_cue_line_break(
        self, index: int, suggestion: tuple[str, ...] | list[str],
    ) -> bool:
        if getattr(self, "_closing", False) or not 0 <= index < len(self.segments):
            return False
        try:
            segments = subtitle_qc.apply_line_break(self.segments, index, suggestion)
        except (IndexError, ValueError):
            return False
        if not self._apply_edit(segments, _("Apply line break")):
            return False
        item = str(index)
        if hasattr(self, "tree") and self.tree.exists(item):
            self.tree.selection_set(item)
            self.tree.focus(item)
            self.tree.see(item)
        return True

    def _apply_selected_line_break(self) -> None:
        if getattr(self, "_closing", False) or not hasattr(self, "_qc_tree"):
            return
        selected = self._qc_tree.selection()
        if not selected:
            return
        try:
            issue = self._qc_issues[int(selected[0])]
        except (ValueError, IndexError):
            return
        if issue.code != "line_too_long" or not issue.suggestion:
            return
        self._apply_cue_line_break(issue.index, issue.suggestion)

    def _apply_all_line_breaks(self) -> None:
        if getattr(self, "_closing", False):
            return
        self._ensure_quality()
        issues = self._visible_quality()
        segments, applied = subtitle_qc.apply_line_breaks(self.segments, issues)
        if not applied:
            return
        if not self._apply_edit(segments, _("Apply all line breaks")):
            return
        notify(
            self,
            ngettext(
                "Applied line break to {n} cue. Use Save changes ({shortcut}) to write.",
                "Applied line breaks to {n} cues. Use Save changes ({shortcut}) to write.",
                applied,
                shortcut=shortcuts.accel_text("s"),
            ),
            "success",
        )

    def _confirm_apply_line_break(
        self, index: int, original: dict[str, Any], suggestion: tuple[str, ...],
    ) -> None:
        if (self._closing or index >= len(self.segments)
                or self.segments[index] is not original
                or self._qc_suggestion_for_cue(index) != suggestion):
            return
        if not messagebox.askyesno(
            _("Apply line break"),
            _("Apply this line break?\n\n{preview}", preview="\n".join(suggestion)),
            parent=self,
        ):
            return
        if (not self._closing and index < len(self.segments) and self.segments[index] is original
                and self._qc_suggestion_for_cue(index) == suggestion):
            self._apply_cue_line_break(index, suggestion)

    def _build_media_panel(self, parent: ttk.Frame) -> None:
        if distribution.is_store_build() and not viewer_sound.store_available():
            # A package missing its sound driver can still use the system player. Use the
            # registered player and keep the active caption visible here.
            ttk.Button(parent, text=_("Open in system player"),
                       command=self._open_in_system_player).pack(anchor="w", pady=8)
            self._words_lbl = ttk.Label(parent, text="", justify="left", wraplength=px(380))
            rtl_layout.keep_ltr(self._words_lbl)
            self._words_lbl.pack(anchor="w", fill="x")
            return
        # VLC needs a mapped surface until its native handle has been bound.
        self.video_canvas = tk.Frame(parent, bg="black", height=300)
        self.video_canvas.pack(fill="both", expand=True, pady=(4, 6))

        # Every row under the video frame is packed from the bottom BEFORE the frame
        # (each one before the previous), so a short window shrinks the expanding video
        # frame instead of pushing the play and skip buttons out of view.
        controls = ttk.Frame(parent)
        rtl_layout.keep_ltr(controls)  # a player runs from left to right in every language
        controls.pack(fill="x", side="bottom", before=self.video_canvas)
        self.play_btn = ttk.Button(controls, text=_("▶ Play"), command=self._toggle_play)
        self.play_btn.pack(side="left")
        self._speed_box = ttk.Combobox(controls, values=_SPEEDS, state="readonly", width=5)
        self._speed_box.set("1×")
        self._speed_box.pack(side="left", padx=(6, 0))
        self._speed_box.bind("<<ComboboxSelected>>", self._on_speed)
        more = ttk.Menubutton(controls, text=_("More"), direction="above")
        playback = tk.Menu(more, tearoff=False)
        actions = ((readable_symbols(self, _("⏮ Restart")), self._restart),
                   (_("Open in system player"), self._open_in_system_player))
        for label, run in actions:
            playback.add_command(label=label, command=run)
        more.configure(menu=playback)
        more.pack(side="right")
        self._wide_actions(controls, actions, more)

        # -- transport bar: draggable seek slider + skip + readout ------
        # A horizontal scale the user drags to scrub. The position loop
        # writes the playhead into it, EXCEPT while the user is dragging
        # (self._seeking) so the thumb doesn't fight the drag. On release
        # we jump the player to the slider's fraction.
        self._transport = ttk.Frame(parent)
        rtl_layout.keep_ltr(self._transport)
        self._transport.pack(fill="x", pady=(8, 0), side="bottom", before=controls)

        seek_row = ttk.Frame(self._transport)
        seek_row.pack(fill="x")
        # Reserve the clock's width before giving the remaining space to the slider.
        self.time_var = tk.StringVar(value="00:00 / 00:00")
        ttk.Label(seek_row, textvariable=self.time_var).pack(side="right", padx=(8, 0))
        self.seek_var = tk.DoubleVar(value=0.0)
        self.seek_scale = ttk.Scale(
            seek_row,
            length=px(40),  # expand into spare space, without crowding a long clock
            from_=0.0,
            to=float(_SEEK_SLIDER_MAX),
            orient="horizontal",
            variable=self.seek_var,
            command=self._on_seek_drag,
        )
        self.seek_scale.pack(side="left", fill="x", expand=True)
        # Drag lifecycle: press → suppress auto-update; release → commit
        # the seek to the player and resume auto-update.
        self.seek_scale.bind("<ButtonPress-1>", self._on_seek_press)
        self.seek_scale.bind("<ButtonRelease-1>", self._on_seek_release)

        skips = ttk.Frame(self._transport)
        skips.pack(fill="x", pady=(4, 0))
        self._skip_btns: list[ttk.Button] = []
        for label, delta in (
            (_("⏪ -10s"), -10000),
            (_("◀ -5s"), -5000),
            (_("+5s ▶"), 5000),
            (_("+10s ⏩"), 10000),
        ):
            b = ttk.Button(
                skips, text=readable_symbols(self, label), width=-1,
                command=lambda d=delta: self._skip(d),
            )
            b.pack(side="left", padx=(0, 4))
            self._skip_btns.append(b)

        # Retained for backwards compatibility — some callers/tests refer
        # to position_var. The loop keeps it updated alongside time_var.
        self.position_var = tk.StringVar(value="00:00:00 / 00:00:00")

        # Karaoke word panel — shows the active segment's words with
        # the current one highlighted. When the segment has no word
        # timestamps, falls back to the segment text.
        caption = self._caption = _CaptionBox(parent, self.video_canvas)
        self._words_lbl = caption.label
        # As wide as the pane, but Tk tears a longer right-to-left row into pieces.
        most = longest_row(tkfont.Font(root=caption, font=ttk.Style(caption).lookup("TLabel", "font")
                                       or "TkDefaultFont").measure)

        def on_width(event: "tk.Event[tk.Misc]") -> None:
            wrap = max(1, min(event.width - 6, most or event.width))
            if str(self._words_lbl.cget("wraplength")) == str(wrap):
                return  # to lay out a very long right-to-left text again takes a second
            self._words_lbl.configure(wraplength=wrap)
            if rtl_shaping.applies():  # its rows are made for the old width
                self._refresh_caption()

        caption.bind_width(on_width)
        caption.pack(fill="x", pady=(8, 0), side="bottom", before=self._transport)

        self._vlc_note: ttk.Label | None = None
        if self.vlc_mod is None:
            note = self._vlc_note = ttk.Label(
                parent,
                text=self.vlc_unavailable_reason
                or _("Embedded playback not available."),
                foreground=tokens.themed(tokens.DANGER_TEXT),
                wraplength=px(360),
                justify="left",
            )
            note.pack(anchor="w", pady=(8, 0), side="bottom", before=caption)
        if self.vlc_mod is None or not self.media_path:
            # No embedded player, or no media file was found next to the
            # JSON → the transport bar can't control anything, so grey it
            # out instead of presenting controls that silently do nothing.
            # "Open in system player" stays enabled (it has its own
            # "no media found" message). So does Play when only VLC is
            # missing: it looks for VLC again (_find_vlc_again).
            self.play_btn.state(["!disabled" if self.media_path else "disabled"])
            self._set_transport_enabled(False)

    def _on_speed(self, _event: tk.Event | None = None) -> None:
        self._apply_speed()
        self.tree.focus_set()  # Space and the arrow keys control the player again

    def _apply_speed(self) -> None:
        box = self.__dict__.get("_speed_box")
        if box is not None and self.vlc_player is not None:
            self._speed = float(box.get().rstrip("×"))
            self.vlc_player.set_rate(self._speed)

    def _set_transport_enabled(self, enabled: bool) -> None:
        """Enable/disable every transport-bar control as a group.

        Used both when VLC is absent at build time and when the deferred
        HWND bind fails at runtime (_disable_embedded_playback). All
        lookups are guarded so this is safe even before the widgets
        exist or after they're destroyed.
        """
        state = ["!disabled"] if enabled else ["disabled"]
        for attr in ("seek_scale", "_speed_box"):
            widget = getattr(self, attr, None)
            if widget is not None:
                try:
                    widget.state(state)
                except Exception:  # noqa: BLE001
                    pass
        for b in getattr(self, "_skip_btns", []):
            try:
                b.state(state)
            except Exception:  # noqa: BLE001
                pass

    # -- chapters ----------------------------------------------------------

    def _chapters_path(self) -> str:
        base, _unused = os.path.splitext(self.json_path)
        return base + ".chapters.json"

    def _load_chapters(self) -> None:
        """Read the ``<name>.chapters.json`` sidecar core.chapters writes,
        if present. Missing/corrupt/empty is a normal state — not every
        job has 'Generate auto-chapter markers' on — the tab shows a
        hint instead of a list in that case."""
        from app.dialogs.share_page import read_chapter_file

        self.chapters = read_chapter_file(self._chapters_path())
        self._populate_chapters_list()

    def _build_chapters_panel(self, parent: ttk.Frame) -> None:
        ttk.Label(parent, text=_("Chapters"), font=fonts.font(parent, "strong")).pack(
            anchor="w"
        )
        self._chapters_empty_label = ttk.Label(
            parent,
            text=_("No chapters detected for this transcript.") if distribution.is_store_build() else
                 _("No chapters detected for this transcript.\n\n"
                   "Turn on 'Make chapters automatically' in Advanced "
                   "Settings' AI Tools section before transcribing to get "
                   "chapters here."),
            foreground=tokens.themed(tokens.TEXT_MUTED), wraplength=px(360), justify="left",
        )
        cols = ("time", "title")
        self._chapters_tree = ttk.Treeview(
            parent, columns=cols, show="headings", height=16,
        )
        self._chapters_tree.heading("time", text=pgettext("column", "Start"))
        self._chapters_tree.heading("title", text=pgettext("column", "Title"))
        self._chapters_tree.column("time", width=px(70), anchor="w")
        self._chapters_tree.column("title", width=px(280))
        self._chapters_tree.bind("<<TreeviewSelect>>", self._on_chapter_select)
        self._chapters_tree.bind("<Double-Button-1>", self._on_chapter_double_click)
        # Packed/unpacked by _populate_chapters_list depending on whether
        # this transcript has any chapters to show.

    def _populate_chapters_list(self) -> None:
        self._chapters_tree.delete(*self._chapters_tree.get_children())
        if not self.chapters:
            self._chapters_tree.pack_forget()
            self._chapters_empty_label.pack(anchor="w", pady=(8, 0))
            return
        self._chapters_empty_label.pack_forget()
        self._chapters_tree.pack(fill="both", expand=True)
        for i, ch in enumerate(self.chapters):
            title = str(ch.get("title") or _("Chapter {number}", number=i + 1))
            start = _seg_float(ch, "start")
            self._chapters_tree.insert(
                "", "end", iid=str(i), values=(_fmt_hms(start), one_row(_in_reading_order(title))),
                tags=script_fonts.tree_row_tags(self._chapters_tree, title, language=self.language),
            )

    def _on_chapter_select(self, _event: tk.Event) -> str | None:
        item = self._chapters_tree.focus()
        if not item:
            return
        try:
            idx = int(item)
        except ValueError:
            return
        if 0 <= idx < len(self.chapters):
            start = _seg_float(self.chapters[idx], "start")
            if self._ear and not self._ear.leave(start):
                return "break"
            self._seek_to(start)
            self._select_segment_near(start)

    def _on_chapter_double_click(self, event: tk.Event) -> None:
        if self._on_chapter_select(event) == "break" or self._vlc_bind_pending:
            return
        if self.vlc_player is not None and not self.vlc_player.is_playing():
            play_transcript_audio(self)
            self.play_btn.configure(text=readable_symbols(self, _("⏸ Pause")))

    def _select_segment_near(self, seconds: float, segment_index: int | None = None) -> None:
        """Select + scroll the segment list to the segment whose start is
        closest to (without going past) ``seconds``. Used by chapter
        jumps, the initial-seek constructor arg, and (via open_viewer)
        the search dialog's 'Open at result' action. Only an explicit
        search result overrides the viewer's filter or reading mode."""
        if not self.segments:
            return
        if (segment_index is not None and 0 <= segment_index < len(self.segments)
                and _seg_float(self.segments[segment_index], "start") == seconds):
            i = segment_index
        else:
            timeline = _cue_timeline(self)
            pos = bisect_right(timeline, (seconds, len(self.segments), math.inf))
            i = timeline[max(0, pos - 1)][1]
        item = str(i)
        try:
            if segment_index is not None:
                TranscriptViewer._show_cue_list(self)
                if not self.tree.exists(item):
                    _show_all_lines(self)
            if self.tree.exists(item):
                self.tree.selection_set(item)
                self.tree.focus(item)
                self.tree.see(item)
                self._set_active_segment(i)
        except Exception:  # noqa: BLE001
            pass

    # -- AI panel ------------------------------------------------------------

    def _full_transcript_text(self) -> str:
        return "\n".join(
            _seg_text(seg).strip()
            for seg in self.segments
            if _seg_text(seg).strip()
        )

    def _app_config(self) -> dict[str, Any]:
        cfg = getattr(self.master, "app_config", None)
        return cfg if isinstance(cfg, dict) else {}

    def _post_to_main(self, fn) -> None:
        """Thread-safe UI update — mirrors App.post_to_main (the master
        IS the App instance at every real call site: open_viewer is only
        ever invoked with the App as master). Falls back to
        self.after(0, fn) defensively if that's ever not true."""
        poster = getattr(self.master, "post_to_main", None)
        if callable(poster):
            poster(fn)
            return
        try:
            self.after(0, fn)
        except Exception:  # noqa: BLE001
            pass

    def _get_llm_runner(self) -> "tuple[Any, str]":
        """Return ``(runner, "")`` or ``(None, friendly_error)``.

        Cached on ``self._llm_runner`` after the first successful build
        (see the comment in __init__) — call this from a BACKGROUND
        thread only, never the Tk main thread: the local provider's
        first build can pay a multi-second model-load cost
        (LLMRunner.load()) that would otherwise freeze the UI.

        The cache is keyed on the provider-selecting config fields, not
        just "was a runner ever built": if the user edits Advanced
        Settings (switches local<->remote, or changes the remote URL/
        key/model) while this viewer stays open, the NEXT AI action
        rebuilds against the new settings instead of silently keeping
        the old provider for the rest of the viewer's lifetime.
        """
        cfg = getattr(self, "_ai_request_config", None)
        if cfg is None:
            cfg = self._app_config()
        cache_key = (
            bool(cfg.get("ai_enabled", False)),
            str(cfg.get("llm_provider") or "local").strip().lower(),
            str(cfg.get("ai_model_path") or ""),
            str(cfg.get("llm_remote_base_url") or ""),
            str(cfg.get("llm_remote_api_key") or ""),
            str(cfg.get("llm_remote_model") or ""),
            str(cfg.get("llm_remote_max_input_tokens") or ""),
        )
        if self._llm_runner is not None and self._llm_runner_cache_key == cache_key:
            return self._llm_runner, ""
        from core import llm as _llm
        if not cfg.get("ai_enabled", False):
            return None, _(
                "The AI tools are off. Turn them on in Advanced settings, "
                "under AI Tools."
            )
        runner = _llm.build_runner_from_config(cfg)
        if runner is None:
            if str(cfg.get("llm_provider") or "local").strip().lower() == "remote":
                return None, _(
                    "Remote LLM isn't configured — set Base URL + Model "
                    "in Advanced Settings' AI Tools section."
                )
            from app.dialogs.ai_install import offer_install

            offer_install(self)
            return None, _("The local AI model isn't installed yet.")
        self._llm_runner = runner
        self._llm_runner_cache_key = cache_key
        return runner, ""

    @staticmethod
    def _give_transcript_room(body: ttk.PanedWindow, transcript: ttk.Frame) -> None:
        """Once, as the window opens: panels that ask for too much (a font measured far too wide)
        would push the transcript out of the window. Its size is the user's choice afterwards."""
        body.unbind("<Map>")
        width, first = body.winfo_width(), str(body.panes()[0]) == str(transcript)
        if (body.sashpos(0) if first else width - body.sashpos(0)) < width // 2:
            body.sashpos(0, width // 2)

    def _build_ai_panel(self, parent: ttk.Frame) -> None:
        ttk.Label(parent, text=_("AI Tools"), font=fonts.font(parent, "strong")).pack(
            anchor="w"
        )
        self._ai_status_var = tk.StringVar(value="")
        self._ai_status_label = ttk.Label(
            parent, textvariable=self._ai_status_var,
            foreground=tokens.themed(tokens.TEXT_MUTED), wraplength=px(380), justify="left",
        )
        self._ai_status_label.pack(anchor="w", pady=(2, 8))
        # Shown while the AI layer is off (_sync_ai_panel).
        self._ai_settings_btn = ttk.Button(
            parent, text=_("Advanced settings…"), command=self._open_ai_settings)

        row1 = ttk.Frame(parent)
        row1.pack(fill="x", pady=(0, 4))
        self._ai_summarise_btn = ttk.Button(
            row1, text=_("Summarise"), command=self._run_summarise,
        )
        self._ai_summarise_btn.pack(side="left")
        self._ai_actionitems_btn = ttk.Button(
            row1, text=_("Action items"), command=self._run_action_items,
        )
        self._ai_actionitems_btn.pack(side="left", padx=(6, 0))

        row2 = ttk.Frame(parent)
        row2.pack(fill="x", pady=(0, 8))
        ttk.Label(row2, text=_("Ask:")).pack(side="left")
        self._ai_question_var = tk.StringVar()
        ttk.Entry(row2, textvariable=self._ai_question_var, width=24).pack(
            side="left", padx=(4, 4)
        )
        self._ai_ask_btn = ttk.Button(row2, text=_("Ask"), command=self._run_ask)
        self._ai_ask_btn.pack(side="left")

        ttk.Separator(parent, orient="horizontal").pack(fill="x", pady=6)

        row3 = ttk.Frame(parent)
        row3.pack(fill="x", pady=(0, 4))
        ttk.Label(row3, text=_("Target language:")).pack(side="left")
        self._ai_target_lang_var = tk.StringVar(value="English")
        ttk.Entry(row3, textvariable=self._ai_target_lang_var, width=14).pack(
            side="left", padx=(4, 4)
        )
        self._ai_translate_btn = ttk.Button(
            row3, text=_("Translate (preview)"), command=self._run_translate_preview,
        )
        self._ai_translate_btn.pack(side="left")

        row4 = ttk.Frame(parent)
        row4.pack(fill="x", pady=(0, 4))
        self._ai_bilingual_btn = ttk.Button(
            row4, text=_("Save bilingual subtitle…"),
            command=self._run_bilingual_translate,
        )
        self._ai_bilingual_btn.pack(side="left")
        help_icon(
            row4,
            lazy("Translates every segment one at a time — needed to keep an "
                 "exact line-for-line pairing with the original — and writes "
                 "a new '.bilingual.<language>.srt' file with the original "
                 "text and the translation under each cue. Can take a while "
                 "on a long transcript with the local model."),
        ).pack(side="left", padx=(4, 0))
        self._ai_cancel_btn = ttk.Button(
            row4, text=_("Cancel"), command=self._cancel_bilingual_translate,
        )
        # Not packed here — only shown while a bilingual translate runs.

        self._ai_progress_var = tk.StringVar(value="")
        ttk.Label(parent, textvariable=self._ai_progress_var, foreground=tokens.themed(tokens.TEXT_MUTED)).pack(
            anchor="w"
        )

        ttk.Label(parent, text=_("Result:")).pack(anchor="w", pady=(8, 2))
        result_frame = ttk.Frame(parent)
        result_frame.pack(fill="both", expand=True)
        # The Copy button is packed from the bottom BEFORE the expanding result frame, so a
        # short window shrinks the result box instead of pushing the button out of view.
        self._ai_copy_btn = ttk.Button(parent, text=_("Copy result"), command=self._copy_ai_result)
        self._ai_copy_btn.pack(anchor="w", pady=(4, 0), side="bottom", before=result_frame)
        self._ai_result_text = tk.Text(
            result_frame, wrap="word", height=12, state="disabled",
        )
        script_fonts.use_text_font(self._ai_result_text)
        ai_vsb = ttk.Scrollbar(
            result_frame, orient="vertical", command=self._ai_result_text.yview,
        )
        self._ai_result_text.configure(yscrollcommand=ai_vsb.set)
        self._ai_result_text.pack(side="left", fill="both", expand=True)
        ai_vsb.pack(side="left", fill="y")
        self._sync_ai_panel()
        # The settings may have changed in another window: look again on the way back.
        self.bind("<FocusIn>", self._sync_ai_panel, add="+")

    def _open_ai_settings(self) -> None:
        self.master.open_advanced_dialog("AI Tools")  # type: ignore[attr-defined]  # returns when it closes
        if not self._closing:
            self._sync_ai_panel()

    def _sync_ai_panel(self, _event: tk.Event | None = None) -> None:
        """While the AI layer is off, offer its settings instead of buttons that cannot work."""
        if self._closing or self._ai_busy:
            return
        self._refresh_ai_status()
        on = bool(self._app_config().get("ai_enabled", False))
        for button in (
            self._ai_summarise_btn, self._ai_actionitems_btn, self._ai_ask_btn,
            self._ai_translate_btn, self._ai_bilingual_btn,
        ):
            button.state(["!disabled" if on else "disabled"])
        if on or not callable(getattr(self.master, "open_advanced_dialog", None)):
            self._ai_settings_btn.pack_forget()
        elif not self._ai_settings_btn.winfo_manager():
            self._ai_settings_btn.pack(anchor="w", pady=(0, 8), after=self._ai_status_label)

    def _refresh_ai_status(self) -> None:
        if self.__dict__.get("_pictures") is not None:
            return
        cfg = getattr(self, "_ai_request_config", None)
        if cfg is None:
            cfg = self._app_config()
        if not cfg.get("ai_enabled", False):
            self._ai_status_var.set(_(
                "The AI tools are off. Turn them on in Advanced settings, "
                "under AI Tools."
            ))
            return
        provider = str(cfg.get("llm_provider") or "local").strip().lower()
        if provider == "remote":
            model = (cfg.get("llm_remote_model") or "").strip() or _("(no model set)")
            self._ai_status_var.set(_("Provider: remote — {model}", model=model))
        else:
            from core import llm

            own_model = str(cfg.get("ai_model_path") or "").strip()
            installed = llm.installed_model()
            name = os.path.basename(own_model) or (installed.label if installed else "")
            self._ai_status_var.set(_("Provider: local ({model})", model=name) if name
                                    else _("The local AI model isn't installed yet."))

    def _set_ai_buttons_busy(self, busy: bool) -> None:
        self._ai_busy = busy
        # The provider shown at launch owns the whole action, even if the
        # settings change before the worker starts or between bilingual cues.
        self._ai_request_config = dict(self._app_config()) if busy else None
        if getattr(self, "_ai_status_var", None) is not None and not self._closing:
            self._refresh_ai_status()
        self._bilingual_busy_state = None
        if busy:
            self._bilingual_worker_state = None
            self._ai_worker_state = None
        state = ["disabled"] if busy else ["!disabled"]
        for b in (
            self._ai_summarise_btn, self._ai_actionitems_btn, self._ai_ask_btn,
            self._ai_translate_btn, self._ai_bilingual_btn,
        ):
            try:
                b.state(state)
            except Exception:  # noqa: BLE001
                pass
        if not busy and "_ai_settings_btn" in self.__dict__:
            self._sync_ai_panel()  # the layer may have been switched off meanwhile

    def _set_ai_result(self, text: str, language: str | None = None) -> None:
        """Show ``text`` in the result box; ``language`` is the result's, when known."""
        self._ai_copy_text = text
        try:
            self._ai_result_text.configure(state="normal")
            self._ai_result_text.delete("1.0", "end")
            self._ai_result_text.insert("1.0", text)
            script_fonts.tag_script_lines(self._ai_result_text, language=language)
            self._ai_result_text.configure(state="disabled")
        except Exception:  # noqa: BLE001
            pass

    def _copy_ai_result(self) -> None:
        try:
            text = getattr(self, "_ai_copy_text", None)
            if text is None:
                text = self._ai_result_text.get("1.0", "end-1c")
        except Exception:  # noqa: BLE001
            return
        self._copy_to_clipboard(text)

    def _run_ai_task(
        self, label: str, work, language: str | None = None, *, _retry_result: Any = None,
    ) -> None:
        """Shared driver for the simple (non-bilingual) AI actions.

        ``label`` is the action's English name ("Summarise", "Action items", "Ask",
        "Translate"); the texts shown while it runs and when it fails are looked up in
        ``_AI_TASK_TEXTS`` and translated, and the worker thread is named after it.

        ``work(runner) -> str`` runs on a background thread — including
        the runner build/load itself, so a first-use local-model load
        never blocks the Tk main thread. Its return value (or a
        friendly error) lands in the result box back on the Tk thread,
        tagged for ``language`` (the result's language, when known).
        Guarded by self._ai_busy against double-clicks.
        """
        if self._ai_busy:
            return
        from core.llm import SavedAIResult, ai_result_is_saved, retry_save_ai_result, save_ai_result

        pending = getattr(self, "_ai_pending_result", None)
        retry = _retry_result if isinstance(_retry_result, SavedAIResult) else (
            pending if isinstance(pending, SavedAIResult) and not ai_result_is_saved(pending) else None
        )
        cfg = self._app_config()
        if retry is None and not cfg.get("ai_enabled", False):
            notify(
                self,
                _("The AI tools are off. Turn them on in Advanced settings, "
                  "under AI Tools."),
                "warning",
            )
            return
        if retry is None and not self.segments:
            notify(self, _("This transcript has no segments to work with."), "warning")
            return
        busy_text, failed_text = _AI_TASK_TEXTS.get(label, (label + "…", label + " failed: {error}"))
        self._set_ai_buttons_busy(True)
        self._set_ai_result(_("Saving…") if retry is not None else translate(busy_text))
        source_json = str(getattr(self, "json_path", ""))
        state = threading.Event()
        state.set()
        self._ai_worker_state = state
        delivery: Callable[[], None] | None = None

        def post(result: Any, result_language: str | None = None) -> None:
            nonlocal delivery

            def deliver() -> None:
                nonlocal delivery
                if getattr(self, "_ai_worker_state", None) is state and delivery is deliver:
                    delivery = None
                    self._finish_ai_task(result, result_language)

            delivery = deliver
            self._post_to_main(deliver)

        def check_delivery() -> None:
            # A full main queue drops callbacks. The timer runs on the UI
            # thread and shares the same one-shot delivery as the queue.
            self._ai_poll_id = None
            if self._closing or getattr(self, "_ai_worker_state", None) is not state:
                return
            if state.is_set():
                self._ai_poll_id = self.after(250, check_delivery)
            elif delivery is not None:
                delivery()

        def _worker() -> None:
            try:
                try:
                    if retry is not None:
                        completed = retry_save_ai_result(retry)
                    else:
                        runner, err = self._get_llm_runner()
                        if runner is None:
                            post(err)
                            return
                        text = work(runner)
                        completed = save_ai_result(text, action=label, source_json=source_json,
                                                   language=language)
                    # Plain Python state is set BEFORE delivery; a missing UI
                    # callback cannot discard a response whose storage failed.
                    if getattr(self, "_ai_worker_state", None) is state:
                        self._ai_pending_result = completed
                except Exception as error:  # Provider/build errors are not completed responses.
                    post(translate(failed_text, error=error))
                    return
                post(completed, completed.language)
            finally:
                state.clear()

        from core._threads import safe_thread
        try:
            safe_thread(_worker, name=f"ai-{label.lower().replace(' ', '-')}")
        except Exception as error:  # The thread never started; still on the UI thread.
            state.clear()
            self._finish_ai_task(translate(failed_text, error=error))
            return
        if callable(getattr(self, "after", None)) and (state.is_set() or delivery is not None):
            previous = getattr(self, "_ai_poll_id", None)
            if previous is not None and callable(getattr(self, "after_cancel", None)):
                try:
                    self.after_cancel(previous)
                except Exception:  # noqa: BLE001
                    pass
            self._ai_poll_id = self.after(250, check_delivery)

    def _finish_ai_task(self, result: Any, language: str | None = None) -> None:
        if self._closing:
            return
        from core.llm import SavedAIResult

        copy_text = result.text if isinstance(result, SavedAIResult) else str(result)
        shown = copy_text
        if isinstance(result, SavedAIResult):
            self._ai_pending_result = result
            if result.saved_path:
                shown += "\n\n" + _("Recovery copy: {path}", path=result.saved_path)
            else:
                action = {"Summarise": _("Summarise"), "Action items": _("Action items"),
                          "Ask": _("Ask"), "Translate": _("Translate (preview)")}.get(result.action, _("AI Tools"))
                shown += "\n\n" + _("The result is kept in memory. Click {action} to retry saving.",
                                      action=action)
        self._set_ai_buttons_busy(False)
        self._set_ai_result(shown, language)
        self._ai_copy_text = copy_text

    def _run_summarise(self) -> None:
        text = self._full_transcript_text()
        self._run_ai_task(
            "Summarise",
            lambda runner: _with_trim_note(runner, runner.summarise(text)),
            self.language,
        )

    def _run_action_items(self) -> None:
        text = self._full_transcript_text()

        def work(runner: Any) -> str:
            from core.llm import ActionItemsFormatError

            try:
                items = runner.action_items(text)
            except ActionItemsFormatError as error:
                # Preserve the actual reply through the same save-before-UI
                # path as successful results; invalid is not proof of no tasks.
                return _with_trim_note(runner, _(
                    "The AI reply was not a valid action-item list. Original reply:\n{reply}",
                    reply=error.reply,
                ))
            return _with_trim_note(runner, "\n".join(f"- {i}" for i in items) if items else (
                _("(no action items detected)")
            ))

        self._run_ai_task("Action items", work, self.language)

    def _run_ask(self) -> None:
        from core.llm import SavedAIResult, ai_result_is_saved

        pending = getattr(self, "_ai_pending_result", None)
        if isinstance(pending, SavedAIResult) and not ai_result_is_saved(pending):
            # A retry saves the previous answer; its question/source must not
            # depend on what the user has edited since the provider completed.
            self._run_ai_task("Ask", lambda runner: pending.text, pending.language,
                              _retry_result=pending)
            return
        question = (self._ai_question_var.get() or "").strip()
        if not question:
            notify(self, _("Type a question first."), "warning")
            return
        text = self._full_transcript_text()
        self._run_ai_task(
            "Ask",
            lambda runner: _with_trim_note(runner, runner.ask(text, question)),
            self.language,
        )

    def _run_translate_preview(self) -> None:
        lang = (self._ai_target_lang_var.get() or "English").strip() or "English"
        text = self._full_transcript_text()

        def work(runner: Any) -> str:
            from core.llm import TranslationCutoff

            try:
                return _with_trim_note(runner, runner.translate(text, target_language=lang))
            except TranslationCutoff as error:
                if not error.partial:
                    raise
                # Preserve a useful preview with its warning, never as a full subtitle.
                return _("(Shortened to fit the AI provider's size limit.)") + "\n\n" + error.partial

        # The target is a free-text name ("Japanese"), not a code: the result's Han text picks
        # its font from kana alone, never from the transcript's language.
        self._run_ai_task("Translate", work)

    def _launch_bilingual_worker(self, work: Callable[[threading.Event], None], name: str) -> None:
        from core._threads import safe_thread

        state = threading.Event()
        state.set()
        self._bilingual_worker_state = state
        self._bilingual_busy_state = state
        self._bilingual_delivery: Callable[[], None] | None = None

        def run() -> None:
            try:
                work(state)
            finally:
                state.clear()

        try:
            safe_thread(run, name=name)
        except BaseException:
            state.clear()
            self._set_ai_buttons_busy(False)
            raise

        def check_delivery() -> None:
            # A full shared UI queue can silently drop the completion.
            # This timer starts on the UI thread and never touches a later job.
            if self._closing or self._bilingual_worker_state is not state:
                return
            if state.is_set():
                self.after(250, check_delivery)
            elif self._bilingual_delivery is not None:
                self._bilingual_delivery()

        if callable(getattr(self, "after", None)) and (state.is_set() or self._bilingual_delivery):
            self.after(250, check_delivery)

    def _post_bilingual_result(
        self, state: threading.Event, segments: list[dict[str, Any]],
        translations: list[str] | None, lang: str, error: str | None,
    ) -> None:
        def deliver() -> None:
            if getattr(self, "_bilingual_worker_state", None) is state and self._bilingual_delivery is deliver:
                self._bilingual_delivery = None
                self._finish_bilingual_translate(segments, translations, lang, error)

        self._bilingual_delivery = deliver
        self._post_to_main(deliver)

    def _run_bilingual_translate(self) -> None:
        active = getattr(self, "_bilingual_worker_state", None)
        if self._ai_busy or (active is not None and active.is_set()):
            return
        pending = getattr(self, "_pending_bilingual_save", None)
        if pending is not None:
            from core.writers import bilingual_srt as _bsrt

            self._set_ai_buttons_busy(True)

            def _retry(state: threading.Event) -> None:
                result = _bsrt.retry_save(pending)
                self._pending_bilingual_save = result
                TranscriptViewer._post_bilingual_result(
                    self, state, result.segments, result, result.language, None,
                )

            TranscriptViewer._launch_bilingual_worker(self, _retry, "ai-bilingual-save-retry")
            return
        if not self.segments:
            notify(self, _("This transcript has no segments to translate."), "warning")
            return
        cfg = self._app_config()
        if not cfg.get("ai_enabled", False):
            notify(
                self,
                _("The AI tools are off. Turn them on in Advanced settings, "
                  "under AI Tools."),
                "warning",
            )
            return
        lang = (self._ai_target_lang_var.get() or "English").strip() or "English"
        if not messagebox.askyesno(
            _("Bilingual subtitle"),
            ngettext("Translate all {n} segment(s) to {language}, one "
                     "at a time? This can take a while, especially with the local "
                     "model.",
                     "Translate all {n} segment(s) to {language}, one "
                     "at a time? This can take a while, especially with the local "
                     "model.",
                     len(self.segments), language=lang),
            parent=self,
        ):
            return
        segments_snap = copy.deepcopy(self.segments)
        for seg in segments_snap:
            seg["text"] = _seg_text(seg)
        source_json = self.json_path
        media_path = self.media_path or ""
        base, _ext = os.path.splitext(source_json)
        target_path = f"{base}.bilingual.{_bilingual_lang_slug(lang)}.srt"
        cancel_event = threading.Event()
        self._bilingual_cancel = cancel_event
        self._set_ai_buttons_busy(True)
        self._ai_cancel_btn.pack(side="left", padx=(6, 0))
        self._ai_progress_var.set(_("Loading AI model…"))

        progress_queued = threading.Event()
        latest_done = 0

        def _progress(done: int, total: int, state: threading.Event) -> None:
            nonlocal latest_done
            latest_done = done
            if progress_queued.is_set():
                return
            progress_queued.set()

            def update() -> None:
                progress_queued.clear()
                if (getattr(self, "_bilingual_worker_state", None) is state and not self._closing
                        and self._bilingual_cancel is cancel_event and not cancel_event.is_set()):
                    self._ai_progress_var.set(_("Translating {done}/{total}…", done=latest_done, total=total))

            try:
                self._post_to_main(update)
            except Exception:  # noqa: BLE001 - UI progress must not discard generated text
                progress_queued.clear()
                logger.debug("Bilingual progress delivery failed", exc_info=True)

        def _worker(state: threading.Event) -> None:
            try:
                runner, err = self._get_llm_runner()
                if runner is None:
                    TranscriptViewer._post_bilingual_result(
                        self, state, segments_snap, None, lang, err,
                    )
                    return
                from core import llm as _llm
                translations = _llm.translate_segments(
                    runner, segments_snap, target_language=lang,
                    progress_cb=lambda done, total: _progress(done, total, state), cancel_event=cancel_event,
                )
                if translations is not None and not cancel_event.is_set():
                    from core.writers import bilingual_srt as _bsrt

                    translations = _bsrt.save_result(
                        segments_snap, translations, source_json=source_json,
                        language=lang, target=target_path, media_path=media_path,
                    )
                    # Plain Python state, not a Tk call: failed UI dispatch must
                    # not be the only owner of an unsaved completed result.
                    self._pending_bilingual_save = translations
                error = None
            except Exception as e:  # noqa: BLE001
                translations = None
                error = str(e)
            TranscriptViewer._post_bilingual_result(
                self, state, segments_snap, translations, lang, error,
            )

        TranscriptViewer._launch_bilingual_worker(self, _worker, "ai-bilingual-translate")

    def _cancel_bilingual_translate(self) -> None:
        if self._bilingual_cancel is not None:
            self._bilingual_cancel.set()
            self._ai_progress_var.set(_("Cancelling…"))

    def _finish_bilingual_translate(
        self, segments: "list[dict[str, Any]]",
        translations: "list[str] | None", lang: str, error: str | None,
    ) -> None:
        from core.writers import bilingual_srt as _bsrt

        cancelled = self._bilingual_cancel is not None and self._bilingual_cancel.is_set()
        prepared = isinstance(translations, _bsrt.SavedBilingual)
        build_failure: str | None = None
        if translations is not None and not prepared and not cancelled:
            # Legacy/direct callers keep the same list contract; the normal
            # worker already persisted the result before scheduling this UI.
            base, _ext = os.path.splitext(self.json_path)
            try:
                translations = _bsrt.save_result(
                    segments, translations, source_json=self.json_path, language=lang,
                    target=f"{base}.bilingual.{_bilingual_lang_slug(lang)}.srt",
                    media_path=self.media_path or "",
                )
                prepared = True
            except ValueError as build_error:
                build_failure = str(build_error)
                translations = None
        if isinstance(translations, _bsrt.SavedBilingual):
            if translations.saved_path is not None and not _bsrt._valid_output(translations):
                translations.saved_path = None
                translations.error = "Bilingual output changed before delivery was verified"
            self._pending_bilingual_save = translations if translations.saved_path is None else None
        if self._closing:
            return
        self._set_ai_buttons_busy(False)
        try:
            self._ai_cancel_btn.pack_forget()
        except Exception:  # noqa: BLE001
            pass
        self._bilingual_cancel = None
        self._ai_progress_var.set("")
        if build_failure is not None:
            show_error(self, _("Save failed"), _("Could not build the bilingual subtitle."),
                       detail=build_failure)
            return
        if translations is None:
            if error:
                messagebox.showinfo(_("Bilingual subtitle"), error, parent=self)
            return
        if cancelled and not prepared:
            messagebox.showinfo(
                _("Bilingual subtitle"), _("Cancelled — no file was written."), parent=self,
            )
            return
        assert isinstance(translations, _bsrt.SavedBilingual)
        out_path = translations.saved_path
        if out_path is None:
            detail = translations.error or "Bilingual output could not be saved"
            if translations.recovery_path and _bsrt._valid_recovery(translations):
                detail += "\n\n" + _("Recovery copy: {path}", path=translations.recovery_path)
            else:
                detail += "\n\n" + _("The translation is kept in memory. Click {action} to retry saving.",
                                      action=_("Save bilingual subtitle…"))
                if translations.recovery_error:
                    detail += "\n" + translations.recovery_error
            show_error(
                self, _("Save failed"), _("Could not write the bilingual subtitle file."),
                detail=detail,
            )
            return
        translated_count = sum(1 for t in translations if t)
        # Segments that had text but came back empty (the provider kept
        # refusing after its retries) are gaps, not empty cues.
        missing = sum(
            1 for seg, t in zip(segments, translations)
            if _seg_text(seg).strip() and not t)
        summary = ngettext(
            "Wrote {done}/{n} translated segment(s) → {name}",
            "Wrote {done}/{n} translated segment(s) → {name}",
            len(translations), done=translated_count, name=os.path.basename(out_path))
        # A long background job ends here and the user may be in another window, so
        # the result stays a dialog (a notice would be gone before it is seen).
        if missing:
            notices = [summary]
            if translations.shortened_count:
                notices.append(f"{translations.shortened_count} " + _("(Shortened to fit the AI provider's size limit.)"))
            if translations.offline_count:
                notices.append(f"{translations.offline_count} — " + _("Offline mode is on"))
            other = missing - translations.shortened_count - translations.offline_count
            if translations.key_refused:
                notices.append(_("FAILED — Key check failed: {error}", error="HTTP 401"))
            elif other > 0:
                notices.append(ngettext(
                    "{n} segment(s) could not be translated "
                    "(the AI provider kept refusing or timed out) and are left "
                    "empty in the file. Run it again to fill them.",
                    "{n} segment(s) could not be translated "
                    "(the AI provider kept refusing or timed out) and are left "
                    "empty in the file. Run it again to fill them.",
                    other))
            messagebox.showwarning(
                _("Bilingual subtitle saved with gaps"),
                "\n\n".join(notices),
                parent=self,
            )
            return
        if (translations.format == "srt" and not cancelled
                and hasattr(self, "_offer_bilingual_ass")
                and self._offer_bilingual_ass(translations, summary)):
            return
        messagebox.showinfo(
            _("Bilingual subtitle saved"), summary, parent=self,
        )

    def _offer_bilingual_ass(self, result: "SavedBilingual", summary: str) -> bool:
        """Offer only a complete, renderable copy of the saved request."""
        from core.writers import ass, bilingual_srt

        try:
            ass.validate_bilingual(result.segments, result)
        except ValueError:
            return False
        assert result.saved_path is not None
        target = os.path.splitext(result.saved_path)[0] + ".ass"

        def save(state: threading.Event) -> None:
            try:
                copy_ass = bilingual_srt.SavedBilingual(
                    result.segments, result, source_json=result.source_json, language=result.language,
                    target=target, format="ass",
                )
                self._pending_bilingual_save = bilingual_srt.retry_save(copy_ass)
            except Exception as error:
                TranscriptViewer._post_bilingual_result(
                    self, state, result.segments, None, result.language, str(error),
                )
                return
            TranscriptViewer._post_bilingual_result(
                self, state, result.segments, copy_ass, result.language, None,
            )

        if messagebox.askyesno(
            _("Bilingual subtitle saved"),
            summary + "\n\n" + _("Also save an ASS file with the original above and the translation below?"),
            parent=self, default="no",
        ):
            self._set_ai_buttons_busy(True)
            TranscriptViewer._launch_bilingual_worker(self, save, "bilingual-ass-save")
        return True

    # -- loading ---------------------------------------------------------

    def _load_segments(self, prepared: PreparedTranscript | None = None) -> None:
        try:
            # utf-8-sig: a transcript re-saved by an editor that adds a BOM
            # still loads.
            raw, disk_stamp = ((prepared.raw, prepared.stamp) if prepared is not None
                               else _read_transcript(self.json_path))
            opened_text = raw.decode("utf-8-sig")
            payload = json.loads(opened_text)
            if not isinstance(payload, list):
                # A transcript JSON is always a list of segment dicts. A dict
                # root almost always means the user picked the wrong file
                # (e.g. a credentials/config JSON), so say so plainly.
                raise ValueError(_(
                    "This file is not a transcript. Pick the .json file next to your audio or video."))
            # The root is a list, but it may be a list of NON-dict elements
            # (e.g. ``[1, 2, 3]`` or ``["a", "b"]`` from an unrelated JSON
            # array). Downstream code calls ``.get(...)`` on each segment, so
            # keep only the dict entries. If nothing qualifies, the file isn't
            # a transcript at all — surface the same "pick the .json" guidance
            # instead of crashing with an AttributeError in _populate_listbox.
            segments = [item for item in payload if isinstance(item, dict)]
            if payload and not segments:
                raise ValueError(_(
                    "This JSON is a list, but none of its entries look like "
                    "transcript segments — pick the .json next to your "
                    "audio/video."
                ))
            # Display only cues, but keep other array entries in their original
            # slots so that saving a correction cannot silently delete them.
            self._opened_bytes = raw
            self._disk_stamp = disk_stamp
            self._non_cues = {i: item for i, item in enumerate(payload) if not isinstance(item, dict)}
            self.segments = segments
            self._saved_segments = self.segments
        except Exception as e:  # noqa: BLE001
            messagebox.showerror(
                _("Failed to load transcript"),
                _("Could not read {path}:\n{error}", path=self.json_path, error=e),
                parent=self,
            )
            self._disk_stamp = None
            self.segments = []
            self._saved_segments = []
            return
        self._scan_siblings(opened_text)

    def _scan_siblings(self, opened_text: str) -> None:
        """Note, in a worker thread, the exports next to the JSON that it still produces.

        Save rewrites only these. A file that differs from the JSON was
        edited elsewhere (for example in Subtitle Edit or Word), and
        overwriting it would throw that work away. The scan works from the JSON text
        as it was read, so the edits made meanwhile cannot leak into it, and the window
        never waits for a long Word build.
        """
        self._scan_generation += 1
        generation = self._scan_generation
        media_path = getattr(self, "_comparison_media_path", None) or self.media_path
        json_path = self.json_path
        outputs = getattr(self, "_output_paths", None)
        if outputs is None and not viewer_exports.exports_exist(json_path):
            # Nothing to check. (getattr: a bare viewer built without __init__, as some
            # tests do for _load_segments, has no events; a real one always has them.)
            for name in ("_scan_fast_done", "_scan_done"):
                event = getattr(self, name, None)
                if event is not None:
                    event.set()
            self._scan_start = None
            return
        self._scan_fast_done.clear()
        self._scan_done.clear()

        # A more authoritative reopen may supersede this scan before it starts.
        result = viewer_exports.ScanResult(
            self._synced_siblings, self._sibling_plan, self._sibling_unchecked,
            output_paths=outputs,
        )

        def work() -> None:
            try:
                with viewer_exports.responsive_threads():
                    segments = viewer_exports.segments_from_json(opened_text)
                    # The quick files first: Subtitle Edit and a fast Save need only those.
                    viewer_exports.scan_exports(
                        json_path, segments, media_path, result, slow=False)
                    if generation == self._scan_generation:
                        self._scan_fast_done.set()
                    viewer_exports.scan_exports(
                        json_path, segments, media_path, result, slow=True)
            except Exception:  # noqa: BLE001 - a scan bug must not end in a lost Save
                logger.warning("Could not check the exports of %s", json_path, exc_info=True)
            finally:
                if generation == self._scan_generation:
                    self._scan_fast_done.set()
                    self._scan_done.set()

        # Started once the window is built (a busy thread slows every Tk call the window
        # makes while it fills its list); anything that needs the result starts it at once.
        self._scan_start = lambda: _start_export_thread(work, "viewer-export-scan", daemon=True)
        try:
            self._scan_start_id = self.after(100, self._start_scan)
        except tk.TclError:
            self._start_scan()
            self._scan_start_id = None

    def _start_scan(self) -> None:
        self._scan_start_id = None
        start, self._scan_start = self._scan_start, None
        if start is not None:
            start()

    def _show_speaker_column(self) -> None:
        """Show the Speaker column only when a line has a speaker."""
        if "tree" not in self.__dict__:
            return
        wanted = any(_seg_text(seg, "speaker").strip() for seg in self.segments)
        shown = [str(name) for name in self.tree.cget("displaycolumns")]
        if shown == ["#all"]:
            shown = [str(name) for name in self.tree.cget("columns")]
        if wanted == ("speaker" in shown):
            return
        if wanted:
            shown.insert(1, "speaker")  # between the other two, also in a mirrored window
        else:
            shown.remove("speaker")
        self.tree.configure(displaycolumns=shown)

    def _populate_listbox(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self.filtered_indices = []
        self._flagged_indices = []
        self._hover_y = None
        self._flag_item = ""
        raw_query = self.search_var.get() if hasattr(self, "search_var") else ""
        query = _cue_row_text(raw_query)
        if "_star" in self.__dict__:  # without a marked line the filter would only empty the list
            marked = any(seg.get("marked") is True for seg in self.segments)
            self._star.state(["!disabled" if marked else "disabled"])
            if not marked:
                self._marked_only.set(False)
        marked_only = "_marked_only" in self.__dict__ and self._marked_only.get()
        active_idx = self._active_segment_idx
        self._cell_font = None  # the text size may have changed
        for idx, seg in enumerate(self.segments):
            row_text = _cue_row_text(_seg_text(seg))
            speaker = _seg_text(seg, "speaker").strip()
            # Folded like the global search: a half-space, Arabic kaf/yeh,
            # vowel marks, digit styles and case do not hide a match.
            if query and not (folded_contains(row_text, query) or folded_contains(speaker, query)
                              or (("\r" in raw_query or "\n" in raw_query)
                                  and folded_contains(_cue_row_text(_seg_text(seg, subtitle=True)), query))):
                continue
            marked = seg.get("marked") is True
            if marked_only and not marked:
                continue
            self.filtered_indices.append(idx)
            # Confidence colour, suspect / timing backgrounds and the script
            # font (see _tags_for). Re-layer the karaoke 'active' tag on top
            # when this row is the currently-playing segment.
            base_tags = self._tags_for(idx)
            if any(tag in base_tags for tag in ("suspect", "ts_warn", "conf_low", "conf_med")):
                self._flagged_indices.append(idx)
            if active_idx is not None and idx == active_idx:
                tags = ("active",) + base_tags
            else:
                tags = base_tags
            self.tree.insert(
                "",
                "end",
                iid=str(idx),
                values=(f"{_STAR} " * marked + _fmt_hms(_seg_float(seg, "start")), rtl_shaping.screen(speaker),
                        row_text),
                tags=tags,
            )
        if "_flag_reason" in self.__dict__:
            self._flag_reason.configure(text="")
            self._show_correct_hint()
            enabled = bool(self._flagged_indices) and not self._reading_enabled.get()
            self._next_flag_btn.state(["!disabled" if enabled else "disabled"])
        self._align_columns()
        self._refresh_caption()
        # As in the ear editor, let a long transcript open before building
        # the hidden report. Mapping its tab or asking for a cue suggestion
        # checks the latest revision through _ensure_quality.
        if (len(self.segments) >= 1000 and "_qc_tree" in self.__dict__
                and not self._qc_tree.winfo_ismapped()):
            self._qc_pending = True
        else:
            self._refresh_quality()
        self._refresh_reading()
        self._cut_rows = set()
        self._cut_visible_rows()

    def _align_columns(self, *, text_only: bool = False) -> None:
        """Tk assigns one anchor per column. Base it on the first displayed content."""
        if not isinstance(self.tree, ttk.Treeview):
            return
        for key in (("text",) if text_only else ("text", "speaker")):
            sample = next((s for i in self.filtered_indices
                           if (s := _seg_text(self.segments[i], key).strip())), "")
            anchor = "e" if begins_rtl(sample) else "w"
            if str(self.tree.column(key, "anchor")) != anchor:
                self.tree.column(key, anchor=anchor)
                if key == "text":
                    self._cut_rows.clear()

    def _cut_visible_rows(self) -> None:
        """Cut the rows on the screen to their column. Measuring a right-to-left one takes about
        6 ms, so the other thousands of a long recording wait until they are scrolled to."""
        if self._reading_enabled.get() or self._closing:
            return
        if self._cell_width and (width := int(self.tree.column("text", "width"))) != self._cell_width:
            self._cell_width = width  # every line cut before was cut for another width
            self._cut_rows = set()
        first, last = self.tree.yview()
        count = len(self.filtered_indices)
        begin = max(0, int(first * count) - 1)
        for idx in self.filtered_indices[begin:min(math.ceil(last * count) + 1, begin + _MOST_ROWS_SHOWN)]:
            if idx in self._cut_rows or idx >= len(self.segments):
                continue
            self._cut_rows.add(idx)
            text = _cue_row_text(_seg_text(self.segments[idx]))
            shown = self._row_for_cell(text)
            if isinstance(self.tree, ttk.Treeview) and self._cell_font and shown:
                # For mixed transcripts fill the unused side of an opposite-direction
                # cell on screen only. Editing, copying and searching use the raw cue.
                right = str(self.tree.column("text", "anchor")) == "e"
                if right != begins_rtl(text):
                    room = self._cell_width - px(12) - self._cell_font.measure(shown)
                    pad = " " * max(0, room // max(1, self._cell_font.measure(" ")))
                    shown = shown + pad if right else pad + shown
            if self.tree.exists(str(idx)) and self.tree.set(str(idx), "text") != shown:
                self.tree.set(str(idx), "text", shown)

    def _row_for_cell(self, row_text: str) -> str:
        """*row_text* for its cell. Tk cuts a cell off at its right end without a sign, and there a
        right-to-left line begins: every line is cut at its own end, with an ellipsis."""
        tree = self.__dict__.get("tree")
        rtl = begins_rtl(row_text)
        if tree is None or not (rtl or isinstance(tree, tk.Misc)):  # no list to measure
            return _in_reading_order(row_text)
        font = self._cell_font  # one for the whole list: a long recording has thousands of rows
        if font is None:
            name = str(ttk.Style(self.tree).lookup("Treeview", "font") or "TkDefaultFont")
            # The font itself: a copy of one in pixels, as the theme's, is rounded to whole points: a
            # pixel smaller here and there, and then lines are cut for more room than there is.
            font = self._cell_font = (
                tkfont.Font(root=self.tree, name=name, exists=True) if name in tkfont.names(self.tree)
                else tkfont.Font(root=self.tree, font=name))
        # Before a hidden list has ever been mapped the stretch column only
        # has its minimum request. Recut for the real width on Configure.
        self._cell_width = (px(300) if isinstance(tree, ttk.Treeview) and tree.winfo_width() <= 1
                            else int(self.tree.column("text", "width")))
        # The room the theme leaves around the text, and a script font that is a little wider.
        room = int(self._cell_width * 0.96) - px(12)
        measure = font.measure
        if rtl and rtl_shaping.applies():  # joined letters are narrower
            def measure(text: str) -> int:
                # Not screen(): that remembers each of the many beginnings tried here.
                return font.measure(rtl_shaping.rows(text)[0].shown)
        cut = clip_to_width(row_text, max(room, px(40)), measure)
        return one_row(_in_reading_order(cut)) if rtl else _in_reading_order(cut)

    def _on_tree_resize(self, _event: "tk.Event[tk.Misc]") -> None:
        if self._reveal_selection:
            self._reveal_selection = False
            # On Windows this event arrives before the list has its new height.
            self.after_idle(self._reveal_selected_row)
        if self._cell_width and self._cells_timer is None:
            self._cells_timer = self.after(150, self._recut_cells)

    def _reveal_selected_row(self) -> None:
        item = self.tree.focus()
        if item and item in self.tree.selection():
            self.tree.see(item)

    def _on_columns_fitted(self, _event: "tk.Event[tk.Misc]") -> None:
        if self._cells_timer is None:
            self._cells_timer = self.after_idle(self._recut_cells)

    def _recut_cells(self) -> None:
        self._cells_timer = None
        if self._closing or int(self.tree.column("text", "width")) == self._cell_width:
            return
        self._cell_font = None
        self._cut_visible_rows()

    def _refilter(self) -> None:
        self._populate_listbox()

    def _refresh_caption(self) -> None:
        """Redraw the caption under the player from the active segment as it is now.

        The caption (``_words_lbl``) is set when a segment becomes the active one, so a Find &
        Replace, Remove fillers or a timestamp edit left the old wording there ("fox" after the
        segment said "cat") until the playhead moved to another segment.
        """
        label = getattr(self, "_words_lbl", None)
        if label is None:
            return  # the list is filled before the player pane exists
        idx = self._active_segment_idx
        if idx is not None and not 0 <= idx < len(self.segments):
            idx = self._active_segment_idx = None
        # The edited words list may differ: let the next playhead tick rebuild the highlight.
        self._active_word_idx = None
        try:
            label.configure(text="" if idx is None else _caption_text(
                label, _seg_text(self.segments[idx], subtitle=True).strip()))
        except tk.TclError:
            pass  # the window is closing

    # -- callbacks -------------------------------------------------------

    def _show_flag_reason(self, item: str) -> None:
        if self._flag_item == item:
            return  # Mouse motion within one row need not rescan its words.
        self._flag_item = item
        text = ""
        if item.isdecimal():
            idx = int(item)
            if 0 <= idx < len(self.segments):
                text = _cue_flags(self.segments, idx).explanation(idx + 1)
        self._flag_reason.configure(text=text)
        self._show_correct_hint()

    def _on_flag_hover(self, event: tk.Event) -> None:
        self._hover_y = event.y
        self._show_flag_reason(self.tree.identify_row(event.y))

    def _on_tree_scroll(self, first: float | str, last: float | str) -> None:
        if self._reading_enabled.get():
            return  # The hidden tree and the reading text share one scrollbar.
        self._reading_scroll.set(float(first), float(last))
        self._cut_visible_rows()
        # Wheel or playback scrolling can move a different cue under a stationary pointer.
        if self._hover_y is not None:
            self._show_flag_reason(self.tree.identify_row(self._hover_y))

    def _on_flag_leave(self, _event: tk.Event | None) -> None:
        self._hover_y = None
        self._show_flag_reason(self.tree.focus())

    def _next_flag(self, _event: tk.Event | None = None) -> str:
        if self._flagged_indices and not self._reading_enabled.get():
            current = int(self.tree.focus() or -1)
            pos = bisect_right(self._flagged_indices, current)
            item = str(self._flagged_indices[pos % len(self._flagged_indices)])
            self.tree.focus(item)
            self.tree.selection_set(item)
            self.tree.see(item)
            self.tree.focus_set()
            self._hover_y = None
            self._show_flag_reason(item)
        return "break"

    def _on_segment_select(self, _event: tk.Event) -> str | None:
        item = self.tree.focus()
        selected = self.tree.selection()
        if len(selected) == 1 and selected[0] != item:
            # Right-click selects a row without updating the tree's keyboard focus.
            item = selected[0]
            self.tree.focus(item)
        self._hover_y = None
        self._show_flag_reason(item)
        self._show_line_text(item)
        if not item:
            return
        try:
            idx = int(item)
        except ValueError:
            return
        if not 0 <= idx < len(self.segments):
            return
        if item == self._reselected:
            return  # the list was only drawn again after an edit: playback stays where it is
        if self._ear and not self._ear.follow(idx):
            return "break"
        self._reselected = None
        seg = self.segments[idx]
        start = _cue_seek_seconds(seg)
        if start is not None:
            self._seek_to(start)
        self._set_active_segment(idx)

    def _listen_to_row(self, event: tk.Event) -> None:
        if not self._sound or int(event.state) & 0x5 or self.tree.identify_region(event.x, event.y) != "cell":
            return
        item = self.tree.identify_row(event.y)
        if item and self.tree.selection() == (item,):
            if self._ear and not self._ear.follow(int(item)):
                return
            start = _cue_seek_seconds(self.segments[int(item)])
            if start is not None:
                self._seek_to(start)

    def _on_segment_double_click(self, _event: tk.Event) -> None:
        # Same as single-select but also start playback if paused.
        if self._on_segment_select(_event) == "break" or self._vlc_bind_pending:
            return
        if self.vlc_player is not None and not self.vlc_player.is_playing():
            play_transcript_audio(self)
            self.play_btn.configure(text=readable_symbols(self, _("⏸ Pause")))

    def _selected_lines(self) -> list[int]:
        if self._reading_enabled.get():
            return []
        return [idx for item in self.tree.selection() if (idx := int(item)) < len(self.segments)]

    def _add_line_commands(self, menu: tk.Menu, lines: list[int]) -> None:
        """The commands for the selected *lines*; most of them need exactly one."""
        revision = self.segments

        def on_line(action: Callable[[int], None]) -> None:
            # On X11 the posted menu can outlive the revision it was built for.
            if self.segments is revision:
                action(idx)

        cues = [self.segments[line] for line in lines]
        idx = lines[0] if len(lines) == 1 else -1
        seg = self.segments[idx] if idx >= 0 else {}
        state: Literal["normal", "disabled"] = "normal" if idx >= 0 else "disabled"
        speaker = _seg_text(seg, "speaker").strip()
        # A separate speaker on each word would disagree with a cue-only correction.
        word_labels = any(isinstance(word, dict) and word.get("speaker") not in (None, "")
                          for word in _seg_words(seg))
        menu.add_command(
            label=_("Change speaker on this line…"),
            state="normal" if speaker and not word_labels else "disabled",
            command=lambda revision=self.segments: self._change_line_speaker(revision, idx, seg, speaker),
        )
        if speaker:
            turn = self._speaker_turn(idx, speaker)
            if turn:
                menu.add_command(
                    label=ngettext("Change speaker on {n} consecutive line", "Change speaker on {n} consecutive lines", len(turn)),
                    command=lambda revision=self.segments: self._change_turn(revision, idx, turn, speaker),
                )
            menu.add_command(
                label=_("Rename '{speaker}' (everywhere)...", speaker=speaker),
                command=lambda s=speaker: self._rename_speaker(s),
            )
        if not distribution.is_store_build():
            def review() -> None:
                if self.segments is revision:
                    from app.dialogs.viewer_voices import Review
                    Review(self)
            menu.add_command(label=_("Suggest names"), command=review)
        if idx >= 0 and self._word_preview():
            menu.add_command(label=_("Repair word timing…"), command=lambda: self._repair_word_timing(seg))
        menu.add_command(label=_("Edit text…"), command=lambda: on_line(self._edit_cue_text),
                         state=state)
        menu.add_command(label=_("Correct by ear"), command=self._correct_by_ear,
                         state="normal" if self.media_path and self.filtered_indices else "disabled")
        line_break = self._qc_suggestion_for_cue(idx)
        if line_break is not None:
            menu.add_command(
                label=_("Apply line break…"),
                command=lambda: self._confirm_apply_line_break(idx, seg, line_break),
            )
        menu.add_command(label=_("Edit timestamp..."), state=state,
                         command=lambda: on_line(self._open_edit_timestamp))
        menu.add_command(label=_("Split subtitle…"), command=lambda: on_line(self._open_split_cue), state=state)
        if idx >= 0:
            timed_words.add_moves(self, menu, idx)
        elif 2 <= len(lines) <= 100 and max(lines) - min(lines) + 1 == len(lines) and timed_words.can_regroup(cues):
            menu.add_command(label=_("Regroup selected lines…"), command=lambda revision=self.segments:
                             timed_words.preview(self, revision, sorted(lines), _language_code(self.language)))
        menu.add_command(label=_("Join with next"), command=lambda: on_line(self._join_next),
                         state="normal" if idx >= 0 and self._can_join_next(idx) else "disabled")
        menu.add_command(
            label=_("Copy text"), state="normal" if lines else "disabled",
            command=lambda: self._copy_to_clipboard(
                "\n".join(_seg_text(cue).strip() for cue in cues)),
        )
        menu.add_command(label=_("Mark or unmark"), accelerator="M", command=lambda: self._toggle_mark(lines, cues),
                         state="normal" if lines else "disabled")
        part = self._clip_part(lines)
        menu.add_command(
            label=_("Save as clip…"),
            state="normal" if part is not None and self._clip_cancel is None else "disabled",
            command=lambda: part and self._save_clip(*part),
        )
        from app.dialogs import viewer_reread
        menu.add_command(
            label=_("Transcribe this part again…"),
            state="normal" if lines and self.media_path else "disabled",
            command=lambda revision=self.segments: viewer_reread.show(self, revision, lines),
        )
        from app.dialogs import viewer_speakers
        viewer_speakers.add_commands(self, menu)

    def _on_mark_key(self, event: tk.Event) -> str | None:
        # On Windows the key code finds the M key in every keyboard language.
        if event.keysym.lower() != "m" and not (sys.platform == "win32" and event.keycode == 77):
            return None
        # Ctrl, and Alt or Command. The bit of Mod1 is Num Lock on Windows.
        held = {"win32": 0x20004, "darwin": 0x1C}.get(sys.platform, 0x0C)
        if int(event.state) & held:
            return None
        playing = self.vlc_player is not None and self.vlc_player.is_playing()
        idx = self._active_segment_idx
        self._toggle_mark([idx] if playing and idx is not None else self._selected_lines())
        return "break"

    def _toggle_mark(self, lines: list[int], cues: list[dict[str, Any]] | None = None) -> None:
        """Mark the lines; when all of them are marked, take the marks away.

        A menu passes the *cues* it was opened for: other lines at these places stay as they are.
        """
        if not lines or (cues is not None and [self.segments[i] for i in lines if i < len(self.segments)] != cues):
            return
        selected = self.tree.selection()
        marked = not all(self.segments[idx].get("marked") is True for idx in lines)
        self._apply_edit(segment_ops.mark(self.segments, lines, marked), _("Mark or unmark"))
        self.tree.selection_set([item for item in selected if self.tree.exists(item)])

    def _clip_part(self, lines: list[int]) -> tuple[float, float] | None:
        """From the start of the first of *lines* to the end of the last, or None.

        None too when a line between them is not selected: its words would be in the clip."""
        if lines and max(lines) - min(lines) >= len(set(lines)):
            return None
        cues = [self.segments[line] for line in lines]
        starts = [start for cue in cues if (start := _cue_seek_seconds(cue)) is not None]
        ends = [end for cue in cues if math.isfinite(end := _seg_float(cue, "end", math.nan))]
        if not self.media_path or not starts or not ends or max(ends) <= min(starts):
            return None
        return min(starts), max(ends)

    def _save_clip(self, start: float, end: float) -> None:
        source = self.media_path
        if not source or self._clip_cancel is not None:
            return
        cancel = self._clip_cancel = threading.Event()
        recording = getattr(self, "_export_source", None)
        errors: list[OSError] = []
        formats: list[str] = []
        percent = [0.0]

        def probe() -> None:  # reads the whole of most videos
            try:
                share_page.verify_source(recording, source)
            except OSError as exc:
                errors.append(exc)
                return
            try:
                formats.extend(clip_export.formats_for(
                    source, cancel_check=lambda: cancel.is_set() or self._closing,
                    progress_cb=lambda value: percent.__setitem__(0, value)))
            except clip_export.ClipCancelled:
                pass

        self._show_clip_progress(cancel, percent)
        self._run_file_job(probe, "viewer-clip-probe",
                           lambda: self._clip_done(errors[0]) if errors else
                           self._choose_clip_file(source, start, end, formats or ["mp3"], recording))

    def _show_clip_progress(self, cancel: threading.Event, percent: list[float]) -> None:
        """Keep the row with the bar and the Cancel button up to date while *cancel* is in use."""
        def show() -> None:
            if not self._closing and self._clip_cancel is cancel:
                self._clip_progress.configure(value=percent[0])
                self.after(200, show)

        self._clip_row.grid()
        show()

    def _choose_clip_file(self, source: str, start: float, end: float, formats: list[str],
                          recording: Any = None) -> None:
        if self._closing:
            return
        self._clip_row.grid_remove()
        if self._clip_cancel is not None and self._clip_cancel.is_set():
            self._clip_cancel = None
            return
        chosen = tk.StringVar(self)
        times = f"{_fmt_hms(start)}-{_fmt_hms(end)}".replace(":", ".")
        path = filedialog.asksaveasfilename(
            parent=self, title=_("Save as clip…"), initialdir=os.path.dirname(self.json_path),
            initialfile=core_paths.save_suggestion(os.path.splitext(os.path.basename(self.json_path))[0],
                                                   f" {times}"),
            filetypes=[(fmt.upper(), f"*.{fmt}") for fmt in formats], typevariable=chosen,
            confirmoverwrite=False,
        )
        if not path:
            self._clip_cancel = None
            return
        if os.path.splitext(path)[1].lower().lstrip(".") not in formats:
            kind = chosen.get().lower()
            path += f".{kind if kind in formats else formats[0]}"
        cancel = self._clip_cancel = threading.Event()
        percent = [0.0]
        outcome: list[str | Exception] = []

        def work() -> None:
            try:
                outcome.append(clip_export.export_clip(
                    source, path, start, end, audio_track=self._chosen_audio_track(),
                    verify_source=lambda: share_page.verify_source(recording, source),
                    progress_cb=lambda value: percent.__setitem__(0, value), cancel_check=cancel.is_set))
            except Exception as exc:  # noqa: BLE001 - shown to the user below
                outcome.append(exc)

        self._show_clip_progress(cancel, percent)
        self._run_file_job(work, "viewer-clip", lambda: self._clip_done(outcome[0]), path)

    def _cancel_clip(self) -> None:
        if self._clip_cancel is not None:
            self._clip_cancel.set()

    def _clip_done(self, result: str | Exception) -> None:
        self._clip_cancel = None
        window = self.master if self._closing else self
        if not self._closing:
            self._clip_row.grid_remove()
        if isinstance(result, clip_export.ClipCancelled):
            return
        if isinstance(result, Exception):
            logger.warning("Saving a clip failed: %s", type(result).__name__)
            show_error(window, _("Export failed"), _("Could not save the file"), detail=str(result))
        else:
            notify(window, _("Saved {name}", name=os.path.basename(result)), "success")

    def _on_segment_right_click(self, event: tk.Event) -> None:
        """Post the cue editing menu for the row under the pointer."""
        item = self.tree.identify_row(event.y)
        if not item:
            return
        try:
            idx = int(item)
        except ValueError:
            return
        # Several selected lines stay selected; another row becomes the selection.
        if item not in self.tree.selection():
            if (ear := self.__dict__.get("_ear")) and not ear.follow(idx):
                return
            self.tree.selection_set(item)
        lines = [line for row in self.tree.selection() if (line := int(row)) < len(self.segments)]
        menu = self._row_menu
        if menu is None:
            menu = self._row_menu = tk.Menu(self, tearoff=0)
        else:
            menu.delete(0, "end")
        self._add_line_commands(menu, lines or [idx])
        # X11 returns while the menu is still posted. Tk keeps the grab
        # until dismissal, and the same widget can serve the next row.
        menu.tk_popup(event.x_root, event.y_root)

    def _open_json_folder(self) -> None:
        folder = os.path.dirname(self.json_path) or "."
        try:
            if is_darwin():
                # Reveal in Finder: the JSON is selected inside its folder.
                open_folder(folder, parent=self, select=self.json_path)
            else:
                _os_open(folder, self)
        except Exception as e:  # noqa: BLE001
            show_error(
                self, _("Open failed"),
                _("Could not open the transcript's folder."), detail=str(e),
            )

    def _save_shareable_page(self) -> None:
        """Export what the list shows now (unsaved edits included) as a web page."""
        recording = getattr(self, "_export_source", None)
        original = getattr(self, "_comparison_media_path", None)
        share_page.save_shareable_page(
            self,
            segments=self.segments,
            media_path=self.media_path,
            json_path=self.json_path,
            **({"original_media": original} if original and original != self.media_path else {}),
            **({"recording": recording} if recording else {}),
            chapters=getattr(self, "chapters", None),
            language=_language_code(self.language) or None,
        )

    def _open_in_subtitle_edit(self) -> None:
        """Open the subtitle file next to this JSON in Subtitle Edit.

        Subtitle Edit reads the file on disk, so unsaved edits are offered a
        save first (Save also rewrites the subtitle files). A transcript with
        no subtitle file yet gets an SRT written from the saved JSON.
        """
        if self._dirty:
            answer = messagebox.askyesnocancel(
                _("Unsaved edits"),
                _("Subtitle Edit opens the saved subtitle file. Save your edits "
                  "first so it shows them?\n\nYes: save, then open.\n"
                  "No: open the last saved version."),
                parent=self,
            )
            if answer is None:
                return
            if answer:
                self._save_changes()
                if self._dirty:
                    return
        self._open_saved_subtitles(time.monotonic() + 60)

    def _open_saved_subtitles(self, deadline: float) -> None:
        if self.__dict__.get("_closing"):
            return
        # A second Save may still be waiting for the first Word rebuild.
        # Keep processing UI events while waiting for the newest subtitles.
        published = self._saved_exports
        possible = (subtitle_edit.sibling_subtitle_candidates(self.json_path)
                    if self._output_paths is None else self._output_paths)
        saves = [_SUBTITLE_SAVES[os.path.abspath(p)] for p in possible
                 if os.path.abspath(p) in _SUBTITLE_SAVES]
        if any(not save.ready.wait(0.05) for save in saves):
            if time.monotonic() >= deadline:
                notify(self, _("Some files were not updated"), "warning")
                return
            if self.after(100, self._open_saved_subtitles, deadline) is not None:
                return
        if published is not None and not self._wait_for_subtitle_files():
            notify(self, _("Some files were not updated"), "warning")
            return
        candidates = [p for p in possible if subtitle_edit.pick_subtitle_file([p])
                      if os.path.isfile(p)]
        subtitle_path = subtitle_edit.pick_subtitle_file(candidates)
        if ((subtitle_path is not None or self._dirty or published is not None)
                and self._disk_stamp is not None and self._disk_stamp != _file_stamp(self.json_path)):
            notify(self, _("Transcript changed on disk"), "warning")
            return
        config = self._app_config()
        if saves and published is None and subtitle_path:
            open_result_subtitle(self, config, candidates)
            return
        if subtitle_path is None and subtitle_edit.find_subtitle_edit(
            str(config.get(subtitle_edit.CONFIG_KEY) or "")
        ) is not None:
            subtitle_path = self._export_srt_for_subtitle_edit(
                allow_latest_disk=not self._dirty and published is None,
            )
            if subtitle_path is None:
                return
            candidates = [subtitle_path]
        if published is not None and subtitle_path:
            current = next((p for p in candidates if p in published and _file_stamp(p) == published[p]), None)
            if current is not None:
                subtitle_path = current
            elif not messagebox.askyesno(
                _("Open in Subtitle Edit"),
                _("Some files were not updated") + "\n\n" + os.path.basename(subtitle_path)
                + "\n" + _("Open in Subtitle Edit") + "?",
                parent=self, default="no",
            ):
                return
        subtitle_edit_ui.open_in_subtitle_edit(self, config, subtitle_path)

    def _segments_on_disk(self) -> tuple[list[dict[str, Any]], viewer_exports.FileStamp] | None:
        """Read the latest saved JSON and its verified stamp from disk."""
        try:
            with open(self.json_path, "rb") as f:
                raw = f.read()
                stamp = viewer_exports.stamp_for_bytes(os.fstat(f.fileno()), raw)
            return viewer_exports.segments_from_json(raw.decode("utf-8-sig")), stamp
        except (OSError, ValueError, RecursionError) as exc:
            show_error(self, _("Export failed"), _("Could not write a subtitle file for Subtitle Edit."),
                       detail=str(exc))
            return None

    def _export_srt_for_subtitle_edit(self, *, allow_latest_disk: bool = False) -> str | None:
        """Write ``<json name>.srt`` from the saved transcript; its path, or None."""
        loaded_from_disk = "_disk_stamp" in self.__dict__
        source_stamp: viewer_exports.FileStamp | None = self._disk_stamp
        if loaded_from_disk:
            segments: list[dict[str, Any]] = list(getattr(self, "_saved_segments", ()))
        else:
            segments = self.segments
        if (loaded_from_disk and source_stamp is not None and allow_latest_disk
                and _file_stamp(self.json_path) != source_stamp):
            latest = self._segments_on_disk()
            if latest is None:
                return None
            segments, source_stamp = latest
        if not segments:
            show_error(self, _("Export failed"), _("This transcript has no segments to work with."))
            return None
        if loaded_from_disk and source_stamp is None:
            show_error(
                self, _("Export failed"),
                _("Could not write a subtitle file for Subtitle Edit."),
                detail=_("Transcript changed on disk"),
            )
            return None
        path = os.path.splitext(self.json_path)[0] + ".srt"
        try:
            text = _render_sibling("srt", segments)
            written_stamp = _write_text_atomically(
                path, text, create_only=True,
                source=(self.json_path, source_stamp) if source_stamp is not None else None,
            )
        except viewer_exports.ChangedWhileBuilding:
            show_error(
                self, _("Export failed"),
                _("Could not write a subtitle file for Subtitle Edit."),
                detail=_("Transcript changed on disk"),
            )
            return None
        except Exception as e:  # noqa: BLE001
            show_error(
                self, _("Export failed"),
                _("Could not write a subtitle file for Subtitle Edit."), detail=str(e),
            )
            return None
        # Adopt into this viewer's synced siblings only when it still matches this viewer's revision.
        self._wait_for_subtitle_files()  # the open-time scan must not overwrite this entry
        matches_viewer = (not loaded_from_disk) or (
            source_stamp == self._disk_stamp and _file_stamp(self.json_path) == self._disk_stamp
        )
        if matches_viewer:
            self._synced_siblings[path] = written_stamp
            if self._saved_exports is not None:
                self._saved_exports[path] = written_stamp
            self._sibling_plan[path] = ("srt", "")
            self._remember_output(path)
            self._sibling_unchecked.discard(path)
        notify(self, _("Wrote {name} for Subtitle Edit.", name=os.path.basename(path)), "info")
        return path

    def _open_in_system_player(self) -> None:
        if not self.media_path:
            notify(self, _("No media file was found alongside the transcript JSON."), "warning")
            return
        open_file(
            self.media_path, parent=self,
            error_text=_("Could not open the media file in your system player."),
        )

    # -- edit operations -------------------------------------------------

    def _apply_edit(self, segments: list[dict[str, Any]], label: str) -> bool:
        """Return whether the requested revision was accepted, including an unchanged one."""
        # Replace changed cues before committing. Unchanged records, including
        # nested word lists, are shared with earlier revisions.
        if len(segments) == len(self.segments) and all(
            old is new or old == new for old, new in zip(self.segments, segments)
        ):
            return True
        ear = self.__dict__.get("_ear")
        # Tk runs background completion callbacks while a modal editor holds a row index.
        if self.__dict__.get("_choosing_cue_edit") and not (ear and ear.committing):
            notify(self, _("Finish or cancel the open cue edit first."), "warning")
            return False
        anchor = None
        if ear and not ear.committing and ear.has_changes():
            anchor = next((i for i, cue in enumerate(segments) if cue is ear.anchor), None)
            if anchor is None:
                self._keep_open_for_cue_draft()
                return False
        history = self.__dict__.get("_edit_history")
        if history is None:
            # Budget revision lists, changed rows and text, sharing untouched cues.
            history = self._edit_history = segment_ops.History(
                self.segments, capacity=1024, max_bytes=_UNDO_BUDGET,
                copy_state=lambda state: state,
            )
            if not self._dirty:
                self._saved_segments = self.segments
        segment_ops.discard_stale_split_edges(segments)
        if anchor is not None and ear is not None:
            # Only this cleanup may copy an untouched draft line to drop obsolete join metadata.
            ear.anchor = segments[anchor]
        history.push(segments, label)
        self._show_edit_revision(segments)
        return True

    def _show_edit_revision(self, segments: list[dict[str, Any]]) -> None:
        if strip := self.__dict__.get("_fix_strip"):
            strip.dismiss()
        focused = ""
        if len(segments) != len(self.segments):
            self._active_segment_idx = None
            if self._find_dialog is not None:
                self._find_dialog._forget_match()
        elif "_flag_reason" in self.__dict__:
            focused = self.tree.focus()
        ear = self.__dict__.get("_ear")
        one = (ear is not None and ear.committing and not self._reading_enabled.get()
               and not self.search_var.get() and self.tree.exists(str(ear.index)))
        self.segments = segments
        if not one:
            self._show_speaker_column()
        self._dirty = segments is not self.__dict__.get("_saved_segments")
        self._mark_unsaved()
        if one and ear is not None:
            ear.refresh_row()
        else:
            self._populate_listbox()
        if focused and self.tree.exists(focused):
            self.tree.focus(focused)
            self.tree.selection_set(focused)
            self._reselected = focused
            self._show_flag_reason(focused)
        if ear is not None:
            ear.changed()

    def _mark_unsaved(self) -> None:
        """A star before the window title while there are edits to save."""
        if "_title" in self.__dict__:
            self.title(f"* {self._title}" if self._dirty else self._title)

    def _refresh_history_menu(self) -> None:
        history = self.__dict__.get("_edit_history")
        undo = history.undo_label if history else None
        redo = history.redo_label if history else None
        self._edit_menu.entryconfigure(
            0, label=_("Undo {action}", action=undo) if undo else _("Undo"),
            state="normal" if undo else "disabled",
        )
        self._edit_menu.entryconfigure(
            1, label=_("Redo {action}", action=redo) if redo else _("Redo"),
            state="normal" if redo else "disabled",
        )
        self._edit_menu.delete(5, "end")  # what follows the separator is about the selected line
        self._add_line_commands(self._edit_menu, self._selected_lines())

    def _history_shortcut(self, action: Callable[[], None]) -> str | None:
        try:
            focused = self.focus_get()
        except KeyError:  # a dialog of Tk itself has the keyboard
            return None
        if isinstance(focused, (tk.Entry, ttk.Entry, tk.Spinbox)):
            return None
        if isinstance(focused, tk.Text) and focused.cget("state") != "disabled":
            return None
        action()
        return "break"

    def _restore_edit(self, redo: bool) -> None:
        history = self.__dict__.get("_edit_history")
        if history is None or not (history.can_redo if redo else history.can_undo):
            return
        if (ear := self.__dict__.get("_ear")) and ear.has_changes():
            self._keep_open_for_cue_draft()
            return
        if self._find_dialog is not None:
            self._find_dialog._forget_match()
        self._show_edit_revision(history.redo() if redo else history.undo())

    def _undo_edit(self) -> None:
        self._restore_edit(redo=False)

    def _redo_edit(self) -> None:
        self._restore_edit(redo=True)

    def _apply_cue_text(self, index: int, text: str, label: str, *, manual: bool = True) -> bool:
        if text == _seg_text(self.segments[index], subtitle=True):
            return True
        segments = self.segments.copy()
        segments[index] = segments[index].copy()
        if manual and (words := segment_ops.corrected_words(segments[index], text)):
            segments[index]["words"] = words
        _set_segment_text(segments[index], text, keep_wrap=True)
        return self._apply_edit(segments, label)

    def _commit_cue_text(self, index: int, text: str) -> bool:
        old = _seg_text(self.segments[index], subtitle=True)
        if old == text:
            return True
        before = self.segments
        self._apply_cue_text(index, text, _("Edit text"))
        if self.segments is before:
            return False
        if strip := self.__dict__.get("_fix_strip"):
            strip.offer(index, old, text)
        return True

    def _edit_cue_text(self, index: int) -> None:
        self._choosing_cue_edit = True
        try:
            if (ear := self._ear) and ear.index == index and not ear.leave():
                return
            dialog = EditCueDialog(self, _seg_text(self.segments[index], subtitle=True))
        finally:
            self._choosing_cue_edit = False
        if dialog.result is not None:
            self._commit_cue_text(index, dialog.result)

    def _open_split_cue(self, index: int) -> None:
        self._choosing_cue_edit = True
        try:
            dialog = SplitCueDialog(self, self.segments[index])
        finally:
            self._choosing_cue_edit = False
        if dialog.result is not None:
            self._split_at_caret(index, *dialog.result)

    def _split_at_caret(self, index: int, offset: int, translation_offset: int | None = None) -> None:
        try:
            pieces = segment_ops.split_viewer_cue(self.segments[index], offset, translation_offset)
        except segment_ops.SegmentOpError:
            notify(self, _("Choose a valid boundary in each text."), "warning")
            return
        self._apply_edit([*self.segments[:index], *pieces, *self.segments[index + 1:]],
                         _("Split subtitle"))

    def _can_join_next(self, index: int) -> bool:
        visible = self.__dict__.get("filtered_indices")
        return (0 <= index < len(self.segments) - 1
                and (visible is None or (index in visible and index + 1 in visible)))

    def _join_next(self, index: int) -> None:
        if not TranscriptViewer._can_join_next(self, index):
            return
        try:
            joined = segment_ops.join_viewer_cues(self.segments[index], self.segments[index + 1])
        except segment_ops.SegmentOpError:
            notify(self, _("These cues have incompatible timing or metadata."), "warning")
            return
        self._apply_edit([*self.segments[:index], joined, *self.segments[index + 2:]],
                         _("Join cues"))

    def _review_private(self) -> None:
        from app.dialogs.private_review import PrivateReview

        path, stamp, cues = self.json_path, self._disk_stamp, self.segments
        if not stamp or not cues:
            notify(self, _("Save the transcript first."), "warning")
            return

        def snapshot() -> str:
            return "\n".join(_seg_text(cue, subtitle=True) for cue in cues)

        text = snapshot()

        def current() -> bool:
            return (self.json_path == path and self._disk_stamp == stamp
                    and self.segments is cues and snapshot() == text)

        PrivateReview(self, text, (path, stamp), current)

    def _open_find_replace(self) -> None:
        if self._find_dialog is not None:
            try:
                if self._find_dialog.winfo_exists():
                    self._find_dialog.show()
                    return
            except Exception:  # noqa: BLE001
                pass
        self._find_dialog = FindReplaceDialog(self)
        self._find_dialog.show()

    def _speaker_turn(self, idx: int, speaker: str) -> list[dict[str, Any]]:
        stop = idx
        while stop < len(self.segments) and _seg_text(self.segments[stop], "speaker").strip() == speaker:
            stop += 1
        if stop - idx < 2 or not set(self.filtered_indices).issuperset(range(idx, stop)):
            return []
        return self.segments[idx:stop]

    def _change_turn(
        self, revision: list[dict[str, Any]], idx: int, turn: list[dict[str, Any]], current: str,
    ) -> None:
        def valid() -> bool:
            if self.segments is not revision:
                return False
            live = self._speaker_turn(idx, current)
            return len(live) == len(turn) and all(a is b for a, b in zip(live, turn))

        if not valid():
            return
        title = ngettext("Change speaker on {n} consecutive line", "Change speaker on {n} consecutive lines", len(turn))
        new = ask_text(self, title, _("New speaker name"), initial=current)
        if not new or new.splitlines() != [new] or not new.strip() or new.strip() == current or not valid():
            return
        segments = revision.copy()
        for i, cue in enumerate(turn, idx):
            changed = _with_speaker(cue, current, new.strip())
            if changed is None:
                notify(self, _("The words and the line have different speakers. Nothing was renamed."),
                       "warning")
                return
            segments[i] = changed
        self._apply_edit(segments, title)

    def _change_line_speaker(
        self, revision: list[dict[str, Any]], idx: int, cue: dict[str, Any], current: str,
    ) -> None:
        def still_current() -> bool:
            return (self.segments is revision and 0 <= idx < len(revision)
                    and revision[idx] is cue and _seg_text(cue, "speaker").strip() == current)

        if not still_current():
            return
        title = _("Change speaker on this line")
        new = ask_text(self, title, pgettext("column", "Speaker"), initial=current)
        if not new or new.splitlines() != [new] or not still_current():
            return
        new = new.strip()
        if not new or new == current:
            return
        changed = _with_speaker(cue, current, new)
        if changed is None:
            notify(self, _("The words and the line have different speakers. Nothing was renamed."),
                   "warning")
            return
        segments = revision.copy()
        segments[idx] = changed
        self._apply_edit(segments, title)

    def _rename_speaker(self, current: str) -> None:
        new = ask_text(
            self, _("Rename speaker"), _("Rename every '{speaker}' to:", speaker=current), initial=current,
        )
        # Guard against the user pressing OK with empty / whitespace-
        # only input — that would erase every matching speaker label.
        if new is None:
            return
        new_clean = new.strip()
        if not new_clean or new_clean == current:
            return
        if any(_seg_text(seg, "speaker").strip() == new_clean for seg in self.segments):
            if not messagebox.askyesno(
                _("Rename speaker"), _("Rename every '{speaker}' to:", speaker=current)
                + f" {new_clean}\n\n{current} + {new_clean} → {new_clean}?",
                parent=self, default="no",
            ):
                return
        self._apply_speaker_names({i: new_clean for i, seg in enumerate(self.segments)
                                   if _seg_text(seg, "speaker").strip() == current})

    def _apply_speaker_names(self, names: dict[int, str], *, preserve_foreign: bool = False) -> bool:
        segments = self.segments.copy()
        for index, name in names.items():
            seg = segments[index]
            changed = _with_speaker(seg, _seg_text(seg, "speaker").strip(), name,
                                    preserve_foreign=preserve_foreign)
            if changed is None:
                notify(self, _("The words and the line have different speakers. Nothing was renamed."),
                       "warning")
                return False
            segments[index] = changed
        renamed = len(names)
        if renamed and self._apply_edit(segments, _("Rename speaker")):
            notify(
                self,
                ngettext("Renamed {n} segment(s). Use Save changes ({shortcut}) to write.",
                         "Renamed {n} segment(s). Use Save changes ({shortcut}) to write.",
                         renamed, shortcut=shortcuts.accel_text('s')),
                "success",
            )
            return True
        return False

    def _open_edit_timestamp(self, idx: int) -> None:
        if idx < 0 or idx >= len(self.segments):
            return
        EditTimestampDialog(self, idx)

    def _remove_fillers(self) -> None:
        words = _filler_words_for(self.language)
        if not words:
            notify(
                self,
                _("Remove fillers needs the transcript's language, and it is unknown here.")
                if not _language_code(self.language) else
                _("There is no filler list for the language '{language}', "
                  "so nothing was removed.", language=self.language),
                "warning",
            )
            return
        if not messagebox.askyesno(
            _("Remove fillers"),
            _("Remove these filler words from every segment?\n\n{words}", words=", ".join(words)),
            parent=self,
        ):
            return
        pattern = _filler_regex(words)
        language = _language_code(self.language)
        changed = 0
        segments = self.segments.copy()
        for index, seg in enumerate(self.segments):
            # The confirmation covers only this language's filler list.
            cue_language = _language_code(seg.get("language"))
            if cue_language and cue_language != language:
                continue
            original = _seg_text(seg)
            cleaned = _strip_fillers(original, pattern)
            if cleaned != original.strip():
                segments[index] = seg.copy()
                _set_segment_text(segments[index], cleaned)
                changed += 1
        if changed and not self._apply_edit(segments, _("Remove fillers")):
            return
        notify(
            self,
            ngettext("Fillers removed: updated {n} segment(s). Use Save changes ({shortcut}) to write.",
                     "Fillers removed: updated {n} segment(s). Use Save changes ({shortcut}) to write.",
                     changed, shortcut=shortcuts.accel_text('s')),
            "success" if changed else "info",
        )

    def _save_changes(self) -> None:
        if (pictures := self.__dict__.get("_pictures")) is not None:
            pictures.save()
            return
        if (ear := self.__dict__.get("_ear")) and ear.has_changes():
            self._keep_open_for_cue_draft()
            return
        # A subtitle opened from the library has no JSON yet: its first Save must write one.
        unsaved_import = getattr(self, "_defer_media", False) and self._disk_stamp is None and self.segments
        if not self._dirty and not unsaved_import:
            return
        # Both questions pump Tk. An edit can replace the entire revision
        # while either one is open. Do not let its answer approve new text.
        revision = self.segments
        approved_paths = None
        if self._confirm_legacy_exports and self._output_paths is None:
            # Identical text or timing alone does not prove run membership.
            # Freeze the approved candidate set before the JSON is written.
            candidates = {path for path, _formats in viewer_exports.sibling_files(self.json_path)}
            candidates.update(self._sibling_plan.copy())
            candidates.update(self._sibling_unchecked.copy())
            title = _("Save changes  ({shortcut})", shortcut=shortcuts.accel_text("s"))
            if candidates and not messagebox.askyesno(
                _("Save changes  ({shortcut})", shortcut=shortcuts.accel_text("s")),
                title + "?\n\n" + "\n".join(sorted(candidates)), parent=self, default="no",
            ):
                candidates.clear()
            if self.segments is not revision:
                return
            approved_paths = (self.json_path, *sorted(candidates))
        disk_stamp = _file_stamp(self.json_path)
        if disk_stamp != self._disk_stamp:
            if not messagebox.askyesno(
                _("Transcript changed on disk"),
                _("{name} was changed or removed by "
                  "something else after it was opened here.\n\n"
                  "Overwrite it with the version in this window?",
                  name=os.path.basename(self.json_path)),
                parent=self,
                default="no",
            ):
                return
            if self.segments is not revision:
                return
        if approved_paths is not None:
            self._output_paths = approved_paths
        try:
            from core.writers import json_writer
            payload_s = json_writer.write(
                self.segments, audio_path=self.media_path or "", preserve_metadata=True,
            )
            non_cues = getattr(self, "_non_cues", None)
            if non_cues:
                cues = json.loads(payload_s)
                restored = []
                pos = 0
                for slot, item in non_cues.items():
                    count = max(0, slot - len(restored))
                    restored.extend(cues[pos:pos + count])
                    pos += count
                    restored.append(item)
                restored.extend(cues[pos:])
                payload_s = json.dumps(restored, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
            written_stamp = _write_text_atomically(
                self.json_path, payload_s, expect_stamp=disk_stamp, check_missing=True,
            )
        except Exception as e:  # noqa: BLE001
            show_error(
                self, _("Save failed"),
                _("Could not write your changes to the transcript file."),
                detail=str(e),
            )
            return
        self._dirty = False
        self._mark_unsaved()
        self._saved_segments = self.segments
        self._disk_stamp = written_stamp
        # A subtitle opened from the library had no file to watch until this Save.
        if (watch := self.__dict__.get("_recovery")) or getattr(self, "_defer_media", False):
            self._opened_bytes = payload_s.encode("utf-8")
            if watch:
                watch.close()
            self._recovery = viewer_recovery.Watch(self)
        if old_text := viewer_exports.not_rebuilt_notice(self.json_path):
            notify(self, old_text, "warning")  # first: the result below then stays on screen
        notify(
            self,
            ngettext("Saved {n} segment(s) → {name}", "Saved {n} segment(s) → {name}",
                     len(self.segments), name=os.path.basename(self.json_path)),
            "success",
        )
        # The JSON is on disk: only now the other exports follow, off the UI thread.
        self._queue_exports(payload_s)

    def _queue_exports(self, saved_json_text: str) -> None:
        """Rebuild the exports next to the JSON from the text just saved, in a worker.

        A newer Save replaces one still waiting (only the last text matters); the worker
        reports when it is done (``_poll_exports``) and the window shows a busy cursor.
        """
        global _EXPORT_REVISION
        output_paths = getattr(self, "_output_paths", None)
        if (not output_paths and not viewer_exports.exports_exist(self.json_path)
                and not self.__dict__.get("_export_running")
                and not self.__dict__.get("_sibling_plan") and not self.__dict__.get("_sibling_unchecked")
                and ("_scan_done" not in self.__dict__ or self._scan_done.is_set())):
            self._saved_exports = {}
            return
        self._start_scan()
        names = [p for p, _f in viewer_exports.export_files(self.json_path, output_paths)]
        if output_paths is None:
            names.extend(self._sibling_plan.copy())
            names.extend(self._sibling_unchecked.copy())
        with self._export_lock:
            # Registered and listed before the thread exists: an exit that gives up early
            # can still name every file that was waiting.
            if self not in _EXPORTING:
                _EXPORTING.append(self)
            # The running pass holds its set's bound discard callback. Give
            # a newer revision its own set so old progress cannot consume it.
            self._export_remaining = set(names)
            self._saved_exports = {}
            self._export_pending = saved_json_text
            _EXPORT_REVISION += 1
            # Pin the revision here. A second Save can change _disk_stamp
            # before the worker even starts processing the first payload.
            self._export_pending_stamp = getattr(self, "_disk_stamp", None)
            self._export_fast_done.clear()
            save = _SubtitleSave(self._export_fast_done, self._saved_exports, self.json_path,
                                 getattr(self, "_disk_stamp", None))
            for path in self._export_remaining:
                if subtitle_edit.pick_subtitle_file([path]):
                    _SUBTITLE_SAVES[os.path.abspath(path)] = save
            start = not self._export_running
            if start:
                self._export_running = True
                self._export_idle.clear()
        if start:
            _start_export_thread(self._export_worker, "viewer-export-update")
        self._set_busy(True)
        self._schedule_export_poll()

    def _export_worker(self) -> None:
        """Worker thread: rebuild for each queued Save in turn (no widget access here)."""
        finished = False
        try:
            finished = self._export_loop()
        finally:
            if not finished:
                # The loop died (a bug inside its own error handling): never leave the
                # exit waiting for a worker that is gone.
                logger.error("The export worker of %s stopped unexpectedly", self.json_path)
                with self._export_lock:
                    self._export_running = False
                    self._export_pending = None
                    self._export_fast_done.set()
                    self._export_idle.set()
                    if self in _EXPORTING:
                        _EXPORTING.remove(self)

    def _export_loop(self) -> bool:
        while True:
            with self._export_lock:
                text = self._export_pending
                revision = getattr(self, "_export_pending_stamp", None)
                self._export_pending = None
                if text is None:
                    self._export_running = False
                    self._export_fast_done.set()
                    self._export_idle.set()
                    self._export_remaining.clear()
                    if self in _EXPORTING:
                        _EXPORTING.remove(self)  # nothing left to wait for at exit
                    return True
                progress = self._export_remaining.discard
                published = getattr(self, "_saved_exports", None)
            try:
                self._scan_fast_done.wait()
                segments = viewer_exports.segments_from_json(text)
                scan = viewer_exports.ScanResult(
                    self._synced_siblings, self._sibling_plan, self._sibling_unchecked, published,
                    source=getattr(self, "_comparison_media_path", None),
                    saved_json=(self.json_path, revision) if revision is not None else None,
                    output_paths=getattr(self, "_output_paths", None),
                )
                with viewer_exports.responsive_threads():
                    report = viewer_exports.update_exports(
                        self.json_path, segments, scan, self._mark_export_fast_done,
                        self._wait_for_scan, progress,
                    )
            except Exception:  # noqa: BLE001 - never leave a Save without a report
                logger.exception("Updating the exports of %s failed", self.json_path)
                report = viewer_exports.ExportReport(
                    failed=sorted(self._export_remaining)
                )
            with self._export_lock:
                if self._export_pending is not None:
                    # Our own newer Save will retry these exports. Keep any
                    # warnings about independent edits to the targets.
                    report.source_changed.clear()
                self._export_reports.append(report)
            if report.source_changed:
                # The viewer can close before the warning reaches the UI.
                logger.warning("Exports left unchanged because the transcript changed: %s",
                               ", ".join(os.path.basename(p) for p in report.source_changed))

    def _mark_export_fast_done(self) -> None:
        """The running job's quick files are written: say so unless a newer Save is waiting
        (its files are the ones the waiters need)."""
        with self._export_lock:
            if self._export_pending is None:
                self._export_fast_done.set()

    def _schedule_export_poll(self) -> None:
        if self._export_poll_id is not None or self._closing:
            return
        try:
            self._export_poll_id = self.after(150, self._poll_exports)
        except tk.TclError:
            self._export_poll_id = None

    def _poll_exports(self) -> None:
        self._export_poll_id = None
        if self._closing:
            return
        # Idle is read BEFORE the reports are taken: a worker that finishes in between
        # leaves a report this round did not deliver, and the next round must run for it.
        idle = self._export_idle.is_set()
        self._deliver_export_reports()
        if idle:
            self._set_busy(self._file_jobs > 0)
        else:
            self._schedule_export_poll()

    def _report_after_close(self, root: tk.Misc) -> None:
        idle = self._export_idle.is_set()
        self._deliver_export_reports(root)
        if not idle:
            root.after(150, self._report_after_close, root)

    def _deliver_export_reports(self, recipient: tk.Misc | None = None) -> None:
        with self._export_lock:
            reports, self._export_reports = self._export_reports, []
        for report in reports:
            for text, kind in viewer_exports.report_notices(report, self.json_path):
                if recipient is None or kind == "warning":
                    notify(recipient if recipient is not None else self, text, kind)  # type: ignore[arg-type]

    def _set_busy(self, busy: bool) -> None:
        try:
            self.configure(cursor="watch" if busy else "")
        except tk.TclError:
            pass

    def _finish_exports(self, timeout: float | None = None) -> None:
        """Wait for the exports of the last Save and show their notices (tests, Subtitle Edit)."""
        self._start_scan()
        self._scan_done.wait(timeout)
        self._export_idle.wait(timeout)
        self._deliver_export_reports()
        self._set_busy(False)

    def _wait_for_scan(self) -> None:
        self._scan_done.wait()

    def _wait_for_subtitle_files(self, timeout: float = 60.0) -> bool:
        """Wait until the quick exports (subtitles included) of the last Save are written."""
        self._start_scan()
        return self._scan_fast_done.wait(timeout) and self._export_fast_done.wait(timeout)

    def _copy_to_clipboard(self, text: str, *, verify: bool = False) -> bool:
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            return not verify or self.clipboard_get().replace("\r\n", "\n") == text
        except Exception:  # noqa: BLE001
            return False

    # -- VLC + karaoke ---------------------------------------------------

    def _fit_recording(self) -> None:
        """A sound player never draws video. For VLC, inspect streams off Tk after binding."""
        caption = self.__dict__.get("_caption")
        path = self.media_path
        if not caption or not path:
            return
        if self._sound:
            caption.set_audio_only(True)
            return
        caption.set_audio_only(False)
        if getattr(self, "_defer_media", False):
            return
        generation = self._picture_check = object()
        result: list[bool] = []

        def inspect() -> None:
            result.append(viewer_sound.audio_only(path))

        def apply() -> None:
            if self._closing or self.media_path != path or self._picture_check is not generation or self._sound:
                return
            if not result:
                self.after(80, apply)
            elif result[0]:
                caption.set_audio_only(True)

        threading.Thread(target=inspect, daemon=True, name="viewer-picture").start()
        self.after(80, apply)

    def _init_vlc_player(self) -> None:
        if self.vlc_mod is None:
            if not self.media_path or not hasattr(self, "play_btn"):
                return
            try:
                if not os.path.getsize(self.media_path):
                    return  # An empty recording cannot be decoded. Keep the external options.
            except OSError:
                return
            self._load_media()
            self._fit_recording()
            self.play_btn.state(["!disabled"])
            self._set_transport_enabled(True)
            self._update_position()
            return
        try:
            if caption := self.__dict__.get("_caption"):
                caption.set_audio_only(False)
            options = ["--no-xlib", "--quiet"]
            if sys.platform == "win32":
                # Even paused audio keeps autodetected SRT/VTT files open on
                # Windows, preventing Save from replacing them atomically.
                options.append("--no-sub-autodetect-file")
            self.vlc_instance = self.vlc_mod.Instance(*options)
            self.vlc_player = self.vlc_instance.media_player_new()
            self._playback_audio_track = self._chosen_audio_track()
            self._load_media()
            # CRITICAL: do NOT bind the native window handle here. This runs
            # during __init__, before the Toplevel has been realized/mapped,
            # so video_canvas.winfo_id() is either 0 or a not-yet-valid HWND.
            # Calling libvlc set_hwnd() on an unrealized window triggers a
            # native Windows access-violation that bypasses Python try/except
            # and kills the whole process ("View transcript closes the app").
            # Defer the bind until the window is actually mapped. The first try
            # runs before the event loop has mapped the Toplevel (a user report
            # and a real-desktop repro: the canvas was never mapped yet, so the
            # embedded player was dropped for good). So the bind waits for the
            # canvas <Map> event and polls a bounded number of times; until it
            # is bound, Play and the transport bar stay greyed out so nothing
            # can start libvlc in a window of its own.
            self._vlc_bind_pending = True
            self._vlc_bind_tries = 0
            self.play_btn.state(["disabled"])
            self._set_transport_enabled(False)
            self.video_canvas.bind("<Map>", self._on_vlc_canvas_map, add="+")
            self._vlc_bind_id = self.after(0, self._bind_vlc_window)
        except Exception as e:  # noqa: BLE001
            logger.warning("VLC init failed: %s", e)
            # Same degraded state as a failed HWND bind: no player, and
            # the play/transport controls greyed out so they don't sit
            # enabled while silently doing nothing.
            self._disable_embedded_playback()

    def _chosen_audio_track(self) -> int | None:
        """The audio track this transcript was made from, when one was picked."""
        cue = self.segments[0] if self.segments else {}
        ordinal = cue.get("audio_track")
        if type(ordinal) is int and ordinal >= 0 and cue.get("audio_repaired") is not True:
            return ordinal
        return None

    def _load_media(self) -> None:
        """Give the stopped player its recording; playback starts at the place chosen last."""
        if self.vlc_mod is None:
            if self.media_path:
                if self._sound:
                    self._sound.close()
                self._sound = viewer_sound.Playback()
                self.vlc_player = self._sound
                self._sound.open(self.media_path, self._chosen_audio_track(), self._pending_seek_ms or 0,
                                 defer=getattr(self, "_defer_media", False))
                self._pending_seek_ms = None
                self._apply_speed()
            return
        media = self.vlc_instance.media_new(self.media_path)
        if self._playback_audio_track is not None:
            media.add_option(":start-paused")
        if self._pending_seek_ms:
            media.add_option(f":start-time={self._pending_seek_ms / 1000:.3f}")
        try:
            # The length is known before the first Play, so the slider works then too.
            if not getattr(self, "_defer_media", False):
                media.parse_with_options(self.vlc_mod.MediaParseFlag.local, 0)
        except Exception:  # noqa: BLE001 - an old libvlc: the length comes with playback
            logger.debug("Could not read the recording's length early", exc_info=True)
        self._vlc_media = media
        self.vlc_player.set_media(media)
        self._apply_speed()

    def _player_state(self) -> str:
        """libvlc's state by name ("Playing", "Ended", ...); "" for a player without states."""
        if self.__dict__.get("_sound"):
            return self.vlc_player.state
        states = getattr(self.vlc_mod, "State", None)
        if states is None or self.vlc_player is None:
            return ""
        state = self.vlc_player.get_state()
        return next((name for name in ("Opening", "Buffering", "Playing", "Paused", "Ended", "Error")
                     if state == getattr(states, name)), "Stopped")

    def _load_at_start_time(self) -> None:
        """Called right before Play. libvlc ignores a seek while it is stopped, and after the
        end it ignores Play as well: a fresh media object starts at the chosen place."""
        if not self._sound and self._player_state() in ("Stopped", "Ended", "Error"):
            self._load_media()

    def _length_ms(self) -> int:
        if sound := self.__dict__.get("_sound"):
            return sound.length
        length = self.vlc_player.get_length() or 0
        if length <= 0 and self._vlc_media is not None:
            length = self._vlc_media.get_duration()
        return max(0, length)

    def _playhead_ms(self) -> int:
        """Where playback is, or where it will start."""
        if self._pending_seek_ms is not None:
            return self._pending_seek_ms
        reported = max(0, self.vlc_player.get_time() or 0)
        if self.__dict__.get("_sound"):
            return reported
        now = time.monotonic()
        if self._clock is None or self._clock[0] != reported or not self.vlc_player.is_playing():
            self._clock = (reported, now)
            return reported
        # libvlc reports a new time about twice a second. In between the clock runs on at the
        # chosen speed, or at 2x the highlighted word would be a second late.
        return reported + round(min(1.0, now - self._clock[1]) * 1000 * self._speed)

    def _apply_pending_seek(self) -> None:
        """Forget the wanted place once playback got there; seek if it started elsewhere."""
        if self._pending_seek_ms is None or self._player_state() not in ("Playing", "Paused"):
            return
        now = self.vlc_player.get_time()
        if now <= 0 and self._pending_seek_ms > 0:
            return  # started, but the clock does not run yet
        if abs(now - self._pending_seek_ms) > 1500:
            self.vlc_player.set_time(self._pending_seek_ms)
        self._pending_seek_ms = None

    def _bind_vlc_window(self) -> None:
        """Bind libvlc to the video canvas — only once it is realized.

        Must run AFTER the Toplevel is mapped: set_hwnd/set_xwindow/
        set_nsobject on an unmapped window or a zero window id is a native
        crash on Windows. We force a layout pass, then verify the canvas is
        mapped and has a non-zero id; if not, we degrade to the "Open in
        system player" button rather than risk the access-violation, and we
        do NOT start the position loop (no embedded surface to track).
        """
        if self._vlc_binding:
            # update_idletasks() below can deliver the canvas <Map> event right here;
            # that nested call must not bind a second time.
            return
        self._vlc_binding = True
        try:
            self._bind_vlc_window_once()
        finally:
            self._vlc_binding = False

    def _bind_vlc_window_once(self) -> None:
        if self._vlc_bind_id is not None:
            # Called directly (a <Map> event): drop the timer that is still queued.
            try:
                self.after_cancel(self._vlc_bind_id)
            except Exception:  # noqa: BLE001
                pass
        self._vlc_bind_id = None
        if self._closing or self.vlc_player is None or not self._vlc_bind_pending:
            return
        try:
            # Force the geometry manager to realize + map the canvas so its
            # native handle is valid before we hand it to libvlc.
            self.update_idletasks()
            mapped = bool(self.video_canvas.winfo_ismapped())
            handle = int(self.video_canvas.winfo_id())
        except Exception as e:  # noqa: BLE001
            logger.warning("VLC window not ready: %s", e)
            self._disable_embedded_playback()
            return
        if not mapped or handle == 0:
            # Not realized yet: wait for the <Map> event or the next poll. Only
            # after the bounded number of tries fall back to the system player
            # button; set_hwnd is never called on an unmapped or zero handle.
            self._vlc_bind_tries += 1
            if self._vlc_bind_tries < _VLC_BIND_MAX_TRIES:
                try:
                    self._vlc_bind_id = self.after(_VLC_BIND_RETRY_MS, self._bind_vlc_window)
                except tk.TclError:
                    self._vlc_bind_id = None
                return
            logger.info(
                "VLC video surface not mapped (mapped=%s, id=%s) after %d tries; "
                "using system player fallback.", mapped, handle, self._vlc_bind_tries,
            )
            self._disable_embedded_playback()
            return
        try:
            # The libvlc call differs per platform: HWND on Windows, an
            # NSObject (NSView) on macOS, an X11 window id on Linux.
            if sys.platform == "darwin":
                self.vlc_player.set_nsobject(handle)
            elif os.name == "nt":
                self.vlc_player.set_hwnd(handle)
            else:
                self.vlc_player.set_xwindow(handle)
        except Exception as e:  # noqa: BLE001
            logger.warning("VLC set window handle failed: %s", e)
            self._disable_embedded_playback()
            return
        # Start the position-update loop ONLY after a successful bind.
        self._vlc_bind_pending = False
        self._fit_recording()
        try:
            self.play_btn.state(["!disabled"])
            self._set_transport_enabled(True)
        except tk.TclError:
            pass
        self.after(250, self._update_position)

    def _on_vlc_canvas_map(self, _event: tk.Event) -> None:
        """The video canvas got mapped: bind now instead of waiting for the next poll."""
        if self._vlc_bind_pending and not self._closing:
            self._bind_vlc_window()

    def _disable_embedded_playback(self) -> None:
        """Tear down embedded playback so only the system-player path stays.

        Called when the video surface can't be bound safely. Releases the
        player and disables the Play button; "Open in system player" still
        works, so the viewer keeps degrading gracefully.
        """
        try:
            if self.vlc_player is not None:
                self.vlc_player.stop()
        except Exception:  # noqa: BLE001
            pass
        self._close_sound()
        self.vlc_player = None
        self._vlc_bind_pending = False
        try:
            self.play_btn.state(["disabled"])
        except Exception:  # noqa: BLE001
            pass
        # Nothing left to scrub — grey out the seek slider + skip buttons.
        self._set_transport_enabled(False)

    def _close_sound(self) -> None:
        if self._sound:
            self._sound.close()
            self._sound = self.vlc_player = None
            if self.vlc_seek_after:
                self.after_cancel(self.vlc_seek_after)
                self.vlc_seek_after = None

    def _find_vlc_again(self) -> None:
        """Play without VLC: it may have been installed since this window opened."""
        if distribution.is_store_build() or (self.vlc_player and self.vlc_player.is_playing()):
            return
        self.vlc_mod, self.vlc_unavailable_reason = _try_load_vlc()
        if self.vlc_mod is None:
            notify(self, self.vlc_unavailable_reason, "info")
            return
        self._close_sound()
        if self._vlc_note is not None:
            self._vlc_note.pack_forget()
        self._init_vlc_player()
        idx = self._active_segment_idx
        start = _cue_seek_seconds(self.segments[idx]) if idx is not None else None
        if start is not None:
            self._seek_to(start)
        self._bind_vlc_window()  # the window is on the screen: no need to wait

    def _toggle_play(self) -> None:
        if (self.vlc_player is None and self.vlc_mod is None and self.media_path
                and not distribution.is_store_build()):
            self._find_vlc_again()
        if self.vlc_player is None or self._vlc_bind_pending:
            return
        if playback_requested(self):
            pause_transcript_audio(self)
        else:
            play_transcript_audio(self)
            self.play_btn.configure(text=readable_symbols(self, _("⏸ Pause")))

    def _restart(self) -> None:
        if self.vlc_player is None or self._vlc_bind_pending:
            return
        if self._ear and not self._ear.leave(0):
            return
        self._seek_to(0)
        if not self.vlc_player.is_playing():
            play_transcript_audio(self)
            self.play_btn.configure(text=readable_symbols(self, _("⏸ Pause")))

    def _seek_to(self, seconds: float) -> bool:
        if self.vlc_player is None:
            return False
        target = max(0, int(seconds * 1000))
        try:
            if sound := self.__dict__.get("_sound"):
                sound.seek(target)
            elif self._player_state() in ("", "Playing", "Paused"):
                self._pending_seek_ms = None
                return self.vlc_player.set_time(target) != -1
            else:
                self._pending_seek_ms = target  # see _load_at_start_time
        except Exception:  # noqa: BLE001
            return False
        return True

    # -- transport bar: skip + drag-to-seek ------------------------------

    def _skip(self, delta_ms: int) -> None:
        """Jump the playhead by ``delta_ms`` (negative = back), clamped.

        Wired to the ⏪/⏩ buttons and the Left/Right keys. Fully guarded:
        a None / not-yet-bound / VLC-absent player is a silent no-op so
        no exception escapes into the Tk event loop.
        """
        if self.vlc_player is None:
            return
        try:
            target = _clamp_time_ms(self._playhead_ms(), delta_ms, self._length_ms())
            if self._ear and not self._ear.leave(target / 1000):
                return
            self._seek_to(target / 1000)
        except Exception:  # noqa: BLE001
            pass

    def _typing_in_entry(self) -> bool:
        """True when keyboard focus is inside a text-entry widget.

        The transport hotkeys are bound on the Toplevel, so they'd
        otherwise hijack Space / arrow keys while the user types in the
        Search box or the Find-and-replace fields. Skip the hotkey then
        and let the keystroke reach the entry normally.
        """
        try:
            focused = self.focus_get()
        except Exception:  # noqa: BLE001
            return False
        if focused is None:
            return False
        return isinstance(focused, (tk.Entry, ttk.Entry, tk.Text, tk.Spinbox))

    def _focus_on_tree(self) -> bool:
        """True when the segment Treeview holds keyboard focus.

        Left/Right normally drive the tree's own column scroll and Up/Down
        its row navigation; we don't want the video-skip hotkey to fight
        that, so the arrow hotkeys defer to the tree when it's focused.
        """
        try:
            return self.focus_get() is self.tree
        except Exception:  # noqa: BLE001
            return False

    def _on_key_skip_back(self, _event: tk.Event) -> str | None:
        # Defer to a focused entry/tree so we don't hijack their arrows.
        if self._typing_in_entry() or self._focus_on_tree():
            return None
        self._skip(-5000)
        return "break"

    def _on_key_skip_fwd(self, _event: tk.Event) -> str | None:
        if self._typing_in_entry() or self._focus_on_tree():
            return None
        self._skip(5000)
        return "break"

    def _on_key_toggle_play(self, _event: tk.Event) -> str | None:
        # Space in an entry types a space; elsewhere (including the tree,
        # where Space has no useful default) it toggles play/pause.
        if self._typing_in_entry():
            return None
        self._toggle_play()
        return "break"

    def _on_seek_press(self, _event: tk.Event) -> None:
        """User grabbed the slider — suppress the auto-update so the
        position loop stops writing the playhead into the thumb and
        fighting the drag."""
        self._seeking = True

    def _on_seek_drag(self, _value: str) -> None:
        """Fires continuously while the slider moves (ttk.Scale command).

        We don't seek the player on every motion event (that would
        stutter the decoder); we only keep the MM:SS readout live so the
        user sees where they're scrubbing to. The actual seek happens on
        button release. Only acts while a drag is in progress.
        """
        if not self._seeking or self.vlc_player is None:
            return
        try:
            total_ms = self._length_ms()
            if total_ms and total_ms > 0:
                frac = _slider_to_fraction(self.seek_var.get())
                preview_ms = frac * total_ms
                self.time_var.set(
                    f"{_fmt_mmss(preview_ms)} / {_fmt_mmss(total_ms)}"
                )
        except Exception:  # noqa: BLE001
            pass

    def _on_seek_release(self, _event: tk.Event) -> None:
        """User let go of the slider — commit the seek, then resume the
        auto-update. We prefer set_time(fraction*duration) when the
        length is known (frame-accurate); otherwise fall back to
        set_position(fraction) for streams with no duration."""
        if self.vlc_player is None:
            self._seeking = False
            return
        try:
            frac = _slider_to_fraction(self.seek_var.get())
            total_ms = self._length_ms()
            if total_ms and total_ms > 0:
                seconds = frac * total_ms / 1000
                if not self._ear or self._ear.leave(seconds):
                    self._seek_to(seconds)
            elif not self.__dict__.get("_sound"):
                if not self._ear or self._ear.leave():
                    self.vlc_player.set_position(frac)
        except Exception:  # noqa: BLE001
            pass
        finally:
            # Always clear the flag so a failed seek doesn't freeze the
            # slider's auto-update forever.
            self._seeking = False

    def _update_position(self) -> None:
        # Guard against ticks that fire after the viewer's been
        # destroyed. _on_close sets _closing BEFORE destroy() so a
        # tick mid-flight short-circuits cleanly rather than calling
        # self.after() on a dead Tcl interpreter.
        if self._closing or self.vlc_player is None:
            return
        try:
            if sound := self.__dict__.get("_sound"):
                sound.poll()
                if sound.state == "Error":
                    if sound.child.error == "device":
                        message = _("Check your sound output, then press Play.")
                    elif sound.child.error == "worker":
                        message = _("The player stopped. Press Play to try again.")
                    else:
                        message = _("Could not play this recording.")
                else:
                    from core.media_types import VIDEO_EXTENSIONS
                    message = _("Preparing audio…") if sound.state == "Opening" else _("Sound only")
                    if (sys.platform.startswith("linux") and sound.state != "Opening"
                            and os.path.splitext(self.media_path or "")[1].lower() in VIDEO_EXTENSIONS):
                        message = _("Sound only. For video playback, install VLC from your distribution.")
                if self._vlc_note is not None and self._vlc_note.cget("text") != message:
                    self._vlc_note.configure(text=message, foreground=tokens.themed(tokens.TEXT_MUTED))
            self._apply_pending_seek()
            if self._player_state() in ("Ended", "Error"):
                self.play_btn.configure(text=_("▶ Play"))
            cur_ms = self._playhead_ms()
            total_ms = self._length_ms()
            self.position_var.set(
                f"{_fmt_hms(cur_ms / 1000.0)} / {_fmt_hms(total_ms / 1000.0)}"
            )
            # Transport bar: compact MM:SS readout + slider position.
            # Skip BOTH while the user is dragging the slider — updating
            # time_var would be harmless but updating the thumb would
            # yank it back to the playhead (the "snap-back" the spec
            # warns against). _on_seek_drag keeps the readout live during
            # the drag instead.
            if not self._seeking:
                self.time_var.set(
                    f"{_fmt_mmss(cur_ms)} / {_fmt_mmss(total_ms)}"
                )
                pos = (cur_ms / total_ms if total_ms else 0) if sound else self.vlc_player.get_position()
                if self._pending_seek_ms is not None and total_ms:
                    pos = cur_ms / total_ms
                if pos is not None and pos >= 0.0:
                    self.seek_var.set(_fraction_to_slider(float(pos)))
            self._update_karaoke(cur_ms / 1000.0)
        except Exception:  # noqa: BLE001
            pass
        # Re-arm only if we're still alive. Without this re-check a
        # close that lands between the try block and the after()
        # schedules a tick on a destroyed window.
        if self._closing:
            return
        try:
            playing = self.vlc_player is not None and self.vlc_player.is_playing()
            delay = 30 if self._sound and (playing or self._sound.state == "Opening") else 100 if playing else 250
            self.vlc_seek_after = self.after(delay, self._update_position)
        except tk.TclError:
            self.vlc_seek_after = None

    def _set_active_segment(self, idx: int | None) -> None:
        """Mark a segment as the active one (visually + for karaoke).

        ``idx=None`` clears the active highlight without selecting a
        new row — used when the playhead lands in a gap between
        segments.
        """
        if self._active_segment_idx == idx:
            return
        # Clear the previous row's active tag.
        if self._active_segment_idx is not None:
            try:
                prev = str(self._active_segment_idx)
                if self.tree.exists(prev):
                    self.tree.item(prev, tags=self._tags_for(self._active_segment_idx))
            except Exception:  # noqa: BLE001
                pass
        self._active_segment_idx = idx
        self._active_word_idx = None
        caption: _CaptionBox | None = getattr(self, "_caption", None)  # the Store edition has none
        if caption is not None:
            caption.scroll_to(0)
        if idx is None:
            # Clear the karaoke word panel so a stale highlighted
            # word doesn't linger between segments.
            try:
                self._words_lbl.configure(text="")
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            cur = str(idx)
            if self.tree.exists(cur):
                # Layer "active" on top of the colour tag.
                tags = ("active",) + self._tags_for(idx)
                self.tree.item(cur, tags=tags)
                self.tree.see(cur)
        except Exception:  # noqa: BLE001
            pass
        # Reset the karaoke panel to the new segment's text (or empty
        # if no words list); the per-word highlight will fill in on
        # the next tick.
        try:
            seg = self.segments[idx] if 0 <= idx < len(self.segments) else None
            if seg is not None:
                self._words_lbl.configure(text=_caption_text(
                    self._words_lbl, _seg_text(seg, subtitle=True).strip()))
        except Exception:  # noqa: BLE001
            pass

    def _tags_for(self, idx: int) -> tuple[str, ...]:
        if idx < 0 or idx >= len(self.segments):
            return ()
        seg = self.segments[idx]
        # A font that draws the segment's script in full (tall marks,
        # conjuncts); only the font, so it never competes with the colours.
        font = script_fonts.tree_row_tags(
            self.tree, _seg_text(seg), language=self.language,
        )
        if self.__dict__.get("_pictures") is not None:
            return (("conf_med",) if seg["doubtful"] else ()) + font
        return _cue_flags(self.segments, idx).tags() + font

    def _update_karaoke(self, t_seconds: float) -> None:
        """Highlight the most recently started cue still covering the playhead."""
        if not self.segments:
            return
        timeline = _cue_timeline(self)
        pos = bisect_right(timeline, (t_seconds, len(self.segments), math.inf))
        active_idx: int | None = None
        while pos:
            pos -= 1
            start, i, furthest = timeline[pos]
            if furthest < t_seconds:
                break
            if t_seconds <= _seg_float(self.segments[i], "end", start):
                active_idx = i
                break
        if active_idx is None:
            # Playhead in a gap between segments — clear any lingering
            # highlight rather than leaving the previous segment lit.
            if self._active_segment_idx is not None:
                self._set_active_segment(None)
            return
        if active_idx != self._active_segment_idx:
            self._set_active_segment(active_idx)

        seg = self.segments[active_idx]
        text = _seg_text(seg, subtitle=True)
        words = _seg_words(seg)
        aligned = karaoke_tokens_with_breaks(seg)
        if aligned is None:
            self._words_lbl.configure(text=_caption_text(self._words_lbl, text.strip()))
            return
        # Find the active word inside the segment. Non-dict entries are
        # skipped for the same reason as in _segment_min_probability: a
        # hand-edited words list (e.g. ``[1, 2]``) must not raise here —
        # a failure aborts the whole highlight update for that tick.
        active_w_idx: int | None = None
        for w_idx, w in enumerate(words):
            if not isinstance(w, dict):
                continue
            try:
                ws = float(w.get("start", 0.0))
                we = float(w.get("end", ws))
            except (TypeError, ValueError, OverflowError):
                continue
            if ws <= t_seconds <= we:
                active_w_idx = w_idx
                break
        if active_w_idx == self._active_word_idx:
            return
        self._active_word_idx = active_w_idx
        active_word = words[active_w_idx] if active_w_idx is not None else None
        parts = [f"{sep}[{token}]" if word is active_word else sep + token for word, token, sep in aligned]
        self._words_lbl.configure(text=_caption_text(self._words_lbl, "".join(parts)))
        caption: _CaptionBox | None = getattr(self, "_caption", None)
        if caption is not None and active_word is not None:
            at = next((i for i, (word, _token, _sep) in enumerate(aligned) if word is active_word), 0)
            caption.follow("".join(parts[:at + 1]))

    # -- cleanup ---------------------------------------------------------

    def _keep_open_for_cue_draft(self) -> bool:
        if (pictures := self.__dict__.get("_pictures")) is not None:
            pictures.capture()
            return self._file_jobs > 0
        for draft in self.__dict__.get("_cue_drafts", ()):
            if draft.has_changes():
                self._bring_forward()
                if isinstance(draft, viewer_ear.Ear):
                    draft.box.focus_set()
                else:
                    draft.lift()
                notify(draft, _("Finish or cancel the open cue edit first."), "warning")
                return True
        return False

    def _on_close(self) -> None:
        from app.dialogs.translate_subtitles import defer_close, dismiss_pickers
        if defer_close(self, lambda: self._on_close()):
            return
        if self._keep_open_for_cue_draft():
            return
        if self._closing:  # VLC may still be releasing the withdrawn window.
            return
        decisions: _ResultDiscardDecisions = {}
        if not _confirm_completed_results(lambda: [self], decisions):
            return
        discarded = None
        if self._dirty:
            revision = self.segments
            answer = messagebox.askyesnocancel(
                _("Unsaved transcript edits"),
                _("{name} has edits that were not saved.\n\n"
                  "Yes: save them, then close.\n"
                  "No: close and discard them.\n"
                  "Cancel: keep the window open.", name=os.path.basename(self.json_path)),
                parent=self,
            )
            if answer is None or self.segments is not revision:
                return
            if answer:
                self._save_changes()
                if self._dirty:
                    return  # not written: the reason is on screen and the edits are still here
            else:
                discarded = revision
        # The edit prompt can run callbacks that finish another AI result.
        if not _confirm_completed_results(lambda: [self], decisions):
            return
        if (self._dirty and self.segments is not discarded) or self._keep_open_for_cue_draft():
            return
        if defer_close(self, lambda: self._on_close()):
            return
        # Set the closing flag FIRST so any after()-loop tick in
        # flight (notably _update_position → _update_karaoke) sees
        # it and short-circuits before touching widgets.
        if self._speech_cancel is not None:
            self._speech_cancel.set()
        self._closing = True
        if cancel := self.__dict__.get("_speaker_cancel"):
            cancel.set()
        dismiss_pickers(self)
        if self._vlc_bind_id is not None:
            try:
                self.after_cancel(self._vlc_bind_id)
            except Exception:  # noqa: BLE001
                pass
            self._vlc_bind_id = None
        if self.vlc_seek_after is not None:
            try:
                self.after_cancel(self.vlc_seek_after)
            except Exception:  # noqa: BLE001
                pass
            self.vlc_seek_after = None
        # Destroy any open find/replace dialog so it doesn't become
        # a zombie referencing this viewer's destroyed widgets.
        if self._find_dialog is not None:
            try:
                self._find_dialog.destroy()
            except Exception:  # noqa: BLE001
                pass
            self._find_dialog = None
        self._close_sound()
        if self.__dict__.get("_export_idle") is not None:
            self._report_after_close(self.master)
        player, instance = self.vlc_player, self.vlc_instance

        def release() -> None:
            for obj, method in ((player, "stop"), (player, "release"), (instance, "release")):
                if obj is not None:
                    try:
                        getattr(obj, method)()
                    except Exception:  # noqa: BLE001
                        logger.debug("VLC teardown failed", exc_info=True)

        if not (sys.platform.startswith("linux") and player and instance and self.media_path):
            release()
            self.destroy()
            return

        # A blocked Linux sound sink can hold VLC's stop call indefinitely.
        # Keep its X11 drawable alive until release, without tying up Tk.
        self.withdraw()
        self.vlc_player = self.vlc_instance = None
        if self._registry_key and _OPEN_VIEWERS.get(self._registry_key) is self:
            del _OPEN_VIEWERS[self._registry_key]
        if self._recovery:
            self._recovery.close()
            self._recovery = None
        if reader := self.__dict__.get("_reread"):
            reader.destroy()
        worker = threading.Thread(target=release, daemon=True, name="viewer-vlc-close")
        worker.start()

        def finish() -> None:
            if worker.is_alive():
                self.after(80, finish)
            else:
                self.destroy()

        finish()

    def _bring_forward(self) -> None:
        """Show this viewer in front, so a question about it is seen.

        A viewer follows its parent window: while the app sits hidden in the tray, the
        viewer is hidden with it, so the parent is shown first.
        """
        try:
            parent = self.master
            if isinstance(parent, (tk.Tk, tk.Toplevel)) and parent.state() == "withdrawn":
                parent.deiconify()
            self.deiconify()
            self.lift()
            self.focus_force()
            # Map the window before a question is attached to it: macOS shows a
            # message box as a sheet on a mapped window, and Windows stacks the
            # box above it only once the window has its place.
            self.update_idletasks()
        except tk.TclError:
            logger.debug("Could not bring the viewer forward", exc_info=True)

    def _confirm_exit(self, show_folder: bool = False) -> bool:
        """Ask what to do with this viewer's unsaved edits as the app exits.

        True: go on exiting (saved, or discarded on purpose). False: stay open (the user
        cancelled, or the save did not happen: the edits are still here to retry).
        ``show_folder`` adds the folder, for two transcripts that share a file name.
        """
        revision = self.segments
        self._bring_forward()
        name = os.path.basename(self.json_path)
        if show_folder:
            question = _("{name} has edits that were not saved.\n"
                         "Folder: {folder}\n\n"
                         "Yes: save them, then exit.\n"
                         "No: exit and discard them.\n"
                         "Cancel: stay in the app.",
                         name=name, folder=os.path.dirname(self.json_path))
        else:
            question = _("{name} has edits that were not saved.\n\n"
                         "Yes: save them, then exit.\n"
                         "No: exit and discard them.\n"
                         "Cancel: stay in the app.", name=name)
        answer = messagebox.askyesnocancel(
            _("Unsaved transcript edits"), question, parent=self,
        )
        if answer is None or self.segments is not revision:
            return False
        if not answer:
            return True
        try:
            self._save_changes()
        except Exception as e:  # noqa: BLE001 - a save that blew up must not end in a discard
            logger.exception("Saving %s on exit failed", self.json_path)
            if not self._dirty:
                # The JSON was written; only the work after it (the subtitle files next
                # to it, the "saved" notice) failed. Nothing is lost: say so and go on.
                self._notice_quietly(
                    _("Saved, but the subtitle files next to it could not be updated; "
                      "the details are in app.log."),
                    "warning",
                )
                return True
            show_error(
                self, _("Save failed"),
                _("Could not write your changes to the transcript file, so the app was not closed."),
                detail=str(e),
            )
            return False
        # Still dirty: the write failed (its error is on screen) or the user declined to
        # overwrite a file changed on disk. Either way nothing was saved: do not exit.
        if self._dirty:
            self._notice_quietly(_("Not saved, so the app stays open."), "warning")
            return False
        # The JSON is on disk. The quick exports (subtitle files) land before the app goes;
        # a long Word build is waited for, within a limit, by finish_exports_before_exit.
        self._wait_for_subtitle_files()
        return True

    def _notice_quietly(self, text: str, kind: Kind) -> None:
        """A notice that can never itself stop the exit."""
        try:
            notify(self, text, kind)
        except Exception:  # noqa: BLE001
            logger.warning("Could not show the notice: %s", plain(str(text)), exc_info=True)

    def destroy(self) -> None:
        # Also reached when the main window goes away with the viewer open.
        if self._pictures is not None:
            self.after_cancel(self._pictures.timer)
            self._pictures.store.submit(None, None)
        if cancel := self.__dict__.get("_speaker_cancel"):
            cancel.set()
        self._close_sound()
        if self._recovery:
            self._recovery.close()
        menu = self._row_menu
        if (menu is not None and menu.winfo_exists()
                and str(menu.tk.call("grab", "current", str(menu))) == str(menu)):
            # Use Tk's dismissal path to restore the previous X11 focus and grab.
            menu.tk.call("::tk::MenuUnpost", str(menu))
        for attr in ("_export_poll_id", "_scan_start_id", "_vlc_bind_id", "_ai_poll_id", "_cells_timer"):
            poll_id = getattr(self, attr, None)
            if poll_id is not None:
                try:
                    self.after_cancel(poll_id)
                except Exception:  # noqa: BLE001
                    pass
                setattr(self, attr, None)
        key = self._registry_key
        if key is not None and _OPEN_VIEWERS.get(key) is self:
            del _OPEN_VIEWERS[key]
        super().destroy()


class ComparisonPresetDialog(simpledialog.Dialog):
    """Choose per-run options without altering the main transcription form."""

    def __init__(self, parent: tk.Misc, choices: list[str]) -> None:
        self.choices = choices
        self.result: int | None = None
        super().__init__(parent, title=_("Transcribe again"))

    def body(self, master: tk.Misc) -> ttk.Combobox:
        ttk.Label(master, text=_("Choose a preset for this run.")).pack(anchor="w", pady=(4, 6))
        self.combo = ttk.Combobox(master, values=self.choices, state="readonly", width=36)
        self.combo.current(0)
        self.combo.pack(fill="x")
        return self.combo

    def buttonbox(self) -> None:
        buttons = ttk.Frame(self)
        buttons.pack(pady=8)
        ttk.Button(buttons, text=_("Transcribe again"), command=self.ok).pack(side="left", padx=4)
        ttk.Button(buttons, text=_("Cancel"), command=self.cancel).pack(side="left", padx=4)
        self.bind("<Escape>", self.cancel)

    def apply(self) -> None:
        self.result = self.combo.current()


def _segments_for_comparison(path: str) -> list[dict[str, Any]]:
    viewer = _OPEN_VIEWERS.get(_viewer_key(path))
    return viewer.segments if viewer is not None else share_page.load_transcript(path)


def show_transcript_comparison(
    parent: tk.Tk | tk.Toplevel, original: str, result: str, history: HistoryDB,
    preferred: str | None = None,
) -> None:
    try:
        generation = history.comparison_generation(original, result)
        on_disk = (share_page.load_transcript(original), share_page.load_transcript(result))
        snapshots = (copy.deepcopy(_segments_for_comparison(original)),
                     copy.deepcopy(_segments_for_comparison(result)))
        blocks = segment_ops.compare_time_blocks(*snapshots)
    except (OSError, ValueError, RecursionError, LookupError, sqlite3.Error) as exc:
        show_error(parent, _("Compare transcripts"), _("Could not read both transcripts."), detail=str(exc))
        return
    TranscriptComparison(parent, (original, result), history, preferred, blocks, snapshots, generation, on_disk)


class TranscriptComparison(tk.Toplevel):
    _non_modal = True

    def __init__(
        self, parent: tk.Tk | tk.Toplevel, paths: tuple[str, str], history: HistoryDB,
        preferred: str | None, blocks: list[segment_ops.ComparisonBlock],
        snapshots: tuple[list[dict[str, Any]], list[dict[str, Any]]],
        generation: int,
        on_disk: tuple[list[dict[str, Any]], list[dict[str, Any]]],
    ) -> None:
        super().__init__(parent)
        self.paths = paths
        self.snapshots = snapshots
        self.generation = generation
        self.on_disk = on_disk
        self.history = history
        self.blocks = blocks
        self.title(_("Compare transcripts"))
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda _event: self.destroy())
        width, height = scaled_size(self, 960, 620)
        place_over(self, parent, width, height)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.rowconfigure(1, weight=2)

        row_list = ttk.Frame(self, padding=(10, 10, 10, 0))
        row_list.grid(row=0, column=0, sticky="nsew")
        row_list.columnconfigure(0, weight=1)
        row_list.rowconfigure(0, weight=1)
        self.rows = ttk.Treeview(row_list, columns=("time", "original", "result"),
                                 show="headings", selectmode="browse", height=6)
        self.rows.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(row_list, command=self.rows.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.rows.configure(yscrollcommand=scrollbar.set)
        self.rows.heading("time", text=pgettext("column", "Time"))
        self.rows.heading("original", text=_("Original transcript"))
        self.rows.heading("result", text=_("New transcript"))
        self.rows.column("time", width=px(110), stretch=False)
        self.rows.column("original", width=px(350))
        self.rows.column("result", width=px(350))
        for index, block in enumerate(blocks):
            self.rows.insert("", "end", iid=str(index), values=(
                _fmt_hms_ms(block.start), self._preview(block.original), self._preview(block.result),
            ))

        detail = ttk.Frame(self, padding=10)
        detail.grid(row=1, column=0, sticky="nsew")
        detail.columnconfigure((0, 1), weight=1, uniform="version")
        detail.rowconfigure(1, weight=1)
        self.texts: list[ReadingText] = []
        for index, path in enumerate(paths):
            label = _("Original transcript") if index == 0 else _("New transcript")
            live = _OPEN_VIEWERS.get(_viewer_key(path))
            if live is not None and live._dirty:
                label += " (" + _("Unsaved edits") + ")"
            ttk.Label(detail, text=f"{label} — {os.path.basename(path)}").grid(
                row=0, column=index, sticky="w", padx=4,
            )
            frame = ttk.Frame(detail)
            frame.grid(row=1, column=index, sticky="nsew", padx=4, pady=(4, 0))
            text = ReadingText(frame, width=1, height=6, wrap="word", state="disabled", padx=8, pady=8)
            scroll = ttk.Scrollbar(frame, command=text.yview)
            scroll.pack(side="right", fill="y")
            text.configure(yscrollcommand=scroll.set)
            text.pack(side="left", fill="both", expand=True)
            script_fonts.use_text_font(text)
            self.texts.append(text)

        footer = WrapRow(self, gap=10)
        footer.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 10))
        self.preferred = preferred
        self.preference = tk.StringVar(self, preferred or "")
        for label, path in ((_("Keep both"), ""), (_("Prefer original"), paths[0]),
                            (_("Prefer new"), paths[1])):
            footer.add(ttk.Radiobutton(footer, text=label, variable=self.preference, value=path,
                                       command=self._save_preference))
        self.rows.bind("<<TreeviewSelect>>", self._show_block)
        if blocks:
            self.rows.selection_set("0")
            self.rows.focus("0")
            self._show_block()

    @staticmethod
    def _preview(text: str) -> str:
        return _version_text(" ".join(text.split())[:180])[0]

    def _show_block(self, _event: tk.Event | None = None) -> None:
        selected = self.rows.selection()
        if not selected:
            return
        block = self.blocks[int(selected[0])]
        for widget, text in zip(self.texts, (block.original, block.result)):
            widget.configure(state="normal")
            widget.clear_text()
            if rtl_shaping.applies():  # the box makes its rows from the text itself
                widget.add_text(text, text, rtl=begins_rtl(text))
            else:
                shown, rtl = _version_text(text)
                widget.add_text(shown, text, rtl=rtl)
            widget.configure(state="disabled")

    def _save_preference(self) -> None:
        preferred = self.preference.get() or None
        try:
            for path, snapshot, saved in zip(self.paths, self.snapshots, self.on_disk):
                if (snapshot != _segments_for_comparison(path)
                        or saved != share_page.load_transcript(path)
                        or (path == preferred and saved != snapshot)):
                    self.preference.set(self.preferred or "")
                    notify(self, _("Transcript changed on disk"), "warning")
                    return
            self.history.prefer_transcript(*self.paths, preferred, generation=self.generation)
        except (sqlite3.Error, LookupError, ValueError, OSError, RecursionError) as exc:
            self.preference.set(self.preferred or "")
            show_error(self, _("Save failed"), _("Could not save the preferred transcript."), detail=str(exc))
        else:
            self.preferred = preferred


class EditCueDialog(simpledialog.Dialog):
    """Edit one cue using a local undo buffer for uncommitted typing."""

    def __init__(self, viewer: TranscriptViewer, text: str) -> None:
        self.viewer = viewer
        self.initial_text = text
        self.result: str | None = None
        super().__init__(viewer, title=_("Edit text"))

    def body(self, master: tk.Misc) -> tk.Text:
        self.text = tk.Text(master, wrap="word", width=64, height=10, undo=True, maxundo=32)
        script_fonts.use_text_font(self.text)
        self.text.pack(fill="both", expand=True, padx=8, pady=8)
        self.text.insert("1.0", self.initial_text)
        self.text.edit_reset()
        for key, operation in (("z", self.text.edit_undo), ("y", self.text.edit_redo)):
            shortcuts.bind_shortcut(self.text, key, lambda op=operation: self._draft_history(op))
        self.view = EditView(self.text)
        self.viewer._cue_drafts.add(self)
        return self.text

    @staticmethod
    def _draft_history(operation: Callable[[], None]) -> str:
        try:
            operation()
        except tk.TclError:
            pass  # empty undo or redo stack
        return "break"

    def buttonbox(self) -> None:
        buttons = ttk.Frame(self)
        buttons.pack(pady=(0, 8))
        ttk.Button(buttons, text=_("Save"), command=self.ok).pack(side="left", padx=4)
        ttk.Button(buttons, text=_("Cancel"), command=self.cancel).pack(side="left", padx=4)
        self.bind("<Escape>", self.cancel)

    def apply(self) -> None:
        self.result = self.text.get("1.0", "end-1c")

    def has_changes(self) -> bool:
        return self.text.get("1.0", "end-1c") != self.initial_text

    def destroy(self) -> None:
        self.viewer._cue_drafts.discard(self)
        super().destroy()


class SplitCueDialog(simpledialog.Dialog):
    """Choose the break in the original and, when present, the paired text."""

    def __init__(self, viewer: TranscriptViewer, cue: dict[str, Any]) -> None:
        self.cue = cue
        self.result: tuple[int, int | None] | None = None
        self.fields: list[tk.Text] = []
        super().__init__(viewer, title=_("Split subtitle…"))

    def body(self, master: tk.Misc) -> tk.Text:
        ttk.Label(master, text=_("Place the caret at the split in each text.")).pack(anchor="w")
        texts = [_seg_text(self.cue)]
        if self.cue.get("translation"):
            texts.append(_seg_text(self.cue, "translation"))
        for text in texts:
            field = tk.Text(master, wrap="word", width=52, height=5, takefocus=True)
            field.pack(fill="both", expand=True, pady=4)
            field.insert("1.0", text)
            field.mark_set("insert", "1.0")
            field.configure(state="disabled")
            field.tag_configure("split_boundary", background=tokens.themed(tokens.ROW_ACTIVE))
            field.bind("<ButtonRelease-1>", lambda _event, widget=field: self._mark_caret(widget))
            field.bind("<KeyRelease>", lambda _event, widget=field: self._mark_caret(widget))
            self.fields.append(field)
            EditView(field)
        self.error_var = tk.StringVar()
        ttk.Label(master, textvariable=self.error_var, wraplength=px(350)).pack(anchor="w")
        return self.fields[0]

    @staticmethod
    def _mark_caret(field: tk.Text) -> None:
        # Tk hides the native caret in a read-only Text.
        field.tag_remove("split_boundary", "1.0", "end")
        field.tag_add("split_boundary", "insert", "insert + 1 chars")

    def buttonbox(self) -> None:
        buttons = ttk.Frame(self)
        buttons.pack(pady=(0, 8))
        ttk.Button(buttons, text=_("Split subtitle"), command=self.ok).pack(side="left", padx=4)
        ttk.Button(buttons, text=_("Cancel"), command=self.cancel).pack(side="left", padx=4)
        self.bind("<Escape>", self.cancel)

    def validate(self) -> bool:
        offsets = [len(field.get("1.0", "insert")) for field in self.fields]
        arguments = offsets[0], offsets[1] if len(offsets) == 2 else None
        try:
            segment_ops.split_viewer_cue(self.cue, *arguments)
        except segment_ops.SegmentOpError:
            self.error_var.set(_("Choose a valid boundary in each text."))
            return False
        self.result = arguments
        return True


class EditTimestampDialog(tk.Toplevel):
    """Small modal to hand-edit one segment's start/end time.

    Opened from the segment right-click menu ("Edit timestamp...").
    Fields take ``HH:MM:SS.mmm``; bare seconds (``83.5``) also parse.
    Only this one segment changes — matching the reference app
    (faster-whisper-GUI)'s own per-row editable table, this does NOT
    shift any other segment's timestamps. A resulting overlap or
    sub-1s duration just gets a visual warning (see ``ts_warn`` tag),
    it never blocks saving.
    """

    def __init__(self, viewer: "TranscriptViewer", seg_idx: int) -> None:
        super().__init__(viewer)
        self.viewer = viewer
        self.seg_idx = seg_idx
        seg = self.original_cue = viewer.segments[seg_idx]
        self.title(_("Edit timestamp"))
        self.transient(viewer)
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        start_default = _seg_float(seg, "start")
        end_default = _seg_float(seg, "end", start_default)
        self.start_var = tk.StringVar(value=_fmt_hms_ms(start_default))
        self.end_var = tk.StringVar(value=_fmt_hms_ms(end_default))
        self.initial_times = (self.start_var.get(), self.end_var.get())

        body = ttk.Frame(self, padding=10)
        body.pack(fill="both", expand=True)

        ttk.Label(body, text=_("Start (HH:MM:SS.mmm)")).grid(
            row=0, column=0, sticky="w", pady=4
        )
        start_entry = self._start_entry = ttk.Entry(body, textvariable=self.start_var, width=16)
        start_entry.grid(row=0, column=1, sticky="w", padx=(6, 0))
        ttk.Label(body, text=_("End (HH:MM:SS.mmm)")).grid(
            row=1, column=0, sticky="w", pady=4
        )
        end_entry = ttk.Entry(body, textvariable=self.end_var, width=16)
        end_entry.grid(row=1, column=1, sticky="w", padx=(6, 0))
        self._preedit = False
        for entry in (start_entry, end_entry):
            entry.bind("<<StartComposition>>", lambda e: setattr(self, "_preedit", True))
            entry.bind("<<EndComposition>>", lambda e: setattr(self, "_preedit", False))
            entry.bind("<Up>", self._adjust)
            entry.bind("<Down>", self._adjust)
        ttk.Label(body, text=_("Up or Down adjusts by 0.1 s. Hold Shift for 1 s."),
                  wraplength=px(320)).grid(row=2, column=0, columnspan=2, sticky="w")

        self.error_var = tk.StringVar(value="")
        ttk.Label(body, textvariable=self.error_var, foreground=tokens.themed(tokens.DANGER_STRONG)).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )

        btns = ttk.Frame(body)
        btns.grid(row=4, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(btns, text=_("Save"), command=self._save).pack(side="left", padx=4)
        ttk.Button(btns, text=_("Cancel"), command=self.destroy).pack(side="left", padx=4)

        self.bind("<Return>", lambda e: None if self._composing(e.widget) else self._save())
        self.bind("<Escape>", lambda e: None if self._composing(e.widget) else self.destroy())
        place_over(self, viewer)
        start_entry.focus_set()
        start_entry.selection_range(0, "end")
        self.viewer._cue_drafts.add(self)

    def has_changes(self) -> bool:
        return (self.start_var.get(), self.end_var.get()) != self.initial_times

    def destroy(self) -> None:
        self.viewer._cue_drafts.discard(self)
        super().destroy()

    def _composing(self, widget: Any) -> bool:
        return self._preedit or viewer_ear.composing(widget)

    def _adjust(self, event: tk.Event) -> str | None:
        entry: Any = event.widget
        # Shift and the locks (Num Lock is Mod1 on Windows, Mod2 on X11), plus what the
        # system sets on every arrow key: "extended" on Windows, Mod3 and Mod4 on a Mac.
        allowed = 3 | {"win32": 0x40000 | 8 | 32, "darwin": 32 | 64}.get(sys.platform, 16)
        if int(event.state) & ~allowed or self._composing(entry):
            return None
        seconds = _parse_hms_ms(entry.get())
        if seconds is None:
            self.error_var.set(_("Enter a valid time: HH:MM:SS.mmm, MM:SS.mmm, or plain seconds."))
            return "break"
        step = 1000 if int(event.state) & 1 else 100
        ms = round(seconds * 1000) + (step if event.keysym == "Up" else -step)
        formatted = _fmt_hms_ms(min(MAX_SECONDS, max(0, ms) / 1000))
        length = entry.index("end")

        def position(index: str) -> int | str:
            offset = entry.index(index)
            if offset == length:
                return "end"
            return max(0, len(formatted) - length + offset) if offset else 0

        cursor = position("insert")
        selection = (position("sel.first"), position("sel.last")) if entry.selection_present() else None
        var = self.start_var if entry is self._start_entry else self.end_var
        var.set(formatted)
        entry.icursor(cursor)
        if selection:
            entry.selection_range(*selection)
        self.error_var.set("")
        return "break"

    def _save(self) -> None:
        start = _parse_hms_ms(self.start_var.get())
        end = _parse_hms_ms(self.end_var.get())
        if start is None or end is None:
            self.error_var.set(
                _("Enter a valid time: HH:MM:SS.mmm, MM:SS.mmm, or plain seconds.")
            )
            return
        if end <= start:
            self.error_var.set(_("End must be after start."))
            return
        segments = self.viewer.segments.copy()
        if self.seg_idx >= len(segments) or segments[self.seg_idx] is not self.original_cue:
            self.error_var.set(_("This cue changed. Reopen the timestamp editor."))
            return
        segments[self.seg_idx] = segment_ops.retime_viewer_cue(self.original_cue, start, end)
        if self.viewer._apply_edit(segments, _("Edit timestamp")):
            self.destroy()


def _cue_matches(
    text: str, needle: str, start: int, exact: bool,
    *, for_edit: bool = False,
) -> Iterator[tuple[int, int]]:
    """Match the displayed phrase but return offsets in the original cue."""
    offsets = None
    if not exact:
        # Only CRLF changes the length. Each displayed space starts at the
        # CR, and the next displayed character starts after the LF.
        if "\r\n" in text:
            offsets = [i for i, ch in enumerate(text) if not (ch == "\n" and i and text[i - 1] == "\r")]
            offsets.append(len(text))
            start = bisect_left(offsets, start)
        text = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
        needle = needle.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    while (span := find_folded_span(text, needle, start, exact=exact, for_edit=for_edit)) is not None:
        start = span[1]
        yield span if offsets is None else (offsets[span[0]], offsets[span[1]])


def _segment_matches(
    seg: dict[str, Any], needle: str, start: int, exact: bool,
    *, for_edit: bool = False,
) -> Iterator[tuple[int, int]]:
    """Map a folded match back to a cue with a generated zero-space wrap."""
    raw = _seg_text(seg, subtitle=True)
    flat = _seg_text(seg)
    if exact or raw == flat or "\r" in needle or "\n" in needle:
        yield from _cue_matches(raw, needle, start, exact, for_edit=for_edit)
        return
    split = raw.index("\n")
    # A match starting at the break starts after the LF. One ending at
    # that same offset ends before it. Only a crossing match consumes it.
    for begin, end in _cue_matches(flat, needle, start - int(start > split), False, for_edit=for_edit):
        yield begin + int(begin >= split), end + int(end > split)


class FindReplaceDialog(tk.Toplevel):
    """Compact Ctrl+F dialog.

    Operates on the parent viewer's ``segments`` list in memory:
    ``Find next`` scrolls + selects the next matching row, ``Replace``
    overwrites the selected match, ``Replace all`` does the whole list
    in one shot. Save is a separate explicit step in the viewer.
    """

    # Set in __init__; None keeps a partly built dialog working (tests).
    remember_var: tk.BooleanVar | None = None

    def __init__(self, viewer: "TranscriptViewer") -> None:
        super().__init__(viewer)
        self.viewer = viewer
        self.title(_("Find and replace"))
        self.transient(viewer)
        width, height = scaled_size(self, 420, 205)
        self.geometry(f"{width}x{height}")
        place_over(self, viewer, width, height)
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        self.find_var = tk.StringVar()
        self.replace_var = tk.StringVar()
        self.case_var = tk.BooleanVar(value=False)
        # The user's own list, applied to later transcripts (core.corrections).
        self.remember_var = tk.BooleanVar(value=False)
        self.last_match_idx: int = -1
        # Start of the selected match inside that segment's text.
        self.last_match_pos: int = -1
        # A new search word forgets the old match, so Replace never acts on
        # a position found for the previous word.
        self.find_var.trace_add("write", lambda *_: self._forget_match())
        self.case_var.trace_add("write", lambda *_: self._forget_match())

        body = ttk.Frame(self, padding=10)
        body.pack(fill="both", expand=True)

        ttk.Label(body, text=pgettext("field", "Find")).grid(row=0, column=0, sticky="w", pady=4)
        self.bind("<Escape>", lambda _event: self.destroy())
        self.find_entry = ttk.Entry(body, textvariable=self.find_var, width=42)
        self.find_entry.grid(
            row=0, column=1, sticky="ew", padx=(6, 0)
        )
        ttk.Label(body, text=pgettext("field", "Replace")).grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(body, textvariable=self.replace_var, width=42).grid(
            row=1, column=1, sticky="ew", padx=(6, 0)
        )
        ttk.Checkbutton(body, text=_("Match case"), variable=self.case_var).grid(
            row=2, column=1, sticky="w", padx=(6, 0)
        )
        ttk.Checkbutton(body, text=_("Also fix this in new transcripts"), variable=self.remember_var).grid(
            row=3, column=1, sticky="w", padx=(6, 0)
        )

        btns = ttk.Frame(body)
        btns.grid(row=4, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(btns, text=_("Find next"), command=self.find_next).pack(
            side="left", padx=4
        )
        ttk.Button(btns, text=pgettext("button", "Replace"), command=self.replace_current).pack(
            side="left", padx=4
        )
        ttk.Button(btns, text=_("Replace all"), command=self.replace_all).pack(
            side="left", padx=4
        )
        ttk.Button(btns, text=pgettext("button", "Close"), command=self.destroy).pack(
            side="left", padx=4
        )

        body.columnconfigure(1, weight=1)

    def _forget_match(self) -> None:
        self.last_match_idx = -1
        self.last_match_pos = -1

    def show(self) -> None:
        _focus_on_open(self, self.find_entry)

    def _needle(self) -> str:
        return self.find_var.get() or ""

    def _is_valid_needle(self, needle: str) -> bool:
        """Reject empty or whitespace-only needles — replacing every
        space in every segment with a user-supplied string is almost
        never intentional and breaks the transcript silently."""
        return bool(needle) and bool(needle.strip())

    def _match(self, haystack: str, needle: str) -> bool:
        return self._search(haystack, needle) is not None

    def _search(self, haystack: str, needle: str, start: int = 0) -> tuple[int, int] | None:
        """The ``(start, end)`` span of the next match in the ORIGINAL text.

        Matching folds Persian spelling like the global search (half-space,
        Arabic kaf/yeh, vowel marks, digit styles, case). "Match case" turns
        every fold off: a plain, exact substring search. Replace rewrites the
        returned span, so the text around it is never touched by the folding.
        """
        return next(_cue_matches(haystack, needle, start, self.case_var.get()), None)

    def find_next(self, *, quiet: bool = False) -> bool:
        """Select the next match: later in the same segment first, then the
        following segments (wrapping round). Remembers the match's position
        so Replace changes exactly that occurrence."""
        needle = self._needle()
        if not self._is_valid_needle(needle):
            return False
        segments = self.viewer.segments
        n = len(segments)
        start_idx = 0
        if 0 <= self.last_match_idx < n:
            m = next(_segment_matches(segments[self.last_match_idx], needle,
                                      self.last_match_pos + 1, self.case_var.get()), None)
            if m is not None:
                self.last_match_pos = m[0]
                self._reveal(self.last_match_idx)
                return True
            start_idx = self.last_match_idx + 1
        for offset in range(n):
            idx = (start_idx + offset) % n
            m = next(_segment_matches(segments[idx], needle, 0, self.case_var.get()), None)
            if m is not None:
                self.last_match_idx = idx
                self.last_match_pos = m[0]
                self._reveal(idx)
                return True
        if not quiet:
            messagebox.showinfo(_("No match"), _("'{needle}' not found.", needle=needle), parent=self)
        return False

    _matched_text: str | None = None

    def _reveal(self, idx: int) -> None:
        self._matched_text = _seg_text(self.viewer.segments[idx], subtitle=True)
        item = str(idx)
        try:
            self.viewer._show_cue_list()
            if not self.viewer.tree.exists(item):
                # The search box hides this row: clear the filter so the
                # match can be shown.
                _show_all_lines(self.viewer)
            self.viewer.tree.see(item)
            self.viewer.tree.selection_set(item)
            self.viewer.tree.focus(item)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _safe_replace(text: str, needle: str, replacement: str, case_sensitive: bool) -> str:
        """Replace ``needle`` with ``replacement`` literally.

        ``needle`` matches the way the global search does (half-space, Arabic
        kaf/yeh, vowel marks) unless ``case_sensitive`` ("Match case") asks for
        an exact match; only the matched spans of ``text`` change.

        The replacement is literal: backreferences in it (``\\1``,
        ``\\g<name>``, ``\\\\``) are kept as plain characters, never parsed
        as regex syntax (an earlier version read ``\\1`` as group 1 and
        either crashed or mangled the segment text).
        """
        parts = []
        last = 0
        for begin, end in _cue_matches(text, needle, 0, case_sensitive, for_edit=True):
            parts.extend((text[last:begin], replacement))
            last = end
        parts.append(text[last:])
        return "".join(parts)

    def replace_current(self) -> None:
        """Replace the selected occurrence only, then select the next one."""
        needle = self._needle()
        if not self._is_valid_needle(needle):
            return
        segments = self.viewer.segments
        if self.last_match_idx < 0 and not self.find_next():
            return
        if self.last_match_idx >= len(segments):
            self.find_next()
            return
        seg = segments[self.last_match_idx]
        text = _seg_text(seg, subtitle=True)
        if self._matched_text is not None and (
            text != self._matched_text or self.viewer._reading_enabled.get()
            or self.viewer.tree.selection() != (str(self.last_match_idx),)
        ):
            self.find_next()
            return
        pos = max(0, self.last_match_pos)
        m = next(_segment_matches(seg, needle, pos, self.case_var.get(), for_edit=True), None)
        if m is None or m[0] != pos:
            # The text changed since the match was found: find it again.
            self.find_next()
            return
        replacement = self.replace_var.get() or ""
        if not self.viewer._apply_cue_text(
            self.last_match_idx, text[:m[0]] + replacement + text[m[1]:], _("Replace"), manual=False,
        ):
            return
        if self._for_later():
            spelling = corrections.whole_spelling(text, *m)
            kept, note = self._remember([spelling] if spelling else [], replacement)
            notify(self.viewer, note, "success" if kept else "warning")
        # Continue after the inserted text, so it is not matched again.
        self.last_match_pos = m[0] + len(replacement) - 1
        self.find_next(quiet=True)  # it was the last one: the replacement worked, no message

    def _for_later(self) -> bool:
        """True when the replacement is also kept for new transcripts."""
        return self.remember_var is not None and bool(self.remember_var.get())

    def _remember(self, spellings: Collection[str], replacement: str) -> tuple[bool, str]:
        """Keep the replacement for new transcripts, and what to tell the user about it."""
        try:
            added = corrections.remember(self.viewer._app_config(), spellings, replacement)
        except OSError as exc:
            return False, _("Save failed") + f": {exc}"
        if not added:
            return False, _("Not added for new transcripts: it needs a whole word and a replacement.")
        return True, "\n".join([_("Also fix this in new transcripts") + ":", *added])

    def replace_all(self) -> None:
        needle = self._needle()
        if not self._is_valid_needle(needle):
            return
        replacement = self.replace_var.get() or ""
        case_sensitive = self.case_var.get()
        count = 0
        found = False
        for_later = self._for_later()
        spellings: dict[str, None] = {}  # every whole word that was replaced, as written
        segments = self.viewer.segments.copy()
        for index, seg in enumerate(self.viewer.segments):
            text = _seg_text(seg, subtitle=True)
            parts = []
            last = 0
            for begin, end in _segment_matches(seg, needle, 0, case_sensitive, for_edit=True):
                parts.extend((text[last:begin], replacement))
                last = end
                found = True
                if for_later and (spelling := corrections.whole_spelling(text, begin, end)):
                    spellings[spelling] = None
            parts.append(text[last:])
            new_text = "".join(parts)
            if new_text != text:
                segments[index] = seg.copy()
                _set_segment_text(segments[index], new_text, keep_wrap=True)
                count += 1
        if count:
            if not self.viewer._apply_edit(segments, _("Replace all")):
                return
            self._forget_match()
        message = ngettext("Replaced in {n} segment(s).", "Replaced in {n} segment(s).", count)
        if for_later:
            # Not in this transcript: keep what was typed.
            message += "\n\n" + self._remember(spellings if found else [needle], replacement)[1]
        messagebox.showinfo(_("Replace all"), message, parent=self)

    def destroy(self) -> None:  # type: ignore[override]
        # Clear the parent's reference so re-opening Ctrl+F builds a
        # fresh dialog instead of a stale one.
        try:
            if self.viewer._find_dialog is self:
                self.viewer._find_dialog = None
        except Exception:  # noqa: BLE001
            pass
        super().destroy()


_ResultDiscardDecisions = dict[tuple[int, str], tuple[object, object, str]]


def _result_discard_approved(
    decisions: _ResultDiscardDecisions, viewer: "TranscriptViewer", kind: str,
    pending: object, body: str,
) -> bool:
    approved = decisions.get((id(viewer), kind))
    return approved is not None and approved[0] is viewer and approved[1] is pending and approved[2] == body


def _ai_needs_discard(viewer: "TranscriptViewer", decisions: _ResultDiscardDecisions) -> bool:
    pending = getattr(viewer, "_ai_pending_result", None)
    if pending is None:
        return False
    from core.llm import SavedAIResult, ai_result_is_saved

    return isinstance(pending, SavedAIResult) and not (
        _result_discard_approved(decisions, viewer, "ai", pending, pending.text)
        or ai_result_is_saved(pending)
    )


def _bilingual_needs_discard(viewer: "TranscriptViewer", decisions: _ResultDiscardDecisions) -> bool:
    pending = getattr(viewer, "_pending_bilingual_save", None)
    if pending is None:
        return False
    from core.writers import bilingual_srt as _bsrt

    return not (
        _result_discard_approved(decisions, viewer, "bilingual", pending, getattr(pending, "body", ""))
        or _bsrt._valid_output(pending)
        or _bsrt._valid_recovery(pending)
    )


def _confirm_ai_discard(viewer: "TranscriptViewer", decisions: _ResultDiscardDecisions) -> bool:
    """Record an explicit discard of this exact response for this exit attempt."""
    pending = getattr(viewer, "_ai_pending_result", None)
    if pending is None:
        return True
    from core.llm import SavedAIResult

    if not isinstance(pending, SavedAIResult) or not _ai_needs_discard(viewer, decisions):
        return True
    body = pending.text
    state = getattr(viewer, "_ai_worker_state", None)
    if state is not None and not state.is_set():
        viewer._set_ai_buttons_busy(False)
    answer = messagebox.askyesno(
        _("Discard changes?"),
        _("A completed AI result has not been saved. Close anyway?"),
        parent=viewer, default="no",
    )
    if answer:
        decisions[(id(viewer), "ai")] = (viewer, pending, body)
    return answer


def _confirm_bilingual_discard(viewer: "TranscriptViewer", decisions: _ResultDiscardDecisions) -> bool:
    """Ask before closing the last in-memory copy of a completed translation."""
    pending = getattr(viewer, "_pending_bilingual_save", None)
    if not _bilingual_needs_discard(viewer, decisions):
        return True
    body = getattr(pending, "body", "")
    active = getattr(viewer, "_bilingual_worker_state", None)
    if active is not None and not active.is_set() and (
        getattr(viewer, "_bilingual_busy_state", None) is active
    ):
        viewer._set_ai_buttons_busy(False)
    answer = messagebox.askyesno(
        _("Discard changes?"),
        _("A completed translation has not been saved. Close anyway?"),
        parent=viewer, default="no",
    )
    if answer:
        decisions[(id(viewer), "bilingual")] = (viewer, pending, body)
    return answer


def _undecided_running_results(
    viewer: "TranscriptViewer", decisions: _ResultDiscardDecisions,
) -> list[tuple[str, object]]:
    running = []
    for kind, name in (("ai-running", "_ai_worker_state"), ("bilingual-running", "_bilingual_worker_state")):
        state = getattr(viewer, name, None)
        if state is not None and state.is_set() and not _result_discard_approved(
            decisions, viewer, kind, state, "",
        ):
            running.append((kind, state))
    return running


def _confirm_running_results(viewer: "TranscriptViewer", decisions: _ResultDiscardDecisions) -> bool:
    # A response can finish after the final close check. Keep its owner alive
    # unless the user explicitly accepts losing this exact in-flight task.
    for kind, state in _undecided_running_results(viewer, decisions):
        if not messagebox.askyesno(
            _("Discard changes?"),
            _("An AI task is still running. Close anyway? Its unsaved response may be lost."),
            parent=viewer, default="no",
        ):
            return False
        decisions[(id(viewer), kind)] = (viewer, state, "")
    return True


def _confirm_completed_results(
    viewers: Callable[[], list["TranscriptViewer"]], decisions: _ResultDiscardDecisions,
) -> bool:
    """Repeat after modal prompts until every current memory-only result is decided."""
    def live() -> list["TranscriptViewer"]:
        found = []
        for viewer in viewers():
            try:
                exists = getattr(viewer, "winfo_exists", None)
                if viewer._closing or (callable(exists) and not exists()):
                    continue
            except tk.TclError:
                continue
            found.append(viewer)
        return found

    while True:
        for viewer in live():
            try:
                if (not _confirm_ai_discard(viewer, decisions)
                        or not _confirm_bilingual_discard(viewer, decisions)
                        or not _confirm_running_results(viewer, decisions)):
                    return False
            except tk.TclError:
                try:
                    if viewer.winfo_exists():
                        return False
                except tk.TclError:
                    pass
        # A provider may have finished in an earlier viewer while a later
        # viewer's modal question ran the event loop. Do not miss that result.
        if not any(_ai_needs_discard(viewer, decisions) or _bilingual_needs_discard(viewer, decisions)
                   or _undecided_running_results(viewer, decisions)
                   for viewer in live()):
            return True


def refresh_ai_status(master: object) -> None:
    """Show the saved provider in every open AI panel before the next action."""
    if distribution.is_store_build():
        return
    for viewer in list(_OPEN_VIEWERS.values()):
        try:
            if viewer.master is master and not viewer._closing and viewer.winfo_exists():
                viewer._refresh_ai_status()
        except tk.TclError:
            continue  # A viewer closed while the settings dialog was open.


def _dirty_viewers() -> list["TranscriptViewer"]:
    """The open viewers that hold unsaved edits, in the order they were opened."""
    found: list[TranscriptViewer] = []
    for viewer in list(_OPEN_VIEWERS.values()):
        try:
            if viewer._closing or not viewer.winfo_exists() or not viewer._dirty:
                continue
        except tk.TclError:
            continue  # the window is already gone
        found.append(viewer)
    return found


def dirty_viewers() -> list["TranscriptViewer"]:
    """The open viewers that hold unsaved edits (for the app's exit)."""
    return _dirty_viewers()


def confirm_unsaved_before_exit(
    skip: "Collection[TranscriptViewer]" = (), *,
    result_decisions: _ResultDiscardDecisions | None = None,
    discarded_edits: list[tuple[object, object]] | None = None,
) -> bool:
    """Exit hook: Save / Discard / Cancel for every viewer with unsaved edits.

    False means the exit is cancelled (or a save failed) and the app stays as it is.
    One question per viewer, each in front and naming its file: a combined list could not
    say which transcript a Save or Discard applies to. Edits are never touched until the
    user answers, so Cancel at a later viewer leaves an earlier one saved or still dirty,
    as chosen. Completed results without a saved copy are checked independently of
    transcript edits. ``skip`` applies only to edits; ``result_decisions`` shares exact
    result approvals between checks within one app-exit attempt.
    """
    # Transcript-edit decisions and completed-result decisions are independent.
    # The app shares only decisions made during this one exit attempt.
    decisions = result_decisions if result_decisions is not None else {}
    viewers = lambda: list(_OPEN_VIEWERS.values())
    # Editing replaces the list of segments. Hold the exact list while a
    # decision is in use, including during another viewer's modal question.
    approved = {id(v): v.segments for v in skip}
    while True:
        if not _confirm_completed_results(viewers, decisions):
            return False
        if any(viewer._keep_open_for_cue_draft() for viewer in viewers()):
            return False
        pending = _dirty_viewers()
        dirty = [v for v in pending if approved.get(id(v)) is not v.segments]
        if not dirty:
            if discarded_edits is not None:
                # A later Save retires the old decision, even if Undo
                # brings that exact list of segments back on the next wait.
                discarded_edits[:] = [(v, v.segments) for v in pending]
            return True
        names = [os.path.normcase(os.path.basename(v.json_path)) for v in dirty]
        for viewer in dirty:
            show_folder = names.count(os.path.normcase(os.path.basename(viewer.json_path))) > 1
            try:
                revision = viewer.segments
                if not viewer._confirm_exit(show_folder):
                    return False
                if viewer._dirty:
                    if viewer.segments is not revision:
                        return False
                    approved[id(viewer)] = revision
                else:
                    approved.pop(id(viewer), None)
            except tk.TclError:
                # A closed viewer already asked about its edits. A failed
                # question in an open window must keep the app open.
                logger.warning("Exit question for %s failed", viewer.json_path, exc_info=True)
                try:
                    if viewer.winfo_exists():
                        return False
                except tk.TclError:
                    pass


EXIT_EXPORT_WAIT_S = 30.0


def unfinished_files() -> list[str]:
    """New documents and clips that are still being written."""
    return [job.path for job in _FILE_JOBS if not job.finished.is_set()]


def finish_exports_before_exit(
    timeout: float = EXIT_EXPORT_WAIT_S,
    on_wait: "Callable[[int], None] | None" = None,
    pump: "Callable[[], None] | None" = None,
) -> list[str]:
    """Exit hook: let the export rebuilds, new documents and clips of every viewer finish,
    within ``timeout``.

    The process ends with ``os._exit`` right after the app's teardown, which kills the
    worker threads, so a Word file still being rebuilt would keep its old text without a
    word (a viewer closed meanwhile counts too). The transcripts are already saved: this only
    waits (up to ``timeout`` seconds in all, never for ever), calling ``on_wait(jobs still running)`` and ``pump()`` (the
    window's event loop, so it does not look frozen) every 100 ms. Returns the exports
    that were NOT rebuilt when the time ran out (also logged), empty when all finished; new
    files among them are in :func:`unfinished_files`.
    """
    deadline = time.monotonic() + timeout
    from app.dialogs import viewer_speakers
    viewer_speakers.stop_for_exit(timeout)
    if "app.dialogs.viewer_voices" in sys.modules:
        from app.dialogs import viewer_voices
        viewer_voices.stop_for_exit(timeout)
    while True:
        # Read again each time: a new document that a Save overtook is rebuilt afterwards. With
        # an event loop a job counts until its result was told (and that rebuild was started).
        viewers = [v for v in _EXPORTING if not v._export_idle.is_set()]
        jobs = [job for job in _FILE_JOBS if pump is not None or not job.finished.is_set()]
        if not (viewers or jobs) or time.monotonic() >= deadline:
            break
        if on_wait is not None:
            on_wait(len(viewers) + len(jobs))
        if pump is not None:
            try:
                pump()
            except tk.TclError:
                pump = None
        time.sleep(0.1)
    left: list[str] = []
    for viewer in viewers:
        left.extend(sorted(viewer._export_remaining))
    _EXPORTING[:] = [v for v in _EXPORTING if not v._export_idle.is_set()]
    if left:
        logger.warning(
            "Exiting before these exports were rebuilt (they keep the old text): %s",
            ", ".join(left),
        )
    new = unfinished_files()
    if new:
        logger.warning("Exiting before these files were saved: %s", ", ".join(new))
    return left + new


def _is_json_file(path: str) -> bool:
    """Whether the file holds JSON. An unreadable one counts: the viewer says why."""
    try:
        with open(path, "rb") as f:
            # A look at the start keeps an hour of audio out of the memory.
            if not f.read(4096).removeprefix(b"\xef\xbb\xbf").lstrip().startswith((b"[", b"{")):
                return False
            f.seek(0)
            json.loads(f.read().decode("utf-8-sig"))
    except ValueError:  # not text, or text that is not JSON
        return False
    except (OSError, RecursionError):
        pass
    return True


def _locate_hit(viewer: TranscriptViewer, hit: SearchHit) -> tuple[float | None, int | None]:
    """Use the actual open revision, including unsaved edits and repeated OCR cues."""
    cues = viewer.segments
    lines = hit.passage_lines or (hit.text,)

    def matches(i: int) -> bool:
        return 0 <= i <= len(cues) - len(lines) and all(
            _seg_text(cues[i + offset]).strip() == line for offset, line in enumerate(lines)
        )

    index = hit.segment_index
    if matches(index) and _seg_float(cues[index], "start") == hit.start_seconds:
        return hit.start_seconds, index
    candidates = (i for i in range(len(cues)) if matches(i))
    first = next(candidates, None)
    if first is not None and next(candidates, None) is None:
        return _seg_float(cues[first], "start"), first
    notify(viewer, _("Transcript changed on disk"), "warning")
    return None, None


def open_viewer(
    master: "tk.Tk | tk.Toplevel",
    json_path: Optional[str] = None,
    initial_seek_seconds: float | None = None,
    language: str | None = None,
    media_path: str | None = None,
    *,
    playback_path: str | None = None,
    allow_media_guess: bool = True,
    initial_segment_index: int | None = None,
    search_hit: SearchHit | None = None,
    output_paths: list[str] | None = None,
    activate: bool = True,
    prepared: PreparedTranscript | None = None,
) -> "TranscriptViewer | None":
    """Open the viewer, or bring forward the one already showing this JSON.

    If ``json_path`` is None, prompt the user to pick one.
    ``initial_seek_seconds``, when given, seeks the media and selects
    the nearest segment on open — used by the search dialog's "Open at
    result" action. ``language`` is the transcript's language when the
    caller knows it (``TranscriptViewer.language``). ``media_path`` is the
    task's real source; when it is missing on disk the viewer looks for
    media next to the JSON if allowed. The playback path can point to a
    repaired copy of the source audio. Returns the viewer, or None when
    nothing was opened.
    """
    manual_selection = json_path is None
    if json_path is None:
        chosen = filedialog.askopenfilename(
            title=_("Open transcript JSON"),
            filetypes=[(_("Transcript JSON"), "*.json"), (_("All files"), "*.*")],
            parent=master,
        )
        if not chosen:
            return None
        json_path = chosen
    if prepared is None and not os.path.isfile(json_path):
        messagebox.showerror(
            _("Transcript missing"),
            _("That JSON file does not exist:\n{path}", path=json_path),
            parent=master,
        )
        return None
    # A damaged .json goes on: the viewer says that it could not be read.
    if not json_path.lower().endswith(".json") and not _is_json_file(json_path):
        messagebox.showerror(
            _("Failed to load transcript"),
            _("This file is not a transcript. Pick the .json file next to your audio or video."),
            parent=master,
        )
        return None
    from core.history import HistoryDB

    history = getattr(master, "history", None)
    # A history lookup by path would reattach an unrelated replacement to
    # the old recording and its exports.
    if prepared is None and isinstance(history, HistoryDB):
        try:
            recorded_path = os.path.normpath(json_path)
            recorded = history.outputs_for_transcript(recorded_path)
            if recorded is None and recorded_path != json_path:
                recorded_path = json_path
                recorded = history.outputs_for_transcript(recorded_path)
            if recorded is not None:
                output_paths = recorded
                if not media_path:
                    media_path = history.media_for_transcript(recorded_path)
        except sqlite3.Error:
            logger.warning("Could not look up transcript exports", exc_info=True)
            if output_paths is None:
                output_paths = []  # Never adopt unverified neighbors on a database error.
    if output_paths is not None:
        allow_media_guess = False
    key = prepared.key if prepared is not None else _viewer_key(json_path)
    existing = _OPEN_VIEWERS.get(key)
    if existing is None and prepared is not None and prepared.alias is not None:
        alias, observed = prepared.alias
        candidate = _OPEN_VIEWERS.get(alias)
        if (candidate is not None and id(candidate) == observed and prepared.stamp is not None
                and candidate._disk_stamp == prepared.stamp):
            key, existing = alias, candidate
    if existing is not None:
        try:
            alive = bool(existing.winfo_exists())
        except tk.TclError:
            alive = False
        if alive:
            if prepared is not None:
                # A folder hit may seek a matching session, never retarget an editor.
                if search_hit is not None:
                    if (getattr(existing, "_library_pair", None) != getattr(search_hit, "pair_id", None)
                            or existing._disk_stamp != prepared.stamp or existing.media_path != prepared.media
                            or existing._dirty):
                        notify(existing, _("Close transcript first."), "warning")
                    else:
                        seconds, index = _locate_hit(existing, search_hit)
                        if seconds is not None and (not existing._ear or existing._ear.leave(seconds)):
                            existing._seek_to(seconds)
                            existing._select_segment_near(seconds, index)
                # Never change the source of an existing editing session.
                if activate and isinstance(master, tk.Misc):
                    _focus_on_open(existing, existing)
                if existing._disk_stamp != prepared.stamp:
                    notify(existing, _("The saved transcript changed. Close this window and reopen the transcript."), "warning")
                return existing
            if search_hit is not None:
                initial_seek_seconds, initial_segment_index = _locate_hit(existing, search_hit)
            if (initial_seek_seconds is not None and (ear := existing.__dict__.get("_ear"))
                    and not ear.leave(initial_seek_seconds)):
                return existing
            if manual_selection and output_paths is None:
                existing._confirm_legacy_exports = True
            previous_source = getattr(existing, "media_path", None)
            if (not allow_media_guess and (media_path or previous_source)) or (
                media_path and os.path.isfile(media_path)
            ):
                existing._use_search_source(media_path)
            elif media_path:
                existing._comparison_media_path = media_path
            if playback_path:
                existing._comparison_repair_path = playback_path
                if existing.media_path is None:
                    existing.media_path = _managed_repair_path(playback_path)
                    if existing.media_path:
                        existing._export_source = share_page.export_source(existing.media_path)
                        existing._refresh_media_label()
                        existing._init_vlc_player()
            rescan = previous_source != getattr(existing, "media_path", None)
            if output_paths is not None and tuple(output_paths) != existing._output_paths:
                existing._output_paths = tuple(output_paths)
                rescan = True
            if rescan and not existing._export_running and existing._disk_stamp == _file_stamp(json_path):
                existing._synced_siblings = {}
                existing._sibling_plan = {}
                existing._sibling_unchecked = set()
                existing._scan_siblings(json.dumps(getattr(existing, "_saved_segments", existing.segments)))
            if language and not existing.language:
                existing.language = language
                existing._refresh_quality()
            if activate and isinstance(master, tk.Misc):
                _focus_on_open(existing, existing)
            if initial_seek_seconds is not None:
                existing._seek_to(initial_seek_seconds)
                existing._select_segment_near(initial_seek_seconds, initial_segment_index)
            return existing
        _OPEN_VIEWERS.pop(key, None)
    viewer = TranscriptViewer(
        master, json_path, media_path=media_path,
        initial_seek_seconds=None if search_hit else initial_seek_seconds,
        language=language, playback_path=playback_path,
        allow_media_guess=allow_media_guess,
        initial_segment_index=initial_segment_index,
        output_paths=output_paths,
        confirm_legacy_exports=manual_selection and output_paths is None,
        prepared=prepared,
    )
    if search_hit is not None:
        if prepared is not None:
            viewer._library_pair = getattr(search_hit, "pair_id", None)
        seconds, index = _locate_hit(viewer, search_hit)
        if seconds is not None:
            viewer._seek_to(seconds)
            viewer._select_segment_near(seconds, index)
    if activate and isinstance(master, tk.Misc):
        _focus_on_open(viewer, viewer)
    return viewer
