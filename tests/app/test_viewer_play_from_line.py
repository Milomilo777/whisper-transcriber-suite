"""Play starts at the line the person chose, also before the first Play and after the end.

``Player`` behaves like libvlc 3: a stopped player ignores ``set_time``, an ended one ignores
``play`` too, and new media starts at its ``:start-time``.
"""
from __future__ import annotations

from enum import Enum
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv

State = Enum("State", "NothingSpecial Opening Buffering Playing Paused Stopped Ended Error")
LENGTH = 240_000


class Media:
    def __init__(self, path):
        self.options: list[str] = []
        self.add_option = self.options.append
        self.parse_with_options = Mock()
        self.get_duration = lambda: LENGTH


class Player:
    def __init__(self):
        self.state, self.time, self.media = State.NothingSpecial, -1, None

    def set_media(self, media):
        self.state, self.time, self.media = State.NothingSpecial, -1, media

    def play(self):
        if self.state is State.Paused:
            self.state = State.Playing
        elif self.state in (State.NothingSpecial, State.Stopped):
            start = [o for o in self.media.options if o.startswith(":start-time=")]
            self.state = State.Playing
            self.time = round(float(start[-1].split("=")[1]) * 1000) if start else 0

    def pause(self):
        self.state = State.Paused

    def is_playing(self):
        return int(self.state is State.Playing)

    def set_time(self, ms):
        if self.state in (State.Playing, State.Paused):
            self.time = ms

    get_state = property(lambda self: lambda: self.state)
    get_time = property(lambda self: lambda: self.time)
    get_length = property(lambda self: lambda: LENGTH if self.time >= 0 else -1)

    def get_position(self):
        return self.time / LENGTH if self.time >= 0 else -1.0


@pytest.fixture
def viewer():
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v.segments = [{"start": 0.0, "end": 9.0, "text": "first"}, {"start": 156.0, "end": 160.0, "text": "chosen"}]
    v.vlc_mod = SimpleNamespace(State=State, MediaParseFlag=SimpleNamespace(local=0))
    v.vlc_instance = SimpleNamespace(media_new=Media)
    v.vlc_player = Player()
    v.media_path = "talk.mp3"
    v._closing = v._vlc_bind_pending = v._seeking = False
    v._active_segment_idx = v._active_word_idx = None
    for name in ("play_btn", "position_var", "time_var", "seek_var", "tree", "_words_lbl", "after",
                 "_show_flag_reason"):
        setattr(v, name, Mock())
    v._tags_for = lambda _idx: ()
    v.tree.selection.return_value = ("1",)
    v.tree.focus.return_value = "1"
    v._load_media()
    return v


def _tick(viewer):
    viewer._update_position()
    return viewer.time_var.set.call_args.args[0], viewer._active_segment_idx


def test_play_starts_at_the_selected_line(viewer):
    viewer._on_segment_select(Mock())
    # Before Play: the line's text and time are already shown.
    assert _tick(viewer) == ("02:36 / 04:00", 1)
    assert viewer._words_lbl.configure.call_args.kwargs["text"] == "chosen"
    viewer._toggle_play()
    assert viewer.vlc_player.time == 156_000
    viewer.vlc_player.time += 250
    assert _tick(viewer) == ("02:36 / 04:00", 1) and viewer._pending_seek_ms is None


def test_double_click_and_a_search_result_start_there(viewer):
    viewer._on_segment_double_click(Mock())
    assert viewer.vlc_player.is_playing() and viewer.vlc_player.time == 156_000
    viewer.vlc_player.set_media(Media(""))
    viewer._seek_to(42.5)  # what "Open at result" does while the window is built
    viewer._toggle_play()
    assert viewer.vlc_player.time == 42_500


def test_after_the_end_play_works_again(viewer):
    viewer._toggle_play()
    viewer.vlc_player.state, viewer.vlc_player.time = State.Ended, LENGTH - 1000
    _tick(viewer)
    assert viewer.play_btn.configure.call_args.kwargs["text"] == tv._("▶ Play")
    viewer._toggle_play()
    assert (viewer.vlc_player.state, viewer.vlc_player.time) == (State.Playing, 0)
    viewer.vlc_player.state = State.Ended
    viewer._on_segment_double_click(Mock())
    assert viewer.vlc_player.time == 156_000


def test_a_line_chosen_while_the_file_opens_is_reached(viewer):
    viewer._toggle_play()
    viewer.vlc_player.state = State.Opening
    viewer._seek_to(156)
    viewer.vlc_player.state, viewer.vlc_player.time = State.Playing, 0
    _tick(viewer)
    assert viewer._pending_seek_ms == 156_000  # the clock does not run yet
    viewer.vlc_player.time = 40
    _tick(viewer)
    assert viewer.vlc_player.time == 156_000 and viewer._pending_seek_ms is None


def test_skip_slider_and_restart_before_the_first_play(viewer):
    viewer._seek_to(100)
    viewer._skip(-5000)
    assert viewer._pending_seek_ms == 95_000
    viewer._seeking = True
    viewer.seek_var.get.return_value = tv._fraction_to_slider(0.5)
    viewer._on_seek_release(Mock())
    assert viewer._pending_seek_ms == LENGTH // 2 and viewer._seeking is False
    viewer._restart()
    assert viewer.vlc_player.time == 0 and viewer.vlc_player.is_playing()


def test_a_seek_while_playing_or_paused_is_immediate(viewer):
    viewer._toggle_play()
    viewer._seek_to(10)
    assert viewer.vlc_player.time == 10_000
    viewer._toggle_play()
    viewer._on_segment_select(Mock())
    assert viewer.vlc_player.time == 156_000 and viewer.vlc_player.state is State.Paused
    media = viewer.vlc_player.media
    viewer._toggle_play()  # resume, not a new start
    assert viewer.vlc_player.media is media and viewer.vlc_player.time == 156_000


@pytest.mark.parametrize("compare", [False, True])
def test_other_viewer_yields_playback(viewer, monkeypatch, compare):
    from app.dialogs.viewer_reread import Compare

    viewer._toggle_play()
    monkeypatch.setitem(tv._OPEN_VIEWERS, "گفت‌وگو", viewer)
    other = SimpleNamespace(vlc_player=Player(), _load_at_start_time=Mock())
    other.vlc_player.media = Media("第二.mp3")
    if compare:
        reader = SimpleNamespace(viewer=other, sound=Mock(), part=Mock(start=0),
                                 pause=lambda: False, listen=Mock())
        Compare.play(reader)
        reader.sound.play.assert_called_once()
    else:
        tv.play_transcript_audio(other)
        assert other.vlc_player.is_playing()
    assert viewer.vlc_player.state is State.Paused


@pytest.mark.parametrize("state", [State.Opening, State.Buffering, State.Ended])
def test_handoff_never_restarts_a_player(viewer, monkeypatch, state):
    player = viewer.vlc_player
    player.state = state
    player.play = Mock()
    player.set_pause = Mock()
    if state == State.Ended:
        player.is_playing = Mock(side_effect=[True, False, False])
    monkeypatch.setitem(tv._OPEN_VIEWERS, "first", viewer)
    tv.play_transcript_audio(SimpleNamespace(vlc_player=Mock(), _load_at_start_time=Mock()))
    player.play.assert_not_called()
    if state != State.Ended:
        player.set_pause.assert_called_once_with(1)


def test_ear_pause_while_vlc_opens(viewer):
    from app.dialogs.viewer_ear import Ear
    viewer.vlc_player.state = State.Opening
    viewer.vlc_player.set_pause = Mock()
    ear = SimpleNamespace(viewer=viewer, current=lambda: True, box=Mock(), replay=Mock(), cancel_timer=Mock())
    ear.stop = lambda: Ear.stop(ear)
    Ear.toggle(ear)
    ear.replay.assert_not_called()
    viewer.vlc_player.set_pause.assert_called_once_with(1)


def test_pause_when_vlc_is_already_audible_during_selection(viewer):
    viewer._audio_track_pending = True
    viewer.vlc_player.state = State.Playing
    viewer.vlc_player.set_pause = Mock()
    viewer._toggle_play()
    assert viewer._audio_track_paused
    viewer.vlc_player.set_pause.assert_called_once_with(1)


def test_ear_stop_at_eof_does_not_restart(viewer):
    from app.dialogs.viewer_ear import Ear
    player = viewer.vlc_player
    player.state = State.Ended
    player.is_playing = Mock(side_effect=[True, False, False])
    player.set_pause = Mock()
    player.play = Mock()
    Ear.stop(SimpleNamespace(viewer=viewer, cancel_timer=Mock()))
    player.play.assert_not_called()
