""""move downloads to another folder" leaves the small offline models behind."""
import json
from pathlib import Path

from core import config, storage, tinytranslate
from core.backends import kirinki_be, tinyasr


def test_every_downloaded_model_is_still_found_after_a_move(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "_another_reader", lambda folder: False)
    cache = Path(config.user_cache_dir())
    hub = cache / "models"
    hub.mkdir(parents=True)
    profile = Path(config.config_path())
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_text(json.dumps({"hub_folder": str(hub)}), encoding="utf-8")

    def models():
        return {"Kirinki": kirinki_be.folder() / kirinki_be.FILE,
                "TinyTranslate": tinytranslate.folder() / "models" / "core.ttpack.gz",
                "TinyASR": tinyasr.folder() / "tinyasr.wasm",
                "voices (control)": storage.cache_root(cache) / "tts" / "voice.bin"}

    for file in models().values():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"model")
    new = tmp_path / "other-disk" / "store"
    new.parent.mkdir()
    result = storage.move_files(
        {"storage_folder": "", "hub_folder": str(hub), "model_path": "", "ai_model_path": ""}, new, lambda: True)
    assert storage.cache_root(cache) == new and not result.kept  # the move reports that it is complete
    assert [name for name, file in models().items() if not file.is_file()] == []
