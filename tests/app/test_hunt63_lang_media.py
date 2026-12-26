"""Test transcript media pairing on disk without creating a window."""

import wave
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv

from app.dialogs.transcript_viewer import _find_media_next_to


def test_unconfirmed_numbered_media_blocks_bare_fallback(tmp_path, monkeypatch):
    names = ["Talk.wav", "talk (1).wav"]
    monkeypatch.setattr(tv.os, "listdir", lambda folder: names)
    monkeypatch.setattr(tv.os.path, "isfile", lambda path: Path(path).name in names)
    transcript = str(tmp_path / "Talk (1).json")
    assert _find_media_next_to(transcript) is None
    names.reverse()
    assert _find_media_next_to(transcript) is None
    names.remove("talk (1).wav")
    assert _find_media_next_to(transcript) == str(tmp_path / "Talk.wav")


@pytest.mark.parametrize("binding", [False, True])
def test_known_job_does_not_guess_neighbor_on_open_or_reopen(tmp_path, monkeypatch, binding):
    transcript = tmp_path / "Talk (1).json"
    transcript.write_text("[]", encoding="utf-8")
    neighbor = transcript.with_suffix(".wav")
    neighbor.touch()
    source = tmp_path / "Talk.wav"
    path = str(transcript)
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.__dict__.update(
        media_path=str(neighbor), segments=[{"text": "unsaved"}], _saved_segments=[],
        _comparison_repair_path=None, _output_paths=None, _export_running=False,
        _disk_stamp=tv._file_stamp(path), _scan_siblings=Mock(), _refresh_media_label=Mock(),
        vlc_mod=Mock(), vlc_player=Mock(), vlc_instance=Mock(), play_btn=Mock(), winfo_exists=lambda: True,
        _vlc_bind_pending=binding, _fit_recording=Mock(),
        deiconify=Mock(), lift=Mock(), focus_force=Mock(),
    )
    constructor = Mock()
    monkeypatch.setattr(tv, "TranscriptViewer", constructor)
    monkeypatch.setattr(tv, "_OPEN_VIEWERS", {})
    tv.open_viewer(None, path, media_path=str(source), output_paths=[path])
    assert constructor.call_args.kwargs["allow_media_guess"] is False
    source.touch()
    tv._OPEN_VIEWERS[tv._viewer_key(path)] = viewer
    tv.open_viewer(None, path, media_path=str(source), output_paths=[path])
    viewer.vlc_player.stop.assert_called_once()
    viewer.vlc_instance.media_new.assert_called_once_with(str(source))
    viewer.vlc_player.set_media.assert_called_once_with(viewer.vlc_instance.media_new.return_value)
    assert viewer._fit_recording.call_count == int(not binding)
    viewer._scan_siblings.assert_called_once_with("[]")
    assert viewer.media_path == str(source) and viewer.segments[0]["text"] == "unsaved"


def test_media_pairing_keeps_distinct_stems(tmp_path):
    sources = [tmp_path / "Masse.WAV", tmp_path / "Maße.WAV"]
    sources[0].touch()
    if sources[1].exists() and sources[0].samefile(sources[1]):
        pytest.skip("filesystem folds 'ß' and 'ss' to the same file")
    for index, source in enumerate(sources, 1):
        source.with_suffix(".json").write_text("[]", encoding="utf-8")
        with wave.open(str(source), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", "none"))
            audio.writeframes(b"\0\0" * (1000 * index))

    # Check both names so directory iteration order cannot mask the collision.
    for source in sources:
        found = _find_media_next_to(str(source.with_suffix(".json")))
        assert found is not None
        assert Path(found).samefile(source), (found, source)


def test_missing_media_does_not_guess_an_expanded_stem(tmp_path):
    (tmp_path / "Maße.mp4").touch()
    assert _find_media_next_to(str(tmp_path / "Masse.json")) is None
    exact = tmp_path / "Masse.WaV"
    exact.touch()
    assert _find_media_next_to(str(tmp_path / "Masse.en-translated (1).json")) == str(exact)


def test_media_case_alias_follows_the_volume(tmp_path):
    actual = tmp_path / "Clip.WaV"
    actual.touch()
    found = _find_media_next_to(str(tmp_path / "clip.json"))
    if (tmp_path / "clip.wav").is_file():
        assert found and actual.samefile(found)
    else:
        assert found is None


def test_ambiguous_extension_declines_pairing(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr(os, "listdir", lambda folder: ["a.WAV", "a.wav"])
    monkeypatch.setattr(os.path, "isfile", lambda path: True)
    assert _find_media_next_to(str(tmp_path / "a.json")) is None


def test_media_never_pairs_by_short_filename(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr(os, "listdir", lambda folder: ["SampleLongName.wav"])
    monkeypatch.setattr(os.path, "isfile", lambda path: path.endswith("SAMPLE~1.wav"))
    assert _find_media_next_to(str(tmp_path / "SAMPLE~1.json")) is None


def test_media_alias_respects_the_live_volume_identity_check(tmp_path, monkeypatch):
    import os
    from core import paths

    media = tmp_path / "Clip.wav"
    media.touch()
    monkeypatch.setattr(paths, "same_existing_file", lambda a, b: False)
    monkeypatch.setattr(os.path, "isfile", lambda path: True)
    assert _find_media_next_to(str(tmp_path / "clip.json")) is None
    monkeypatch.setattr(paths, "same_existing_file", lambda a, b: True)
    assert _find_media_next_to(str(tmp_path / "clip.json")) == str(media)
