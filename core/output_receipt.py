"""Private proof of a complete export for the lifetime of one worker."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path

from .paths import windows_io_path
from .worker_exit import EXIT_FILE_ENV


def record(run_id: str, source: str, paths: list[str], digests: dict[str, bytes]) -> None:
    """Replace the previous job's receipt only after every writer succeeded."""
    marker = os.environ.get(EXIT_FILE_ENV)
    if not marker or not paths:
        return
    try:
        outputs = {path: digests[path].hex() for path in paths}
        target = Path(marker).with_name("publication.json")
        staged = target.with_suffix(".new")
        staged.write_text(json.dumps([run_id, source, outputs]), encoding="ascii")
        staged.replace(target)
    except Exception:
        # A missing receipt prevents inference only. Normal delivery still works.
        logging.getLogger(__name__).warning("Could not record output publication", exc_info=True)


def verified(marker: Path, run_id: str, source: str = "") -> list[str]:
    """Called after process exit, before its private directory is removed."""
    try:
        owner, original, outputs = json.loads(marker.with_name("publication.json").read_bytes())
        # A one-shot child calling the writer directly has no command ID.
        # Its private process directory and source bind that export. A
        # reusable worker always supplies the per-command run ID.
        if owner != run_id and not (owner == "" and source and original == source):
            return []
        if not run_id or not isinstance(outputs, dict):
            return []
        for path, expected in outputs.items():
            with open(windows_io_path(path), "rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    return []
        return list(outputs)
    except (OSError, ValueError, TypeError, RecursionError):
        return []


def available(paths: list[str], no_speech: bool) -> bool:
    """An empty file is a legitimate export only when no speech was found."""
    try:
        for path in paths:
            with open(windows_io_path(path), "rb") as stream:
                if not stream.read(1) and not no_speech:
                    return False
        return True
    except (OSError, ValueError, TypeError):
        return False
