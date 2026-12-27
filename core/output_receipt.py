"""Proof of a complete export, retained across restarts if History cannot save it."""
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


def verified(marker: Path, run_id: str, source: str = "", *,
             digests: dict[str, str] | None = None) -> list[str]:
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
        paths = _verified_paths(outputs)
        if paths and digests is not None:
            digests.update(outputs)
        return paths
    except (OSError, ValueError, TypeError, RecursionError):
        return []


def _verified_paths(outputs: dict[str, str]) -> list[str]:
    try:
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


def _pending(source: str, run: str) -> Path:
    name = hashlib.sha256(run.encode()).hexdigest()[:24]
    return Path(windows_io_path(source)).with_name(f".wts-{name}.done")


def discard(receipt: Path | None) -> None:
    """The History row is finished: leave no file of ours beside the recording."""
    if receipt is not None:
        try:
            receipt.unlink(missing_ok=True)
        except OSError:
            logging.getLogger(__name__).debug("Could not remove the export receipt", exc_info=True)


def _recovery_root() -> Path:
    from ._checkpoint import user_data_dir

    return user_data_dir() / "transcript-recovery"


def _relative(path: Path, folder: Path) -> str:
    name = path.relative_to(folder)
    if name.anchor or ".." in name.parts:
        raise ValueError("Invalid output name")
    return str(name)


def retain(task) -> Path | None:
    """Keep only relative names and worker digests on the still-writable volume."""
    proof = getattr(task, "_export_proof", None)
    if not isinstance(proof, (list, tuple)) or len(proof) != 2:
        return None
    run, outputs = proof
    if not run or run != task.run_id or not isinstance(outputs, dict) or list(outputs) != task.output_paths:
        return None
    receipt = None
    try:
        folder = Path(task.file_path).parent
        target = _pending(task.file_path, run)
        root = _recovery_root()
        if any(Path(p).is_relative_to(root) for p in outputs):
            # A retry can include both successful originals and relocated files.
            entries = []
            for path, digest in outputs.items():
                relocated = Path(path).is_relative_to(root)
                entries.append((relocated, _relative(Path(path), root if relocated else folder), digest))
            data = json.dumps(entries).encode()
            target = root / target.name
        else:
            data = json.dumps({_relative(Path(p), folder): d for p, d in outputs.items()}).encode()
        stamp = hashlib.blake2s(data, key=run.encode()).digest()
        with target.open("xb") as stream:
            receipt = target
            stream.write(stamp + data)
        return receipt
    except (OSError, ValueError, TypeError, RecursionError):
        logging.getLogger(__name__).warning("Could not retain export receipt", exc_info=True)
        discard(receipt)  # half of one, on a full disk
        return None


def receipt_of(row: dict) -> Path | None:
    options = row.get("run_options")
    if not isinstance(options, dict) or options.get("queued_only"):
        return None
    dispatch = options.get("checkpoint_dispatch")
    run = dispatch.get("owner") if isinstance(dispatch, dict) else None
    if not isinstance(run, str) or not run:
        return None
    target = _pending(row["file_path"], run)
    try:
        if target.is_file():
            return target
    except OSError:
        pass
    try:
        fallback = _recovery_root() / target.name
        if fallback.is_file():
            return fallback
    except OSError:
        pass
    return target


def retained(row: dict) -> list[str]:
    receipt = receipt_of(row)
    if receipt is None:
        return []
    run = row["run_options"]["checkpoint_dispatch"]["owner"]
    source = row["file_path"]
    try:
        if not receipt.is_file() or receipt.is_symlink():
            return []
        with receipt.open("rb") as stream:
            stamp, data = stream.read(32), stream.read(65536)
        if hashlib.blake2s(data, key=run.encode()).digest() != stamp:
            return []
        outputs = json.loads(data)
        if isinstance(outputs, list):
            paths = {}
            for relocated, name, digest in outputs:
                root = _recovery_root() if relocated else Path(source).parent
                if Path(name).anchor or ".." in Path(name).parts:
                    return []
                paths[str(root / name)] = digest
            return _verified_paths(paths)
        if any(Path(k).anchor or ".." in Path(k).parts for k in outputs):
            return []
        return _verified_paths({str(Path(source).parent / k): v for k, v in outputs.items()})
    except (OSError, ValueError, TypeError, RecursionError, AttributeError):
        return []
