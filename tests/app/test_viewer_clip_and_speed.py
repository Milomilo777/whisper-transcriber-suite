"""Save as clip from the selected lines, and the speed box, without a window."""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv
from core import clip_export


class Root:
    def after(self, _ms, call):
        time.sleep(0.01)
        call()


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v.master = Root()
    v.json_path = str(tmp_path / "گفتگو.json")
    v.media_path = str(tmp_path / "talk.mp4")
    v.segments = [
        {"start": 1.0, "end": 2.0, "text": "a", "audio_track": 1},
        {"start": 2.5, "end": 4.0, "text": "b"},
        {"start": 3.0, "end": 3.5, "text": "c"},
        {"start": 9.0, "end": "x", "text": "no end"},
    ]
    v._closing = False
    v._export_idle = SimpleNamespace(is_set=lambda: True)
    for name in ("_set_busy", "_clip_row", "_clip_progress", "after"):
        setattr(v, name, Mock())
    monkeypatch.setattr(tv, "notify", Mock())
    monkeypatch.setattr(tv, "show_error", Mock())
    monkeypatch.setattr(tv.tk, "StringVar", lambda *_a: SimpleNamespace(get=lambda: v.picked))
    monkeypatch.setattr(clip_export, "formats_for", lambda _source, **_kw: ("mp4", "mp3"))
    v.picked = "MP3"
    v.ask = Mock(side_effect=lambda **kw: str(tmp_path / kw["initialfile"]))
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", v.ask)
    v.export = Mock(side_effect=lambda _source, out, *_a, **_kw: out)
    monkeypatch.setattr(clip_export, "export_clip", v.export)
    return v


def test_the_part_runs_from_the_first_to_the_last_line(viewer):
    assert viewer._clip_part([1, 2]) == (2.5, 4.0) and viewer._clip_part([0, 1]) == (1.0, 4.0)
    assert viewer._clip_part([3]) is None and viewer._clip_part([]) is None
    assert viewer._clip_part([0, 2]) is None  # the words between would be in the clip
    viewer.media_path = None
    assert viewer._clip_part([0]) is None


@pytest.mark.parametrize("picked, name, saved", [
    ("MP3", None, "گفتگو 00.00.01-00.00.04.mp3"),
    ("MP4", None, "گفتگو 00.00.01-00.00.04.mp4"),
    ("", None, "گفتگو 00.00.01-00.00.04.mp4"),  # a dialog without a type list: the video
    ("MP4", "mine.mp3", "mine.mp3"),  # a typed ending wins
])
def test_the_name_and_the_chosen_type_reach_the_export(viewer, tmp_path, picked, name, saved):
    viewer.picked = picked
    if name:
        viewer.ask.side_effect = lambda **_kw: str(tmp_path / name)
    viewer._save_clip(1.0, 4.0)
    args, options = viewer.export.call_args
    assert args == (viewer.media_path, str(tmp_path / saved), 1.0, 4.0) and options["audio_track"] == 1
    assert tv.notify.call_args.args[1:] == (f"Saved {saved}", "success")
    assert viewer._clip_cancel is None and viewer._clip_row.grid_remove.called


def test_cancel_reaches_the_running_job_and_says_nothing(viewer):
    def export(*_a, cancel_check, **_kw):
        viewer._cancel_clip()
        assert cancel_check()
        raise clip_export.ClipCancelled("cancelled")

    viewer.export.side_effect = export
    viewer._save_clip(1.0, 2.0)
    assert not tv.notify.called and not tv.show_error.called and viewer._clip_cancel is None


def test_cancel_works_while_the_recording_is_read_before_the_save_dialog(viewer, monkeypatch):
    def formats(_source, *, cancel_check, progress_cb):
        assert viewer._clip_row.grid.called
        progress_cb(40)
        viewer._show_clip_progress(viewer._clip_cancel, [40.0])
        viewer._clip_progress.configure.assert_called_with(value=40.0)
        assert not cancel_check()
        viewer._cancel_clip()
        assert cancel_check()
        raise clip_export.ClipCancelled("cancelled")

    monkeypatch.setattr(clip_export, "formats_for", formats)
    viewer._save_clip(1.0, 2.0)
    assert not viewer.ask.called and not viewer.export.called and not tv.show_error.called
    assert viewer._clip_cancel is None and viewer._clip_row.grid_remove.called


def test_a_failure_is_shown_and_the_next_clip_can_start(viewer):
    viewer.export.side_effect = RuntimeError("disk full")
    viewer._save_clip(1.0, 2.0)
    assert tv.show_error.call_args.kwargs["detail"] == "disk full" and viewer._clip_cancel is None


def test_a_closed_dialog_or_window_starts_nothing(viewer):
    viewer.ask.side_effect = lambda **_kw: ""
    viewer._save_clip(1.0, 2.0)
    assert viewer._clip_cancel is None
    viewer.ask.reset_mock()
    viewer._closing = True
    viewer._save_clip(1.0, 2.0)
    assert not viewer.ask.called and not viewer.export.called


@pytest.mark.parametrize("row, kept", [("2", ("1", "2")), ("0", ("0",))])
def test_a_right_click_keeps_a_selection_it_lands_in(viewer, row, kept):
    chosen = [("1", "2")]
    viewer.tree = Mock(identify_row=lambda _y: row, selection=lambda: chosen[-1],
                       selection_set=lambda item: chosen.append((item,)))
    viewer._row_menu = Mock()
    viewer._add_line_commands = Mock()
    viewer._on_segment_right_click(SimpleNamespace(y=0, x_root=0, y_root=0))
    assert viewer._add_line_commands.call_args.args[1] == [int(i) for i in kept]


def test_the_highlight_runs_on_between_two_reports(viewer, monkeypatch):
    now = [10.0]
    monkeypatch.setattr(tv.time, "monotonic", lambda: now[0])
    viewer._pending_seek_ms = None
    viewer.vlc_player = SimpleNamespace(get_time=lambda: viewer.reported, is_playing=lambda: viewer.on,
                                        set_rate=Mock())
    viewer._speed_box = SimpleNamespace(get=lambda: "2×")
    viewer.tree = Mock()
    viewer._on_speed()
    viewer.vlc_player.set_rate.assert_called_once_with(2.0)
    viewer.reported, viewer.on = 5000, True
    assert viewer._playhead_ms() == 5000
    now[0] += 0.25
    assert viewer._playhead_ms() == 5500
    now[0] += 60  # playback stalled: do not run away
    assert viewer._playhead_ms() == 7000
    viewer.on = False
    assert viewer._playhead_ms() == 5000
    viewer.reported = 8000
    assert viewer._playhead_ms() == 8000


def test_every_speed_is_a_number():
    speeds = [float(text.rstrip("×")) for text in tv._SPEEDS]
    assert speeds == sorted(speeds) and speeds[0] == 0.5 and speeds[-1] == 2 and 1 in speeds
