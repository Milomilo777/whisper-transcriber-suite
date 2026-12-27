"""Use the Hub's own local-directory filenames, including its temporary suffix."""
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from faster_whisper import utils
from huggingface_hub import file_download

from core import config, language_models, model_manager, transcriber
from tests.core.test_mcp_control import call


def _download(folder, monkeypatch, revision):
    # Exercise the installed client's normal staging, move and metadata writes.
    # Stub only the remote metadata and bytes, and observe the open file's name.
    opened = []

    def metadata(**kwargs):
        return ("https://example.invalid/model.bin", revision * 64, revision * 40, 7, None, None)

    def transfer(url, stream, **kwargs):
        opened.append(Path(stream.name))
        stream.write(b"weights\0")

    monkeypatch.setattr(file_download, "_get_metadata_or_catch_error", metadata)
    monkeypatch.setattr(file_download, "http_get", transfer)
    file_download.hf_hub_download(
        "example/custom", "model.bin", local_dir=folder, force_download=True, token=False,
    )
    return opened[0]


def _interrupted_attempt(folder, monkeypatch):
    # Recreate what a hard exit leaves before the client's move and finally block.
    partial = _download(folder, monkeypatch, "a")
    (folder / "model.bin").unlink()
    partial.write_bytes(b"prefix")
    os.utime(partial, (1_600_000_000, 1_600_000_000))
    return partial


@pytest.mark.parametrize("case", ["plain", "nested", "same age", "newer", "unknown", "ambiguous", "other folder"])
def test_hashed_remnant_needs_a_unique_newer_sibling(tmp_path, monkeypatch, case):
    partial = _interrupted_attempt(tmp_path, monkeypatch)
    key, etag, *_ = partial.name.split(".")
    if case == "plain":
        partial = partial.rename(partial.with_name(f"{key}.{etag}.incomplete"))
    if case == "unknown":
        partial = partial.rename(partial.with_name(f"{key}.{etag}.unknown.incomplete"))
    if case == "ambiguous":
        (tmp_path / partial.name.rsplit(".", 2)[0]).write_bytes(b"also plausible")
    if case in ("nested", "other folder"):
        (partial.parent / "sub").mkdir()
        partial = partial.rename(partial.parent / "sub" / partial.name)
    folder = tmp_path / "sub" if case == "nested" else tmp_path
    folder.mkdir(exist_ok=True)
    finished = folder / "model.bin"
    finished.write_bytes(b"weights\0")
    if case in ("same age", "newer"):
        stamp = partial.stat().st_mtime_ns - (0 if case == "same age" else 10**9)
        os.utime(finished, ns=(stamp, stamp))
    assert model_manager._hf_download_unfinished(tmp_path) is (case not in ("plain", "nested"))
    assert partial.read_bytes() == b"prefix"


def test_finished_custom_download_recognises_real_hub_leftover(tmp_path, monkeypatch):
    partial = _interrupted_attempt(tmp_path, monkeypatch)
    assert model_manager._hf_download_unfinished(tmp_path)

    def finish(ref, output_dir):
        _download(Path(output_dir), monkeypatch, "b")
        (Path(output_dir) / "config.json").write_bytes(b"{}")

    monkeypatch.setattr(utils, "download_model", finish)
    cfg = {"model": {"name": "custom", "hf_repo": "example/custom"}, "model_path": str(tmp_path)}
    assert Path(model_manager.ensure_model(cfg)) == tmp_path
    assert partial.is_file()
    assert (tmp_path / "model.bin").read_bytes() == b"weights\0"


def test_long_transfer_name_can_outgrow_the_final_path(tmp_path, monkeypatch):
    folder = tmp_path / ("name" * 15)
    partial = _interrupted_attempt(folder, monkeypatch)
    _download(folder, monkeypatch, "b")
    assert partial.is_file()
    assert not model_manager._hf_download_unfinished(folder)


def test_dangling_literal_name_makes_a_hashed_match_ambiguous(tmp_path, monkeypatch):
    partial = _interrupted_attempt(tmp_path, monkeypatch)
    _download(tmp_path, monkeypatch, "b")
    literal = tmp_path / partial.name.rsplit(".", 2)[0]
    try:
        literal.symlink_to(tmp_path / "missing")
    except OSError:
        pytest.skip("symlink creation unavailable")
    assert model_manager._hf_download_unfinished(tmp_path)


def test_old_hub_partial_cannot_silently_change_assistant_clip_model(tmp_path, monkeypatch):
    cfg = {**config.DEFAULT_CONFIG, "hub_folder": str(tmp_path / "models"),
           "whisper_model": "tiny", "transcribe_backend": "faster_whisper",
           "mcp_allowed_folders": [str(tmp_path)]}
    monkeypatch.setattr(config, "load_config", lambda: cfg)
    monkeypatch.setattr(transcriber, "config", cfg)
    row = language_models.LANGUAGE_MODELS["ja"]
    folder = Path(language_models.whisper_model_folder(cfg, row))
    partial = _interrupted_attempt(folder, monkeypatch)
    _download(folder, monkeypatch, "b")
    (folder / "config.json").write_bytes(b"{}")
    assert partial.stat().st_mtime < (folder / "model.bin").stat().st_mtime
    media = tmp_path / "talk.wav"
    media.touch()

    def chosen_model():
        manager = Mock()
        manager.submit_local.return_value = "job"
        result = call("transcribe_file", {"path": str(media), "language": "ja",
                                         "clip_start": 2, "clip_end": 10}, manager=manager)
        assert not result["result"]["isError"], result
        return manager.submit_local.call_args.kwargs.get("language_model")

    selected = chosen_model()
    partial.unlink()
    assert chosen_model() == (row.model, row.name)
    assert selected == (row.model, row.name)
