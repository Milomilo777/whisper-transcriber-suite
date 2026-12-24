"""Wrapped labels of a Persian interface where Tk cannot order the text (Linux): the beginning of the
sentence is on the first row. On a real Tk window; only the answer "Tk cannot do it here" is set."""
from __future__ import annotations

import copy
import sys
import tkinter as tk
from tkinter import commondialog, messagebox, ttk

import pytest

pytest.importorskip("arabic_reshaper")
pytest.importorskip("bidi")

from app import i18n, rtl_shaping, shaped_labels
from app.widgets.shaped_rows import for_label

LONG = "برای نوشتن متن این پرونده نخست یک مدل را انتخاب کنید و سپس دکمهٔ Start را بزنید (حدود 3 دقیقه)."
OTHER = "پرونده ذخیره شد و می‌توانید آن را در پوشهٔ خروجی پیدا کنید یا همین حالا دوباره باز کنید."


@pytest.fixture
def root(monkeypatch):
    here = frozenset({sys.platform})
    monkeypatch.setattr(i18n, "RTL_PLATFORMS", frozenset())
    monkeypatch.setattr(i18n, "SHAPED_PLATFORMS", here)
    monkeypatch.setattr(rtl_shaping, "SHAPED_PLATFORMS", here)
    try:
        window = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    i18n.set_language("fa")
    assert i18n.rtl_shaped()
    yield window
    i18n.set_language("en")
    window.destroy()


def _drawn(label) -> list[str]:
    """What Tk has, not what cget answers."""
    name = str(label.tk.call(str(label), "cget", "-textvariable"))
    return str(label.tk.globalgetvar(name) if name else label.tk.call(str(label), "cget", "-text")).split("\n")


def _check(label, text: str) -> None:
    rows = _drawn(label)
    assert len(rows) > 1
    assert " ".join(i18n.plain(row).strip() for row in rows) == text
    first = text.split()[0]
    assert i18n.plain(rows[0]).startswith(first)
    tall = label.winfo_reqheight()
    label.tk.call(str(label), "configure", "-wraplength", 0)
    assert label.winfo_reqheight() == tall  # Tk itself broke none of the rows


@pytest.mark.parametrize("kind", [ttk.Label, tk.Label])
def test_a_wrapped_label_begins_with_the_beginning(root, kind) -> None:
    shaped = rtl_shaping.visual(LONG, logical_input=True)
    label = kind(root, text=shaped, wraplength=220)
    assert label.cget("text") == shaped == label["text"]  # the program sees what it set
    _check(label, LONG)
    later = kind(root, text=shaped)
    assert _drawn(later) == [shaped]  # it does not wrap
    later.configure(wraplength=180)
    narrow = len(_drawn(later))
    later["wraplength"] = 400
    assert 1 < len(_drawn(later)) < narrow
    later.config(text=rtl_shaping.visual(OTHER, logical_input=True), wraplength=220)
    _check(later, OTHER)


@pytest.mark.parametrize("kind", [ttk.Label, tk.Label])
def test_a_label_with_a_variable_follows_it(root, kind) -> None:
    said = tk.StringVar(root, rtl_shaping.visual(LONG, logical_input=True))
    label = kind(root, textvariable=said, wraplength=220)
    assert str(label.cget("textvariable")) == str(said)
    assert len(_drawn(label)) > 1
    said.set(rtl_shaping.visual(OTHER, logical_input=True))
    assert said.get() == rtl_shaping.visual(OTHER, logical_input=True)
    _check(label, OTHER)
    said.set("Whisper")
    assert _drawn(label) == ["Whisper"]
    own = str(label.tk.call(str(label), "cget", "-textvariable"))
    label.destroy()
    assert not int(root.tk.call("info", "exists", "::" + own))
    said.set("after it is gone")
    assert root.tk.call("trace", "info", "variable", str(said)) in ("", ())


@pytest.mark.parametrize("kind", [ttk.Label, tk.Label])
def test_a_label_knows_its_text_however_many_others_were_shaped_since(root, monkeypatch, kind) -> None:
    """A long transcript shapes thousands of rows, more than app.rtl_shaping remembers by their look."""
    monkeypatch.setattr(rtl_shaping, "_REMEMBERED", 30)
    shaped = rtl_shaping.visual(LONG, logical_input=True)
    said = tk.StringVar(root, rtl_shaping.visual(OTHER, logical_input=True))
    fixed = kind(root, text=shaped, wraplength=220)
    later = kind(root, text=shaped)  # it wraps when it is laid out
    changed = kind(root)
    changed.configure(text=shaped)
    follows = kind(root, textvariable=said, wraplength=220)
    lost = kind(root, wraplength=900)
    old = tk.StringVar(root, shaped)
    for n in range(60):
        rtl_shaping.visual(f"سطر شمارهٔ {n}", logical_input=True)
    assert rtl_shaping.logical(str(shaped)) != LONG  # it is forgotten
    lost.configure(textvariable=old)
    assert _drawn(lost) == [str(shaped)]  # never shaped a second time
    for label, text in ((fixed, LONG), (later, LONG), (changed, LONG), (follows, OTHER)):
        for room in (400, 180):
            label.configure(wraplength=room)
            assert _drawn(label) == _rows_of(label, text, room)


@pytest.mark.parametrize("sentence", ["He said that سلام دنیا is what they always say, and then he left the room.",
                                      "سلام دنیا is what they always say (report.txt), and then he left."])
def test_rows_the_program_made_stay_as_they_are(root, sentence) -> None:
    """The caption under the player is broken for its label, in the direction of its sentence."""
    label = ttk.Label(root, wraplength=200)
    rows = for_label(label, sentence, rtl=False)
    assert "\n" in rows
    for text in (rows, copy.copy(rows)):
        label.configure(text=text)
        assert _drawn(label) == str(rows).split("\n")
    # A name or a sentence shaped from left to right, but not broken: rows in that direction.
    label.configure(text=rtl_shaping.screen(sentence))
    assert _drawn(label) == str(rows).split("\n")


@pytest.mark.parametrize("kind", [ttk.Label, tk.Label])
def test_a_label_changes_from_a_variable_to_a_text(root, kind) -> None:
    said = tk.StringVar(root, rtl_shaping.visual(LONG, logical_input=True))
    label = kind(root, textvariable=said, wraplength=220)
    label.configure(textvariable="", text=rtl_shaping.visual(OTHER, logical_input=True))
    assert _drawn(label) == _rows_of(label, OTHER, 220)
    said.set("no longer followed")
    assert _drawn(label) == _rows_of(label, OTHER, 220)
    label.configure(textvariable=said)
    assert _drawn(label) == ["no longer followed"]
    given = tk.Label(root, {"text": rtl_shaping.visual(LONG, logical_input=True), "wraplength": 220})
    assert _drawn(given) == _rows_of(given, LONG, 220)


def _rows_of(label, text: str, room: int) -> list[str]:
    font = str(label.cget("font")) or str(ttk.Style(label).lookup("TLabel", "font")) or "TkDefaultFont"
    return [row.shown for row in rtl_shaping.rows(
        text, "R", lambda part: int(label.tk.call("font", "measure", font, part)), room)]


def test_a_latin_text_and_a_short_one_are_left_alone(root) -> None:
    for text in ("A long English sentence that Tk can wrap by itself without any help.", "", "Whisper"):
        assert _drawn(ttk.Label(root, text=text, wraplength=100)) == [text]
    short = rtl_shaping.visual("ذخیره شد")
    assert _drawn(ttk.Label(root, text=short, wraplength=400)) == [short]


def test_the_text_of_a_message_box_has_its_rows(root, monkeypatch) -> None:
    shown: dict = {}
    monkeypatch.setattr(commondialog.Dialog, "show", lambda _self, **options: shown.update(options) or "ok")
    messagebox.showinfo("x", rtl_shaping.visual(LONG * 3, logical_input=True), parent=root)
    rows = str(shown["message"]).split("\n")
    assert len(rows) > 1 and i18n.plain(rows[0]).startswith("برای")


def test_another_language_takes_the_hook_away(root) -> None:
    i18n.set_language("en")
    assert shaped_labels._undo == [] and "cget" not in ttk.Label.__dict__ and "show" not in messagebox.Message.__dict__
    shaped = rtl_shaping.visual(LONG, logical_input=True)
    assert _drawn(ttk.Label(root, text=shaped, wraplength=100)) == [shaped]
