"""A small model file that is there but empty or unreadable is fetched again, alone."""
from __future__ import annotations

import json

import pytest

from core import hub, model_download as md, model_manager as mm, transcriber as tr
from tests.core.test_model_download import PAYLOAD, REPO, Server, downloader, entry

GOOD = json.dumps({"model": {"vocab": {"a": 0}}}).encode()
DAMAGED = [b"", b"\0" * len(GOOD), GOOD[:-9]]


def _folder(tmp_path, **files):
    for name, body in {"model.bin": PAYLOAD, "config.json": b"{}", "vocabulary.txt": b"a\nb\n",
                       "tokenizer.json": GOOD, **files}.items():
        (tmp_path / name).write_bytes(body)
    return tmp_path


@pytest.mark.parametrize("name", ["tokenizer.json", "config.json", "preprocessor_config.json", "vocabulary.json"])
@pytest.mark.parametrize("body", DAMAGED)
def test_a_damaged_small_file_means_not_installed(tmp_path, name, body):
    assert not hub.model_weights_present(_folder(tmp_path, **{name: body}))


def test_an_empty_word_list_means_not_installed(tmp_path):
    assert not hub.model_weights_present(_folder(tmp_path, **{"vocabulary.txt": b""}))
    assert not hub.model_weights_present(_folder(tmp_path, **{"vocabulary.txt": b"\0\0\0\0"}))


def test_older_installations_stay_valid(tmp_path):
    folder = _folder(tmp_path, **{"tokenizer.json": b"\xef\xbb\xbf" + GOOD + b"\r\n", "vocabulary.json": b' ["a"] \n'})
    assert hub.model_weights_present(folder)
    for name in ("tokenizer.json", "vocabulary.json", "config.json", "vocabulary.txt"):
        (folder / name).unlink()  # other revisions have other files
        assert hub.model_weights_present(folder)


@pytest.mark.parametrize("body", DAMAGED)
def test_only_the_damaged_file_is_fetched(tmp_path, body):
    folder = _folder(tmp_path, **{"tokenizer.json": body})
    pinned = entry(PAYLOAD, **{"tokenizer.json": GOOD, "config.json": b"{}"})
    weights = (folder / "model.bin").stat().st_mtime_ns
    assert not md.model_complete(folder, pinned)
    assert md.downloaded_bytes(folder, pinned) < sum(info.size for info in pinned.files.values())
    with Server(GOOD) as server:
        assert downloader(server.url).download(REPO, folder, pinned)
    assert [path.rsplit("/", 1)[1] for path, _range in server.gets] == ["tokenizer.json"]
    assert (folder / "tokenizer.json").read_bytes() == GOOD
    assert (folder / "model.bin").stat().st_mtime_ns == weights
    assert md.model_complete(folder, pinned) and not list(folder.glob(".*saved*"))


def test_a_model_without_a_pin_loses_only_the_damaged_file_before_the_download(tmp_path, monkeypatch):
    import faster_whisper.utils as utils

    folder = _folder(tmp_path, **{"tokenizer.json": b""})
    seen = []

    def fetch(ref, output_dir):
        seen.append(sorted(p.name for p in folder.iterdir()))
        (folder / "tokenizer.json").write_bytes(GOOD)

    monkeypatch.setattr(utils, "download_model", fetch)
    monkeypatch.setattr(md, "load_manifest", dict)
    assert mm._download_via_huggingface("faster-whisper-tiny", folder, None, None, None, hf_repo="someone/else")
    assert seen == [["config.json", "model.bin", "vocabulary.txt"]]


def test_the_loader_names_the_damaged_file(tmp_path, monkeypatch):
    folder = _folder(tmp_path, **{"tokenizer.json": b""})
    monkeypatch.setitem(tr.config, "transcribe_backend", "faster_whisper")
    monkeypatch.setitem(tr.config, "model_path", str(folder))
    monkeypatch.setattr(tr, "_load_selected_whisper_model", lambda *a: pytest.fail("must not load"))
    assert not tr.load_existing_model()
    assert "tokenizer.json" in str(tr.MODEL_ERROR) and "model.bin" not in str(tr.MODEL_ERROR)
