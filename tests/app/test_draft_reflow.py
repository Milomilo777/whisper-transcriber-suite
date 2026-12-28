import tkinter as tk
import time
import pytest

from app.domain.draft_text import accept
from app.widgets.read_along import DraftBox
from core.task import TranscriptionTask


@pytest.fixture
def reader():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    root.geometry("420x180")
    box = DraftBox(root)
    box.pack(fill="both", expand=True)
    root.update()
    yield box
    root.destroy()


def test_follow_only_when_at_end(reader, monkeypatch):
    job = TranscriptionTask("lecture.wav")
    seen = []
    monkeypatch.setattr(reader.text, "see", seen.append)
    for i, fraction in enumerate([1., .9995, .998, 1.]):
        monkeypatch.setattr(reader.text, "yview", lambda: (0., fraction))
        accept(job, i, [[i, i + 1, "سلام‌جهان"]])
        reader.sync(job)
    assert seen == ["end", "end"]


def test_reflow_yields_and_keeps_selection_and_new_cues(reader, monkeypatch):
    job = TranscriptionTask("lecture.wav")
    accept(job, 0, [[i, i + 1, f"سلام‌جهان {i}"] for i in range(600)])
    root = reader.winfo_toplevel()
    reader.sync(job)
    deadline = time.monotonic() + 15
    while reader.count < 600 and time.monotonic() < deadline:
        root.update()
        time.sleep(.002)
    assert reader.count == 600
    root.update()
    reader.text.yview("250.0")
    root.update()
    if reader.text.shaped:
        reader.text.shaped.select(10, 32)
    else:
        reader.text.select("2.1", "3.3")
    selected = reader.text.selected()
    inserts = []
    insert = tk.Text.insert

    def count(*args, **kwargs):
        inserts.append(1)
        return insert(*args, **kwargs)

    monkeypatch.setattr(tk.Text, "insert", count)
    root.geometry("370x180")
    root.update()
    time.sleep(.1)
    root.update()
    assert len(inserts) < 600
    root.geometry("390x180")
    accept(job, 600, [[600, 601, "尾声"]])
    reader.sync(job)
    for _ in range(500):
        root.update()
        time.sleep(.003)
        if not reader.reflowing:
            break
    assert not reader.reflowing
    assert reader.text.selected() == selected
    assert abs(int(reader.text.index("@0,0").split(".")[0]) - 250) <= 1
    assert "尾声" in reader.text.get("1.0", "end")
    root.geometry("310x180")
    root.update()
    time.sleep(.1)
    root.update()
    accept(job, 0, [[0, 1, "new"]])
    reader.sync(job)
    root.update()
    assert not reader.reflowing
    assert reader.text.get("1.0", "end").strip().endswith("new")


def test_hidden_reader_resumes_new_generation_on_map(reader):
    root = reader.winfo_toplevel()
    reader.pack_forget()
    root.update()
    job = TranscriptionTask("hidden.wav")
    accept(job, 0, [(i, i + 1, "old") for i in range(400)])
    reader.sync(job)
    accept(job, 0, [(i, i + 1, f"درس‌ {i}") for i in range(400)])
    reader.sync(job)
    time.sleep(.03)
    root.update()
    reader.pack(fill="both", expand=True)
    deadline = time.monotonic() + 8
    while reader.count < 400 and time.monotonic() < deadline:
        root.update()
        time.sleep(.003)
    assert reader.count == 400
    assert "old" not in reader.text.get("1.0", "end")


def test_wider_reader_reuses_unwrapped_lines_but_reflows_wrapped_text(reader):
    root = reader.winfo_toplevel()
    job = TranscriptionTask("width.wav")
    accept(job, 0, [(0, 1, "درس‌ یک")])
    reader.sync(job)
    root.update()
    first = reader.text
    root.geometry("485x180")
    root.update()
    time.sleep(.09)
    root.update()
    assert not reader.reflowing and reader.text is first
    accept(job, 0, [(0, 1, "درس‌ یک " * 34)])
    reader.sync(job)
    root.update()
    if reader.text.shaped:
        before = int(reader.text.index("end").split(".")[0])
        assert before > 3
        root.geometry("880x180")
        root.update()
        limit = time.monotonic() + 5
        while reader.reflowing and time.monotonic() < limit:
            root.update()
            time.sleep(.003)
        assert int(reader.text.index("end").split(".")[0]) < before


def test_native_reader_keeps_rtl_punctuation_inside_the_spoken_line(reader, monkeypatch):
    from app import i18n, rtl_shaping
    monkeypatch.setattr(reader.text, "_shaped", None)
    monkeypatch.setattr(rtl_shaping, "applies", lambda: False)
    monkeypatch.setattr(i18n, "SHAPED_PLATFORMS", frozenset())
    job = TranscriptionTask("lecture.wav")
    speeches = ["این جلسه‌ی شماره ۲ است.", "مرحبا، 12:30!", "Hello, 12:30!"]
    accept(job, 0, [(i, i + 1, line) for i, line in enumerate(speeches)])
    reader.sync(job)
    shown = reader.text.get("1.0", "end").splitlines()
    assert all(i18n.RLE in line and line.endswith(i18n.PDF) for line in shown[:2])
    assert shown[2].endswith(speeches[2]) and i18n.RLE not in shown[2]
    assert [cue[2] for cue in job.draft_cues] == speeches
