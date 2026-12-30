"""One changed line per page. File I/O stays on a worker."""
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
import tkinter as tk
from tkinter import messagebox, ttk

from app.dpi import place_over
from app.i18n import _
from app.rtl_layout import keep_ltr
from core import chinese_script as cc


def review(parent: tk.Tk, source: Path, target: str) -> None:
    dlg = tk.Toplevel(parent)
    dlg.title(_("Chinese writing"))
    dlg.transient(parent)
    body = ttk.Frame(dlg, padding=12)
    body.pack(fill="both", expand=True)
    status = ttk.Label(body, text=_("Source: {name}", name=source.name), width=48)
    status.pack(fill="x")
    pane = ttk.Frame(body)
    pane.pack(fill="both", expand=True, pady=8)
    text = tk.Text(pane, width=48, height=10, wrap="char", state="disabled")
    keep_ltr(text)
    scroll = ttk.Scrollbar(pane, command=text.yview)
    text.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    text.pack(fill="both", expand=True)
    cancelled = Event()
    replies: Queue[cc.Preview | Path | Exception] = Queue()
    plan: cc.Preview | None = None
    page = 0
    kept: set[int] = set()
    original = tk.BooleanVar(dlg)
    saving = False

    def toggle() -> None:
        if plan:
            index = plan.changes[page].index
            (kept.add if original.get() else kept.discard)(index)
            save.configure(state="disabled" if len(kept) == len(plan.changes) else "normal")

    def show(delta: int) -> None:
        nonlocal page
        if not plan or saving:
            return
        page = max(0, min(page + delta, len(plan.changes) - 1))
        row = plan.changes[page]
        original.set(row.index in kept)
        count.configure(text=f"{page+1} / {len(plan.changes)}")
        text.configure(state="normal")
        text.delete("1.0", "end")
        text.insert("end", f"{row.index+1}   {row.before}\n\n→   {row.after}")
        text.yview_moveto(0)
        text.configure(state="disabled")
        back.configure(state="normal" if page else "disabled")
        forward.configure(state="normal" if page+1 < len(plan.changes) else "disabled")
        check.configure(state="normal")
        toggle()

    def close() -> None:
        cancelled.set()
        dlg.destroy()

    def poll() -> None:
        nonlocal plan, saving
        try:
            reply = replies.get_nowait()
        except Empty:
            dlg.after(50, poll)
            return
        if isinstance(reply, cc.Preview) and reply.changes:
            plan = reply
            show(0)
            return
        if isinstance(reply, Path):
            messagebox.showinfo(_("Chinese writing"), _("Saved {name}", name=str(reply)), parent=dlg)
        elif isinstance(reply, cc.Preview):
            messagebox.showinfo(_("Chinese writing"), _("No changes."), parent=dlg)
        elif isinstance(reply, cc.Unavailable):
            messagebox.showerror(_("Chinese writing"), _("Chinese dictionaries are unavailable."), parent=dlg)
        elif not isinstance(reply, cc.Cancelled):
            error = _("Could not save the file") if saving and not isinstance(reply, ValueError) else _(
                "Cannot safely convert this file. Check the original.")
            messagebox.showerror(_("Chinese writing"), error, parent=dlg)
            if saving and isinstance(reply, OSError):
                saving = False
                show(0)
                return
        close()

    def run(snapshot: cc.Preview | None, skips: set[int]) -> None:
        try:
            replies.put(cc.save(snapshot, skips, cancelled) if snapshot else cc.preview(source, target, cancelled))
        except Exception as exc:
            replies.put(exc)

    def launch() -> None:
        nonlocal saving
        if saving:
            return
        saving = plan is not None
        for widget in (check, back, forward, save):
            widget.configure(state="disabled")
        count.configure(text="…")
        Thread(target=run, args=(plan, kept.copy()), daemon=True).start()
        dlg.after(50, poll)

    check = ttk.Checkbutton(body, text=_("Keep this line"), variable=original, command=toggle)
    check.pack(anchor="w")
    bar = ttk.Frame(body)
    bar.pack(fill="x", pady=6)
    back = ttk.Button(bar, text=_("Back"), command=lambda: show(-1))
    count = ttk.Label(bar)
    forward = ttk.Button(bar, text=_("Next"), command=lambda: show(1))
    for control in (back, count, forward):
        control.pack(side="left", padx=3)
    save = ttk.Button(bar, text=_("Save"), command=launch, style="Accent.TButton")
    save.pack(side="right")
    ttk.Button(bar, text=_("Cancel"), command=close).pack(side="right", padx=6)
    dlg.protocol("WM_DELETE_WINDOW", close)
    dlg.bind("<Escape>", lambda e: close())
    dlg.bind("<Destroy>", lambda e: cancelled.set() if e.widget is dlg else None)
    place_over(dlg, parent)
    dlg.grab_set()
    launch()
