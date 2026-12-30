"""Review changed physical lines together. File I/O stays on a worker."""
import codecs
import re
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
import tkinter as tk
from tkinter import messagebox, ttk

from app.dpi import place_over
from app.i18n import _, ngettext
from app.rtl_layout import keep_ltr
from core import chinese_script as cc
from core.paths import windows_io_path


def has_chinese(source: Path) -> bool:
    """Sample only the prefix, tolerating an incomplete final code point."""
    try:
        with Path(windows_io_path(str(source))).open("rb") as stream:
            data = stream.read(65536)
        codec = "utf-16" if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8"
        sample = codecs.getincrementaldecoder(codec)().decode(data)
    except (OSError, UnicodeError):
        return False
    return any(re.search(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U000323af]", line)
               and not re.search(r"[\u3041-\u309f\u30a1-\u30fa\u30fc-\u30ff\u31f0-\u31ff\uff66-\uff9f"
                                 r"\U0001aff0-\U0001afff\U0001b000-\U0001b16f]", line)
               for line in sample.splitlines())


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
    tree = ttk.Treeview(pane, columns=("line", "before", "after", "keep"),
                        show="headings", height=12, selectmode="extended")
    keep_ltr(tree)
    tree.column("line", width=64, stretch=False, anchor="center")
    tree.column("keep", width=152, stretch=False, anchor="center")
    for column in ("before", "after"):
        tree.column(column, width=280, minwidth=160)
    tree.heading("before", text=_("Original"))
    tree.heading("after", text=_("Simplified") if target == "Hans" else _("Traditional"))
    tree.heading("keep", text=_("Keep this line"))
    scroll = ttk.Scrollbar(pane, command=tree.yview)
    horizontal = ttk.Scrollbar(pane, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
    horizontal.pack(side="bottom", fill="x")
    scroll.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    # Tree cells clip long cues. Keep the full pair readable at any width.
    detail = ttk.Frame(body)
    detail.pack(fill="x")
    text = tk.Text(detail, width=1, height=4, wrap="char", state="disabled")
    keep_ltr(text)
    vertical = ttk.Scrollbar(detail, command=text.yview)
    vertical.pack(side="right", fill="y")
    text.configure(yscrollcommand=vertical.set)
    text.pack(fill="x", expand=True)

    def show_pair(event: tk.Event) -> None:
        item = tree.focus()
        if item:
            _, before, after, _kept = tree.item(item, "values")
            text.configure(state="normal")
            text.delete("1.0", "end")
            text.insert("end", f"{before}\n→ {after}")
            text.yview_moveto(0)
            text.configure(state="disabled")

    tree.bind("<<TreeviewSelect>>", show_pair)
    cancelled = Event()
    replies: Queue[cc.Preview | Path | Exception] = Queue()
    plan: cc.Preview | None = None
    kept: set[int] = set()
    saving = False
    yes, no = _("Yes"), _("No")

    def refresh() -> None:
        if plan and not saving:
            count.configure(text=f"{len(kept)} / {len(plan.changes)}")
            save.configure(state="disabled" if len(kept) == len(plan.changes) else "normal")

    def toggle(rows: tuple[str, ...]) -> None:
        if saving:
            return
        for item in rows:
            index = int(item)
            (kept.discard if index in kept else kept.add)(index)
            tree.set(item, "keep", yes if index in kept else no)
        refresh()

    def click(event: tk.Event) -> None:
        # Leave modifier clicks to Tk's extended selection bindings.
        if not int(event.state) & 0x0005 and tree.identify_region(event.x, event.y) == "cell":
            toggle((tree.identify_row(event.y),))

    def space(event: tk.Event) -> str:
        toggle(tree.selection())
        return "break"

    tree.bind("<Button-1>", click)
    tree.bind("<space>", space)

    def populate(start: int = 0) -> None:
        if not plan or cancelled.is_set():
            return
        end = start + 250
        for row in plan.changes[start:end]:
            tree.insert("", "end", iid=str(row.index), values=(row.index+1, row.before, row.after, no))
        if end < len(plan.changes):
            parent.after(1, populate, end)

    def close() -> None:
        cancelled.set()
        dlg.destroy()

    def poll() -> None:
        nonlocal plan, saving
        if cancelled.is_set():
            return
        try:
            reply = replies.get_nowait()
        except Empty:
            parent.after(50, poll)
            return
        skipped = ""
        if isinstance(reply, cc.Preview) and reply.skipped:
            skipped = ngettext("{n} line skipped.", "{n} lines skipped.", reply.skipped)
            status.configure(text=skipped + "  " + _("Source: {name}", name=source.name))
        if isinstance(reply, cc.Preview) and reply.changes:
            plan = reply
            refresh()
            populate()
            tree.focus_set()
            first = str(plan.changes[0].index)
            tree.focus(first)
            tree.selection_set(first)
            return
        if isinstance(reply, Path):
            messagebox.showinfo(_("Chinese writing"), _("Saved {name}", name=str(reply)), parent=dlg)
        elif isinstance(reply, cc.Preview):
            messagebox.showinfo(_("Chinese writing"), _("No changes.") + "\n" + skipped, parent=dlg)
        elif isinstance(reply, cc.Unavailable):
            messagebox.showerror(_("Chinese writing"), _("Chinese dictionaries are unavailable."), parent=dlg)
        elif not isinstance(reply, cc.Cancelled):
            error = _("Could not save the file") if saving and not isinstance(reply, ValueError) else _(
                "Cannot safely convert this file. Check the original.")
            messagebox.showerror(_("Chinese writing"), error, parent=dlg)
            if saving and isinstance(reply, OSError):
                saving = False
                refresh()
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
        save.configure(state="disabled")
        count.configure(text="…")
        Thread(target=run, args=(plan, kept.copy()), daemon=True).start()
        parent.after(50, poll)

    bar = ttk.Frame(body)
    bar.pack(fill="x", pady=4)
    count = ttk.Label(bar)
    count.pack(side="left")
    save = ttk.Button(bar, text=_("Save"), command=launch, style="Accent.TButton")
    save.pack(side="right")
    ttk.Button(bar, text=_("Cancel"), command=close).pack(side="right", padx=6)
    dlg.protocol("WM_DELETE_WINDOW", close)
    dlg.bind("<Escape>", lambda e: close())
    dlg.bind("<Destroy>", lambda e: cancelled.set() if e.widget is dlg else None)
    place_over(dlg, parent)
    dlg.grab_set()
    launch()
