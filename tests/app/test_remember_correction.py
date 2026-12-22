"""Find & Replace can keep a correction for later transcripts, and Advanced shows the list."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import advanced
from app.dialogs import transcript_viewer as tv
from core import config


def _var(value):
    return SimpleNamespace(get=lambda: value)


@pytest.fixture
def dialog(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "config_path", lambda: str(tmp_path / "config.json"))
    config.save_config({"corrections": "Ann = Anne"})
    monkeypatch.setattr(tv.messagebox, "showinfo", Mock())
    monkeypatch.setattr(tv, "notify", Mock())
    live: dict = {}

    def build(texts, needle, replacement, remember=True, case=False):
        dlg = tv.FindReplaceDialog.__new__(tv.FindReplaceDialog)
        dlg.viewer = Mock(segments=[{"text": text} for text in texts], _app_config=lambda: live)
        dlg.find_var, dlg.replace_var = _var(needle), _var(replacement)
        dlg.case_var, dlg.remember_var = _var(case), _var(remember)
        dlg.last_match_idx = dlg.last_match_pos = 0
        dlg.find_next = Mock()
        dlg.live = live
        return dlg
    return build


def _saved() -> str:
    return config.load_config(fetch_online=False)["corrections"]


def test_replace_all_keeps_each_spelling_it_replaced(dialog):
    dlg = dialog(["Jon met jon", "Jonas"], "jon", "John")
    dlg.replace_all()
    assert _saved() == dlg.live["corrections"] == "Ann = Anne\nJon = John\njon = John"
    shown = tv.messagebox.showinfo.call_args.args[1]
    assert "Jon = John" in shown and "Replaced in 2" in shown


def test_without_the_tick_nothing_is_kept(dialog):
    dlg = dialog(["Jon"], "Jon", "John", remember=False)
    dlg.replace_all()
    dlg.replace_current()
    assert _saved() == "Ann = Anne" and dlg.live == {}


@pytest.mark.parametrize("needle, replacement", [("Jon", ""), ("ona", "x")])
def test_what_cannot_be_a_rule_is_said_and_the_edit_still_happens(dialog, needle, replacement):
    dlg = dialog(["Jonas and Jon" if replacement == "" else "Jonas"], needle, replacement)
    dlg.replace_all()
    assert _saved() == "Ann = Anne"
    dlg.viewer._apply_edit.assert_called_once()
    assert "whole word" in tv.messagebox.showinfo.call_args.args[1]


def test_a_word_that_is_not_here_is_kept_as_typed(dialog):
    dialog(["nothing"], " Jon ", "John").replace_all()
    assert _saved().endswith("\nJon = John")


def test_replace_one_keeps_it_too(dialog):
    dialog(["Jon met Jon"], "jon", "John").replace_current()
    assert _saved().endswith("\nJon = John")
    assert tv.notify.call_args.args[2] == "success"


def test_a_locked_settings_file_does_not_stop_the_replacement(dialog, monkeypatch):
    monkeypatch.setattr(tv.corrections, "remember", Mock(side_effect=config.ConfigBusyError(0, "busy")))
    dlg = dialog(["Jon"], "Jon", "John")
    dlg.replace_all()
    dlg.viewer._apply_edit.assert_called_once()
    assert "busy" in tv.messagebox.showinfo.call_args.args[1]


def _advanced(text, shown=""):
    dlg = advanced.AdvancedDialog.__new__(advanced.AdvancedDialog)
    dlg._corrections = Mock(get=lambda *_: text)
    dlg._corrections_shown = shown
    dlg._show = Mock()  # opens the closed group around the field
    return dlg


def test_advanced_names_the_lines_it_cannot_use(monkeypatch):
    warn = Mock()
    monkeypatch.setattr("tkinter.messagebox.showwarning", warn)
    dlg = _advanced("Jon = John\num =\nplain")
    assert dlg._unusable_corrections() is True
    dlg._show.assert_called_once_with(dlg._corrections)
    message = warn.call_args.args[1]
    assert "um =" in message and "plain" in message and "Jon = John" not in message
    assert _advanced("Jon = John\n")._unusable_corrections() is False
    # An untouched list is neither judged nor written back.
    old = _advanced("um =", shown="um =")
    assert old._unusable_corrections() is False and old._edited_corrections() is None
    assert _advanced("", shown="Jon = John")._edited_corrections() == ""
