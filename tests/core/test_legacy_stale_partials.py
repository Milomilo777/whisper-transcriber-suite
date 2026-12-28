"""A cut-off attempt of an older revision must not make a finished model look unfinished.

huggingface_hub keeps a transfer as ``.cache/huggingface/download/<file>.<etag>.incomplete`` and
moves it onto ``<file>`` when it is whole. When a file changed between two attempts, the first
attempt's partial (another etag) stays behind after the second one finishes. It used to make
``_hf_download_unfinished`` report a complete model as cut off: a download that had really
finished was reported as failed, and the "is it installed?" gates offered the download again.

Only a partial that is OLDER than the finished file it belongs to is a leftover. A newer one is an
interrupted update of that file, and a partial of a file that is not there is an unfinished
download, so both still count. No network, no Hub metadata: the decision uses the folder alone.
"""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from core import model_manager as mm

NOW = 1_800_000_000


def _file(path: Path, data: bytes, mtime: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))
    return path


def _partial(model: Path, relative: str, etag: str, mtime: float) -> Path:
    name = Path(relative)
    return _file(model / ".cache" / "huggingface" / "download" / name.parent / f"{name.name}.{etag}.incomplete",
                 b"prefix", mtime)


def test_a_partial_older_than_its_finished_file_is_a_leftover(tmp_path):
    _file(tmp_path / "model.bin", b"weights", NOW)
    _partial(tmp_path, "model.bin", "oldetag", NOW - 3600)
    assert mm._hf_download_unfinished(tmp_path) is False


def test_a_leftover_beside_a_file_in_a_subfolder_is_found_by_its_path(tmp_path):
    _file(tmp_path / "model.bin", b"weights", NOW)
    _file(tmp_path / "sub" / "dir" / "tokenizer.json", b"{}", NOW)
    _partial(tmp_path, "sub/dir/tokenizer.json", "oldetag", NOW - 60)
    assert mm._hf_download_unfinished(tmp_path) is False


def test_a_partial_of_a_file_that_is_not_there_is_unfinished(tmp_path):
    _file(tmp_path / "model.bin", b"weights", NOW)
    _partial(tmp_path, "tokenizer.json", "etag", NOW - 60)
    assert mm._hf_download_unfinished(tmp_path) is True


def test_a_partial_newer_than_the_old_file_is_an_interrupted_update(tmp_path):
    _file(tmp_path / "model.bin", b"older weights", NOW - 86400)
    _partial(tmp_path, "model.bin", "newetag", NOW)
    assert mm._hf_download_unfinished(tmp_path) is True


def test_a_partial_with_the_same_time_is_not_assumed_to_be_a_leftover(tmp_path):
    _file(tmp_path / "model.bin", b"weights", NOW)
    _partial(tmp_path, "model.bin", "etag", NOW)
    assert mm._hf_download_unfinished(tmp_path) is True


def test_a_partial_without_an_etag_in_its_name_is_unfinished(tmp_path):
    _file(tmp_path / "model.bin", b"weights", NOW)
    _file(tmp_path / ".cache" / "huggingface" / "download" / "old.incomplete", b"prefix", NOW - 60)
    assert mm._hf_download_unfinished(tmp_path) is True


def test_one_real_unfinished_file_outweighs_any_number_of_leftovers(tmp_path):
    _file(tmp_path / "model.bin", b"weights", NOW)
    _partial(tmp_path, "model.bin", "old1", NOW - 60)
    _partial(tmp_path, "model.bin", "old2", NOW - 30)
    _partial(tmp_path, "vocabulary.json", "etag", NOW - 30)
    assert mm._hf_download_unfinished(tmp_path) is True


def test_a_cut_off_part_file_is_still_unfinished(tmp_path):
    _file(tmp_path / "model.bin", b"weights", NOW)
    _file(tmp_path / "tokenizer.json.part", b"x", NOW)
    assert mm._hf_download_unfinished(tmp_path) is True


def test_a_finished_legacy_download_with_an_older_leftover_reports_ready(tmp_path, monkeypatch):
    """The whole path: the Hub download returns, the folder is complete, only a leftover remains."""
    from faster_whisper import utils

    from core import model_download as md

    leftover = _partial(tmp_path, "model.bin", "oldetag", NOW - 7200)

    def finish(ref, output_dir):
        _file(Path(output_dir) / "model.bin", b"weights\0", NOW)
        _file(Path(output_dir) / "config.json", b"{}", NOW)

    monkeypatch.setattr(utils, "download_model", Mock(side_effect=finish))
    monkeypatch.setattr(md, "load_manifest", lambda: {})
    config = {"model": {"name": "custom", "hf_repo": "custom/repo"}, "model_path": str(tmp_path)}
    assert Path(mm.ensure_model(config)) == tmp_path
    assert leftover.is_file()  # nothing is deleted; the file is just not counted


@pytest.mark.parametrize("remnant", ["model.bin.oldetag.incomplete", "tokenizer.json.oldetag.incomplete"])
def test_a_download_that_returned_with_a_real_gap_still_fails(tmp_path, monkeypatch, remnant):
    """The Hub returns quietly when it cannot be reached: a missing or cut-off file is still a failure."""
    from faster_whisper import utils

    from core import model_download as md

    cache = tmp_path / ".cache" / "huggingface" / "download"
    _file(cache / remnant, b"prefix", NOW - 60)

    def partial_only(ref, output_dir):
        if remnant.startswith("tokenizer"):
            _file(Path(output_dir) / "model.bin", b"weights", NOW - 3600)  # the tokenizer never arrived

    monkeypatch.setattr(utils, "download_model", Mock(side_effect=partial_only))
    monkeypatch.setattr(md, "load_manifest", lambda: {})
    config = {"model": {"name": "custom", "hf_repo": "custom/repo"}, "model_path": str(tmp_path)}
    with pytest.raises(RuntimeError, match="did not complete"):
        mm.ensure_model(config)
