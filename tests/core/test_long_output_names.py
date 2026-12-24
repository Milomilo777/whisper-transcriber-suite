"""A source name can be legal and still leave no room for " (1)" or a longer extension."""
from __future__ import annotations

import os

import pytest

from core import paths
from core import transcriber as tr
from core.task import TranscriptionTask

SEGMENTS = [{"start": 0.0, "end": 1.0, "text": "hello"}]
full_names = pytest.mark.skipif(not paths._long_paths_enabled(), reason="This Windows allows 259 characters in all")


def _export(folder, stem, formats=("srt", "json", "txt"), **kwargs):
    return [os.path.basename(p) for p in tr._write_outputs(
        str(folder / stem), SEGMENTS, str(folder / f"{stem}.mp4"), list(formats), template="{base}.{ext}", **kwargs)]


@full_names
def test_a_second_run_of_a_long_name_is_saved_beside_the_first(tmp_path):
    stem = "a" * 250
    assert _export(tmp_path, stem) == [f"{stem}.srt", f"{stem}.json", f"{stem}.txt"]
    again = _export(tmp_path, stem)
    assert again == [f"{'a' * 246} (1).{ext}" for ext in ("srt", "json", "txt")]
    assert _export(tmp_path, stem)[0] == f"{'a' * 246} (2).srt"
    assert not list(tmp_path.glob(".*"))


@full_names
def test_an_extension_longer_than_the_medias_shortens_the_whole_set(tmp_path):
    names = _export(tmp_path, "b" * 252, chapters=[{"title": "Start", "start": 0.0, "end": 1.0}])
    assert {name.split(".")[0] for name in names} == {"b" * 241}
    assert [name.partition(".")[2] for name in names] == ["srt", "json", "txt", "chapters.json"]


@full_names
def test_two_long_names_that_become_equal_do_not_collide(tmp_path):
    first, second = (_export(tmp_path, "c" * 251 + last, ["json"]) for last in "xy")
    assert first == ["c" * 250 + ".json"] and second == ["c" * 246 + " (1).json"]


@full_names
def test_the_team_document_keeps_its_fixed_ending(tmp_path):
    pytest.importorskip("docx")
    name, = _export(tmp_path, "d" * 245, ["smtv_docx"], lang="en")
    taken = len(name) if os.name == "nt" else len(os.fsencode(name))  # NTFS counts letters, the others bytes
    assert taken == 255 and name.endswith("d -Transcription in English – Translation in English.docx")
    assert tr._smtv_output_path("talk vol. 2", "en").startswith("talk vol. 2 -Transcription")


@pytest.mark.skipif(os.name != "nt", reason="Windows path lengths")
def test_the_long_path_switch_is_read_as_windows_applies_it(tmp_path):
    try:
        with open(tmp_path / ("g" * 250), "xb"):
            works = True
    except OSError:
        works = False
    assert len(str(tmp_path)) > 10 and paths._long_paths_enabled() is works


@pytest.mark.skipif(os.name != "nt", reason="Windows path lengths")
def test_the_whole_path_fits_where_long_paths_are_switched_off(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "_long_paths_enabled", lambda: False)
    room = 259 - len(str(tmp_path)) - 1 - len(".srt")
    if room < 40:
        pytest.skip("Temporary root is too deep for this test case")
    stem = "e" * room
    assert _export(tmp_path, stem, ["srt"]) == [f"{stem}.srt"]
    again, = _export(tmp_path, stem, ["srt"])
    assert again == f"{'e' * (room - 4)} (1).srt" and len(str(tmp_path / again)) == 259
    team = tr._smtv_output_path(str(tmp_path / ("h" * (room - 5))), "en")
    assert len(team) == 259 and team.endswith("h -Transcription in English – Translation in English.docx")
    # One more character in ".json" shortens the set, here from the start.
    assert _export(tmp_path, "f" * room, ["srt", "json"]) == [f"{'f' * (room - 1)}.{ext}" for ext in ("srt", "json")]


@pytest.mark.skipif(os.name != "nt", reason="Windows path lengths")
def test_a_folder_that_is_too_deep_does_not_cripple_the_name(monkeypatch):
    monkeypatch.setattr(paths, "_long_paths_enabled", lambda: False)
    assert paths.name_excess("C:\\" + "d" * 250 + "\\talk (1).srt") == 0
    assert paths.name_excess("C:\\" + "d" * 200 + "\\" + "n" * 60 + ".srt") == 9


@pytest.mark.parametrize("stem, cut, expected", [
    ("talk", 0, "talk"), ("one two", 3, "one"), ("ab", 9, "a"), ("سلام\u200cها", 4, "سلام"),
])
def test_the_stem_is_cut_between_characters(stem, cut, expected, monkeypatch):
    monkeypatch.setattr(paths, "_name_units", len)
    if stem.startswith("س"):
        cut = 2
    assert paths.shorten_stem(os.path.join("folder", stem + ".srt"), cut) == os.path.join("folder", expected + ".srt")


def test_a_name_windows_refuses_is_exported_to_the_recovery_folder(tmp_path, monkeypatch):
    refused = OSError(22, "The filename, directory name, or volume label syntax is incorrect")
    refused.winerror = 123
    assert tr._is_output_destination_error(refused)
    install = __import__("core.convert", fromlist=["convert"])._install_new_output

    def refuse(staged, target, **kwargs):
        if os.path.dirname(target) == str(tmp_path):
            raise refused
        return install(staged, target, **kwargs)

    monkeypatch.setattr("core.convert._install_new_output", refuse)
    logs: list[str] = []
    task = TranscriptionTask(str(tmp_path / "talk.mp4"))
    written = tr._write_task_outputs(task, str(tmp_path / "talk"), SEGMENTS, task.file_path, ["srt", "json"],
                                     log_cb=logs.append)
    assert [os.path.basename(p) for p in written] == ["transcript.srt", "transcript.json"]
    assert "Recovered exports saved in" in logs[-1]
