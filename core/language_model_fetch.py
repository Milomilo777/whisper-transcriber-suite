"""Download a language model (ADR 0015) to this computer without switching to it (ADR 0018).

The web / LAN page may ask the computer to fetch the model trained for a language, so later web
jobs in that language run on it (ADR 0016). Only offered rows of :mod:`core.language_models`
can be fetched (fixed Hugging Face repositories, never a URL from the request), one download at a
time, and the desktop's own engine and model are never changed. A Whisper-engine row lands in its
folder under the model folder, as the model picker would put it; a transformers-engine row installs
the engine's libraries when they are missing or older than their pins, then puts the model files in
the Hugging Face cache, where the engine loads them from.
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Callable

from . import language_models as lm

logger = logging.getLogger(__name__)

#: Model files the transformers engine never reads (the NeMo checkpoint duplicates the weights).
_SKIP_FILES = ["*.nemo", "assets/*"]
#: Room the transformers engine's libraries take when they are not installed yet.
_ENGINE_BYTES = 1_200 * 1024 * 1024

_LOCK = threading.Lock()
_STATE: dict[str, dict[str, Any]] = {}  # language -> {"state", "percent", "message"}


def status(language: str) -> dict[str, Any] | None:
    """A copy of the last download state for ``language`` ("downloading", "failed" or "done"),
    or None when no download was asked for since the app started."""
    with _LOCK:
        entry = _STATE.get(lm.normalize(language))
        return dict(entry) if entry else None


def busy() -> bool:
    with _LOCK:
        return any(e["state"] == "downloading" for e in _STATE.values())


def start(language: str, cfg: dict[str, Any]) -> tuple[str, str]:
    """Start fetching the model for ``language`` in the background.

    Returns ``(outcome, message)``; outcome is "started", "installed" (nothing to do), "busy"
    (another download runs), "unknown" (no model for that language), or "refused" (offline, no
    room on the disk, or this build cannot install the engine). Never raises.
    """
    row = lm.for_language(language)
    if row is None:
        return "unknown", "No model trained for that language is offered."
    if lm.installed_here(row, cfg):
        return "installed", f"{row.name} is already on this computer."
    problem = _refusal(row, cfg)
    if problem:
        return "refused", problem
    with _LOCK:
        if any(e["state"] == "downloading" for e in _STATE.values()):
            return "busy", "Another model is downloading; try again when it has finished."
        _STATE[row.language] = {"state": "downloading", "percent": None, "message": "Starting…"}
    snapshot = dict(cfg)
    thread = threading.Thread(target=_run, args=(row, snapshot), name=f"lm-fetch-{row.language}",
                              daemon=True)
    try:
        thread.start()
    except Exception as e:
        # "can't start new thread" under thread exhaustion: without this,
        # the "downloading" state committed above never clears and busy()
        # refuses every later request until the app restarts.
        with _LOCK:
            if _STATE.get(row.language, {}).get("state") == "downloading":
                del _STATE[row.language]
        logger.warning("Could not start the %s model download thread: %s", row.name, e)
        return "refused", f"Could not start the download of {row.name}: {e}"
    logger.info("language model download started: %s (%s)", row.name, row.model)
    return "started", f"Downloading {row.name} (about {row.size_gb:.1f} GB) to this computer."


def _refusal(row: lm.LanguageModel, cfg: dict[str, Any]) -> str:
    """Why ``row`` cannot be fetched now, or ""."""
    from . import offline

    if offline.is_offline():
        return "This computer is set to Work offline."
    needed = int(row.size_gb * 1024 ** 3)
    if row.engine == lm.ENGINE_WHISPER:
        from . import hardware

        if not hardware.model_fits_ram(row.model, hardware.system_ram_gb()):
            return f"This computer has too little memory for {row.name}."
        folder = lm.whisper_model_folder(cfg, row)
        if not folder:
            return f"{row.name} is not in this app version's model list."
        from . import model_download

        pin = model_download.load_manifest().get(row.hf_repo)
        if pin is not None:
            needed = sum(info.size for info in pin.files.values()) - model_download.downloaded_bytes(Path(folder), pin)
        targets = [(Path(folder).parent, needed)]
    else:
        from . import optional_deps
        from .backends.nvidia_asr import _deps_available

        engine_missing = not _deps_available() or bool(optional_deps.outdated(lm.ENGINE_TRANSFORMERS))
        if engine_missing and not optional_deps.can_install():
            return optional_deps.FROZEN_INSTALL_MESSAGE
        targets = [(_hf_cache_root(), needed)]
        if engine_missing:
            targets.append((Path(optional_deps.extras_dir()), _ENGINE_BYTES))
    from .model_manager import InsufficientDiskSpace, _require_free_space

    try:
        for folder, size in targets:
            existing = _existing_parent(folder)
            if existing is not None:
                _require_free_space(existing, size, f"{row.name}")
    except InsufficientDiskSpace as e:
        return str(e)
    return ""


def _existing_parent(path: Path) -> Path | None:
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return None


def _hf_cache_root() -> Path:
    from .storage import selected_root

    root = selected_root()
    if root is not None:
        return root / "huggingface"
    from huggingface_hub import constants

    return Path(constants.HF_HUB_CACHE)


def _has_weights(folder: Path) -> bool:
    try:
        config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        return isinstance(config, dict) and any(
            path.is_file() and path.stat().st_size > 0
            for pattern in ("*.safetensors", "*.bin") for path in folder.glob(pattern)
        )
    except (OSError, ValueError, RecursionError):
        return False


def _snapshot_sizes(folder: Path) -> dict[str, int]:
    return {p.name: p.stat().st_size for p in folder.iterdir()
            if p.is_file() and not p.name.startswith(".")}


_ELEMENT_BYTES = {
    "BOOL": 1, "U8": 1, "I8": 1, "F8_E4M3": 1, "F8_E5M2": 1,
    "F16": 2, "BF16": 2, "I16": 2, "U16": 2,
    "F32": 4, "I32": 4, "U32": 4, "F64": 8, "I64": 8, "U64": 8,
}


def _complete_shard(path: Path, size: int, required: set[str] | None = None) -> bool:
    with path.open("rb") as stream:
        length = int.from_bytes(stream.read(8), "little")
        if length > min(size - 8, 100_000_000):
            return False
        header = json.loads(stream.read(length))
    if not isinstance(header, dict):
        return False
    if required and ("__metadata__" in required or not required.issubset(header)):
        return False
    spans = []
    for name, tensor in header.items():
        if name == "__metadata__":
            continue
        if not isinstance(tensor, dict):
            return False
        offsets = tensor.get("data_offsets")
        if (not isinstance(offsets, list) or len(offsets) != 2
                or not all(isinstance(n, int) for n in offsets)
                or not 0 <= offsets[0] <= offsets[1]):
            return False
        dtype = tensor.get("dtype")
        if isinstance(dtype, str) and (width := _ELEMENT_BYTES.get(dtype)):
            shape = tensor.get("shape")
            if not isinstance(shape, list) or any(type(d) is not int or d < 0 for d in shape):
                return False
            extent = offsets[1] - offsets[0]
            if 0 in shape:
                width = 0
            else:
                for dimension in shape:
                    width *= dimension
                    if width > extent:
                        return False
            if width != extent:
                return False
        spans.append((offsets[0], offsets[1]))
    end = 0
    for start, stop in sorted(spans):
        if start != end:
            return False
        end = stop
    return end > 0 and 8 + length + end == size


def _ready(folder: Path) -> bool:
    try:
        marker = (folder / ".wts-ready").read_text(encoding="utf-8")
        if not _has_weights(folder):
            return False
        sizes = _snapshot_sizes(folder)
        if not marker:  # Older installs only touched the marker.
            # A standalone Transformers checkpoint takes precedence over extra shards.
            if "model.safetensors" in sizes:
                return _complete_shard(folder / "model.safetensors", sizes["model.safetensors"])
            shards = [name for name in sizes if name.endswith(".safetensors")]
            if "model.safetensors.index.json" in sizes:
                index = json.loads((folder / "model.safetensors.index.json").read_text(encoding="utf-8"))
                mapping = index.get("weight_map") if isinstance(index, dict) else None
                if not isinstance(mapping, dict) or not mapping:
                    return False
                available = set(shards)
                if not all(isinstance(name, str) and name in available for name in mapping.values()):
                    return False
                required: dict[str, set[str]] = {}
                for key, name in mapping.items():
                    required.setdefault(name, set()).add(key)
                return all(_complete_shard(folder / name, sizes[name], keys)
                           for name, keys in required.items())
            if shards:
                return all(_complete_shard(folder / name, sizes[name]) for name in shards)
            return any(size > 8 for name, size in sizes.items() if name.endswith(".bin"))
        recorded = json.loads(marker)
        return (isinstance(recorded, dict) and "config.json" in recorded
                and any(name.endswith((".safetensors", ".bin")) for name in recorded)
                and all(sizes.get(name) == size for name, size in recorded.items()))
    except (OSError, ValueError, RecursionError):
        return False


def _managed_folder(repo: str, root: Path) -> Path:
    return root / "huggingface" / ("models--" + repo.replace("/", "--"))


def transformer_snapshot(repo: str, root: Path | None) -> Path | None:
    """Look up a complete managed download, then a pre-existing shared snapshot."""
    from huggingface_hub import try_to_load_from_cache

    from .model_manager import _hf_download_unfinished

    if root is not None:
        folder = _managed_folder(repo, root)
        if (_ready(folder)
                and not _hf_download_unfinished(folder)):
            return folder
    file = try_to_load_from_cache(repo, "config.json")
    if isinstance(file, str):
        snapshot = Path(file).parent
        if _has_weights(snapshot) and not any((snapshot.parent.parent / "blobs").glob("*.incomplete")):
            return snapshot
    return None


def missing_download_gb(row: lm.LanguageModel) -> float:
    """What the first use of a transformers row still downloads: the model, and the engine if it is
    not installed. 0 for a Whisper row (the Accuracy choice says it there)."""
    if row.engine != lm.ENGINE_TRANSFORMERS:
        return 0.0
    from .backends.nvidia_asr import _deps_available
    from .storage import selected_root

    missing = 0.0 if transformer_snapshot(row.model, selected_root()) else row.size_gb
    return missing + (0.0 if _deps_available() else _ENGINE_BYTES / 1024 ** 3)


def transformer_source(model_id: str) -> str:
    """Resolve built-in repositories only. Keep custom IDs and local directories intact."""
    from .backends.nvidia_asr import DEFAULT_MODEL_ID
    from .storage import selected_root

    root = selected_root()
    if root is None:
        return model_id
    row = lm.by_model(model_id)
    if row is not None and row.engine == lm.ENGINE_TRANSFORMERS:
        repo = row.model
    elif model_id.lower() == DEFAULT_MODEL_ID.lower():
        repo = DEFAULT_MODEL_ID
    else:
        return model_id
    snapshot = transformer_snapshot(repo, root)
    if snapshot is not None:
        return str(snapshot)

    from huggingface_hub import snapshot_download

    from . import offline
    from .model_manager import _hf_download_unfinished
    from .verified_download import exclusive_lock

    # local_dir keeps regular files together on the chosen disk. Never relocate
    # the shared cache or change where unrelated libraries find their models.
    folder = _managed_folder(repo, root)
    from .storage import ensure_directory
    ensure_directory(folder.parent, storage_folder=str(root))
    lock_path = folder.with_name(folder.name + ".lock")
    with exclusive_lock(lock_path, "Another model download is running.", strict=True):
        snapshot = transformer_snapshot(repo, root)
        if snapshot is not None:
            return str(snapshot)
        marker = folder / ".wts-ready"
        offline.require_online(f"downloading {repo}")
        # A stale Hub metadata file can otherwise make a damaged local file a cache hit.
        pending = folder / ".wts-ready.pending"
        if marker.exists():
            marker.replace(pending)
        if pending.exists():
            snapshot_download(repo, local_dir=str(folder), ignore_patterns=_SKIP_FILES, force_download=True)
        else:
            snapshot_download(repo, local_dir=str(folder), ignore_patterns=_SKIP_FILES)
        if not _has_weights(folder) or _hf_download_unfinished(folder):
            raise RuntimeError("the files are not complete after the download")
        pending.write_text(json.dumps(_snapshot_sizes(folder)), encoding="utf-8")
        pending.replace(marker)
    return str(folder)


def _set(language: str, **changes: Any) -> None:
    with _LOCK:
        _STATE.setdefault(language, {}).update(changes)


def _progress(language: str) -> Callable[[dict[str, Any]], None]:
    def _cb(info: dict[str, Any]) -> None:
        percent = info.get("percent")
        if info.get("phase") == "download" and isinstance(percent, (int, float)):
            _set(language, percent=int(percent), message="Downloading the model…")
    return _cb


def _run(row: lm.LanguageModel, cfg: dict[str, Any]) -> None:
    language = row.language

    def _status(text: str) -> None:
        _set(language, message=str(text)[:300])

    try:
        if row.engine == lm.ENGINE_WHISPER:
            _fetch_whisper(row, cfg, _status, _progress(language))
        else:
            _fetch_transformers(row, cfg, _status, _progress(language))
        if not lm.installed_here(row, cfg):
            raise RuntimeError("the files are not complete after the download")
    except Exception as e:  # noqa: BLE001 - reported to the page, never raised into a thread
        logger.warning("language model download failed: %s: %s", row.model, e)
        _set(language, state="failed", percent=None, message=str(e)[:300] or type(e).__name__)
        return
    except BaseException:
        # Anything else (a SystemExit from an installer) must not leave "downloading" behind:
        # every later request would be refused as busy until the app restarts.
        _set(language, state="failed", percent=None, message="the download stopped unexpectedly")
        raise
    logger.info("language model download finished: %s", row.model)
    _set(language, state="done", percent=100, message=f"{row.name} is on this computer.")


def _fetch_whisper(row: lm.LanguageModel, cfg: dict[str, Any], status_cb: Callable[[str], None],
                   progress_cb: Callable[[dict[str, Any]], None]) -> None:
    from .model_manager import catalog_resolve_entry, ensure_model

    entry = catalog_resolve_entry(cfg, row.model)
    if not entry:
        raise RuntimeError(f"{row.model} is not in the model list")
    ensure_model({**cfg, "model": entry, "model_path": lm.whisper_model_folder(cfg, row),
                  "whisper_model": row.model}, status_cb, progress_cb)


def _fetch_transformers(row: lm.LanguageModel, cfg: dict[str, Any], status_cb: Callable[[str], None],
                        progress_cb: Callable[[dict[str, Any]], None]) -> None:
    from huggingface_hub import snapshot_download

    from . import offline
    from .backends.nvidia_asr import NvidiaAsrBackend
    from .model_manager import _progress_feed
    from .storage import selected_root

    engine = NvidiaAsrBackend(config={**cfg, "nvidia_asr_model_id": row.model})
    if not engine.prepare_engine(status_cb):
        raise RuntimeError(engine.get_error() or "the engine could not be installed")
    offline.require_online(f"downloading {row.name}")  # Work offline may have been turned on meanwhile
    status_cb("Downloading the model…")
    folder = _hf_cache_root() / ("models--" + row.model.replace("/", "--"))
    with _progress_feed(folder, int(row.size_gb * 1024 ** 3), progress_cb):
        if selected_root() is None:
            snapshot_download(row.model, ignore_patterns=_SKIP_FILES)
        else:
            transformer_source(row.model)
