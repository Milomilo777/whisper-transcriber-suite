"""Review extracted pictures in the transcript viewer without losing cue identity."""
from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path
from threading import Event
import tkinter as tk
from tkinter import ttk
from typing import TYPE_CHECKING

from PIL import Image

from app import mac_native, rtl_layout
from app.dialogs import transcript_viewer as tv, viewer_recovery
from core._threads import safe_thread
from app.dpi import px
from app.i18n import _, pgettext
from app.theme import fonts, script_fonts, tokens
from app.widgets.platform import reveal_label
from app.widgets.reading_text import EditView

if TYPE_CHECKING:
    from core.picture_subtitles import Result


def open_review(app: tk.Tk | tk.Toplevel, result: Result) -> tv.TranscriptViewer:
    return tv.TranscriptViewer(app, str(result.paths[0]), pictures=result, allow_media_guess=False)


def recovery_store(result: Result) -> viewer_recovery.Recovery:
    # Never load a text edit onto a different object, language or forced subset.
    digest = hashlib.sha256(repr((result.identity, result.track)).encode())
    for row in result.rows:
        digest.update(repr(tuple(row[k] for k in ("start", "end", "x", "y", "w", "h", "text"))).encode())
    return viewer_recovery.Recovery(str(result.source), (0, 0, digest.digest()))


class PictureReview:
    def __init__(self, viewer: tv.TranscriptViewer, result: Result) -> None:
        self.viewer = v = viewer
        self.result = result
        self.index: int | None = None
        self.photo: tk.PhotoImage | None = None
        v.segments = [dict(row, marked=row["doubtful"]) for row in result.rows]
        gap = tokens.SPACE_SM
        outer = ttk.Frame(v, padding=tokens.SPACE_MD)
        outer.pack(fill="both", expand=True)
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(0, gap))
        ttk.Label(bar, text=_("Search:")).pack(side="left")
        v.search_var = tk.StringVar(v)
        ttk.Entry(bar, textvariable=v.search_var, width=18).pack(side="left", padx=gap)
        ttk.Button(bar, text=pgettext("button", "Clear"), command=lambda: v.search_var.set("")).pack(side="left")
        v._marked_only = tk.BooleanVar(v)
        v._star = ttk.Checkbutton(bar, text=_("Marked lines"), variable=v._marked_only, command=self.refresh)
        v._star.pack(side="left", padx=gap)
        ttk.Button(bar, text=reveal_label(_("Open folder")), command=v._open_json_folder).pack(side="right")
        self.saved = ttk.Label(outer, anchor="w", width=1)
        rtl_layout.keep_ltr(self.saved)
        self.saved.pack(side="bottom", fill="x", pady=(gap, 0))
        self.show_paths(result.paths)

        body = ttk.PanedWindow(outer, orient="horizontal")
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body)
        right = ttk.Frame(body, padding=gap)
        body.add(left, weight=3)
        body.add(right, weight=2)
        rtl_layout.mirror_panes(body)
        v._reading_enabled = tk.BooleanVar(v)
        v._reveal_selection = True
        v._reading_scroll = v._build_cue_tree(left)
        v.tree.configure(selectmode="browse", yscrollcommand=v._on_tree_scroll)
        v.tree.column("time", width=px(112))
        v.tree.bind("<Configure>", v._on_tree_resize)
        v.tree.bind(rtl_layout.COLUMNS_FITTED, v._on_columns_fitted)
        v.tree.bind("<<TreeviewSelect>>", lambda e: self.select())
        v._show_speaker_column()
        nav = ttk.Frame(left)
        nav.grid(row=1, column=0, columnspan=2, pady=(gap, 0))
        ttk.Button(nav, text=_("Back"), command=lambda: self.step(-1)).pack(side="left")
        self.count = ttk.Label(nav)
        self.count.pack(side="left", padx=gap)
        ttk.Button(nav, text=_("Next"), command=lambda: self.step(1)).pack(side="left")

        self.save_button = ttk.Button(right, text=_("Save positioned subtitles"), style="Accent.TButton",
                                      command=v._save_changes, state="disabled")
        self.save_button.pack(side="bottom", fill="x", pady=(gap, 0))
        self.editor = pane = ttk.Frame(right)
        pane.pack(fill="both", expand=True)
        ttk.Label(pane, text=_("Original"), font=fonts.font(pane, "strong")).pack(anchor="w")
        self.image = ttk.Label(pane, anchor="center", width=1)
        self.image.pack(fill="x", pady=(gap, tokens.SPACE_LG))
        self.image.bind("<Configure>", lambda e: self.preview(e.width))
        pos = ttk.Frame(pane)
        pos.pack(side="bottom", fill="x", pady=(gap, 0))
        self.x, self.y = tk.StringVar(v), tk.StringVar(v)
        self.coords = []
        for label, variable in (("X", self.x), ("Y", self.y)):
            ttk.Label(pos, text=label).pack(side="left")
            spin = ttk.Spinbox(pos, width=6, from_=0, textvariable=variable)
            rtl_layout.keep_ltr(spin)
            spin.pack(side="left", padx=gap)
            variable.trace_add("write", lambda *_: self.capture())
            self.coords.append(spin)
        self.resolution = ttk.Label(pos)
        self.resolution.pack(side="right")
        self.screen = tk.Canvas(pane, background=tokens.CAPTION_BG, highlightthickness=0)
        rtl_layout.keep_ltr(self.screen)
        self.screen.pack(side="bottom", pady=gap)
        ttk.Label(pane, text=_("Edit text"), font=fonts.font(pane, "strong")).pack(anchor="w")
        self.box = tk.Text(pane, width=1, height=4, wrap="word", undo=True, maxundo=32, padx=gap, pady=gap)
        script_fonts.use_text_font(self.box)
        self.box.pack(fill="both", expand=True, pady=(gap, 0))
        self.edit_view = EditView(self.box)
        self.box.bind("<<Modified>>", lambda e: self.capture(), add="+")
        v.search_var.trace_add("write", lambda *_: self.refresh())
        self.store = recovery_store(result)
        self.last = v.segments
        self.ready = Event()
        self.found: viewer_recovery.Snapshot | None = None
        safe_thread(self.read_draft, name="picture-draft")
        self.timer = v.after(100, self.tick)

    def read_draft(self) -> None:
        try:
            self.found = self.store.read()
        finally:
            self.ready.set()

    def tick(self) -> None:
        v = self.viewer
        if v._closing:
            return
        if self.ready.is_set() and self.found:
            edits = self.found[0]
            self.found = None
            if not v._dirty and len(edits) == len(v.segments) and all(
                    isinstance(e.get("text"), str) and all(isinstance(e.get(k), (str, int)) for k in ("x", "y"))
                    for e in edits):
                before = v.segments
                recover = tv.messagebox.askyesno(_("Unsaved transcript edits"),
                                                 _("Recover the unsaved corrections?"), parent=v)
                if before is v.segments and not v._closing:
                    if recover:
                        self.store.accepted = True
                        self.index = None
                        v.segments = [dict(row, text=e["text"], x=e["x"], y=e["y"])
                                      for row, e in zip(before, edits)]
                        self.changed()
                        self.refresh()
                    else:
                        self.store.decline()
        self.snapshot()
        if self.store.failed:
            self.saved.configure(text=_("Could not update the recovery copy. Save your changes."))
        if not v._closing:
            self.timer = v.after(1000, self.tick)

    def snapshot(self) -> None:
        v = self.viewer
        if v._dirty and (v.segments is not self.last or self.store.failed):
            self.last = v.segments
            self.store.submit([{key: row[key] for key in ("text", "x", "y")} for row in v.segments], None)

    def show_paths(self, paths: list[Path]) -> None:
        self.saved.configure(text=_("Saved {name}", name="  ·  ".join(p.name for p in paths)))

    def refresh(self) -> None:
        v = self.viewer
        self.capture()
        v._populate_listbox()
        indices = v.filtered_indices
        if indices:
            self.go(self.index if self.index in indices else next(
                (i for i in indices if v.segments[i]["marked"]), indices[0]))
        else:
            self.index = None
            self.editor.pack_forget()
            self.count.configure(text="0 / 0")

    def step(self, delta: int) -> None:
        indices = self.viewer.filtered_indices
        if self.index is not None:
            self.go(indices[(indices.index(self.index) + delta) % len(indices)])

    def go(self, index: int) -> None:
        tree = self.viewer.tree
        tree.focus(str(index))
        tree.selection_set(str(index))
        tree.see(str(index))
        self.select()

    def select(self) -> None:
        v = self.viewer
        if not (items := v.tree.selection()):
            return
        index = int(items[0])
        self.count.configure(text=f"{v.filtered_indices.index(index) + 1} / {len(v.filtered_indices)}")
        if index == self.index:
            return
        self.capture()
        self.index = None  # Ignore field notifications while switching cues.
        row = v.segments[index]
        self.editor.pack(fill="both", expand=True)
        self.box.delete("1.0", "end")
        self.box.insert("1.0", row["text"])
        self.box.edit_reset()
        self.edit_view.follow()
        self.resolution.configure(text=f"{row['width']} × {row['height']}")
        self.coords[0].configure(to=row["width"] - row["w"])
        self.coords[1].configure(to=row["height"] - row["h"])
        self.x.set(str(row["x"]))
        self.y.set(str(row["y"]))
        self.index = index
        self.placement()
        self.preview(self.image.winfo_width())

    def placement(self) -> None:
        if self.index is None:
            return
        row = self.viewer.segments[self.index]
        width, height = row["width"], row["height"]
        scale = min(px(200) / width, px(112) / height)
        self.screen.configure(width=round(width * scale), height=round(height * scale))
        self.screen.delete("all")
        try:
            x, y = int(row["x"]), int(row["y"])
        except ValueError:
            return
        if 0 <= x <= width - row["w"] and 0 <= y <= height - row["h"]:
            self.screen.create_rectangle(x * scale, y * scale, (x + row["w"]) * scale,
                                         (y + row["h"]) * scale, fill=tokens.CAPTION_FG, outline=tokens.CAPTION_FG)

    def preview(self, width: int) -> None:
        if self.index is None or width < 2:
            return
        with Image.open(BytesIO(self.viewer.segments[self.index]["png"])) as image:
            image.thumbnail((width, px(160)), Image.Resampling.LANCZOS)
            out = BytesIO()
            image.save(out, format="PNG")
        self.photo = tk.PhotoImage(master=self.viewer, data=out.getvalue())
        self.image.configure(image=self.photo)

    def capture(self) -> None:
        if self.index is None:
            return
        v = self.viewer
        row = v.segments[self.index]
        text = self.box.get("1.0", "end-1c")
        x, y = self.x.get(), self.y.get()
        if (text, x, y) == (row["text"], str(row["x"]), str(row["y"])):
            return
        # Exit decisions and background saves belong to exactly one revision.
        v.segments = v.segments.copy()
        v.segments[self.index] = dict(row, text=text, x=x, y=y)
        if (x, y) != (str(row["x"]), str(row["y"])):
            self.placement()
        self.changed()
        if text != row["text"] and v.tree.exists(str(self.index)):
            v._cut_rows.discard(self.index)
            v.tree.set(str(self.index), "text", v._row_for_cell(tv._cue_row_text(text)))

    def changed(self) -> None:
        self.viewer._dirty = True
        self.viewer.title("* " + self.viewer._title)
        self.save_button.state(["!disabled"])

    def save(self) -> None:
        from core import picture_subtitles

        v = self.viewer
        self.capture()
        if v._file_jobs or not v._dirty:
            return
        revision = v.segments
        rows = [row.copy() for row in revision]
        for i, row in enumerate(rows):
            del row["marked"]
            for axis, size, dimension, widget in (("x", "w", "width", self.coords[0]),
                                                  ("y", "h", "height", self.coords[1])):
                limit = row[dimension] - row[size]
                raw = str(row[axis])
                if not raw.isdecimal() or len(raw) > 9 or int(raw) > limit or not row["text"].strip():
                    v._marked_only.set(False)
                    v.search_var.set("")
                    self.go(i)
                    (widget if row["text"].strip() else self.box).focus_set()
                    tv.show_error(v, _("Could not save subtitles"),
                                  f"{axis.upper()}   0 – {limit}" if row["text"].strip() else _("Edit text"))
                    return
                row[axis] = int(raw)

        paths: list[Path] = []
        finished = tk.BooleanVar(v)

        def work() -> None:
            try:
                paths.extend(picture_subtitles.publish(self.result, rows))
            except Exception:
                tv.logger.warning("Picture subtitle save failed", exc_info=True)

        self.saved.configure(text=_("Saving…"))
        v._run_file_job(work, "picture-save", lambda: finished.set(True))
        # Keep Tk responsive. The viewer's close and app-exit paths both
        # require a definite save outcome before they release this revision.
        v.wait_variable(finished)
        self.capture()
        if not paths:
            self.saved.configure(text=_("Unsaved edits"))
            tv.show_error(v, _("Save failed"), _("Could not save subtitles"))
            return
        self.show_paths(paths)
        v.json_path = str(paths[0])
        mac_native.set_title_path(v, v.json_path)
        v._title = _("Transcript — {name}", name=paths[0].name)
        v.title("* " + v._title)
        if v.segments is revision:
            self.store.submit(None, None)
            v._dirty = False
            v.title(v._title)
            self.save_button.state(["disabled"])
