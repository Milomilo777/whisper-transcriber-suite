"""Test transcript media pairing on disk without creating a window."""

import wave
from pathlib import Path

from app.dialogs.transcript_viewer import _find_media_next_to


def test_media_pairing_keeps_distinct_stems(tmp_path):
    sources = [tmp_path / "Masse.WAV", tmp_path / "Maße.WAV"]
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
