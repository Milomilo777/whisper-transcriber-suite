"""The offer is only a suggestion. A click applies precisely the previewed change."""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import ttk
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv, viewer_fixes as vf
from core import corrections
from core.writers.base import unwrapped_text


@pytest.mark.parametrize(("before", "after", "expected"), [
    ("Meet Conolly today.", "Meet Connolly today.", ("Conolly", "Connolly")),
    ("Hello\nConolly!", "Hello\nConnolly!", ("Conolly", "Connolly")),
    ("Visit New Rose again", "Visit Newrose again", ("New Rose", "Newrose")),
    ("We met Jone van Dyck at the party today", "We met Joan Von Dyke at the party today",
     ("Jone van Dyck", "Joan Von Dyke")),
    ("We met Jo Le Su Az on Friday", "We met Joe Li So At on Friday", None),
    ("This is GPT4 again", "This is GPT5 again", ("GPT4", "GPT5")),
    ("See v2 now", "See v3 now", ("v2", "v3")),
    ("It is 2009", "It is 2019", None),
    ("Budget ۳۰۰۰", "Budget ۴۰۰۰", None),
    ("A cat", "B cat", None),
    ("go there now", "go their now", None),
    ("there we go", "their we go", None),
    ("There we go", "Their we go", None),
    ("His cat", "Her cat", None),
    ("see his dog", "see her dog", None),
    ("We were ready", "We are ready", None),
    ("I spelt this", "I spilt this", None),
    ("Hello, world!", "Hello world.", None),
    ("A K-pop fan", "A Kpop fan", None),
    ("Hello everyone", "Hello Everyone", ("everyone", "Everyone")),
    ("hello everyone", "Hello everyone", None),
    ("Yes. there it is", "Yes. There it is", None),
    ("This is wrong", "Now say goodbye", None),
    ("My car will start", "My Car will Start", None),
    ("No name", "No new name", None),
    ("Visit OpenAI soon", "Visit soon", None),
    ("Please recieve this", "Please receive this", ("recieve", "receive")),
    ("Please ignore this", "Please delete this", None),
    ("Say Algernon", "Say Algernon!", None),
    ("Wir mögen Göthe sehr", "Wir mögen Goethe sehr", ("Göthe", "Goethe")),
    ("C'est Jean-Piere ici", "C'est Jean-Pierre ici", ("Jean-Piere", "Jean-Pierre")),
    ("Du bist istanbul", "Du bist İstanbul", ("istanbul", "İstanbul")),
    ("Işık geldi", "Isik geldi", ("Işık", "Isik")),
    ("Я видел Моску вчера", "Я видел Москву вчера", ("Моску", "Москву")),
    ("Я знаю его", "Я знаю её", None),
    ("من می‌روم امروز", "من می‌رود امروز", ("می‌روم", "می‌رود")),
    ("من می‌روم امروز", "من میروم امروز", None),
    ("من کار کردم", "من بار کردم", None),
    ("من كلاس دارم", "من کلاس دارم", None),
    ("هذا الكتاب جديد", "هذا الكتتب جديد", ("الكتاب", "الكتتب")),
    ("هو هنا", "هي هنا", None),
    ("היום מיכהל כאן", "היום מיכאל כאן", ("מיכהל", "מיכאל")),
    ("今天，北京大學。", "今天，北京大学。", ("北京大學", "北京大学")),
    ("北京。", "北平。", None),
    ("好", "坏", None),
    ("はい、カタカナ。", "はい、カタガナ。", ("カタカナ", "カタガナ")),
    ("ที่นี่ กรุงเทพ วันนี้", "ที่นี่ กรุงเทบ วันนี้", ("กรุงเทพ", "กรุงเทบ")),
    ("ไป มา", "ไป นา", None),
    ("Xin chào Hùng", "Xin chào Hưng", ("Hùng", "Hưng")),
    ("xin chào bạn", "xin chào ban", None),
    ("We met Ann", "We met Anna", ("Ann", "Anna")),
])
def test_rule_table(before, after, expected):
    fix = vf.suggest(before, after)
    assert fix == expected
    if fix:
        rules = corrections.parse(corrections.add_rule("", *fix)).rules
        assert corrections.correct_text(before, rules) == (after, 1)


def test_uncased_script_must_be_rare():
    lines = [{"text": "میکنم"}] + [{"text": "می‌کنم"}] * 12
    assert vf.preview(lines, 0, ("می‌کنم", "می‌کنید")) is None
    assert vf.preview(lines[:3], 0, ("می‌کنم", "می‌کنید")) is not None


def test_preview_uses_rules_without_mutating_originals():
    lines = [
        {"text": "Connolly, Conolly"}, {"text": "Conollys"}, {"text": "Conolly", "translation": "Conolly",
         "words": [{"word": "Conolly", "start": 0, "end": 1}]},
        {"text": "Conolly Conolly", "recognized_text": "unedited"},
        {"text": "Conolly 漢\n字", "unspaced_break": {"offset": 9, "edge": "漢字"}},
        {"text": None},
    ]
    changed, count = vf.preview(lines, 0, ("Conolly", "Connolly"))
    assert count == 3
    assert all(changed[i] is lines[i] for i in (0, 1, 5))
    assert changed[2] == {"text": "Connolly", "translation": "Conolly",
                          "words": [{"word": "Connolly", "start": 0, "end": 1}]}
    assert lines[2]["words"][0]["word"] == "Conolly"
    assert changed[3] == {"text": "Connolly Connolly", "recognized_text": "unedited"}
    assert unwrapped_text(changed[4]) == "Connolly 漢字"


def test_pasted_book_does_not_trigger_a_quadratic_diff():
    assert vf.suggest("X" * 100000, "Y" * 100000) is None


def test_generated_break_is_not_a_word_boundary():
    old = [
        {"text": "Connolly"},
        {"text": "Conolly\ns", "unspaced_break": {"offset": 7, "edge": "ys"}},
        {"text": "Con\nolly", "unspaced_break": {"offset": 3, "edge": "no"}},
    ]
    changed, count = vf.preview(old, 0, ("Conolly", "Connolly"))
    assert count == 1
    assert changed[1] is old[1]
    assert unwrapped_text(changed[2]) == "Connolly"


@pytest.fixture
def viewer():
    try:
        root = tk.Tk()
    except tk.TclError as e:
        pytest.skip(f"no Tk display: {e}")
    root.geometry("440x300")
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v.master = root
    v._w = ".viewer"
    v.segments = [{"text": "Meet Connolly."}, {"text": "Conolly again."}, {"text": "Ann"}]
    v._find_dialog = None
    v._dirty = False
    v._populate_listbox = Mock()
    v._show_speaker_column = Mock()
    v._run_file_job = lambda work, name, done: (work(), done())
    v.editor = ttk.Entry(root)
    v.editor.grid(row=0, column=0)
    root.columnconfigure(0, weight=1)
    root.rowconfigure(0, weight=1)
    v._fix_strip = vf.FixStrip(v, root, row=1)
    root.update()
    v.editor.focus_force()
    root.update()
    yield v
    root.destroy()


def _offer(viewer, before="Meet Conolly.", after="Meet Connolly."):
    strip = viewer._fix_strip
    strip.offer(0, before, after)
    deadline = time.monotonic() + 5
    while not strip.frame.winfo_ismapped() and time.monotonic() < deadline:
        viewer.master.update()
        time.sleep(.01)
    viewer.master.update()
    assert strip.frame.winfo_ismapped()
    return strip


def test_no_focus_or_automatic_learning_and_one_undo(viewer, monkeypatch):
    original = viewer.segments
    remember = Mock()
    monkeypatch.setattr(corrections, "remember", remember)
    strip = _offer(viewer)
    assert viewer.master.focus_get() is viewer.editor
    assert not strip.future.get()
    assert "Conolly" in strip.tick.cget("text") and "Connolly" in strip.tick.cget("text")
    assert "1 more line" in strip.count.cget("text")
    assert viewer.segments is original
    strip.apply.invoke()
    assert viewer.segments[1]["text"] == "Connolly again."
    remember.assert_not_called()
    viewer._undo_edit()
    assert viewer.segments is original


def test_explicit_tick_resets_and_stale_offer_does_nothing(viewer, monkeypatch):
    remember = Mock()
    monkeypatch.setattr(corrections, "remember", remember)
    strip = _offer(viewer)
    strip.tick.invoke()
    strip.dismiss()
    strip = _offer(viewer)
    assert not strip.future.get()
    strip.tick.invoke()
    viewer.segments = newer = [{"text": "Something else"}]
    strip.apply.invoke()
    assert viewer.segments is newer
    remember.assert_not_called()


def test_failure_to_remember_keeps_manual_edit(viewer, monkeypatch):
    remember = Mock(side_effect=OSError("read only"))
    monkeypatch.setattr(corrections, "remember", remember)
    monkeypatch.setattr(vf, "notify", Mock())
    strip = _offer(viewer)
    strip.tick.invoke()
    remember.assert_not_called()
    strip.apply.invoke()
    remember.assert_called_once_with({}, ["Conolly"], "Connolly", whole_run=True)
    assert viewer.segments[1]["text"] == "Connolly again."
    assert "read only" in vf.notify.call_args.args[1]


def test_single_occurrence_can_be_remembered_without_edit(viewer, monkeypatch):
    remember = Mock(return_value=["Conolly = Connolly"])
    monkeypatch.setattr(corrections, "remember", remember)
    original = viewer.segments = viewer.segments[:1]
    strip = _offer(viewer)
    assert strip.apply.instate(["disabled"])
    strip.tick.invoke()
    strip.apply.invoke()
    remember.assert_called_once_with({}, ["Conolly"], "Connolly", whole_run=True)
    assert viewer.segments is original


def test_tick_wraps_both_long_words_without_cutting_them_off(viewer):
    viewer.master.geometry("300x400")
    viewer.master.update()
    first = "Wissenschaftskommunikationsgesellschaft"
    second = "Wissenschaftskommunikationsgesellschaften"
    strip = _offer(viewer, first, second)
    assert strip.tick.winfo_reqwidth() <= strip.tick.winfo_width()
    text = strip.tick.cget("text").replace("\n", "")
    assert first in text and second in text


@pytest.mark.parametrize("wrong,right,compound", [
    ("Neil", "Neal", "O'Neil O’Neil Neil’s Neil-Jones"),
    ("GPT4", "GPT5", "GPT4-32k GPT4.1 Foo-GPT4"),
    ("北京大学", "北京大學", "北京大学生 读北京大学"),
    ("カタカナ", "カタガナ", "カタカナさん カタカナ語"),
    ("กรุงเทพ", "กรุงเทบ", "ไปกรุงเทพครับ"),
    ("می‌روم", "می‌رود", "نمی‌روم می‌روم‌تا"),
    ("Hùng", "Hưng", "Hùng-Anh"),
    ("الكتاب", "الكتتب", "والكتاب"),
])
def test_whole_run_in_preview_and_after_restart(wrong, right, compound, monkeypatch):
    rows = [{"text": right}, {"text": compound}, {"text": f"({wrong})"}]
    changed, count = vf.preview(rows, 0, (wrong, right))
    assert count == 1 and changed[1] is rows[1] and changed[2]["text"] == f"({right})"
    settings = {"corrections": "old = new"}
    monkeypatch.setattr(corrections.config, "update_config", lambda change: change(settings))
    corrections.remember({}, [wrong], right, whole_run=True)
    rules = corrections.parse(settings["corrections"]).rules
    assert corrections.correct_text(f"{compound} {wrong} old", rules) == (f"{compound} {right} new", 2)
    assert corrections.add_rule(settings["corrections"], wrong, "Other") == f"old = new\n{wrong} = Other"


@pytest.mark.parametrize("pair", ["He She", "It We", "On In", "The They", "His Her", "Sie Wir"])
def test_common_words_cannot_become_global_rules(pair):
    wrong, right = pair.split()
    assert vf.suggest(f"It is {wrong} now", f"It is {right} now") is None


def test_count_matches_in_one_line_and_limit_short_mixed_script():
    fix = ("北京大学", "北京大學")
    assert vf.preview([{"text": fix[1]}, {"text": "。".join([fix[0]] * 20)}], 0, fix) is None
    assert vf.preview([{"text": fix[1]}, {"text": fix[0]}], 0, fix)[1] == 1
    assert vf.suggest("今天，北京1。", "今天，北京2。") is None
    assert vf.suggest("今天，北京大学。", "今天，北京大學。") == fix


def test_legacy_literal_marker_does_not_enable_bulk_changes():
    rules = corrections.parse("[whole] Neil = test").rules
    assert corrections.correct_text("Neil met [whole] Neil", rules) == ("Neil met test", 1)
    assert corrections.add_rule("[whole] Neil = test", "Neil", "Neal", whole_run=True).startswith(
        "[whole] Neil = test\n")
