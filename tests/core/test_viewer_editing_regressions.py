"""Windowless checks for transcript editing and viewer commands."""
from __future__ import annotations

from contextlib import nullcontext
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from app.dialogs import transcript_viewer as tv
from core import llm, segment_ops, subtitle_qc


@pytest.mark.parametrize("edited_index", [0, 1])
def test_viewer_can_split_cue_after_joining_with_edited_text(edited_index):
    cues = [
        {"start": index, "end": index + 1, "text": word,
         "words": [{"start": index, "end": index + 1, "word": word}]}
        for index, word in enumerate(("First", "Second"))
    ]
    tv._set_segment_text(cues[edited_index], "Edited")
    joined = segment_ops.join_viewer_cues(*cues)
    assert "words" not in joined
    split = segment_ops.split_viewer_cue(joined, len(cues[0]["text"]))
    assert [cue["text"] for cue in split] == [cue["text"] for cue in cues]


def test_viewer_joins_cues_with_different_suspect_reasons():
    left = {"start": 0, "end": 1, "text": "First", "suspect": True, "suspect_reason": "repetition"}
    right = {"start": 1, "end": 2, "text": "Second", "suspect": True, "suspect_reason": "low_confidence"}
    assert segment_ops.join_viewer_cues(left, right) == {
        **left, "end": 2, "text": "First Second",
    }


@pytest.mark.parametrize("end,expected", [("17", (15.5, 16.5)), ("19", (16, 18))])
def test_viewer_timestamp_edit_moves_and_scales_word_clocks(end, expected):
    word = {"start": 10.5, "end": 11.5, "word": "First", "probability": 0.95}
    cue = {"start": 10, "end": 12, "text": "First", "words": [word]}
    dialog = SimpleNamespace(
        start_var=Mock(get=lambda: "15"), end_var=Mock(get=lambda: end),
        seg_idx=0, original_cue=cue, destroy=Mock(),
        viewer=SimpleNamespace(segments=[cue], _apply_edit=Mock()),
    )
    tv.EditTimestampDialog._save(dialog)
    updated = dialog.viewer._apply_edit.call_args.args[0][0]
    assert updated["words"] == [{**word, "start": expected[0], "end": expected[1]}]
    assert cue["words"][0]["start"] == 10.5


def test_timestamp_edit_drops_unmappable_words_without_losing_cue_text():
    cue = {"start": 1, "end": 2, "text": "First", "words": [
        {"start": 1, "end": 2, "word": "First"},
        {"start": 3, "end": 4, "word": "extra"},
    ]}
    assert segment_ops.retime_viewer_cue(cue, 5, 6) == {"start": 5, "end": 6, "text": "First"}
    assert len(cue["words"]) == 2


@pytest.mark.parametrize("language", ["Chinese", "Japanese", "Korean", "Cantonese"])
def test_named_transcript_language_uses_cjk_qc_limits(language):
    limits = subtitle_qc.limits_for_language(tv._language_code(language))
    assert (limits.max_line_chars, limits.max_cps) == (16, 9.0)


def test_bilingual_viewer_accepts_numeric_cue_text(tmp_path, monkeypatch):
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.segments = [{"start": 0, "end": 1, "text": 42}, {"start": 1, "end": 2, "text": "Keep"}]
    viewer.json_path = str(tmp_path / "sample.json")
    viewer.media_path = ""
    viewer._closing = viewer._ai_busy = False
    viewer._app_config = lambda: {"ai_enabled": True}
    viewer._ai_target_lang_var = Mock(get=lambda: "French")
    viewer._ai_progress_var = Mock()
    viewer._ai_cancel_btn = Mock()
    viewer._set_ai_buttons_busy = Mock()
    viewer._post_to_main = lambda deliver: deliver()
    translate = Mock(side_effect=["", "Garder"])
    viewer._get_llm_runner = lambda: (SimpleNamespace(translate=translate), "")
    monkeypatch.setattr(llm, "rate_limit_batch", lambda _runner: nullcontext())
    monkeypatch.setattr("core._threads.safe_thread", lambda work, **_kwargs: work())
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *_args, **_kwargs: True)
    showinfo, showwarning = Mock(), Mock()
    monkeypatch.setattr(tv.messagebox, "showinfo", showinfo)
    monkeypatch.setattr(tv.messagebox, "showwarning", showwarning)

    viewer._run_bilingual_translate()

    assert [call.args[0] for call in translate.call_args_list] == ["42", "Keep"]
    assert viewer.segments[0]["text"] == 42
    assert "Garder" in (tmp_path / "sample.bilingual.french.srt").read_text(encoding="utf-8")
    assert "1 segment" in showwarning.call_args.args[1]
    showinfo.assert_not_called()


def test_chapter_double_click_waits_until_vlc_is_bound(monkeypatch):
    player = Mock(is_playing=lambda: False)
    viewer = SimpleNamespace(
        _on_chapter_select=Mock(), _vlc_bind_pending=True, vlc_player=player, play_btn=Mock(),
    )
    play = Mock()
    monkeypatch.setattr(tv, "play_transcript_audio", play)
    event = object()
    tv.TranscriptViewer._on_chapter_double_click(viewer, event)
    viewer._on_chapter_select.assert_called_once_with(event)
    play.assert_not_called()
    viewer._vlc_bind_pending = False
    tv.TranscriptViewer._on_chapter_double_click(viewer, event)
    play.assert_called_once_with(viewer)


def test_segment_popup_stays_live_and_reuses_its_menu(monkeypatch):
    menu = Mock()
    create_menu = Mock(return_value=menu)
    monkeypatch.setattr(tv.tk, "Menu", create_menu)
    viewer = SimpleNamespace(
        _row_menu=None, segments=[{"text": "First"}],
        tree=Mock(identify_row=lambda _y: "0", selection=lambda: ("0",)), media_path=None,
        _correct_by_ear=Mock(), filtered_indices=[0],
        _clip_cancel=None, _clip_part=lambda _lines: None,
        _qc_suggestion_for_cue=lambda _idx: None,  # 2.6 line-break item: none for this cue
        _word_preview=lambda: None, _dirty=False,
        _can_join_next=lambda _idx: False,
    )
    viewer._add_line_commands = partial(tv.TranscriptViewer._add_line_commands, viewer)
    event = SimpleNamespace(y=0, x_root=10, y_root=20)
    tv.TranscriptViewer._on_segment_right_click(viewer, event)
    menu.tk_popup.assert_called_once_with(10, 20)
    menu.after.assert_not_called()
    menu.grab_release.assert_not_called()
    menu.add_command.assert_any_call(
        label=tv._("Correct by ear"), command=viewer._correct_by_ear, state="disabled")
    viewer.media_path = "talk.wav"
    tv.TranscriptViewer._on_segment_right_click(viewer, event)
    menu.delete.assert_called_once_with(0, "end")
    menu.add_command.assert_any_call(
        label=tv._("Correct by ear"), command=viewer._correct_by_ear, state="normal")
    create_menu.assert_called_once()


@pytest.mark.parametrize("owns_grab", [True, False])
def test_viewer_destroy_dismisses_only_its_own_popup(monkeypatch, owns_grab):
    actions = Mock()
    menu = Mock()
    menu.tk.call = actions.tk_call
    actions.tk_call.side_effect = [str(menu) if owns_grab else ".other", ""]
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer._row_menu = menu
    viewer._registry_key = None
    viewer._export_poll_id = viewer._scan_start_id = viewer._vlc_bind_id = None
    monkeypatch.setattr(tv.tk.Toplevel, "destroy", lambda widget: actions.destroy(widget))

    viewer.destroy()

    expected = [call.tk_call("grab", "current", str(menu))]
    if owns_grab:
        expected.append(call.tk_call("::tk::MenuUnpost", str(menu)))
    assert actions.mock_calls == [*expected, call.destroy(viewer)]
