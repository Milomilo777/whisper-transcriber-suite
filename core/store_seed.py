"""Stage the bundled Tiny data in the package profile before first use."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from . import hub, paths

SLUG = "tiny"
MODEL = {"name": "faster-whisper-tiny", "hf_repo": "Systran/faster-whisper-tiny"}
_FILES = ("config.json", "tokenizer.json", "vocabulary.txt", "model.bin")


def install(profile: Path) -> None:
    """Publish a complete copy once, leaving an existing cache untouched."""
    target = hub.model_folder_for(profile / "cache" / hub.HUB_SUBFOLDER_NAME, MODEL["name"])
    if target.exists():
        return
    source = Path(paths.resource_base()) / "store-tiny"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        for name in _FILES:
            shutil.copyfile(source / name, Path(staging) / name)
        try:
            Path(staging).rename(target)
        except FileExistsError:
            # Another app or worker published its copy first.
            if not target.is_dir():
                raise
