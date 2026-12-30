"""Which Whisper model the Live tab uses.

The Live tab transcribes a few seconds of audio at a time, so the model
must finish each chunk faster than the chunk lasts or text falls further
and further behind. Whisper's encoder always processes a 30 s window, so a
short chunk costs almost as much as a long one, and on a CPU the big
models simply cannot keep up. Measured on a 4-core/8-thread i7-6700
(int8, language named, one 8 s chunk of real speech):

    large-v3        ~19 s     large-v3-turbo  ~17 s
    medium          ~12 s     small           ~4 s      base   ~1.6 s

The default is ``tiny`` (owner request, 2026-09-23): it keeps up on any
machine and downloads in seconds. "auto" keeps the main model on a GPU
and picks a small model sized to the machine on a CPU. The user can
pick any model from the catalog; the choice is stored as ``live_model``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

#: ``live_model`` values that are not catalog slugs.
LIVE_AUTO = "auto"
LIVE_MAIN = "main"

#: ``live_model`` when the config has none.
LIVE_DEFAULT = "tiny"

#: Environment variable the Live tab sets on its worker subprocess.
LIVE_MODEL_ENV = "WHISPER_LIVE_MODEL"
LIVE_MAIN_ENV = "WHISPER_LIVE_MAIN"
DICTATION_ENV = "WHISPER_LIVE_DICTATION"
MAX_DICTATION_BYTES = 60 * 16_000 * 2  # mono signed 16-bit PCM


def main_model_identity(config: dict[str, Any]) -> str:
    """Only the main model selection checked in this window crosses to the worker."""
    from .model_manager import DEFAULT_MODEL_SLUG

    engine = str(config.get("transcribe_backend") or "faster_whisper").strip().lower()
    if engine == "nvidia_asr":
        return json.dumps([engine, str(config.get("nvidia_asr_model_id") or "").strip()])
    if engine == "whisper_cpp":
        from .backends.whisper_cpp import model_path_for_load
        path = model_path_for_load(str(config.get("hub_folder") or ""))
        return json.dumps([engine, os.path.normcase(str(path))])
    slug = str(config.get("whisper_model") or DEFAULT_MODEL_SLUG).strip()
    folder = config.get("hub_folder" if engine == "mlx_whisper" else "model_path")
    if engine == "faster_whisper" and not str(folder or "").strip():
        from .config import _apply_runtime_fallbacks
        folder = _apply_runtime_fallbacks(dict(config))["model_path"]
    return json.dumps([engine, slug, os.path.normcase(str(folder or ""))])


def require_local_engine(name: str) -> None:
    """Live microphone and system audio must stay on this computer."""
    if name not in ("faster_whisper", "whisper_cpp", "mlx_whisper", "nvidia_asr"):
        raise RuntimeError("Live needs a local speech model. Pick a model in the Live tab.")


def prepare_worker_model(config: dict[str, Any]) -> str | None:
    """Reject a missing override or a main model changed by another window."""
    if os.environ.get(LIVE_MODEL_ENV):
        slug = apply_env_override(config)
        if not slug:
            raise RuntimeError("Live model unavailable. Check the download and press Start again.")
    else:
        slug = None
    expected = os.environ.get(LIVE_MAIN_ENV)
    if expected and expected != main_model_identity(config):
        raise RuntimeError("Live model settings changed. Check the model and press Start again.")
    engine = str(config.get("transcribe_backend") or "faster_whisper").strip().lower()
    if expected:
        require_local_engine(engine)
    if os.environ.get(DICTATION_ENV) == "1":
        if not expected or engine != "faster_whisper":
            raise RuntimeError("Dictation needs a local faster-whisper model.")
        # Without this file faster-whisper tries a pretrained tokenizer from the Hub.
        if not (Path(config["model_path"]) / "tokenizer.json").is_file():
            raise RuntimeError("The dictation model is missing its tokenizer.")
    return slug


def recommended_cpu_slug(language: str | None, cpu_count: int | None = None) -> str:
    """Fastest model that still transcribes ``language`` usefully on a CPU.

    English has dedicated ``.en`` models, more accurate than multilingual
    ones of the same size. For every other language ``base`` is too weak
    to be worth showing, so ``small`` is the floor.
    """
    threads = cpu_count if cpu_count is not None else (os.cpu_count() or 1)
    if (language or "").lower() == "en":
        return "small.en" if threads >= 8 else "base.en"
    return "small"


def resolve_live_slug(
    config: dict[str, Any], language: str | None, device: str
) -> str | None:
    """Catalog slug the live worker should load, or None for the main model."""
    choice = str(config.get("live_model") or LIVE_DEFAULT).strip()
    if choice == LIVE_MAIN:
        return None
    if choice == LIVE_AUTO:
        if device and device != "cpu":
            return None
        return recommended_cpu_slug(language)
    return choice


def effective_live_slug(
    config: dict[str, Any], language: str | None, device: str
) -> str:
    """Catalog slug the live worker will really run (the main model's for None)."""
    from .model_manager import DEFAULT_MODEL_SLUG

    slug = resolve_live_slug(config, language, device)
    if slug:
        return slug
    return str(config.get("whisper_model") or DEFAULT_MODEL_SLUG).strip()


def live_alternative(
    config: dict[str, Any], language: str | None, device: str, slug: str
) -> tuple[str, str]:
    """``(live_model value, catalog slug)`` to use instead of English-only ``slug``.

    On a CPU: :func:`recommended_cpu_slug`, the fastest model that is still
    useful for ``language``. On a GPU: the main model when it is
    multilingual (it is fast enough there), else ``slug``'s multilingual
    twin.
    """
    from .model_manager import DEFAULT_MODEL_SLUG, is_english_only, multilingual_counterpart

    if not device or device == "cpu":
        pick = recommended_cpu_slug(language)
        return pick, pick
    main = str(config.get("whisper_model") or DEFAULT_MODEL_SLUG).strip()
    engine = str(config.get("transcribe_backend") or "faster_whisper").strip().lower()
    if engine in ("faster_whisper", "mlx_whisper") and is_english_only(config, main) is False:
        return LIVE_MAIN, main
    pick = multilingual_counterpart(config, slug)
    return pick, pick


def live_model_config(config: dict[str, Any], slug: str) -> dict[str, Any] | None:
    """A copy of ``config`` pointed at ``slug`` (for ensure_model / the worker).

    Returns None when ``slug`` is not in the merged model catalog.
    """
    from .hub import default_hub_folder, model_folder_for
    from .model_manager import catalog_resolve_entry

    entry = catalog_resolve_entry(config, slug)
    if entry is None:
        return None
    hub = str(config.get("hub_folder") or "").strip() or str(default_hub_folder())
    out = dict(config)
    out["model"] = entry
    out["whisper_model"] = slug
    out["model_path"] = str(model_folder_for(hub, entry["name"]))
    out["transcribe_backend"] = "faster_whisper"
    return out


def is_downloaded(model_config: dict[str, Any]) -> bool:
    """True when the config's model folder holds real (non-empty) weights."""
    from .hub import model_weights_present

    return model_weights_present(model_config.get("model_path"))


def apply_env_override(config: dict[str, Any]) -> str | None:
    """Worker side: repoint ``config`` in place at the model named in the env.

    Only the live worker's environment carries :data:`LIVE_MODEL_ENV`.
    Returns the slug applied, or None when unset, unknown or missing.
    The worker checks this result before loading any weights.
    """
    slug = os.environ.get(LIVE_MODEL_ENV, "").strip()
    if not slug:
        return None
    patched = live_model_config(config, slug)
    if patched is None or not is_downloaded(patched):
        return None
    for key in ("model", "whisper_model", "model_path", "transcribe_backend"):
        config[key] = patched[key]
    return slug
