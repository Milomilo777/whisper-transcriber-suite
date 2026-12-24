"""Playback must leave the viewer's subtitle exports available for Save."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_player_disables_subtitle_discovery_only_on_windows(monkeypatch, platform):
    # The same instance also creates media when switching recordings.
    monkeypatch.setattr(transcript_viewer, "sys", SimpleNamespace(platform=platform))
    viewer = Mock(media_path="Interview.wav", segments=[], _pending_seek_ms=None,
                  _playback_audio_track=None)
    viewer._load_media = lambda: transcript_viewer.TranscriptViewer._load_media(viewer)
    transcript_viewer.TranscriptViewer._init_vlc_player(viewer)
    instance = viewer.vlc_mod.Instance
    instance.assert_called_once()
    assert ("--no-sub-autodetect-file" in instance.call_args.args) == (platform == "win32")
    instance.return_value.media_new.assert_called_once_with(viewer.media_path)
    viewer.vlc_player.set_media.assert_called_once_with(instance.return_value.media_new.return_value)
