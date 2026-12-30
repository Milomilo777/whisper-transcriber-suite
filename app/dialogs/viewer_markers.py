"""Preview a fixed selection before publishing point markers."""
from __future__ import annotations

import json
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
from core.timeline_markers import RATES, Plan, restore

MAX_BACKUP = 16 * 1024 * 1024


def read_plan(path: str) -> Plan:
    with open(windows_io_path(path), "rb") as stream:
        data = stream.read(MAX_BACKUP + 1)
    if len(data) > MAX_BACKUP:
        raise ValueError
    return restore(data)


def selection(viewer: Any, chapters: bool) -> list[tuple[Any, Any]]:
    if chapters:
        return [(c.get("start"), c.get("title") or plain(_("Chapter {number}", number=i)))
                for i, c in enumerate(viewer.chapters, 1)]
    return [(c.get("start"), c.get("text")) for c in viewer.segments if c.get("marked") is True]


def publish(path: str, plan: Plan) -> None:
    target = Path(windows_io_path(path))
    if os.path.lexists(target):
        raise FileExistsError
    backup = str(target) + ".markers"
    data = plan.snapshot()
    if len(data) > MAX_BACKUP:
        raise ValueError
    viewer_exports.write_atomically(backup, data, create_only=True)
    frozen = read_plan(backup)
    if frozen != plan:
        raise ValueError
    viewer_exports.write_atomically(str(target), frozen.render(target.suffix.lower()), create_only=True)


def save(viewer: Any, plan: Plan, ext: str, origin: str = "") -> bool:
    stem = os.path.splitext(origin or viewer.json_path)[0]
    path = filedialog.asksaveasfilename(
        parent=viewer, title=_("Save timeline markers…"), initialdir=os.path.dirname(stem),
        initialfile=save_suggestion(os.path.basename(stem), (".2" if origin else ".markers") + ext),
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


def recover(viewer: Any, win: tk.Toplevel) -> None:
    path = filedialog.askopenfilename(parent=win, filetypes=[(".markers", "*.markers")])
    if not path or viewer._closing:
        return
    plan = None

    def work() -> None:
        nonlocal plan
        try:
            plan = read_plan(path)
        except Exception:
            pass

    def done() -> None:
        if viewer._closing or not win.winfo_exists():
            return
        if plan is None:
            show_error(win, _("Save failed"), os.path.basename(path))
        else:
            win.destroy()
            open_dialog(viewer, plan, os.path.splitext(path)[0])

    viewer._run_file_job(work, "marker-read", done)


def open_dialog(viewer: Any, frozen: Plan | None = None, origin: str = "") -> None:
    if viewer._closing:
        return
    win = tk.Toplevel(viewer)
    win.transient(viewer)
    win.title(os.path.basename(origin) or _("Save timeline markers…"))
    box = ttk.Frame(win, padding=10)
    box.pack(fill="both", expand=True)
    box.columnconfigure(1, weight=1)
    box.rowconfigure(3, weight=1)
    source = ttk.Combobox(box, state="readonly", values=(_("Marked lines"), _("Chapters")), width=16)
    source.current(0 if selection(viewer, False) or not viewer.chapters else 1)
    if not frozen:
        source.grid(row=0, column=0, sticky="ew")
    output = ttk.Combobox(box, state="readonly", values=("LosslessCut CSV", "Final Cut Pro XML"))
    output.current(int(origin.lower().endswith(".fcpxml")))
    output.grid(row=0, column=1, sticky="ew")
    ttk.Label(box, text=_("Frame rate")).grid(row=1, column=0, sticky="w")
    rate = ttk.Combobox(box, values=tuple(RATES), state="disabled" if frozen else "readonly")
    rate.set(frozen.rate if frozen else "25")
    rate.grid(row=1, column=1, sticky="ew")
    ttk.Label(box, text=_("First frame")).grid(row=2, column=0, sticky="w")
    first = tk.StringVar(win, str(frozen.first if frozen else 0))
    entry = ttk.Entry(box, textvariable=first, state="readonly" if frozen else "normal")
    entry.grid(row=2, column=1, sticky="ew")
    preview = tk.Text(box, width=52, height=8, wrap="word", takefocus=True)
    preview.grid(row=3, column=0, columnspan=2, sticky="nsew", pady=6)
    scroll = ttk.Scrollbar(box, command=preview.yview)
    scroll.grid(row=3, column=2, sticky="ns")
    preview.configure(yscrollcommand=scroll.set)
    for widget in (preview, rate, entry):
        rtl_layout.keep_ltr(widget)
    note = ttk.Label(box, wraplength=340)
    note.grid(row=4, columnspan=2)
    buttons = ttk.Frame(box)
    buttons.grid(row=5, columnspan=2, sticky="ew")
    plan = None

    def refresh(*args: Any) -> None:
        nonlocal plan
        plan = None
        marks = selection(viewer, source.current() == 1) if not frozen else []
        try:
            if not first.get().isdecimal():
                raise ValueError
            plan = frozen or Plan.make(marks, rate.get(), int(first.get()))
        except ValueError as exc:
            text = _("Invalid time range") + "  " + str(exc) if marks else _("No results")
        else:
            text = "\n".join(
                f"{p.seconds}s → {p.frame} {'⚠' if p.frame in plan.collisions else ''}  "
                + reading_order(json.dumps(p.label, ensure_ascii=False), rtl=begins_rtl(p.label))
                for p in plan.points)
        status = _("Also saves a .markers recovery copy.")
        if plan and output.current() == 0 and plan.csv_trims:
            status += "\n" + _("LosslessCut trims outer spaces.")
        note.configure(text=status)
        preview.configure(state="normal")
        preview.delete("1.0", "end")
        preview.insert("1.0", text)
        preview.configure(state="disabled")
        submit.configure(state="normal" if plan else "disabled")

    def submit_plan() -> None:
        if plan and save(viewer, plan, (".csv", ".fcpxml")[output.current()], origin):
            if win.winfo_exists():
                win.destroy()

    ttk.Button(buttons, text=_("Open…"), command=lambda: recover(viewer, win)).pack(side="left")
    ttk.Button(buttons, text=_("Cancel"), command=win.destroy).pack(side="right")
    submit = ttk.Button(buttons, text=_("Save"), command=submit_plan)
    submit.pack(side="right")
    source.bind("<<ComboboxSelected>>", refresh)
    output.bind("<<ComboboxSelected>>", refresh)
    rate.bind("<<ComboboxSelected>>", refresh)
    first.trace_add("write", refresh)
    win.bind("<Escape>", lambda event: win.destroy())
    refresh()
    if rtl_layout.active():
        rtl_layout.mirror_window(win)
    win.grab_set()
    output.focus_set()
