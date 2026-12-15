"""A successful save near the size limit must still be readable on Windows."""

import json

import pytest

from core import presets

from core.presets import MAX_BYTES, PresetStore


def test_last_preset_cannot_make_the_entire_store_unreadable(tmp_path):
    store = PresetStore(tmp_path / "presets.json")
    existing = {str(i): {"initial_prompt": "a" * 10_000} for i in range(104)}

    def encoded(entries):
        return json.dumps({"version": 1, "presets": entries}, ensure_ascii=False, indent=2)

    store.path.write_text(encoded(existing), encoding="utf-8")
    assert store.load() == existing
    empty = encoded({**existing, "last": {"initial_prompt": ""}})
    remaining = MAX_BYTES - len(empty.encode("utf-8")) - 10
    assert 0 < remaining <= 10_000
    last = {"initial_prompt": "z" * remaining}
    try:
        store.save("last", last)
    except ValueError:
        # Refusing a write that would exceed the byte limit is safe.
        assert store.load() == existing
    else:
        assert store.path.stat().st_size <= MAX_BYTES
        assert store.load() == {**existing, "last": last}


def test_legacy_crlf_store_at_normalized_limit_can_be_read_and_rewritten(tmp_path, monkeypatch):
    store = PresetStore(tmp_path / "presets.json")
    preset = {"initial_prompt": "caf\u00e9\r\nnotes"}
    entries = {"one": preset, "two": preset}
    body = json.dumps({"version": 1, "presets": entries}, ensure_ascii=False, indent=2).encode("utf-8")
    monkeypatch.setattr(presets, "MAX_BYTES", len(body))
    legacy = body.replace(b"\n", b"\r\n")
    store.path.write_bytes(legacy)
    assert store.load() == entries
    assert store.path.read_bytes() == legacy
    store.delete("two")
    assert store.load() == {"one": preset}
    store.save("two", preset)
    assert store.path.read_bytes() == body
    with pytest.raises(ValueError, match="full"):
        store.save("three", {})
    assert store.path.read_bytes() == body


def test_genuinely_oversized_crlf_store_is_left_untouched(tmp_path, monkeypatch):
    store = PresetStore(tmp_path / "presets.json")
    body = b'{"version":1,"presets":{}}\r\n'
    monkeypatch.setattr(presets, "MAX_BYTES", len(body) - 2)
    store.path.write_bytes(body)
    with pytest.raises(ValueError, match="too large"):
        store.save("one", {})
    assert store.path.read_bytes() == body


def test_crlf_allowance_excludes_utf16_character_bytes(tmp_path, monkeypatch):
    store = PresetStore(tmp_path / "presets.json")
    entries = {"one": {"initial_prompt": "\u0a0d"}}
    body = json.dumps({"version": 1, "presets": entries}, ensure_ascii=False).encode("utf-16-le")
    assert b"\r\n" in body
    store.path.write_bytes(body)
    monkeypatch.setattr(presets, "MAX_BYTES", len(body))
    assert store.load() == entries
    monkeypatch.setattr(presets, "MAX_BYTES", len(body) - 1)
    with pytest.raises(ValueError, match="too large"):
        store.load()
