"""tools/build_language_model_feed.py: what it writes is what the app accepts. No network."""
from __future__ import annotations

import hashlib
import json

import pytest

from core import language_model_feed as feed
from tests.core.test_language_model_feed import FILES, raw_row
from tools import build_language_model_feed as tool

COMMIT = "a" * 40


def fetcher(url: str, **changes) -> bytes:
    if "/api/models/" in url:
        assert f"/revision/{COMMIT}" in url
        siblings = [{"rfilename": name, "size": size if name == "model.bin" else 2} for name, size in FILES.items()]
        siblings[0]["lfs"] = {"size": FILES["model.bin"], "sha256": "c" * 64}
        siblings += [{"rfilename": "README.md", "size": 9}, {"rfilename": "vocabulary.txt", "size": 2}]
        return json.dumps({"sha": COMMIT, "siblings": siblings, **changes}).encode()
    assert "model.bin" not in url  # never the weights
    return b"{}"


@pytest.fixture
def published(tmp_path):
    path = tmp_path / "app_config.json"
    path.write_text('{"stats_url": "https://stats.whisper-transcriber-suite.com/v1/runs"}', encoding="utf-8")
    seed = tmp_path / "row.json"
    seed.write_text(json.dumps({k: v for k, v in raw_row().items() if k not in ("files", "engine")}), encoding="utf-8")
    return path, seed


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_add_withdraw_restore_and_check(published, capsys):
    path, seed = published
    for _twice in range(2):  # adding again replaces the row
        assert tool.main(["add", str(seed)], path=path, fetcher=fetcher) == 0
    config = read(path)
    assert config["stats_url"].endswith("/v1/runs") and len(config["language_models"]["rows"]) == 1
    row = feed.parse_row(config["language_models"]["rows"][0])
    assert row.revision == COMMIT and ("model.bin", FILES["model.bin"], "c" * 64) in row.files
    assert ("config.json", 2, hashlib.sha256(b"{}").hexdigest()) in row.files
    assert tool.main(["withdraw", "podlodka-large-v3-turbo-ru"], path=path) == 0
    assert read(path)["language_models"]["withdrawn"] == ["podlodka-large-v3-turbo-ru"]
    assert tool.main(["check"], path=path) == 0
    assert "1 published, 1 withdrawn" in capsys.readouterr().out
    assert tool.main(["restore", "podlodka-large-v3-turbo-ru"], path=path) == 0
    assert read(path)["language_models"]["withdrawn"] == []


@pytest.mark.parametrize("changes", [{"licence": "CC-BY-NC-4.0"}, {"language": "klingon"}, {"revision": ""},
                                     {"files": {}}, {"model": "../x"}, {"claim": "x" * 400}])
def test_a_bad_row_is_never_written(published, changes, capsys):
    path, seed = published
    before = path.read_bytes()
    seed.write_text(json.dumps({**read(seed), **changes}), encoding="utf-8")
    assert tool.main(["add", str(seed)], path=path, fetcher=fetcher) == 1
    assert path.read_bytes() == before and "Not published" in capsys.readouterr().err


def test_a_gated_repository_or_an_unknown_slug_is_refused(published):
    path, seed = published
    before = path.read_bytes()
    assert tool.main(["add", str(seed)], path=path, fetcher=lambda url: fetcher(url, gated="auto")) == 1
    assert tool.main(["withdraw", "large-v3"], path=path) == 1
    assert path.read_bytes() == before
    path.write_text(json.dumps({"language_models": {"rows": [raw_row(licence="?")]}}), encoding="utf-8")
    assert tool.main(["check"], path=path) == 1
