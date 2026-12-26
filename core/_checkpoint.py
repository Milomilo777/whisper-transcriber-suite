"""Periodic checkpoint for in-progress transcriptions.

The transcribe loop writes a JSON checkpoint to disk every N segments
or every X seconds (whichever fires first). On a cancel/pause/crash
that checkpoint is the only thing standing between the user and a
re-run from scratch.

Layout:
  ``user_data_dir() / "partials" / "<sha1(abs_source_path)>.json"``

Atomic writes go through ``<path>.tmp`` + ``os.replace`` so a torn
file is never observable to the resume path.

This module is intentionally tiny and self-contained: it imports
nothing from ``core.transcriber`` to keep the dependency direction
one-way (transcriber -> _checkpoint). Checkpoint reads and writes need
no ASR packages. Startup slice cleanup uses an optional process probe;
an unavailable probe retains the file.
"""
from __future__ import annotations

import errno
import hashlib
import json
import logging
import math
import os
import re
import tempfile
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path
from typing import Any, BinaryIO, Literal

from . import storage
from .config import user_data_dir
from .paths import keeps_file_identity, remove_idle_audio, retain_audio, saved_device, saved_stamp

logger = logging.getLogger(__name__)


def _flush_to_disk(f: Any) -> None:
    """Flush and fsync a file, tolerating only unsupported sync operations.

    Certain network shares, FUSE systems, or USB filesystems return
    EINVAL/ENOTSUP for fsync; those volumes remain usable. A genuine error
    such as EIO or ENOSPC means the new bytes may not be durable even when
    flush succeeded. Propagate it before publication so the previous saved
    output/checkpoint survives and the caller cannot report a successful save.
    """
    f.flush()
    try:
        os.fsync(f.fileno())
    except OSError as e:
        if e.errno not in _FSYNC_UNSUPPORTED:
            raise
        logger.warning("Could not fsync file: %s", e)


# Wire-format version. Bump only on a breaking change to the on-disk
# schema (renamed/removed field, type change). Add-only field changes
# do NOT require a bump; the loader tolerates unknown keys.
SCHEMA_VERSION = 1

# How long write_checkpoint keeps retrying a PermissionError at the final
# os.replace (a concurrent writer for the same source holds the target).
# Kept short: a target that stays locked or read-only fails every periodic
# write the same way, so each failed write must stall the transcribe loop
# only briefly (the caller also stops periodic writes after repeated failures).
_REPLACE_RETRY_SECONDS = 1.0

# Write scratch as write_checkpoint() names it: mkstemp(prefix="<sha1>.json.",
# suffix=".tmp"). Anchored on the 40-hex key so an unrelated file such as
# "report.json.notes.tmp" is never swept.
_SCRATCH_NAME = re.compile(r"^[0-9a-f]{40}\.json\..+\.tmp$")
# Sweep only names owned by checkpoint/slice writers. Recovery JSON and
# unrelated files can share the directory and must never expire as partials.
_CHECKPOINT_NAME = re.compile(r"[0-9a-f]{40}\.json")
_SLICE_NAME = re.compile(r"[0-9a-f]{40}(?:\.(?P<pid>[0-9]+)(?:-[0-9]+)?)?\.slice\.wav")

# Keys from the runtime ``config`` dict that materially affect what
# Whisper produces. A change in any of these between checkpoint write
# and resume means the new segments would be inconsistent with the
# already-captured ones, so the resume must refuse and the user must
# re-transcribe. Order is intentionally deterministic — the
# fingerprint is a sha1 over a sorted JSON representation, so a
# different key ordering in ``config`` won't cause a false mismatch.
_CONFIG_FINGERPRINT_KEYS: tuple[str, ...] = (
    "alignment",
    "backend",  # alias seen in some configs; tolerated below
    "batch_size",
    "compute_type",
    # Pre-processing changes the audio the model sees, so resuming with
    # a different setting would splice two differently-conditioned halves
    # into one transcript. ``demucs_enabled`` had the same hole and is
    # fixed here alongside the denoise keys.
    "demucs_enabled",
    "denoise_enabled",
    "denoise_level",
    "device",
    "hotwords",
    "initial_prompt",
    "model",
    "transcribe_backend",
    "vad_enabled",
    "vad_min_silence_ms",
    "vad_speech_pad_ms",
    "vad_threshold",
    "whisper_model",
    "word_timestamps",
)

# Where and how fast the same model runs. The words can differ by a trifle, as they already do
# when a run falls back from the GPU to the CPU by itself, but not enough to throw away hours of
# work: a person who resumes on the CPU after a GPU failure keeps the saved part.
_SPEED_KEYS = frozenset({"batch_size", "compute_type", "device"})

# Keys a fresh profile's config does not store while a run fills them in for its own
# duration (core.transcriber._RUNTIME_OVERRIDE_DEFAULTS). Like the VAD window below, such a
# key joins the hash only when it is not the default: absent and default hash alike, or a
# checkpoint written outside that fill-in would read as "config changed" on resume.
_FINGERPRINT_DEFAULTS: dict[str, Any] = {"alignment": "none"}
_UNSET = object()


def partials_dir() -> Path:
    """Folder where checkpoint JSONs live. Created on demand, best effort.

    The mkdir is best-effort so the READ paths (``has_checkpoint``,
    ``load_checkpoint``, the startup sweep) degrade to "no checkpoint"
    on a read-only profile or a file occupying the path instead of
    raising into the resume menu; a WRITE that needs the dir then fails
    naturally at its own I/O.
    """
    p = user_data_dir() / "partials"
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        logger.debug("Could not create partials dir %s: %s", p, e)
    return p


def scratch_dir() -> Path:
    """Disposable slices and selected tracks. Resumable repairs stay beside the JSON."""
    selected = storage.temp_dir()
    return Path(selected) if selected else partials_dir()


def source_key(source_path: str) -> str:
    """Stable sha1 of the absolute source path.

    The path is run through ``os.path.normcase`` so the key matches the
    filesystem's own case semantics: on Windows it lowercases the drive
    letter / path (and normalises slashes), so a checkpoint written for
    ``C:\\Foo.mp4`` is still found when the same file is reopened as
    ``c:\\foo.mp4`` — otherwise the differing-case path hashed to a
    different key and the resume silently fell back to a full re-run.
    On case-sensitive POSIX, ``normcase`` is a no-op, so two genuinely
    distinct files differing only in case keep distinct keys.

    ``surrogatepass`` keeps a path with lone surrogates (an unpaired UTF-16
    unit on Windows, an undecodable name byte on POSIX) from raising; for
    every other path the encoded bytes, and so the key, are unchanged.
    """
    norm = os.path.normcase(os.path.abspath(source_path))
    return hashlib.sha1(
        norm.encode("utf-8", "surrogatepass"), usedforsecurity=False
    ).hexdigest()


def checkpoint_path(source_path: str) -> Path:
    return partials_dir() / f"{source_key(source_path)}.json"


def resume_checkpoint_id(value: Any) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) else ""


def _checkpoint_owner(value: Any) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{16}", value) else ""


def _has_checkpoint_owner(path: Path, run_id: str, *, unreceipted_only: bool = False) -> bool:
    if not _checkpoint_owner(run_id):
        return False
    try:
        with path.open("rb") as stream:
            header = stream.read(96)
    except FileNotFoundError:
        return False
    # The receipt stays first for legacy readers. The owner immediately follows.
    # A volume without file IDs (st_ino 0) gets no receipt, so the owner leads.
    if unreceipted_only:
        return header.startswith(b'{"owner_run_id": "' + run_id.encode("ascii") + b'"')
    return bool(re.match(
        rb'\{(?:"resume_id": "[0-9a-f]{32}", )?"owner_run_id": "' + run_id.encode("ascii") + rb'"', header,
    ))


def has_resume_checkpoint(source_path: str, checkpoint_id: str) -> bool:
    """Check the receipt at the start of the file without reading its segments."""
    return _has_resume_id(checkpoint_path(source_path), checkpoint_id)


def _offer_token(stream: BinaryIO) -> str:
    """Use the receipt when possible, otherwise fingerprint the original bytes."""
    match = re.match(rb'\{"resume_id": "([0-9a-f]{32})"', stream.read(64))
    if match:
        return match.group(1).decode("ascii")
    stream.seek(0)
    digest = hashlib.sha256()
    while block := stream.read(256 * 1024):
        digest.update(block)
    return digest.hexdigest()


def checkpoint_offer_token(source_path: str) -> str | None:
    """Distinguish missing, legacy and receipted saves. I/O errors are uncertain."""
    try:
        with checkpoint_path(source_path).open("rb") as stream:
            return _offer_token(stream)
    except FileNotFoundError:
        return ""
    except OSError:
        return None


# Last non-missing checkpoint that failed a non-strict load with OSError, so
# quarantine_checkpoint can distinguish a transient read failure on an unchanged
# file from a newly valid save written by another process.
_LAST_UNREADABLE_STAMP: ContextVar[tuple[Path, tuple[int, int, int, int]] | None] = ContextVar(
    "wts_last_unreadable_checkpoint_stamp", default=None,
)


def _checkpoint_file_stamp(path: Path) -> tuple[int, int, int, int] | None:
    """Identity of a checkpoint file on disk, or None when absent or unidentifiable."""
    try:
        st = path.stat()
    except OSError:
        return None
    if not st.st_ino:
        return None
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def load_offered_checkpoint(source_path: str, token: str) -> dict[str, Any] | None:
    """Verify on the same open file that supplies the worker's decoded JSON."""
    if not token:
        return load_checkpoint(source_path)
    _LAST_UNREADABLE_STAMP.set(None)
    with checkpoint_path(source_path).open("rb") as stream:
        if _offer_token(stream) != token:
            raise RuntimeError("The saved checkpoint changed. Choose Re-run to start again.")
        stream.seek(0)
        try:
            data = json.load(stream)
        except (ValueError, RecursionError):
            return None
    return data if isinstance(data, dict) else None


def _has_resume_id(path: Path, checkpoint_id: str) -> bool:
    if not resume_checkpoint_id(checkpoint_id):
        return False
    prefix = b'{"resume_id": "' + checkpoint_id.encode("ascii") + b'"'
    try:
        with path.open("rb") as stream:
            return stream.read(len(prefix)) == prefix
    except OSError:
        return False


def checkpoint_guard(data: dict[str, Any]) -> tuple[str, bytes]:
    """Identify the exact progress read, including pre-receipt checkpoints.

    Keep only a digest of a legacy record. Its segments may be edited in
    memory by the post-processing steps before the comparison under lock.
    """
    if receipt := resume_checkpoint_id(data.get("resume_id")):
        return receipt, b""
    return "", hashlib.sha256(json.dumps(data, ensure_ascii=True).encode("ascii")).digest()


def _matches_legacy(source_path: str, digest: bytes) -> bool:
    current = load_checkpoint(source_path)
    return current is not None and checkpoint_guard(current) == ("", digest)


@contextmanager
def _checkpoint_lock(path: Path) -> Iterator[None]:
    """Serialise checkpoint replacement and removal, including across workers."""
    # Use a small fixed set of locks per profile. Keep their directory entries
    # so another writer always locks the same file. Closing releases the lock.
    with path.with_name(f".checkpoint-{path.name[0]}.lock").open("a+b") as stream:
        deadline = time.monotonic() + _REPLACE_RETRY_SECONDS
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
        yield


def _repair_lock(folder: Path):
    # A repair can be referenced by more than one source. Use one separate
    # profile lock for publishing those references and reaping old repairs.
    return _checkpoint_lock(folder.parent / "repairs")


def config_fingerprint(
    cfg: dict[str, Any], whisper_task: str = "transcribe", *,
    _speed_keys: bool = False, _keep_defaults: bool = False,
) -> str:
    """Stable sha1 over the transcription-affecting config keys.

    Only the keys in ``_CONFIG_FINGERPRINT_KEYS`` are included; the
    user changing e.g. ``theme`` between cancel and resume must not
    invalidate the partial. Nested dicts (``model``) are serialised
    with ``sort_keys=True`` so dict-iteration order doesn't change
    the fingerprint either.

    ``whisper_task`` joins the hash only for ``"translate"``, so the
    fingerprint of a normal transcription (and every checkpoint written
    before the translate option existed) stays unchanged.

    The underscored options spell the hash as earlier builds did.
    """
    extracted: dict[str, Any] = {}
    for key in _CONFIG_FINGERPRINT_KEYS:
        if key in _SPEED_KEYS and not _speed_keys:
            continue
        if key in cfg and (_keep_defaults or cfg[key] != _FINGERPRINT_DEFAULTS.get(key, _UNSET)):
            extracted[key] = cfg[key]
    if whisper_task == "translate":
        extracted["whisper_task"] = whisper_task
    # The VAD window and the loop guard change which segments a run keeps.
    # They join the hash only when their EFFECTIVE value is not the default,
    # so every checkpoint written with defaults stays resumable.
    from . import loop_guard, vad_window

    window = vad_window.window_seconds(cfg)
    if window != vad_window.DEFAULT_WINDOW_S:
        extracted["vad_window_s"] = window
    repeats = loop_guard.repeat_limit(cfg)
    if repeats != loop_guard.DEFAULT_REPEATS:
        extracted["loop_guard_repeats"] = repeats
    blob = json.dumps(extracted, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8"), usedforsecurity=False).hexdigest()


def accepted_fingerprints(cfg: dict[str, Any], whisper_task: str = "transcribe") -> tuple[str, ...]:
    """Fingerprints a resume accepts for ``cfg``: today's and the earlier spellings.

    Up to 2.6 the device settings were hashed too, and builds before the default-omitting rule
    also hashed an explicit ``alignment: "none"`` (a run fills it in). A partial they wrote
    must stay resumable.
    """
    return tuple(dict.fromkeys((
        config_fingerprint(cfg, whisper_task),
        config_fingerprint(cfg, whisper_task, _speed_keys=True),
        config_fingerprint(cfg, whisper_task, _speed_keys=True, _keep_defaults=True),
    )))


def config_for_resume(
    data: dict[str, Any], cfg: dict[str, Any], whisper_task: str = "transcribe",
) -> dict[str, Any]:
    """Recover only the original word setting, without accepting other changes.

    Earlier checkpoints stored only a fingerprint. Try both original boolean
    spellings and the missing-key spelling against that hash. New checkpoints
    also carry the setting explicitly; it must still match the fingerprint.
    """
    saved = data.get("word_timestamps")
    candidates = (saved, None) if isinstance(saved, bool) else (False, True, None)
    for value in candidates:
        candidate = dict(cfg)
        if value is None:
            candidate.pop("word_timestamps", None)
        else:
            candidate["word_timestamps"] = value
        if data.get("config_fingerprint") in accepted_fingerprints(candidate, whisper_task):
            return candidate
    return dict(cfg)


# Source identity of the media each run started on, keyed by
# absolute path. A later stat blip must not replace it with "unknown": the
# checkpoint then still says which media the saved segments came from.
_RUN_IDENTITY: dict[str, os.stat_result] = {}

# Prefix of every validate_checkpoint reason that means "the media identity
# cannot be verified". The checkpoint is KEPT (quarantined) for those, never
# deleted and never auto-resumed.
UNVERIFIABLE_PREFIX = "checkpoint identity cannot be verified"


def note_source_identity(
    source_path: str, *, observed: os.stat_result | None = None, cache: bool = True,
) -> os.stat_result | None:
    """Remember the identity of the media a run starts on.

    Tasks hold the result themselves. Direct callers can cache the note
    for later writes that omit the identity. The note is
    authoritative for the whole run: :func:`write_checkpoint` never replaces
    it, so media swapped in mid-run cannot relabel segments that came from
    the original. A failed stat DROPS any earlier note: it may belong to a
    previous run on different media, and trusting it would stamp this run's
    segments with the wrong identity. Without a note, the first checkpoint
    write stats the file and records what it sees.
    """
    abs_path = os.path.abspath(source_path)
    try:
        st = observed if observed is not None else os.stat(abs_path)
    except OSError:
        if cache:
            _RUN_IDENTITY.pop(abs_path, None)
        return None
    if cache:
        _RUN_IDENTITY[abs_path] = st
    return st


def _previous_identity(abs_path: str) -> tuple[int, float] | None:
    """Numeric identity stored in the checkpoint now on disk, if usable."""
    prev = load_checkpoint(abs_path)
    if not prev:
        return None
    size, mtime = prev.get("source_size"), prev.get("source_mtime")
    if isinstance(size, bool) or isinstance(mtime, bool):
        return None
    if not isinstance(size, int) or not isinstance(mtime, (int, float)):
        return None
    if size == 0 and mtime == 0:
        return None  # the old poison pair is not an identity
    return size, float(mtime)


def _source_file_stamp(st: os.stat_result) -> list[int]:
    return [saved_device(st.st_dev), st.st_ino, st.st_mtime_ns]


def _same_source_file(saved: Any, st: os.stat_result, path: str) -> bool:
    now = _source_file_stamp(st)
    if st.st_ino and saved_stamp(saved) == now:
        return True
    # FAT, exFAT and shares can number an unchanged file anew at each mount.
    # The callers compare the size; the exact write time must match as well.
    return (isinstance(saved, list) and len(saved) == 3 and saved[2] == now[2]
            and not keeps_file_identity(path))


def matching_resume_source(data: dict[str, Any], source_path: str) -> os.stat_result | None:
    """Return the observed identity if the checkpoint still matches this file."""
    saved = data.get("source_path")
    if not isinstance(saved, str) or not saved or (
        os.path.normcase(os.path.abspath(saved)) != os.path.normcase(os.path.abspath(source_path))
    ):
        return None
    try:
        st = os.stat(source_path)
    except OSError:
        return None
    if (data.get("source_size") != st.st_size
            or not _same_source_file(data.get("source_file_stamp"), st, source_path)):
        return None
    return st


class CheckpointNotKeptError(RuntimeError):
    """The saved checkpoint could be neither moved nor copied aside.

    It is still in place and a fresh run would overwrite or delete it, so the
    caller must not start one.
    """


# fsync errors that only mean "this file system cannot sync a file". Every
# other OSError (EIO, ENOSPC, ...) means the bytes may not be on disk.
_FSYNC_UNSUPPORTED = frozenset(
    code
    for code in (
        getattr(errno, "EINVAL", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
    )
    if code is not None
)


def _strict_sync(f: Any) -> None:
    """Flush and fsync ``f``; only "fsync unsupported" is tolerated.

    This explicit spelling marks copies that authorise replacing an original.
    Both sync helpers reject genuine storage errors before publication.
    """
    f.flush()
    try:
        os.fsync(f.fileno())
    except OSError as e:
        if e.errno in _FSYNC_UNSUPPORTED:
            logger.warning("File system cannot fsync (%s); keeping the copy anyway", e)
            return
        raise


# validate_checkpoint reasons that may DISCARD the partial. Every other
# non-empty reason keeps it aside (a reason not listed here, including any
# added later, is kept): the saved text can be the only copy of hours of work.
# These four are reached only after the media identity was verified (the media
# is intact and can be transcribed again), except "segments is not a list",
# where there is no text to lose.
DISCARD_PREFIXES: tuple[str, ...] = (
    "backend changed",
    "model changed",
    "transcription config changed",
    "checkpoint segments field is not a list",
)


def keeps_text(reason: str) -> bool:
    """True if a validate_checkpoint ``reason`` must keep the checkpoint aside."""
    return bool(reason) and not reason.startswith(DISCARD_PREFIXES)


def _segment_stamp(start: Any) -> str:
    """``HH:MM:SS`` for a segment start, ``??:??:??`` for anything unusable."""
    if isinstance(start, bool) or not isinstance(start, (int, float)):
        return "??:??:??"
    try:
        if not math.isfinite(start) or start < 0 or start > 1e9:
            return "??:??:??"
        total = int(start)
    except (ValueError, OverflowError):
        return "??:??:??"
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _segment_line(seg: Any) -> str | None:
    """One readable line for a saved segment (None = not a segment)."""
    if not isinstance(seg, dict):
        return None
    try:
        text = str(seg.get("text", "")).strip()
    except Exception:  # noqa: BLE001 - a hostile value must not hide the others
        text = "(text could not be read)"
    return f"[{_segment_stamp(seg.get('start'))}] {text}\n"


def recovery_text_path(kept: Path) -> Path:
    """Where the readable copy of the kept-aside checkpoint ``kept`` lives.

    ``<sha1>.json.unverified-<tag>`` pairs with ``<sha1>.unverified-<tag>.txt``
    (no ``.json`` in the name, so nothing that looks for kept checkpoints by
    their ``.json.unverified-`` name takes the text file for one).
    """
    return kept.with_name(kept.name.replace(".json.unverified-", ".unverified-", 1) + ".txt")


def _write_recovery_sidecar(kept: Path, source_path: str, reason: str) -> None:
    """Write the readable text copy of a quarantined checkpoint. Never raises.

    Lines go to the file one by one, so a very large transcript is not also
    built as one big string (the JSON itself still has to be loaded).
    """
    import time as _time

    sidecar: Path | None = None
    try:
        sidecar = recovery_text_path(kept)
        try:
            with open(kept, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = None
        segs = data.get("segments") if isinstance(data, dict) else None
        # errors="replace": a lone surrogate in a Windows path cannot be
        # encoded; lose that character, not the whole sidecar.
        with open(sidecar, "w", encoding="utf-8", newline="\n", errors="replace") as f:
            f.write("Kept-aside transcript (safe to delete once you no longer need it).\n")
            f.write(f"Source file: {source_path}\n")
            f.write(f"Kept aside at: {_time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"Reason: {reason or 'not recorded'}\n\n")
            wrote = False
            if isinstance(segs, list):
                for seg in segs:
                    line = _segment_line(seg)
                    if line is not None:
                        f.write(line)
                        wrote = True
            if not wrote:
                f.write("(no readable segments in the saved checkpoint)\n")
            _flush_to_disk(f)
    except Exception as e:  # noqa: BLE001 - the sidecar is a courtesy, never a failure
        logger.warning("Could not write the readable copy %s: %s", sidecar, e)


def _kept_name(path: Path) -> Path:
    """A kept-aside name no other attempt (or process) can also pick."""
    import secrets
    import time as _time

    return path.with_name(
        f"{path.name}.unverified-{int(_time.time())}-{os.getpid()}-{secrets.token_hex(4)}"
    )


class CheckpointInUseError(CheckpointNotKeptError):
    """The checkpoint could not be renamed (usually another process holds it).

    A byte-exact copy WAS kept, but no fresh run may start: it would write over
    the file the other process is using. The caller stops the task.
    ``kept`` is the copy (new, or an identical one that already existed).
    """

    kept: Path | None = None


def _identical_kept_copy(path: Path, data: bytes) -> Path | None:
    """An existing kept-aside copy of this very checkpoint, if there is one."""
    try:
        for cand in sorted(path.parent.glob(path.name + ".unverified-*")):
            try:
                if cand.stat().st_size == len(data) and cand.read_bytes() == data:
                    return cand
            except OSError:
                continue
    except OSError:
        pass
    return None


def _copy_aside(path: Path, why: OSError) -> tuple[Path | None, bool]:
    """Preserve the bytes of ``path`` in a kept file; never touch ``path``.

    Returns ``(kept path, newly created)``. A byte-identical copy that is
    already kept for this checkpoint is reused (no duplicate on every retry).

    The bytes are read once, written to a file created exclusively (so no
    existing file can be overwritten), synced strictly and read back for
    comparison. On failure only a file THIS call created is removed. Returns
    None when ``path`` no longer exists (someone else kept it aside already).
    """
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None, False
    except OSError as e:
        raise CheckpointNotKeptError(
            f"the saved checkpoint {path} could not be kept aside ({why}; read: {e}); "
            "the task was stopped so the saved text is not overwritten"
        ) from e
    existing = _identical_kept_copy(path, data)
    if existing is not None:
        return existing, False
    last: OSError = why
    for _ in range(8):
        target = _kept_name(path)
        created = False
        try:
            with open(target, "xb") as f:
                created = True
                f.write(data)
                _strict_sync(f)
            if target.read_bytes() != data:
                raise OSError("the copy does not match the checkpoint it was made from")
            return target, True
        except FileExistsError as e:
            last = e  # not ours: leave it alone and pick another name
            continue
        except OSError as e:
            last = e
            if created:
                try:
                    target.unlink()
                except OSError:
                    pass
            break
    raise CheckpointNotKeptError(
        f"the saved checkpoint {path} could not be kept aside ({why}; copy: {last}); "
        "the task was stopped so the saved text is not overwritten"
    ) from last


def quarantine_checkpoint(
    source_path: str, reason: str = "", *, expected_resume_id: str = "",
    require_match: bool = False, expected_owner: str = "", expected_offer: str | None = None,
    observed: tuple[str, bytes] | None = None,
) -> Path | None:
    """Keep the checkpoint aside; return the kept path (None = nothing to keep).

    The kept name does not end in ``.json``, so the resume path no longer
    sees it and the age sweep never reaps it. Next to it a ``.txt`` file
    holds the saved text, readable without the app. A fresh run can then
    start without touching the saved segments.

    The file is renamed to a unique name (checked free first; ``os.rename``
    also refuses an existing target on Windows). If the rename fails, the
    file is usually held by another process: its bytes are copied
    (:func:`_copy_aside`, never deleting the original) and
    :class:`CheckpointInUseError` is raised, so no fresh run starts over it.
    If the text cannot be kept either way this raises
    :class:`CheckpointNotKeptError`. Returns None when the checkpoint is
    already gone (another process kept it aside). A confirmed retry passes
    require_match so a checkpoint belonging to another attempt stops the retry.
    """
    path = checkpoint_path(source_path)
    unreadable = _LAST_UNREADABLE_STAMP.get()
    _LAST_UNREADABLE_STAMP.set(None)
    if not require_match and not path.exists():
        return None
    with _checkpoint_lock(path):
        if expected_offer is not None and checkpoint_offer_token(source_path) != expected_offer:
            return None
        if observed is not None:
            receipt, digest = observed
            if receipt:
                matches = _has_resume_id(path, receipt)
            elif digest:
                matches = _matches_legacy(source_path, digest)
            else:
                # A failed first read must not displace a newly valid save.
                try:
                    current = load_checkpoint(source_path, strict_io=True)
                except OSError as error:
                    raise CheckpointNotKeptError("Saved progress could not be verified.") from error
                matches = current is None or (
                    unreadable is not None
                    and unreadable[0] == path
                    and _checkpoint_file_stamp(path) == unreadable[1]
                )
            if not matches:
                # A silent fallback would let a fresh run adopt the new
                # generation and replace it on its first periodic write.
                raise CheckpointNotKeptError("Saved progress changed before it could be kept aside.")
        if (expected_resume_id or require_match) and not _has_resume_id(path, expected_resume_id):
            if require_match:
                if _has_checkpoint_owner(path, expected_owner):
                    return _quarantine_checkpoint(path, source_path, reason)
                try:
                    path.stat()
                except FileNotFoundError:
                    return None
                raise CheckpointNotKeptError("Saved progress belongs to a different or unknown run.")
            return None
        return _quarantine_checkpoint(path, source_path, reason)


def _quarantine_checkpoint(path: Path, source_path: str, reason: str) -> Path | None:
    target: Path | None = None
    rename_error: OSError | None = None
    for _ in range(8):
        candidate = _kept_name(path)
        if candidate.exists():
            continue
        try:
            # Residual risk, accepted: on POSIX os.rename replaces an existing
            # target, so a file created at this name after the exists() check
            # above would be lost. The name carries pid, time and a random
            # tag, so no realistic actor can pick it.
            os.rename(path, candidate)
            target = candidate
        except FileNotFoundError as e:
            if not path.exists():
                return None  # kept aside by someone else in the meantime
            rename_error = e
        except OSError as e:
            rename_error = e
        break
    else:
        rename_error = FileExistsError("no free kept-aside name")
    if target is None:
        assert rename_error is not None
        logger.warning(
            "Could not move checkpoint %s aside (%s); copying it", path, rename_error
        )
        copy, created = _copy_aside(path, rename_error)
        if copy is None:
            return None
        if created:
            logger.warning("Checkpoint %s copied aside as %s", path, copy)
            _write_recovery_sidecar(copy, os.path.abspath(source_path), reason)
        busy = CheckpointInUseError(
            f"the checkpoint {path} is in use or locked ({rename_error}); a copy was "
            f"kept at {copy}; the task was stopped so the saved text is not overwritten"
        )
        busy.kept = copy
        raise busy from rename_error
    logger.warning("Checkpoint %s kept aside as %s", path, target)
    _write_recovery_sidecar(target, os.path.abspath(source_path), reason)
    return target


def write_checkpoint(
    source_path: str,
    *,
    backend: str,
    model_name: str,
    language: str,
    language_probability: float,
    cfg_fingerprint: str,
    last_end_time: float,
    segments: list[dict[str, Any]],
    checkpoint_time: float,
    whisper_task: str = "transcribe",
    transcription_completed: bool = False,
    languages: list[str] | None = None,
    word_timestamps: bool | None = None,
    audio_end: float | None = None,
    audio_delay: float = 0.0,
    timeline: str = "",
    vocal_render: str = "",
    audio_track: int | None = None,
    repair_name: str | None = None,
    repair_identity: tuple[int, int, int] | None = None,
    resume_id: str = "",
    requested_language: str = "",
    expected_resume_id: str = "",
    expected_legacy: bytes = b"",
    allow_missing: bool = False,
    owner_run_id: str = "",
    protect_foreign: bool = False,
    keep_previous: bool = False,
    published_receipts: list[str] | None = None,
    source_identity: os.stat_result | None | Literal["auto"] = "auto",
) -> Path:
    """Atomically persist a checkpoint.

    A task supplies its pre-decode observation, including an explicit
    None for a failed check. Only legacy callers infer identity here.
    """
    import time as _time

    abs_path = os.path.abspath(source_path)
    # The identity noted at run start is authoritative: a later stat would
    # describe whatever sits at the path NOW, and media replaced mid-run
    # would then be recorded for segments that came from the original.
    identity = None
    if isinstance(source_identity, str):
        st = _RUN_IDENTITY.get(abs_path) or note_source_identity(abs_path)
        if st is None:
            identity = _previous_identity(abs_path)
    else:
        st = source_identity
    if st is not None:
        identity = (st.st_size, st.st_mtime)
    size: int | None = identity[0] if identity else None
    mtime: float | None = identity[1] if identity else None

    payload: dict[str, Any] = {
        # Header order matters: _has_resume_id and _has_checkpoint_owner read
        # the receipt and then the owner from the first bytes of the file.
        **({"resume_id": resume_id} if (receipt := bool(resume_id and st is not None and st.st_ino)) else {}),
        **({"owner_run_id": owner} if (owner := _checkpoint_owner(owner_run_id)) else {}),
        **({"requested_language": requested_language,
            "source_file_stamp": _source_file_stamp(st)} if receipt and st is not None else {}),
        "schema_version": SCHEMA_VERSION,
        "source_path": abs_path,
        "source_size": size,
        "source_mtime": mtime,
        "model_name": model_name,
        "backend": backend,
        "language": language or "",
        "language_probability": float(language_probability or 0.0),
        "config_fingerprint": cfg_fingerprint,
        # Add-only field: "translate" or "transcribe". A resume reuses it, so
        # a resumed job never switches task halfway through a transcript.
        "whisper_task": whisper_task,
        "audio_track": audio_track,
        "repair_name": repair_name,
        "repair_identity": repair_identity,
        # Add-only field: the two languages of a mixed-language run (None =
        # one language), so a resume keeps detecting per stretch.
        "languages": list(languages) if languages else None,
        "last_end_time": float(last_end_time),
        "segment_count": len(segments),
        "segments": segments,
        "checkpoint_time": float(checkpoint_time or _time.time()),
        "transcription_completed": transcription_completed,
    }
    if vocal_render:
        payload["vocal_render"] = vocal_render
    if word_timestamps is not None:
        payload["word_timestamps"] = bool(word_timestamps)
    if audio_end is not None:
        payload["audio_end"] = audio_end
    if audio_delay:
        # Without this field the saved times count from the first sound.
        payload["audio_delay"] = float(audio_delay)

    if timeline:
        # "media": the times include gaps in the audio, which earlier versions
        # left out. "decoder": FFmpeg must cut a decoded copy, not the file.
        payload["timeline"] = timeline

    path = checkpoint_path(abs_path)
    # A fixed ".tmp" name let two writers for the same source (two app
    # instances resuming the same interrupted transcription) race: one
    # writer's truncate/write could land on the same inode the other was
    # mid-write into, right before its own os.replace -- producing a
    # torn final file despite the atomic rename. mkstemp's own O_EXCL
    # guarantees a name unique to this call, so concurrent writers never
    # share an inode.
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    replaced = False
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            # ensure_ascii=True: a Windows path can carry lone UTF-16
            # surrogates, which UTF-8 encoding rejects — with
            # ensure_ascii=False every checkpoint write of such a run
            # raised and the transcriber disabled checkpoints for it.
            # JSON \udXXX escapes round-trip through json.load, so the
            # resume sees the same string; the file is machine-read only.
            json.dump(payload, f, ensure_ascii=True)
            _flush_to_disk(f)
        # Two writers can still legitimately race AT the rename itself
        # (two app instances resuming the same source at nearly the same
        # moment): on Windows a destination mid-replace by one thread can
        # make a concurrent os.replace() targeting the SAME path raise
        # PermissionError (WinError 5) rather than silently ordering —
        # POSIX rename has no such window. Retry a few times with a
        # short backoff before giving up; each retry's own os.replace is
        # still atomic, so the eventual winner still leaves a whole file.
        # The wait is bounded by time, not by a fixed attempt count: five
        # attempts spanning ~0.2 s ran out on a busy machine (8 racing
        # writers raised PermissionError about once in 100 rounds).
        deadline = _time.monotonic() + _REPLACE_RETRY_SECONDS
        delay = 0.005
        with _checkpoint_lock(path), (_repair_lock(path.parent) if repair_name else nullcontext()):
            if ((expected_resume_id and not _has_resume_id(path, expected_resume_id))
                    or (expected_legacy and not _matches_legacy(source_path, expected_legacy))):
                # An ordinary decoder may continue after its last save was
                # moved aside. A selected resume still requires its receipt.
                try:
                    path.lstat()
                except FileNotFoundError:
                    if not allow_missing:
                        raise OSError("Another run removed the selected checkpoint.") from None
                else:
                    raise OSError("Another run replaced the selected checkpoint.")
            if (protect_foreign and not expected_resume_id and not expected_legacy
                    and not _has_checkpoint_owner(path, owner_run_id)):
                try:
                    path.lstat()
                except FileNotFoundError:
                    pass
                else:
                    raise OSError("Another run created a checkpoint for this file.")
            if keep_previous and (expected_resume_id or expected_legacy):
                # The receipt proves which bytes were seen. A fresh run has
                # not consumed those words, so preserve them independently.
                why = OSError("a new transcription is saving its first checkpoint")
                copy, created = _copy_aside(path, why)
                if copy is None:
                    raise CheckpointNotKeptError("The previous checkpoint could not be verified.")
                if created:
                    _write_recovery_sidecar(copy, abs_path, str(why))
            while True:
                try:
                    os.replace(tmp, path)
                    replaced = True
                    if receipt and published_receipts is not None:
                        published_receipts.append(resume_id)
                    break
                except PermissionError:
                    if _time.monotonic() >= deadline:
                        raise
                    _time.sleep(delay)
                    delay = min(delay * 2, 0.1)
    finally:
        # Any exception type (a TypeError from bad segment data, a
        # KeyboardInterrupt) must leave no scratch file behind.
        if not replaced:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return path


def load_checkpoint(source_path: str, *, strict_io: bool = False) -> dict[str, Any] | None:
    """Return the on-disk checkpoint dict, or None if missing/corrupt.

    Catches ``ValueError`` (not just ``json.JSONDecodeError``) because a
    checkpoint file that is not valid UTF-8 raises ``UnicodeDecodeError``
    from the read itself — still "corrupt", and the resume path's
    contract is a silent fallback to a full re-transcribe, never an
    exception out of the worker. Before moving an unreadable record,
    strict_io distinguishes a failed read from malformed JSON.
    """
    path = checkpoint_path(source_path)
    if not strict_io:
        _LAST_UNREADABLE_STAMP.set(None)
    if not strict_io and not path.exists():
        return None
    stamp = None if strict_io else _checkpoint_file_stamp(path)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        if strict_io:
            raise
        return None
    except (OSError, ValueError) as e:
        if strict_io and isinstance(e, OSError):
            raise
        if not strict_io and isinstance(e, OSError) and stamp is not None:
            _LAST_UNREADABLE_STAMP.set((path, stamp))
        logger.warning("Corrupt checkpoint at %s: %s", path, e)
        return None
    if not isinstance(data, dict):
        return None
    return data


def load_owned_checkpoint(source_path: str, run_id: str) -> dict[str, Any] | None:
    """Return the checkpoint on disk when run ``run_id`` wrote it and it can be resumed.

    For a worker that died without an error event: the app knows only the run id it
    sent, and every periodic checkpoint carries it as ``owner_run_id``, so the owner
    in the file's first bytes decides. A checkpoint of any other run (an earlier
    attempt, a relocated or concurrent job) or one without an owner is never returned.
    The resume gate mirrors what the worker itself reports after a write (saved
    segments; faster-whisper, or a finished transcript) plus the media identity the
    resume checks. Read-only: nothing is kept aside, replaced or deleted.
    """
    owner = _checkpoint_owner(run_id)
    if not owner:
        return None
    try:
        with checkpoint_path(source_path).open("rb") as stream:
            header = stream.read(96)
    except OSError:
        return None
    # The receipt stays first for legacy readers; the owner immediately follows.
    found = re.match(rb'\{"resume_id": "([0-9a-f]{32})", "owner_run_id": "([0-9a-f]{16})"', header)
    if found is None or found.group(2) != owner.encode("ascii"):
        return None
    data = load_checkpoint(source_path)
    # The file can be replaced between the two reads: the body must be the same write.
    if (
        data is None
        or data.get("resume_id") != found.group(1).decode("ascii")
        or data.get("owner_run_id") != owner
    ):
        return None
    return _resumable_progress(data)


def load_selected_checkpoint(source_path: str, receipt: str) -> dict[str, Any] | None:
    """Revalidate the exact progress selected before a resume attempt failed."""
    if not has_resume_checkpoint(source_path, receipt):
        return None
    data = load_checkpoint(source_path)
    if not data or data.get("resume_id") != receipt:
        return None
    saved = data.get("source_path")
    if not isinstance(saved, str) or source_key(saved) != source_key(source_path):
        return None
    return _resumable_progress(data)


def load_legacy_progress(source_path: str, digest: str) -> dict[str, Any] | None:
    """Recover the exact pre-receipt progress that a dead worker was offered."""
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    try:
        data = load_offered_checkpoint(source_path, digest)
    except (OSError, RuntimeError):
        return None
    if not data or data.get("resume_id"):
        return None
    saved = data.get("source_path")
    if not isinstance(saved, str) or source_key(saved) != source_key(source_path):
        return None
    return _resumable_progress(data)


def _resumable_progress(data: dict[str, Any]) -> dict[str, Any] | None:
    segments = data.get("segments")
    if not isinstance(segments, list) or not segments:
        return None
    if data.get("transcription_completed") is not True and str(data.get("backend") or "") not in (
        "", "faster_whisper",
    ):
        return None
    if media_identity_problem(data):
        return None
    return data


def delete_checkpoint(source_path: str, *, expected_resume_id: str = "", expected_owner: str = "",
                      expected_legacy: bytes = b"") -> None:
    """Remove the checkpoint file for ``source_path``, if any."""
    path = checkpoint_path(source_path)
    _RUN_IDENTITY.pop(os.path.abspath(source_path), None)
    try:
        if path.exists():
            with _checkpoint_lock(path):
                if expected_resume_id and not _has_resume_id(path, expected_resume_id):
                    return
                if expected_owner and not _has_checkpoint_owner(path, expected_owner, unreceipted_only=True):
                    return
                if expected_legacy and not _matches_legacy(source_path, expected_legacy):
                    return
                path.unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        logger.warning("Could not delete checkpoint %s: %s", path, e)


def has_checkpoint(source_path: str) -> bool:
    """True iff a checkpoint JSON exists for the given source path."""
    return checkpoint_path(source_path).exists()


def _checkpoint_for_cleanup(path: Path) -> dict[str, Any] | None:
    """Read only the metadata before a potentially large list of segments.

    The writer puts repair_name before segments. Keep an unfamiliar or
    truncated record and its possible audio dependency on uncertainty.
    """
    limit = 64 * 1024
    with path.open("rb") as stream:
        header = stream.read(limit)
    try:
        if len(header) == limit:
            prefix, separator, _ = header.partition(b', "segments": [')
            if not separator or b'"repair_name": ' not in prefix:
                return None
            header = prefix + b', "segments": []}'
        data = json.loads(header)
    except (ValueError, RecursionError):
        return None if header.lstrip().startswith(b"{") else {}
    return data if isinstance(data, dict) else {}


def recovery_header(source_path: str) -> dict[str, Any] | None:
    """Inspect a launch candidate without parsing an entire interview on Tk."""
    try:
        header = _checkpoint_for_cleanup(checkpoint_path(source_path))
    except FileNotFoundError:
        return None
    if not header:
        raise OSError("Could not read the saved progress header")
    return header


def unfinished_part(
    source_path: str, cfg: dict[str, Any], *, model_name: str, language: str | None = None,
    languages: tuple[str, str] | None = None, whisper_task: str = "transcribe",
) -> tuple[str, int | None, str] | None:
    """(receipt, audio track, earlier run) of the saved part that a new job with these settings continues.

    None when there is none, or when the job asks for something else than the earlier run. The
    worker takes finished words whatever the model is now, but a person who adds the file again
    after choosing another one wants that model: they must match here as well. A part of another
    engine is always finished, and does not say which model that engine used. Reads the header
    only and changes nothing.
    """
    from .media_audio import audio_ordinal

    try:
        data = recovery_header(source_path)
    except OSError:
        return None
    if data is None or not data.get("segment_count") or data.get("repair_name"):
        return None
    receipt = resume_checkpoint_id(data.get("resume_id"))
    backend = str(cfg.get("transcribe_backend") or "faster_whisper").strip().lower()
    if (not receipt or matching_resume_source(data, source_path) is None
            or backend != "faster_whisper"
            or data.get("whisper_task") != whisper_task
            or (data.get("requested_language") or "") != (language or "")
            or (data.get("languages") or None) != (list(languages) if languages else None)
            or validate_checkpoint(
                {**data, "transcription_completed": False}, backend=backend, model_name=model_name,
                cfg_fingerprint=accepted_fingerprints(config_for_resume(data, cfg, whisper_task), whisper_task))):
        return None
    return receipt, audio_ordinal(data.get("audio_track")), str(data.get("owner_run_id") or "")


def newest_part(source_path: str, part: tuple[str, int | None, str]) -> tuple[str, int | None] | None:
    """The receipt and audio track of ``part`` now: a job just cancelled still saved its last words.

    None when the part is gone or another job on the file has replaced it: the worker would refuse it.
    """
    from .media_audio import audio_ordinal

    try:
        data = recovery_header(source_path)
    except OSError:
        return part[:2]  # in use for a moment; the worker reads it again
    receipt = resume_checkpoint_id(data.get("resume_id")) if data else ""
    if not data or not receipt:
        return None
    if receipt != part[0] and not (part[2] and data.get("owner_run_id") == part[2]):
        return None
    return receipt, audio_ordinal(data.get("audio_track"))


def retain_repair(path: Path, stack: ExitStack) -> None:
    """An older worker may have created this repair before the current run."""
    if os.name != "nt":
        retain_audio(path)
        return
    # A Windows read handle on the WAV would also prevent replacement by
    # an external editor. Leave that to the resume identity check. Each
    # reader's empty marker disappears on close, including process exit.
    try:
        with _repair_lock(path.parent):
            stack.enter_context(tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.reader-"))
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise
        # A slow sweep may already have checked the markers. Pin the WAV
        # directly in this exceptional case, even if that delays edits.
        stack.enter_context(path.open("rb"))


def _remove_idle_repair(path: Path) -> bool:
    # Both callers hold the repair lock across this check and removal.
    if os.name == "nt":
        prefix = f".{path.name}.reader-"
        for marker in path.parent.iterdir():
            if not marker.name.startswith(prefix) or not re.fullmatch(r"[a-z0-9_]{8}", marker.name[len(prefix):]):
                continue
            try:
                # An ordinary open cannot share a live delete-on-close
                # handle. Only an abandoned, empty marker can be removed.
                if marker.is_symlink() or not marker.is_file():
                    return False
                with marker.open("rb") as stream:
                    if stream.read(1):
                        return False
                marker.unlink()
            except FileNotFoundError:
                continue
            except OSError:
                return False
    return remove_idle_audio(path)


def discard_unused_repair(path: Path, identity: tuple[int, int, int]) -> None:
    """Serialize last-holder cleanup with publication under any source key."""
    from .media_audio import repair_identity

    with _repair_lock(path.parent):
        for candidate in path.parent.iterdir():
            if _CHECKPOINT_NAME.fullmatch(candidate.name):
                data = _checkpoint_for_cleanup(candidate)
                if data is None or data.get("repair_name") == path.name:
                    return
        if not path.is_symlink() and repair_identity(path) == identity:
            _remove_idle_repair(path)


def sweep_partials(
    *, max_age_days: float = 14.0, slice_max_age_minutes: float = 10.0
) -> int:
    """Best-effort cleanup of the ``partials/`` dir. Returns files removed.

    Removes (a) owned ``<sha1>[.<pid>[-<thread>]].slice.wav`` files
    older than ``slice_max_age_minutes`` whose owner PID is confirmed gone;
    a live/unknown owner or a legacy slice without a PID is retained;
    (b) checkpoint
    write scratch (``<sha1>.json.<random>.tmp`` as :func:`write_checkpoint`
    names it with ``mkstemp``, and the older fixed ``<sha1>.json.tmp``) older
    than the same short window — a
    worker killed mid-write leaves one behind, and it would otherwise never
    be reclaimed (only ``*.json``/``*.slice.wav`` were swept before); and
    (c) empty checkpoint files older than ``max_age_days`` and abandoned
    audio repairs. A saved transcript and its repair must survive until
    completion or explicit removal, even if another window runs cleanup
    before the worker takes an accepted resume.

    Intended to run once at startup. Never raises — a sweep failure must
    never block launch.
    """
    import time as _time
    from .media_audio import PREPARED_NAME, REPAIR_NAME

    try:
        d = partials_dir()
        entries = list(d.iterdir())
    except OSError:
        return 0
    try:
        scratch = scratch_dir()
        if scratch != d and not scratch.is_symlink():
            # Never apply the profile's checkpoint or repair retention policy
            # to other files which happen to be in the scratch directory.
            entries.extend(p for p in scratch.iterdir()
                           if _SLICE_NAME.fullmatch(p.name) or PREPARED_NAME.fullmatch(p.name))
    except OSError:
        pass  # The removable drive can be offline.
    now = _time.time()
    json_cutoff = now - max(0.0, max_age_days) * 86400.0
    slice_cutoff = now - max(0.0, slice_max_age_minutes) * 60.0
    removed = 0
    repairs: list[Path] = []
    for p in entries:
        try:
            name = p.name
            if (
                name.endswith(".json.tmp") and _CHECKPOINT_NAME.fullmatch(name[:-4])
            ) or _SCRATCH_NAME.fullmatch(name):
                # Scratch from an interrupted checkpoint write. Only ever
                # visible for the duration of one json.dump + os.replace,
                # so anything this old is a dead worker's leftover.
                if p.stat().st_mtime < slice_cutoff:
                    p.unlink()
                    removed += 1
            elif (slice_name := (_SLICE_NAME.fullmatch(name) or PREPARED_NAME.fullmatch(name)
                                 or REPAIR_NAME.fullmatch(name))):
                cutoff = json_cutoff if name.startswith("repaired-audio-") else slice_cutoff
                if p.stat().st_mtime < cutoff:
                    owner_pid = slice_name.group("pid")
                    if owner_pid is None:
                        continue  # Old hash-only names cannot identify a dead owner.
                    try:
                        from ._proc import pid_may_be_alive
                        if pid_may_be_alive(int(owner_pid)):
                            continue
                    except Exception:  # noqa: BLE001 - unknown is not abandoned
                        continue
                    if REPAIR_NAME.fullmatch(name):
                        repairs.append(p)
                        continue
                    p.unlink()
                    removed += 1
            elif _CHECKPOINT_NAME.fullmatch(name):
                if p.stat().st_mtime < json_cutoff:
                    with _checkpoint_lock(p):
                        if p.stat().st_mtime < json_cutoff:
                            data = _checkpoint_for_cleanup(p)
                            if data is None or "segments" in data or data.get("transcription_completed"):
                                continue
                            p.unlink()
                            removed += 1
        except OSError:
            continue
    if repairs:
        # A fresh checkpoint can still reference a much older repair.
        # Failure to read even one dependency makes deletion unsafe.
        try:
            with _repair_lock(d):
                needed: set[str] = set()
                for path in d.iterdir():
                    if _CHECKPOINT_NAME.fullmatch(path.name):
                        data = _checkpoint_for_cleanup(path)
                        if data is None:
                            return removed
                        if isinstance(name := data.get("repair_name"), str):
                            needed.add(name)
                for repair in repairs:
                    if repair.name not in needed and _remove_idle_repair(repair):
                        removed += 1
        except OSError:
            return removed
    return removed


def _identity_number(value: Any) -> float | None:
    """A saved size or mtime as a finite float, else None (bool, NaN, inf, junk)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def media_identity_problem(data: dict[str, Any]) -> str:
    """"" if the checkpoint is verified to belong to the media now at its path.

    Only the identity part of :func:`validate_checkpoint` (schema, source path,
    the file exists and can be stat-ed, saved size and date are usable and
    match). Backend, model and settings are NOT looked at: they say nothing
    about the media, and the text can be regenerated when only they differ.
    """
    if not isinstance(data, dict):
        return "checkpoint payload is not a dict"
    schema = data.get("schema_version")
    if schema != SCHEMA_VERSION:
        return f"checkpoint schema_version {schema!r} != expected {SCHEMA_VERSION}"
    src = data.get("source_path")
    if not isinstance(src, str) or not src:
        return "checkpoint missing source_path"
    if not os.path.isfile(src):
        return f"source file no longer exists: {src}"
    try:
        st = os.stat(src)
    except OSError as e:
        return f"could not stat source: {e}"
    # A checkpoint written during a stat blip with no known earlier identity
    # carries the verification fields as null. Matching backend/model says
    # nothing about WHICH media is at the path, so such a checkpoint is
    # refused with the unverifiable reason: the caller keeps it aside and
    # runs fresh instead of resuming onto possibly different media. A field
    # that is absent outright, or non-numeric, is refused as well.
    if "source_size" not in data:
        return "checkpoint missing source_size"
    if "source_mtime" not in data:
        return "checkpoint missing source_mtime"
    # The OLD write_checkpoint's stat-failure output was size=0/mtime=0.0 --
    # a poison pair no real file carries (a genuine 0-byte source has its
    # real mtime). It must keep refusing so an old poisoned checkpoint on
    # disk can never validate a 0-byte source.
    if data.get("source_size") == 0 and data.get("source_mtime") == 0.0:
        return f"{UNVERIFIABLE_PREFIX} (stat-failure sentinel, source_size 0)"
    if data["source_size"] is None or data["source_mtime"] is None:
        return f"{UNVERIFIABLE_PREFIX} (source size or mtime was not recorded)"
    saved_size = _identity_number(data["source_size"])
    saved_mtime = _identity_number(data["source_mtime"])
    if saved_size is None or saved_mtime is None:
        return (
            f"{UNVERIFIABLE_PREFIX} (source_size or source_mtime is not a finite "
            f"number: {data['source_size']!r}, {data['source_mtime']!r})"
        )
    try:
        if int(saved_size) != int(st.st_size):
            return "source file size has changed since checkpoint"
    except (ValueError, OverflowError):
        return f"{UNVERIFIABLE_PREFIX} (source_size {saved_size!r} is unusable)"
    # Allow 1 ms slop -- filesystem mtime granularity on some volumes is
    # coarser than Python's float repr suggests.
    if abs(saved_mtime - float(st.st_mtime)) > 0.001:
        return "source file mtime has changed since checkpoint"
    if "source_file_stamp" in data and not _same_source_file(data["source_file_stamp"], st, src):
        return "source file identity has changed since checkpoint"
    return ""


def validate_checkpoint(
    data: dict[str, Any],
    *,
    backend: str,
    model_name: str,
    cfg_fingerprint: str | tuple[str, ...],
) -> str:
    """Return "" if the checkpoint is usable, else a human reason.

    ``cfg_fingerprint`` is one fingerprint or the tuple of accepted ones
    (:func:`accepted_fingerprints`). A completed transcript needs no further
    decoder work, so only its media identity and segment list must match.

    Caller is responsible for deleting the stale partial when the
    return value is non-empty.
    """
    problem = media_identity_problem(data)
    if problem:
        return problem
    if data.get("transcription_completed") is True:
        # No further decoding is needed: device/model/config differences
        # cannot splice incompatible segments into this complete transcript.
        # Media identity above and segment shape still gate reuse.
        if not isinstance(data.get("segments"), list):
            return "checkpoint segments field is not a list"
        return ""
    if str(data.get("backend") or "") != backend:
        return (
            f"backend changed: checkpoint={data.get('backend')!r} "
            f"current={backend!r}"
        )
    if str(data.get("model_name") or "") != model_name:
        return (
            f"model changed: checkpoint={data.get('model_name')!r} "
            f"current={model_name!r}"
        )
    accepted = (cfg_fingerprint,) if isinstance(cfg_fingerprint, str) else cfg_fingerprint
    if str(data.get("config_fingerprint") or "") not in accepted:
        return "transcription config changed since checkpoint"
    segs = data.get("segments")
    if not isinstance(segs, list):
        return "checkpoint segments field is not a list"
    return ""
