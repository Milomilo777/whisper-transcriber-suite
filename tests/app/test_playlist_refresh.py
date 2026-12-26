"""Progress on one row must not rebuild the other 199."""
import time
import tkinter as tk
from tkinter import ttk
from app.app import App
from tests.core.test_thread_marshalling_and_selection import _download_task, _fake_download_refresh_app


def test_steady_download_rows():
    root = tk.Tk()
    root.withdraw()
    try:
        tasks = [_download_task(f"فیلم‌ {i}") for i in range(200)]
        app = _fake_download_refresh_app(tasks)
        tree = app.download_tree = ttk.Treeview(root, columns=tuple("abcdef"))
        app._download_row_progress = lambda t: t.progress
        app._row_progress_text = lambda status, p: str(p)
        tasks[0].status = "running"
        App.refresh_download_queue(app)
        rows = tree.get_children()
        tree.selection_set(rows[10])
        start = time.perf_counter()
        for n in range(20):
            tasks[0].progress = n + 1
            App.refresh_download_queue(app)
        print("ms per refresh", (time.perf_counter() - start)*50)
        assert tree.get_children() == rows
        assert tree.selection() == (rows[10],)
        assert "20" in str(tree.item(rows[0], "values"))
        tasks.pop(1)
        App.refresh_download_queue(app)
        assert len(tree.get_children()) == 199
        assert app._selected_downloads() == [tasks[9]]
    finally:
        root.destroy()
