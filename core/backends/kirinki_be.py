"""Offline Kirinki-Global in a read-only Deno host. All languages share one verified archive."""
from __future__ import annotations

import os
import platform
import sys
from pathlib import Path
from typing import Any

from .. import distribution, verified_download as downloads
from ..js_runtime import find_deno
from ..language_models import KIRINKI_MODELS, kirinki_language
from ..paths import user_cache_dir
from ..storage import cache_root, ensure_directory
from .tinyasr import DenoASR

PIN = "89ee3f888432076d31830bc5373405cdd62b317a"
FILE = "kirinki-global-v1.zip"
SIZE = 133233274
SHA256 = "ac0e9efac7337aac28cd6973a9b3bb8741a36a7e578417e9153ed451063d39e9"
URL = f"https://huggingface.co/FeanorLabs/Kirinki-Global/resolve/{PIN}/portable/{FILE}"
ENGINE = Path(__file__).resolve().with_name("kirinki")
_BUSY = "Kirinki is in use. Wait for the other job to finish."
_MISSING = "Kirinki files are missing or damaged. Download them in Advanced settings."
_RUNTIME = "Kirinki needs Deno. Install Deno from the Download tab."
_PATH = "Deno cannot read both paths. Choose a model folder without a comma."
_LANGUAGE = "Select a language Kirinki supports, or switch to another engine."


def folder() -> Path:
    return cache_root(user_cache_dir()) / "kirinki" / PIN


def _lock():
    ensure_directory(folder())
    return downloads.exclusive_lock(folder() / "engine.lock", _BUSY, strict=True)


def install(language: str) -> None:
    if distribution.is_store_build():
        raise distribution.StoreFeatureUnavailable("This build only includes Faster-Whisper.")
    if language not in KIRINKI_MODELS:
        raise ValueError(_LANGUAGE)
    with _lock():
        downloads.download_verified(URL, folder() / FILE, size=SIZE, sha256=SHA256, what="Kirinki")


def remove(language: str) -> None:
    if language not in KIRINKI_MODELS:
        raise ValueError(_LANGUAGE)
    with _lock():
        path = folder() / FILE
        part = downloads.part_path(path)
        if downloads.part_stat(part) is not None:
            part.unlink()
        if downloads.is_verified(path, SIZE, SHA256):
            path.unlink()


def _working_dir() -> Path:
    # Deno splits permission lists at every comma, including doubled commas.
    return ENGINE if "," in str(ENGINE) else folder()


def _command(language: str) -> list[str]:
    deno = find_deno()
    if not deno:
        raise RuntimeError(_RUNTIME)
    model = (folder() / FILE).absolute()
    local = _working_dir() == ENGINE
    read = str(model if local else ENGINE)
    if "," in read:
        try:
            read = os.path.relpath(read, ENGINE)
        except ValueError:
            raise RuntimeError(_PATH) from None
        if "," in read:
            raise RuntimeError(_PATH)
    ffi = []
    name = {"win32": "kirinki.dll", "linux": "libkirinki.so"}.get(sys.platform)
    if sys.platform == "darwin" and platform.machine() == "arm64":
        name = "libkirinki.dylib"
    if name:
        library = ENGINE / name
        if library.is_file() and not library.is_symlink():
            ffi.append("--allow-ffi=" + ("./" + name if local else str(library)))
    return [deno, "run", "--no-config", "--no-lock", "--no-prompt", "--cached-only", "--no-npm",
            f"--allow-read=.,{read}", *ffi, str(ENGINE / "run.mjs"), str(model), language]


class Kirinki(DenoASR):
    name = "kirinki"
    label = "Kirinki"

    def load(self, status_cb=None, progress_cb=None, cancel_event=None) -> bool:
        if distribution.is_store_build():
            raise distribution.StoreFeatureUnavailable("This build only includes Faster-Whisper.")
        if not find_deno():
            raise RuntimeError(_RUNTIME)
        if not downloads.is_verified(folder() / FILE, SIZE, SHA256):
            raise RuntimeError(_MISSING)
        return True

    def is_ready(self) -> bool:
        try:
            return self.load()
        except (OSError, RuntimeError):
            return False

    def _prepare(self, language: str | None):
        code = kirinki_language(language)
        if not code:
            raise ValueError(_LANGUAGE)
        return code, _lock(), _working_dir(), _command

    @staticmethod
    def parse(pieces: list[dict[str, Any]], offset: float, seconds: float, language: str) -> list[dict[str, Any]]:
        from ..subtitle_split import split_long_cues

        rows = []
        last = 0.0
        for piece in pieces:
            start, end = float(piece["start"]), float(piece["end"])
            text = piece["text"].strip()
            if not text or not last <= start < end <= seconds + 0.001:
                raise RuntimeError("Kirinki returned invalid cue times. Try another engine.")
            rows.append(dict(start=offset + start, end=offset + end, text=text))
            last = end
        result = split_long_cues(rows, language, preserve_timing=True).segments
        if result and pieces[-1].get("forced"):
            result[-1]["kirinki_tail"] = rows[-1]["text"][-256:]
        return result
