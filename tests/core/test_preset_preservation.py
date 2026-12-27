import json

from core.presets import PresetStore, capture_settings


def test_preserve_other_entries(tmp_path):
    path = tmp_path / "presets.json"
    store = PresetStore(path)
    sibling = {"vad_threshold": 1, "hotwords": "می‌روم", "future": ["中文", None]}
    path.write_text(json.dumps({"version": 1, "presets": {"ไทย": sibling}, "extra": 3}))
    store.save("Other", {"vad_threshold": True, "future": 1})
    raw = json.loads(path.read_bytes())
    assert raw["presets"] == {"ไทย": sibling, "Other": {}}
    assert raw["extra"] == 3
    assert store.load()["ไทย"] == {"vad_threshold": 1.0, "hotwords": "می‌روم"}
    store.delete("Other", expected={})
    assert json.loads(path.read_bytes())["presets"]["ไทย"] == sibling
    store.delete("ไทย", expected=store.load()["ไทย"])


def test_only_valid_numeric_thresholds_are_converted():
    assert type(capture_settings({"vad_threshold": 1})["vad_threshold"]) is float
    for bad in (True, -1, 2, 10**400, "一"):
        assert capture_settings({"vad_threshold": bad}) == {}
