"""Chinese writing picker and preview. GUI cases require a display."""
import ast
import os
from pathlib import Path
from queue import Empty, Queue
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

import pytest

from app.dialogs import chinese_script as ui
from app.dpi import place_over
from app.i18n import _
from app.theme import tokens


@pytest.mark.parametrize("text,eligible", [
    ("中文", True), ("漢𛀁", False), ("𠀀", True), ("漢字かな", False), ("漢字カ", False), ("漢字ｶ", False),
    ("中文・書", True), ("می‌روم", False), ("عَرَبِيّ", False),
    ("汉语かな\nSpeaker 1: 我们", True),
    ("ไทย", False), ("Tiếng Việt", False), ("A" * 65536 + "漢", True),
    ("中文" + "a" * 65532 + "書", True),
])
def test_sample(tmp_path, text, eligible):
    path = tmp_path / "測試.txt"
    path.write_bytes(text.encode())
    assert ui.has_chinese(path) is eligible


@pytest.fixture
def root():
    if sys.platform != "linux" or os.getenv("WTS_CHINESE_XVFB") != "1":
        pytest.skip("needs Xvfb")
    window = tk.Tk()
    window.update()
    yield window
    window.destroy()


def controls(parent, kind):
    for child in parent.winfo_children():
        if isinstance(child, kind):
            yield child
        yield from controls(child, kind)


def wait(root, predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        root.update()
        if predicate():
            return
        time.sleep(.01)
    pytest.fail("dialog timeout")


def test_many_changes(root, tmp_path, monkeypatch):
    source = tmp_path / "字幕.txt"
    source.write_bytes(("普通\n" + "汉语\n" * 5000).encode())
    saved = []
    monkeypatch.setattr(ui.messagebox, "showinfo", lambda *a, **kw: saved.append(True))
    ui.review(root, source, "Hant")
    tree = next(controls(root, ttk.Treeview))
    save = next(b for b in controls(root, ttk.Button) if b["text"] == _("Save"))
    ready = []
    insert = tree.insert

    def observe(*args, **kwargs):
        if not ready:
            ready.append(save.instate(["!disabled"]))
        return insert(*args, **kwargs)

    monkeypatch.setattr(tree, "insert", observe)
    wait(root, lambda: save.instate(["!disabled"]))
    assert ready == [True]
    assert not any(b["text"] in (_("Back"), _("Next")) for b in controls(root, ttk.Button))
    wait(root, lambda: len(tree.get_children()) == 5000)
    rows = tree.get_children()
    assert tree.item(rows[0], "values")[:3] == ("2", "汉语", "漢語")
    tree.focus_force()
    root.update()
    for row, modifier in [(rows[0], ""), (rows[1], "Control-")]:
        x, y, w, h = tree.bbox(row)
        for event in ("ButtonPress", "ButtonRelease"):
            tree.event_generate(f"<{modifier}{event}-1>", x=x+10, y=y+h//2)
    assert len(tree.selection()) == 2
    assert tree.item(rows[0], "values")[-1] != tree.item(rows[1], "values")[-1]
    tree.event_generate("<space>")
    tree.see(rows[-1])
    root.update()
    assert tree.bbox(rows[-1])
    save.invoke()
    wait(root, lambda: saved)
    assert (tmp_path / "字幕.Hant.txt").read_text(encoding="utf8") == "普通\n漢語\n汉语\n" + "漢語\n"*4998


@pytest.mark.parametrize("text,expected", [("漢字", "Hant"), ("漢字です", "json"), ("English", "json")])
def test_picker(root, tmp_path, text, expected, monkeypatch):
    # Exercise the modal method without importing the application's desktop services.
    module = ast.parse((Path(ui.__file__).parents[1] / "app.py").read_text(encoding="utf8"))
    method = next(n for n in ast.walk(module) if isinstance(n, ast.FunctionDef)
                  and n.name == "_ask_convert_format")
    scope = dict(globals())
    exec(compile(ast.Module(body=[method], type_ignores=[]), "picker", "exec"), scope)
    root._COMMON_CONVERT_FORMATS = ("srt", "vtt", "txt", "json")
    source = tmp_path / "字幕.SRT"
    source.write_bytes(text.encode("utf-16"))
    seen = []
    threads = []
    probe = ui.has_chinese

    def sample(path):
        result = probe(path)
        threads.append(threading.current_thread())
        return result

    monkeypatch.setattr(ui, "has_chinese", sample)

    def choose():
        boxes = list(controls(root, ttk.Combobox))
        seen.append(len(boxes))
        if len(boxes) == 2:
            boxes[1].current(2)
            boxes[1].event_generate("<<ComboboxSelected>>")
        next(b for b in controls(root, ttk.Button) if b["text"] == _("Convert")).invoke()

    def check():
        if threads:
            root.after(100, choose)
        else:
            root.after(20, check)

    root.after(20, check)
    timeout = root.after(3000, lambda: next(controls(root, tk.Toplevel)).destroy())
    assert scope["_ask_convert_format"](root, str(source)) == expected
    root.after_cancel(timeout)
    assert threads and threads[0] is not threading.main_thread()
    assert seen == [2 if expected == "Hant" else 1]


def test_long_change(root, tmp_path):
    source = tmp_path / "long.txt"
    source.write_bytes(("一"*200 + "汉").encode())
    ui.review(root, source, "Hant")
    tree = next(controls(root, ttk.Treeview))
    wait(root, tree.get_children)
    detail = next(controls(root, tk.Text))
    assert "汉" in detail.get("1.0", "end") and "漢" in detail.get("1.0", "end")
    tree.focus_force()
    root.update()
    tree.event_generate("<space>")
    save = next(b for b in controls(root, ttk.Button) if b["text"] == _("Save"))
    assert save.instate(["disabled"])
    tree.event_generate("<Escape>")
    root.update()
    assert not list(controls(root, tk.Toplevel))

def test_failed_sample(tmp_path):
    path = tmp_path / "missing.vtt"
    assert not ui.has_chinese(path)
    path.write_bytes("中文".encode() + b"\xff")
    assert not ui.has_chinese(path)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le", "utf-16-be"])
def test_late_han(tmp_path, encoding):
    path = tmp_path / "長.txt"
    for text, expected in [(("a"*20000 + "\r\n")*4 + "漢", True), ("漢" + "a"*70000 + "かな", False)]:
        path.write_bytes(("\ufeff" + text).encode(encoding))
        assert ui.has_chinese(path) is expected
