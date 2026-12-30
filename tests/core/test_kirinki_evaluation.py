"""Offline controls for the paired Kirinki evaluation."""
import hashlib
import json

import pytest

from tools.kirinki import score
from tools.kirinki.score import distance, tokens, validate_pair


def test_score_units():
    assert tokens("We’re ２!", "en") == ["were", "2"]
    assert tokens("서울 학교.", "ko") == list("서울학교")
    assert tokens("あ、猫！", "ja") == ["あ", "猫"]
    assert tokens("No, no.", "es") == ["no", "no"]
    assert distance(["a", "b"], ["b", "b", "a"]) == 2


def test_unsupported_languages():
    for language in ("fa", "ar", "zh", "vi", "th", "en-US", ""):
        with pytest.raises(ValueError):
            tokens("می‌روم", language)


def test_pair():
    expected = {str(i) for i in range(50)}
    validate_pair(expected, list(expected))
    for bad in (list(expected)[:-1], list(expected) + ["1"], ["x"] * 50):
        with pytest.raises(ValueError):
            validate_pair(expected, bad)


def test_same_recordings(tmp_path, monkeypatch):
    files = [f"{i}.wav" for i in range(50)]
    folder = tmp_path / "می‌روم" / "en"
    folder.mkdir(parents=True)
    digest = hashlib.sha256("\n".join(sorted(files)).encode()).hexdigest()
    monkeypatch.setitem(score.SETS, "en", digest)
    monkeypatch.setitem(score.BASE, "en", 2.0)
    refs, tiny, kir = {}, [], []
    for i, name in enumerate(files):
        data = bytes([i])
        (folder / name).write_bytes(data)
        refs[name] = {"raw": "don't"}
        tiny.append(dict(lang="en", file="fl/en/" + name, words=[["do" if not i else "dont"]]))
        kir.append(dict(language="en", file=name, text="dont", sha256=hashlib.sha256(data).hexdigest()))
    (folder / "refs.json").write_text(json.dumps(refs))
    (tmp_path / "tiny-en-ru-uk.jsonl").write_text("\n".join(map(json.dumps, tiny)))
    (tmp_path / "en.jsonl").write_text("\n".join(map(json.dumps, kir)))
    source = {row["file"]: dict(raw="don't", sha256=row["sha256"]) for row in kir}
    (tmp_path / "en.json").write_text(json.dumps(source))
    args = ("en", folder.parent, tmp_path, tmp_path, tmp_path)
    assert score.compare(*args) == ("en", 50, 1, 0, 0.0)
    kir[0]["text"] = "do"
    (tmp_path / "en.jsonl").write_text("\n".join(map(json.dumps, kir)))
    assert score.compare(*args) == ("en", 50, 1, 1, 2.0)
    kir[0]["text"] = ""
    kir[1]["text"] = "no"
    (tmp_path / "en.jsonl").write_text("\n".join(map(json.dumps, kir)))
    assert score.compare(*args) == ("en", 50, 1, 2, 4.0)
    kir[0]["text"] = kir[1]["text"] = "dont"
    for other in ("es", None):
        kir[0]["language"] = other
        (tmp_path / "en.jsonl").write_text("\n".join(map(json.dumps, kir)))
        with pytest.raises(ValueError, match="language"):
            score.compare(*args)
    kir[0]["language"] = "en"
    (tmp_path / "en.jsonl").write_text("\n".join(map(json.dumps, kir)))
    source[files[0]]["raw"] = "unrelated"
    (tmp_path / "en.json").write_text(json.dumps(source))
    with pytest.raises(ValueError, match="Reference changed"):
        score.compare(*args)
    source[files[0]]["raw"] = "don't"
    (tmp_path / "en.json").write_text(json.dumps(source))
    monkeypatch.setitem(score.BASE, "en", 0)
    with pytest.raises(ValueError, match="rate"):
        score.compare(*args)
    (folder / files[0]).write_bytes(b"changed")
    kir[0]["sha256"] = hashlib.sha256(b"changed").hexdigest()
    (tmp_path / "en.jsonl").write_text("\n".join(map(json.dumps, kir)))
    with pytest.raises(ValueError, match="Recording changed"):
        score.compare(*args)
    monkeypatch.setitem(score.SETS, "en", "other")
    with pytest.raises(ValueError, match="Wrong FLEURS"):
        score.compare(*args)
