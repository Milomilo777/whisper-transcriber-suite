"""The subfolder example from docs/CONFIG.md with a file picked by absolute path."""
import os
from pathlib import Path

import pytest

from app.domain.task_outputs import output_folders_for_paths
from core import transcriber
from core.paths import render_filename_template


def test_documented_subfolder_receives_the_transcript(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    media = tmp_path / "media"
    media.mkdir()
    source = media / "episode.wav"
    source.touch()
    template = "transcripts/{base}.{ext}"
    checked = output_folders_for_paths([str(source)], template, formats=["srt"])
    written = transcriber._write_outputs(
        str(source.with_suffix("")), [{"start": 0.0, "end": 1.0, "text": "hello"}],
        str(source), formats=["srt"], template=template,
    )

    folder = media / "transcripts"
    target = folder / "episode.srt"
    assert [Path(p) for p in written] == [target]
    assert "hello" in target.read_text(encoding="utf-8")
    assert [Path(p) for p in checked] == [folder]


def test_relative_folder_keeps_the_chapters_with_the_numbered_transcript(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = Path("media") / "episode.wav"
    source.parent.mkdir()
    source.touch()
    folder = source.parent / "transcripts"
    folder.mkdir()
    previous = folder / "episode.json"
    previous.write_bytes(b"original")
    written = transcriber._write_outputs(
        str(source.with_suffix("")), [{"start": 0.0, "end": 1.0, "text": "hello"}],
        str(source), formats=["json"], template="transcripts/{base}.{ext}",
        chapters=[{"title": "Intro", "start": 0.0, "end": 1.0}],
    )
    assert previous.read_bytes() == b"original"
    assert folder / "episode (1).json" in map(Path, written)
    assert (folder / "episode (1).chapters.json").is_file()


def test_absolute_and_leading_base_templates_keep_their_layout(tmp_path):
    base = str(tmp_path / "episode")
    fixed = str(tmp_path / "fixed.{ext}")
    assert render_filename_template(fixed, base=base, ext="txt") == str(tmp_path / "fixed.txt")
    assert render_filename_template("{base}/sub/{ext}", base=base, ext="txt") == base + "/sub/txt"
    assert render_filename_template("../out/{base}.{ext}", base=base, ext="txt") == base + ".txt"


@pytest.mark.parametrize("prefix", ["{lang}", "{speaker_count}"])
def test_empty_folder_token_keeps_the_rest_of_the_relative_path(tmp_path, prefix):
    base = str(tmp_path / "episode")
    rendered = render_filename_template(prefix + "/transcripts/{base}.{ext}", base=base, ext="txt")
    assert Path(rendered) == tmp_path / "transcripts" / "episode.txt"


def test_relative_template_does_not_follow_a_folder_link_outside_the_source(tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    link = media / "transcripts"
    try:
        os.symlink(tmp_path, link, target_is_directory=True)
    except OSError as error:
        pytest.skip(str(error))
    base = str(media / "episode")
    assert render_filename_template("transcripts/{base}.{ext}", base=base, ext="txt") == base + ".txt"


@pytest.mark.parametrize("template, parts", [
    ("{base}/{base}.{ext}", ("talk", "talk.srt")),
    ("{base}/{ext}/{base}.{ext}", ("talk", "srt", "talk.srt")),
    ("{base}_{base}.{ext}", ("talk_talk.srt",)),
])
def test_only_the_first_leading_base_carries_the_folder(tmp_path, template, parts):
    for name in ("talk", "گفتگو {a} v1.2"):
        rendered = render_filename_template(template, base=str(tmp_path / name), ext="srt")
        assert Path(rendered) == tmp_path.joinpath(*(part.replace("talk", name) for part in parts))


def test_a_folder_for_each_recording_receives_its_transcript(tmp_path):
    source = tmp_path / "talk.wav"
    source.touch()
    written = transcriber._write_outputs(
        str(source.with_suffix("")), [{"start": 0.0, "end": 1.0, "text": "hello"}],
        str(source), formats=["srt"], template="{base}/{base}.{ext}",
    )
    assert [Path(p) for p in written] == [tmp_path / "talk" / "talk.srt"]
