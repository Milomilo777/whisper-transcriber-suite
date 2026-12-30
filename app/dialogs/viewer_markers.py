"""Preview a fixed selection before publishing point markers."""
from __future__ import annotations

import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any

from app import rtl_layout
from app.dialogs import viewer_exports
from app.i18n import _, plain, reading_order
from app.widgets.reading_text import begins_rtl
from app.widgets.error_dialog import show_error
from app.widgets.notice import notify
from core.paths import save_suggestion, windows_io_path
from core.timeline_markers import RATES, EdlLabelError, Plan

STARTS = {".edl": "01:00:00:00", ".fcpxml": "00:00:00:00"}
FORMATS = {"LosslessCut CSV": ".csv", "DaVinci Resolve EDL": ".edl", "Final Cut Pro XML": ".fcpxml"}


def preview_text(plan: Plan) -> str:
    lines = []
    for p in plan.points:
        minutes, seconds = divmod(int(p.seconds), 60)
        hours, minutes = divmod(minutes, 60)
        warning = "⚠ " if p.frame in plan.collisions else ""
        label = reading_order(p.label, rtl=begins_rtl(p.label))
        lines.append(f"{hours}:{minutes:02}:{seconds:02}  {warning}{label}")
    return "\n".join(lines)


def selection(viewer: Any, chapters: bool) -> list[tuple[Any, Any]]:
    if chapters:
        return [(c.get("start"), c.get("title") or plain(_("Chapter {number}", number=i)))
                for i, c in enumerate(viewer.chapters, 1)]
    return [(c.get("start"), c.get("text")) for c in viewer.segments if c.get("marked") is True]


def publish(path: str, plan: Plan) -> None:
    target = Path(windows_io_path(path))
    if os.path.lexists(target):
        raise FileExistsError
    viewer_exports.write_atomically(str(target), plan.render(target.suffix.lower()), create_only=True)


def save(viewer: Any, plan: Plan, ext: str) -> bool:
    stem = os.path.splitext(viewer.json_path)[0]
    path = filedialog.asksaveasfilename(
        parent=viewer, title=_("Save timeline markers…"), initialdir=os.path.dirname(stem),
        initialfile=save_suggestion(os.path.basename(stem), ".markers" + ext),
        defaultextension=ext, filetypes=[(ext[1:].upper(), "*" + ext)], confirmoverwrite=False)
    if not path or viewer._closing:
        return False
    if not path.lower().endswith(ext):
        path += ext
    error = None

    def work() -> None:
        nonlocal error
        try:
            publish(path, plan)
        except Exception as exc:
            error = exc

    def done() -> None:
        parent = viewer.master if viewer._closing else viewer
        if isinstance(error, FileExistsError):
            show_error(parent, _("Save failed"), _("That file already exists. Choose another name."))
        elif error:
            show_error(parent, _("Save failed"), os.path.basename(path), detail=str(error))
        else:
            notify(parent, _("Saved {name}", name=os.path.basename(path)), "info")

    viewer._run_file_job(work, "marker-export", done, path)
    return True


def open_dialog(viewer: Any) -> None:
    if viewer._closing:
        return
    win = tk.Toplevel(viewer)
    win.transient(viewer)
    win.title(_("Save timeline markers…"))
    box = ttk.Frame(win, padding=12)
    box.pack(fill="both", expand=True)
    box.columnconfigure(1, weight=1)
    box.rowconfigure(2, weight=1)
    source = ttk.Combobox(box, state="readonly", values=(_("Marked lines"), _("Chapters")), width=16)
    source.current(0 if selection(viewer, False) or not viewer.chapters else 1)
    source.grid(row=0, column=0, sticky="ew")
    output = ttk.Combobox(box, state="readonly", values=tuple(FORMATS), width=24)
    output.current(0)
    output.grid(row=0, column=1, sticky="ew")
    clock = ttk.Frame(box)
    clock.grid(row=1, columnspan=2, sticky="ew", pady=4)
    clock.columnconfigure(1, weight=1)
    ttk.Label(clock, text=_("Frame rate")).grid(row=0, column=0, sticky="w", padx=4)
    rate = ttk.Combobox(clock, values=tuple(RATES), state="readonly")
    rate.set("25")
    rate.grid(row=0, column=1, sticky="ew")
    ttk.Label(clock, text=_("Start timecode")).grid(row=1, column=0, sticky="w", padx=4)
    starts = STARTS.copy()
    first = tk.StringVar(win)
    entry = ttk.Entry(clock, textvariable=first)
    entry.grid(row=1, column=1, sticky="ew")
    preview = tk.Text(box, width=52, height=8, wrap="word", takefocus=True)
    preview.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=8)
    scroll = ttk.Scrollbar(box, command=preview.yview)
    scroll.grid(row=2, column=2, sticky="ns")
    preview.configure(yscrollcommand=scroll.set)
    for widget in (preview, rate, entry):
        rtl_layout.keep_ltr(widget)
    note = ttk.Label(box, wraplength=340)
    note.grid(row=3, columnspan=2)
    buttons = ttk.Frame(box)
    buttons.grid(row=4, columnspan=2, sticky="ew")
    plan = None

    def refresh(*args: Any) -> None:
        nonlocal plan
        plan = None
        marks = selection(viewer, source.current() == 1)
        ext = FORMATS[output.get()]
        try:
            if ext == ".csv":
                plan = Plan.make(marks)
            else:
                starts[ext] = first.get()
                plan = Plan.make(marks, rate.get(), first.get())
                if ext == ".edl":
                    plan.check_edl()
        except ValueError as exc:
            plan = None
            if not marks:
                text = _("No results")
            elif ext == ".edl" and isinstance(exc, EdlLabelError):
                text = _("EDL cannot save this label. Choose another format.") + "\n" + str(exc)
            else:
                text = _("Invalid time range") + "  " + str(exc)
        else:
            text = preview_text(plan)
        status = _("LosslessCut trims outer spaces.") if plan and ext == ".csv" and plan.csv_trims else ""
        note.configure(text=status)
        preview.configure(state="normal")
        preview.delete("1.0", "end")
        preview.insert("1.0", text)
        preview.configure(state="disabled")
        submit.configure(state="normal" if plan else "disabled")

    def submit_plan() -> None:
        if plan and save(viewer, plan, FORMATS[output.get()]):
            if win.winfo_exists():
                win.destroy()

    def change_format(event: Any = None) -> None:
        ext = FORMATS[output.get()]
        if ext == ".csv":
            clock.grid_remove()
            refresh()
        else:
            clock.grid()
            first.set(starts[ext])

    ttk.Button(buttons, text=_("Cancel"), command=win.destroy).pack(side="right")
    submit = ttk.Button(buttons, text=_("Save"), style="Accent.TButton", command=submit_plan)
    submit.pack(side="right")
    source.bind("<<ComboboxSelected>>", refresh)
    output.bind("<<ComboboxSelected>>", change_format)
    rate.bind("<<ComboboxSelected>>", refresh)
    first.trace_add("write", refresh)
    win.bind("<Escape>", lambda event: win.destroy())
    if rtl_layout.active():
        rtl_layout.mirror_window(win)
    change_format()
    win.grab_set()
    output.focus_set()
