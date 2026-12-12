"""Check setup instructions without downloading models."""

import re
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

from app.app import App, build_about_sections
from core import config, hub

ROOT = Path(__file__).resolve().parents[1]


def test_about_models_identifies_the_fresh_default(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    cfg = config.load_config(fetch_online=False)
    models = [line for _, section in build_about_sections()
              for title, lines in section if title == "Models" for line in lines]
    slug = cfg["whisper_model"].replace("-", " ")
    assert any(slug in line.lower() and "default" in line.lower() for line in models), (slug, models)


def test_manual_model_install_reaches_the_fresh_install_download_check(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    cfg = config.load_config(fetch_online=False)
    guide = (ROOT / "docs/INSTALL.md").read_text(encoding="utf-8")
    # Parse the documented destination without executing any code from the guide.
    example = re.search(r"""snapshot_download\(['"]([^'"]+)['"],\s*local_dir=r?['"]([^'"]+)['"]""", guide)
    assert example, "Check the manual model installation example"
    repo, directory = example.groups()
    assert directory.startswith("$env:LOCALAPPDATA\\")
    existing = guide.split("### Use an existing Whisper model from elsewhere", 1)[1].split("###", 1)[0]
    assert "select the matching model" in existing
    assert "models--Systran--faster-whisper-large-v3-turbo" in existing
    assert "network share is unavailable" in existing
    target = hub.default_hub_folder() / PureWindowsPath(directory).name
    target.mkdir(parents=True)
    # The initial presence check needs only a nonempty weight file.
    (target / "model.bin").write_bytes(b"weights")
    assert hub.model_weights_present(target)
    found = App._model_bytes_present(SimpleNamespace(app_config=cfg))
    assert (repo, target.name, found) == (cfg["model"]["hf_repo"], Path(cfg["model_path"]).name, True)
