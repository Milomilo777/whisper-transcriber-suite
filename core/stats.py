"""Best-effort usage-stats POST (P4-4).

Sends per-transcription usage to the maintainer's stats endpoint
(``config['stats_url']``). PRIVACY: the payload includes the model,
language, audio duration, AI transcription time, status, word count, the
running app version, a random per-install id (:func:`install_id_for`,
deleted when the switch goes off), a two-letter country code taken from the operating
system's region setting (:func:`region_country`, read locally, no network
lookup), and coarse host/hardware facts (OS, machine, CPU count, total RAM).
It never includes the source file's name or folder, a local model folder,
the computer name, a user name, a serial number or an IP address
(:func:`build_stats_payload` takes no file argument at all and passes the
model through :func:`public_model_name`). The server sees the connection's address
like any web server; what
it stores is decided by the server script. The payload is sent only while
``config['telemetry_opt_in']`` is true, which is the default; the user can
switch it off in the Advanced dialog. :func:`post_stats_async` checks the
flag itself. Every field is listed in docs/CONFIG.md ("Usage statistics").

Design rules:

  * Tk-free; local-only introspection (``platform``, ``psutil``, the OS
    region setting) plus stdlib ``urllib`` for the POST — nothing leaves the
    machine besides the one stats request. Short timeout, daemon thread —
    never blocks or crashes a transcription if stats fail. Every error is
    swallowed.
  * The payload builder :func:`build_stats_payload` is a testable function
    with no network I/O; :func:`post_stats_async` does the fire-and-forget
    POST.
  * No POST is attempted when ``stats_url`` is empty.

"""
from __future__ import annotations

import logging
import hashlib
import json
import math
import os
import platform
import re
import sys
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# psutil only feeds the two optional hardware fields below. This module's
# contract is "stats never break anything", so a missing wheel (e.g. a
# source checkout whose venv predates the 1.5.0 requirements bump) must
# degrade those fields to "0", not blow up every importer at import time.
try:
    import psutil
except ImportError:  # pragma: no cover - exercised via a blocked import in tests
    psutil = None  # type: ignore[assignment]

from core import __version__ as _PROGRAM_VERSION
from core import distribution
from .text_metrics import count_words
from .verified_download import urlopen_https_only

logger = logging.getLogger(__name__)

# Fields the PHP endpoint records (form_submitted toggles the insert).
_FORM_FLAG = "form_submitted"
_ERROR_LOCK = threading.RLock()
_CONSENT_LOCK = threading.Lock()  # Memory only: never hold across I/O.
_CONSENT_GENERATION = 0
_PENDING_INSTALL_IDS: dict[int, dict[str, Any]] = {}
_SESSION_ERRORS: dict[str, int] = {}
_ERASURE_DONE = threading.Event()
_ERASURE_DONE.set()
_ERASURE_PENDING: tuple[Path, Path, threading.Event, Path, set[str]] | None = None
_ERASURE_RUNNING = False

# ISO 3166-1 alpha-2 country code shape.
_ISO2_RE = re.compile(r"[A-Za-z]{2}")

# The ``model`` field may name a catalog model ("faster-whisper-large-v3"),
# an engine ("whisper_cpp") or a Hugging Face repo id
# ("nvidia/parakeet-tdt-0.6b-v3"), optionally behind an "<engine>:" prefix.
# Anything else -- above all a local model folder typed into Advanced, whose
# path usually holds the account name -- is sent as LOCAL_MODEL_LABEL.
LOCAL_MODEL_LABEL = "local-model"
# Hub ids the Advanced settings help names as examples for nvidia_asr_model_id.
_DOCUMENTED_MODEL_IDS = frozenset({"nvidia/nemotron-3.5-asr-streaming-0.6b"})
_ENGINE_IDS = frozenset(
    {"faster_whisper", "whisper_cpp", "nvidia_asr", "cloud_stt", "google_cloud_stt"}
)
_ENGINE_PREFIX_RE = re.compile(r"([a-z][a-z0-9_]+):(.*)", re.DOTALL)
_PUBLIC_MODEL_RE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)?"
)

# Windows NLS constants (winnls.h).
_GEOCLASS_NATION = 16
_GEO_ISO2 = 4
_GEOID_NOT_AVAILABLE = -1


def _iso2(value: str) -> str:
    """``value`` upper-cased when it is exactly two ASCII letters, else ""."""
    return value.upper() if _ISO2_RE.fullmatch(value) else ""


def _region_from_locale_name(name: str) -> str:
    """Region part of a POSIX / ICU locale name, or "".

    Handles ``fa_IR.UTF-8``, ``sr_RS@latin``, ``zh_Hant_TW``, ``en-US`` and
    the macOS region override keyword (``en_US@rg=gbzzzz`` -> ``GB``).
    ``C`` / ``POSIX`` / a bare language carry no region.
    """
    base, _, modifiers = name.partition("@")
    for modifier in modifiers.split(";"):
        key, _, value = modifier.partition("=")
        if key.strip().lower() == "rg":
            code = _iso2(value.strip()[:2])
            if code:
                return code
    base = base.partition(".")[0]
    for part in re.split(r"[_-]", base)[1:]:
        code = _iso2(part)
        if code:
            return code
    return ""


def _windows_region() -> str:
    """The Windows "Country or region" setting as ISO alpha-2, or ""."""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes

    # A private WinDLL instance, so setting argtypes here cannot clash with
    # other callers of ctypes.windll.kernel32.
    kernel32 = ctypes.WinDLL("kernel32")
    get_user_geo_id = kernel32.GetUserGeoID
    get_user_geo_id.argtypes = [wintypes.DWORD]
    get_user_geo_id.restype = ctypes.c_long
    geo_id = get_user_geo_id(_GEOCLASS_NATION)
    if geo_id == _GEOID_NOT_AVAILABLE:
        return ""
    get_geo_info = kernel32.GetGeoInfoW
    get_geo_info.argtypes = [
        ctypes.c_long, wintypes.DWORD, ctypes.c_wchar_p, ctypes.c_int,
        wintypes.WORD,
    ]
    get_geo_info.restype = ctypes.c_int
    buf = ctypes.create_unicode_buffer(16)
    if get_geo_info(geo_id, _GEO_ISO2, buf, len(buf), 0) <= 0:
        return ""
    return _iso2(buf.value)


def _macos_region(prefs_path: Path | None = None) -> str:
    """Region of the macOS ``AppleLocale`` preference, or "".

    Read from the global preferences plist (what ``defaults read -g
    AppleLocale`` prints), so no subprocess and no PyObjC is needed.
    """
    import plistlib
    from xml.parsers.expat import ExpatError

    path = prefs_path or (
        Path.home() / "Library" / "Preferences" / ".GlobalPreferences.plist"
    )
    try:
        with open(path, "rb") as fh:
            prefs = plistlib.load(fh)
    except (OSError, ValueError, ExpatError) as e:
        # ExpatError: malformed XML (plistlib does not wrap it in ValueError)
        logger.debug("AppleLocale not readable (ignored): %s", e)
        return ""
    locale_name = prefs.get("AppleLocale") if isinstance(prefs, dict) else None
    if not isinstance(locale_name, str):
        return ""
    return _region_from_locale_name(locale_name)


def _env_region(environ: Any) -> str:
    """Region of the locale environment (``LC_ALL``, then ``LANG``), or "".

    The first non-empty variable wins, as in POSIX, so ``LC_ALL=C`` means
    no region even when ``LANG`` names one.
    """
    for key in ("LC_ALL", "LANG"):
        value = environ.get(key) or ""
        if value:
            return _region_from_locale_name(str(value))
    return ""


def _region_for(platform_name: str) -> str:
    """Dispatch of :func:`region_country` by ``sys.platform`` value."""
    try:
        if platform_name == "win32":
            return _windows_region()
        if platform_name == "darwin":
            code = _macos_region()
            if code:
                return code
        return _env_region(os.environ)
    except Exception as e:  # noqa: BLE001 — stats never break anything
        logger.debug("region lookup failed (ignored): %s", e)
        return ""


def region_country() -> str:
    """Two-letter country code (e.g. ``"DE"``) from the OS region setting.

    Windows: the "Country or region" setting (``GetUserGeoID`` +
    ``GetGeoInfoW(GEO_ISO2)``). macOS: the ``AppleLocale`` preference,
    falling back to the locale environment. Linux and others: the region
    part of ``LC_ALL`` / ``LANG``. Returns "" when no region is set or the
    lookup fails. Local only: no network, never raises.
    """
    return _region_for(sys.platform)


def count_words_in_segments(segments: list[dict] | None) -> int:
    """Total words across a faster-whisper segment list's ``text`` fields.

    A non-string / missing ``text`` counts as 0 words. ``str(None)`` is
    ``"None"`` which would otherwise be miscounted as one real word.
    """
    if not segments:
        return 0
    total = 0
    for s in segments:
        # A JSON sidecar that is a list of non-dicts (a hand-edited or
        # malformed file -> e.g. ["a", "b"]) would AttributeError on
        # ``.get``; skip any element that is not a segment dict.
        if not isinstance(s, dict):
            continue
        text = s.get("text", "")
        if isinstance(text, str):
            total += count_words(text)
    return total


def audio_duration_from_segments(segments: list[dict] | None) -> float:
    """Best-effort audio duration = the last segment's end time (seconds).

    The transcript covers the audio, so the final segment's end is a close
    lower bound on the media length when no probed duration is available.
    Returns 0.0 for an empty list.
    """
    if not segments:
        return 0.0
    last = segments[-1]
    # The final element may not be a segment dict (a malformed sidecar list
    # of non-dicts); ``.get`` would raise AttributeError, which the
    # (TypeError, ValueError) handler below does NOT catch. Guard it.
    if not isinstance(last, dict):
        return 0.0
    try:
        return float(last.get("end", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def public_model_name(value: object) -> str:
    """The ``model`` value as the stats payload may carry it: never a path.

    A model or repo id the app itself offers (catalog, language models, the
    default NVIDIA model) or an engine id passes unchanged (an ``<engine>:``
    prefix is kept). Anything else -- a path, a folder name, a bare custom
    name -- becomes :data:`LOCAL_MODEL_LABEL`, so a model the user picked
    never sends its location or the account name in it.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    prefix = ""
    match = _ENGINE_PREFIX_RE.fullmatch(text)
    if match:
        prefix, text = match.group(1), match.group(2).strip()
        if not text:
            return prefix if prefix in _ENGINE_IDS else LOCAL_MODEL_LABEL
        prefix += ":"
    known_models, engines = _known_public_models()
    if prefix and prefix[:-1] not in engines:
        return LOCAL_MODEL_LABEL
    if (
        (text in known_models or text in engines)
        and _PUBLIC_MODEL_RE.fullmatch(text)
        and ".." not in text
        and not os.path.isdir(text)
    ):
        return prefix + text
    return prefix + LOCAL_MODEL_LABEL


def _known_public_models() -> tuple[frozenset[str], frozenset[str]]:
    """(model ids, engine ids) the app itself offers: only these are sent as
    they are. A bare custom name or a relative path is not on the list."""
    from core import model_manager
    from core.backends.nvidia_asr import DEFAULT_MODEL_ID
    from core.language_models import LANGUAGE_MODELS

    models: set[str] = {DEFAULT_MODEL_ID, *_DOCUMENTED_MODEL_IDS}
    for slug, entry in model_manager.MODEL_REGISTRY.items():
        models.add(slug)
        models.update(str(entry[k]) for k in ("name", "hf_repo") if entry.get(k))
    models.update(row.model for row in LANGUAGE_MODELS.values())
    return frozenset(models), _ENGINE_IDS


#: Suffix of the version column per ``platform.system()``. The stats viewer shows the version but not the
#: platform columns, so macOS and Linux runs carry it there; Windows (most users) stays unmarked.
_OS_VERSION_SUFFIX = {"Darwin": "-mac", "Linux": "-linux"}


def program_version_label(version: object = None, system: str | None = None) -> str:
    """The app version as a stats row carries it: ``2.3.0`` on Windows, ``2.3.0-mac`` / ``2.3.0-linux`` else."""
    text = str(_PROGRAM_VERSION if version is None else version or "")
    return text + _OS_VERSION_SUFFIX.get(platform.system() if system is None else system, "")


def _valid_install_id(value: object) -> bool:
    """True for a canonical lower-case UUID4 string."""
    if not isinstance(value, str):
        return False
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    return parsed.version == 4 and str(parsed) == value


def install_id_for(config: dict[str, Any]) -> str:
    """The random per-install id for the stats rows; "" while stats are off.

    Created once (``uuid.uuid4()``: random, never derived from the hardware,
    the user name, paths or the network) and kept in ``config['install_id']``,
    so the maintainer can count distinct installs. Never made or returned
    while ``telemetry_opt_in`` is off. :func:`forget_install_id` deletes it.
    Never raises.
    """
    try:
        with _CONSENT_LOCK:
            generation = _CONSENT_GENERATION
            if not bool(config.get("telemetry_opt_in", False)):
                return ""
            # A concurrent caller must not identify usage with a candidate
            # whose save can still fail. Usage without an install ID stays deliverable.
            if _PENDING_INSTALL_IDS.get(id(config)) is config:
                return ""
            current = config.get("install_id")
            if _valid_install_id(current):
                return str(current)
        # UUID generation must not delay revocation. Discard work that was
        # admitted before an off/on transition, even if consent is on again.
        candidate = str(uuid.uuid4())
        from core.config import _SAVE_LOCK, save_config

        # Serialize publication/save with config-identity erasure. The consent
        # lock only protects memory, never UUID generation or filesystem I/O.
        with _SAVE_LOCK:
            with _CONSENT_LOCK:
                if (generation != _CONSENT_GENERATION
                        or not bool(config.get("telemetry_opt_in", False))):
                    return ""
                current = config.get("install_id")
                if _valid_install_id(current):
                    return str(current)
                config["install_id"] = candidate
                _PENDING_INSTALL_IDS[id(config)] = config
            try:
                save_config(config)
            except Exception as e:  # noqa: BLE001 - stats never break anything
                # An identified row must match the saved profile at delivery.
                # Preserve usage anonymously when this new identity cannot be
                # saved, rather than caching an identity every send will reject.
                with _CONSENT_LOCK:
                    if (generation == _CONSENT_GENERATION
                            and config.get("install_id") == candidate):
                        config["install_id"] = ""
                logger.debug("install id not saved (sending usage without install id): %s", e)
                return ""
            finally:
                with _CONSENT_LOCK:
                    if _PENDING_INSTALL_IDS.get(id(config)) is config:
                        del _PENDING_INSTALL_IDS[id(config)]
            with _CONSENT_LOCK:
                if (generation == _CONSENT_GENERATION
                        and bool(config.get("telemetry_opt_in", False))
                        and config.get("install_id") == candidate):
                    return candidate
            return ""
    except Exception as e:  # noqa: BLE001
        logger.debug("install id unavailable (ignored): %s", e)
        return ""


def _error_rate_path() -> Path:
    from core.config import config_path as config_file

    return Path(config_file()).with_name("telemetry-errors.json")


def forget_install_id(config: dict[str, Any], *, revoked_install_id: object = None) -> None:
    """Invalidate queued sends immediately and erase local state off the caller.

    If the opt-out save already cleared the id, pass the previous id for
    disk cleanup. Turning the switch on again makes a new, unrelated id.
    A request already admitted for delivery cannot be recalled.
    """
    global _CONSENT_GENERATION, _ERASURE_DONE, _ERASURE_PENDING, _ERASURE_RUNNING
    with _CONSENT_LOCK:
        if bool(config.get("telemetry_opt_in", False)):
            return
        old_id = config.get("install_id") if revoked_install_id is None else revoked_install_id
        if "install_id" in config:
            config["install_id"] = ""
        _CONSENT_GENERATION += 1
    from core.diagnostic import log_path
    from core.config import config_path

    # Resolve the profile now; the daemon must not pick up another profile later.
    target, diagnostic_path = _error_rate_path(), log_path()
    saved_path = Path(config_path())
    revoked = {str(old_id)} if _valid_install_id(old_id) else set()
    with _CONSENT_LOCK:
        done = threading.Event()
        if _ERASURE_PENDING is not None:
            if _ERASURE_PENDING[3] == saved_path:
                revoked.update(_ERASURE_PENDING[4])
            _ERASURE_PENDING[2].set()  # Superseded; its send generation is invalid.
        _ERASURE_PENDING = (target, diagnostic_path, done, saved_path, revoked)
        _ERASURE_DONE = done
        if _ERASURE_RUNNING:
            return
        _ERASURE_RUNNING = True
        try:
            threading.Thread(target=_erase_local_state, daemon=True, name="stats-erase").start()
        except Exception:  # noqa: BLE001 - an unavailable thread cannot break Tk
            _ERASURE_RUNNING = False
            _ERASURE_PENDING = None
            done.set()
            logger.warning("Could not schedule local telemetry erasure", exc_info=True)


def _read_saved_stats_config(path: Path) -> dict[str, Any] | None:
    from core.config import _parse_config_bytes

    limit = 1024 * 1024
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    return _parse_config_bytes(raw) if len(raw) <= limit else None


def _erase_saved_install_ids(path: Path, revoked: set[str]) -> None:
    """Remove only revoked identities, ordered after admitted config saves.

    Keep current settings and a newly enabled identity intact. Read the frozen
    profile directly: the eraser must neither create nor repair a config file.
    """
    if not revoked:
        return
    from core.config import _SAVE_LOCK, _config_file_lock, _write_text_atomic

    with _SAVE_LOCK, _config_file_lock(str(path)):
        try:
            saved = _read_saved_stats_config(path)
        except FileNotFoundError:
            return
        if saved is not None:
            identity = saved.get("install_id")
            if isinstance(identity, str) and identity in revoked:
                saved["install_id"] = ""
                _write_text_atomic(path, json.dumps(saved, indent=2, ensure_ascii=False) + "\n")


def _erase_local_state() -> None:
    """Drain one coalescing erasure queue; no older task can erase newer data."""
    global _ERASURE_PENDING, _ERASURE_RUNNING
    while True:
        with _CONSENT_LOCK:
            pending = _ERASURE_PENDING
            _ERASURE_PENDING = None
            if pending is None:
                _ERASURE_RUNNING = False
                return
        target, diagnostic_path, done, saved_path, revoked = pending
        try:
            _erase_saved_install_ids(saved_path, revoked)
        except Exception:  # noqa: BLE001 - still erase other local state
            logger.warning("Could not erase the saved telemetry identity", exc_info=True)
        try:
            with _ERROR_LOCK:
                _SESSION_ERRORS.clear()
                try:
                    diagnostic_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Could not erase local diagnostics", exc_info=True)
                target.parent.mkdir(parents=True, exist_ok=True)
                # Keep the non-identifying lock inode stable for other processes.
                with target.with_suffix(".lock").open("a+b") as lock:
                    if lock.tell() == 0:
                        lock.write(b"0")
                        lock.flush()
                    lock.seek(0)
                    if sys.platform == "win32":
                        import msvcrt
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    target.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - drain even after an I/O failure
            logger.warning("Could not erase local telemetry rate state", exc_info=True)
        finally:
            done.set()


def consent_generation() -> int:
    """Memory-only epoch for optional senders to discard pre-opt-out work."""
    with _CONSENT_LOCK:
        return _CONSENT_GENERATION


def automatic_stats_allowed(config: dict[str, Any]) -> bool:
    """A blank launch address silences automatic telemetry in this process only."""
    address = os.environ.get("WHISPER_TELEMETRY_URL")
    if address is not None and not address.strip():
        return False
    if "telemetry_opt_in" in config:
        return bool(config["telemetry_opt_in"])
    return distribution.legacy_telemetry_default()


def diagnostics_enabled(config: dict[str, Any]) -> bool:
    """Do not collect diagnostics while off or while older state is being erased."""
    return automatic_stats_allowed(config) and _ERASURE_DONE.is_set()


def _saved_consent_allows(path: Path) -> bool:
    """Check both saved switches even when this process was started online."""
    from core import offline

    try:
        try:
            saved = _read_saved_stats_config(path)
        except FileNotFoundError:
            saved = {"telemetry_opt_in": distribution.telemetry_default()}
        if saved is None or offline.flag_from(saved):
            return False
        consent = saved["telemetry_opt_in"] if "telemetry_opt_in" in saved else distribution.legacy_telemetry_default()
        if consent is not True:
            return False
        if "telemetry_opt_in" not in saved or offline.CONFIG_KEY not in saved:
            # Missing choices mean defaults only for an undamaged profile.
            try:
                path.with_name(path.name + ".corrupt").stat()
            except FileNotFoundError:
                return True
            return False
        return True
    except (OSError, ValueError, UnicodeError):
        return False  # Unreadable preferences must never become consent.


def _saved_identity_matches(path: Path, install_id: object) -> bool:
    """Reject a cached identity revoked or replaced by another app instance."""
    if install_id is None:
        return True
    try:
        saved = _read_saved_stats_config(path)
        return saved is not None and saved.get("install_id") == install_id
    except FileNotFoundError:
        return True  # A new profile may keep its generated identity in memory.
    except (OSError, ValueError, UnicodeError):
        return False


def memory_class(value: int) -> str:
    """Keep byte units for existing readers, but only disclose RAM classes."""
    if value <= 0:
        return "0"
    if value > 128 * 1024**3:
        return "more"
    classes = [gb * 1024**3 for gb in (2, 4, 8, 12, 16, 24, 32, 48, 64, 96, 128)]
    return str(min(classes, key=lambda size: abs(size - value)))


def limit_error_row(payload: dict[str, str], install_id: str, *, path: Path | None = None,
                    now: float | None = None) -> dict[str, str] | None:
    """Reserve an error row before posting; corrupt state resets, I/O errors drop.

    The bounded file holds at most five timestamps/fingerprints and a saturating
    duplicate count. OS locks also serialize independent app processes. Nothing
    here retries a send, and a crash after reserving can only reduce the quota.
    """
    if payload.get("status") != "error":
        return dict(payload)
    try:
        target = path or _error_rate_path()
        timestamp = time.time() if now is None else now
        fingerprint = payload.get("fingerprint", "")
        if not re.fullmatch(r"[0-9a-f]{12}", fingerprint) or not math.isfinite(timestamp):
            return None
        install = hashlib.sha256(install_id.encode("ascii")).hexdigest()[:12]
        with _ERROR_LOCK:
            count = _SESSION_ERRORS[install] = min(10, _SESSION_ERRORS.get(install, 0) + 1)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.with_suffix(".lock").open("a+b") as lock:
                if lock.tell() == 0:
                    lock.write(b"0")
                    lock.flush()
                lock.seek(0)
                if sys.platform == "win32":
                    import msvcrt
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                # Closing the file releases the lock, including on any failure.
                state: dict[str, Any] = {}
                try:
                    with target.open("r", encoding="utf-8") as stream:
                        raw = stream.read(16385)
                    candidate = json.loads(raw) if len(raw) <= 16384 else None
                    if isinstance(candidate, dict) and candidate.get("install") == install:
                        state = candidate
                except (FileNotFoundError, ValueError, UnicodeError):
                    pass
                sent = state.get("sent", [])
                if not isinstance(sent, list) or len(sent) > 5:
                    sent = []
                normalized = []
                for row in sent:
                    if (not isinstance(row, dict)
                            or not isinstance(row.get("t"), (int, float)) or isinstance(row["t"], bool)
                            or not isinstance(row.get("fp"), str)
                            or not re.fullmatch(r"[0-9a-f]{12}", row["fp"])):
                        continue
                    try:
                        recorded = float(row["t"])
                    except (OverflowError, ValueError):
                        continue  # One corrupt timestamp cannot disable every report.
                    if not math.isfinite(recorded):
                        continue
                    # Persist a backwards-clock correction even when suppressing
                    # this row. Keep its quota and fingerprint for at most one
                    # corrected hour rather than resetting them or muting forever.
                    recorded = min(recorded, timestamp)
                    if 0 <= timestamp - recorded < 3600:
                        normalized.append({"t": recorded, "fp": row["fp"]})
                sent = normalized
                raw_pending = state.get("pending", {})
                if not isinstance(raw_pending, dict):
                    raw_pending = {}
                pending = {fp: min(10, value) for fp, value in list(raw_pending.items())[:32]
                           if re.fullmatch(r"[0-9a-f]{12}", fp)
                           and isinstance(value, int) and not isinstance(value, bool) and value >= 0}
                duplicate = any(row["fp"] == fingerprint for row in sent)
                admitted = not duplicate and len(sent) < 5
                result = dict(payload)
                result["session_error_bucket"] = "1" if count == 1 else "2-3" if count < 4 else "4-9" if count < 10 else "10+"
                repeats = pending.get(fingerprint, 0)
                result["repeat_bucket"] = "0" if repeats == 0 else "1-2" if repeats < 3 else "3-9" if repeats < 10 else "10+"
                if admitted:
                    sent.append({"t": timestamp, "fp": fingerprint})
                    pending.pop(fingerprint, None)
                elif fingerprint in pending or len(pending) < 32:
                    pending[fingerprint] = min(10, repeats + 1)
                updated = {"install": install, "sent": sent, "pending": pending}
                # Exclusive staging cannot overwrite another writer's scratch
                # file; publish the reservation before allowing a network send.
                from core.config import _write_text_atomic
                _write_text_atomic(target, json.dumps(updated, separators=(",", ":")))
                return result if admitted else None
    except Exception:  # noqa: BLE001 - a broken state store must not affect a job
        logger.debug("Error row suppressed: rate state unavailable", exc_info=True)
        return None


def build_stats_payload(
    *,
    model: str,
    language: str,
    audio_duration: float,
    transcription_time: float,
    status: str,
    word_count: int = 0,
    install_id: str = "",
    failure_clue: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Build the form-encoded stats payload (no network I/O).

    All values are stringified for ``application/x-www-form-urlencoded``.
    The ``form_submitted`` flag tells the PHP endpoint to record the row.
    ``country`` comes from the OS region setting (:func:`region_country`).
    The source file's name or path, the computer name and any IP address
    are never included; there is deliberately no file parameter, so no
    caller can add one by accident. ``model`` passes through
    :func:`public_model_name`, so a local model folder is never sent.
    ``install_id`` (from :func:`install_id_for`) is added only when it is a
    UUID4 string, so a damaged value can never put anything else on the wire.
    """
    # Local alias: a module-level global is never narrowed by a None
    # check (it could be reassigned elsewhere), a local is.
    ps = psutil
    payload = {
        _FORM_FLAG: "1",
        "model": public_model_name(model),
        "language": str(language or ""),
        "audio_duration": f"{float(audio_duration or 0.0):.3f}",
        "transcription_time": f"{float(transcription_time or 0.0):.3f}",
        "status": str(status or ""),
        "word_count": str(int(word_count or 0)),
        "program_version": program_version_label(),
        "country": region_country(),
        "platform_system": platform.system(),
        "platform_release": platform.release(),
        "platform_version": platform.version(),
        "platform_machine": platform.machine(),
        "platform_processor": platform.processor(),
        "cpu_count": str(ps.cpu_count() or 0) if ps is not None else "0",
        "mem_total": (
            memory_class(int(ps.virtual_memory().total)) if ps is not None else "0"
        ),
    }
    if _valid_install_id(install_id):
        payload["install_id"] = install_id
    try:
        from core.failure_clue import BASE_FIELDS, _fingerprint, log_memory_bucket, sanitise_clue

        if status in {"error", "finished", "done", "cancelled"}:
            # A worker event can never overwrite any of the existing usage facts.
            closed = sanitise_clue(failure_clue, status=status)
            if status == "error":
                closed["peak_mem_mb"] = str(log_memory_bucket(closed.get("peak_mem_mb")))
                closed.setdefault("run_id", uuid.uuid4().hex[:16])
                closed.setdefault("fingerprint", _fingerprint(closed, [closed["top_frame"]] if "top_frame" in closed else []))
            payload.update({k: v for k, v in closed.items() if k not in BASE_FIELDS})
        return sanitise_clue(payload, status=status)
    except Exception:  # noqa: BLE001 - fail closed without affecting transcription
        logger.debug("Failure clue unavailable", exc_info=True)
        return {k: v for k, v in payload.items() if k == "status"}


#: At most this many failed-download rows per hour, each kind and class once.
_DOWNLOAD_ROWS_PER_HOUR = 3
_DOWNLOAD_ROWS: list[tuple[float, str, str]] = []


def post_download_failure(config: dict[str, Any], status: str, error_class: str) -> bool:
    """Send one ``model_download_error`` / ``video_download_error`` row; True when a POST was started.

    The row holds the kind, a registered error class, the app version and the
    operating system name: no install id, link, site, title, folder or message.
    Same gate as every other row (:func:`post_stats_async`).
    """
    try:
        from core.failure_clue import sanitise_clue

        now = time.monotonic()
        payload = sanitise_clue({
            _FORM_FLAG: "1", "status": status, "program_version": program_version_label(),
            "platform_system": platform.system(), "download_error": error_class,
        }, status=status)
        with _ERROR_LOCK:
            _DOWNLOAD_ROWS[:] = [row for row in _DOWNLOAD_ROWS if now - row[0] < 3600]
            if len(_DOWNLOAD_ROWS) >= _DOWNLOAD_ROWS_PER_HOUR or any(
                    row[1:] == (status, error_class) for row in _DOWNLOAD_ROWS):
                return False
            if not post_stats_async(config, payload):
                return False
            _DOWNLOAD_ROWS.append((now, status, error_class))
        return True
    except Exception:  # noqa: BLE001 - statistics never break a download
        logger.debug("Download failure row unavailable", exc_info=True)
        return False


def wait_for_posts(timeout: float) -> None:
    """Give the POST threads already started at most ``timeout`` seconds in all (an app exit ends them)."""
    deadline = time.monotonic() + timeout
    for thread in threading.enumerate():
        if thread.name == "stats-post" and thread is not threading.current_thread():
            thread.join(max(0.0, deadline - time.monotonic()))


def _post(url: str, payload: dict[str, str], timeout: float) -> None:
    """Blocking POST of a form-encoded payload; swallows every error."""
    try:
        data = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": "WhisperTranscriberSuite",
            },
        )
        with urlopen_https_only(req, timeout=timeout) as resp:
            resp.read(1)  # drain a byte; we don't care about the body
        logger.debug("usage stats posted to %s", url)
    except (urllib.error.URLError, OSError, ValueError) as e:
        # Offline / timeout / HTTP error / bad URL — stats are best-effort.
        logger.debug("usage stats post failed (ignored): %s", e)
    except Exception as e:  # noqa: BLE001 — never let stats crash anything
        logger.debug("usage stats post error (ignored): %s", e)


def post_stats_async(
    config: dict[str, Any],
    payload: dict[str, str],
    *,
    timeout: float = 5.0,
) -> bool:
    """Fire-and-forget the stats POST on a daemon thread while stats are on.

    Returns ``True`` when a POST thread was started, ``False`` when it was
    skipped (``telemetry_opt_in`` off, Work offline on, no ``stats_url``, or
    a bad payload). This is the gate: it reads ``telemetry_opt_in`` itself,
    so no caller can send while the user has switched stats off.

    Never raises and never blocks the caller.
    """
    try:
        with _CONSENT_LOCK:
            generation, erased = _CONSENT_GENERATION, _ERASURE_DONE
        if not automatic_stats_allowed(config):
            return False
        from core import offline
        if offline.is_offline():
            logger.debug("stats post skipped: offline mode is on")
            if str(config.get("stats_url") or "").strip():
                offline.skipped("usage statistics")
            return False
        from core.config import config_path, effective_stats_url
        consent_path = Path(config_path())
        url = str(effective_stats_url(config) or "").strip()
        if not url:
            return False
        # A local override may use HTTP, but not a non-web scheme.
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            logger.debug("stats post skipped: non-http(s) stats_url scheme")
            return False
        if not isinstance(payload, dict) or not payload:
            return False
        payload = dict(payload)  # Capture provenance before the caller can mutate it.

        def identity_matches() -> bool:
            return ("install_id" not in payload
                    or (_valid_install_id(payload["install_id"])
                        and payload["install_id"] == config.get("install_id")))

        def send() -> None:
            try:
                from core.failure_clue import sanitise_clue

                # A quick re-enable must not race older erasure. Only the
                # daemon waits; sends from before opt-out become obsolete.
                if (not erased.wait(5.0) or not _saved_consent_allows(consent_path)
                        or not _saved_identity_matches(consent_path, payload.get("install_id"))):
                    return
                # Model validation may inspect the filesystem. Keep it off
                # the caller and outside both local-state locks.
                if "model" in payload:
                    payload["model"] = public_model_name(payload["model"])
                with _ERROR_LOCK:
                    if (generation != _CONSENT_GENERATION
                            or not automatic_stats_allowed(config)
                            or not identity_matches()
                            or offline.is_offline()):
                        return
                    closed = sanitise_clue(payload, status=payload.get("status"))
                    if not closed:
                        return
                    if closed.get("status") == "error":
                        closed = limit_error_row(closed, payload.get("install_id", ""))
                        if closed is None:
                            return
                # Never hold either state lock during the HTTP timeout. Recheck
                # after reservation; requests already in flight may finish.
                if (not _saved_consent_allows(consent_path)
                        or not _saved_identity_matches(consent_path, payload.get("install_id"))):
                    return
                with _CONSENT_LOCK:
                    admitted = (generation == _CONSENT_GENERATION
                                and automatic_stats_allowed(config)
                                and identity_matches()
                                and not offline.is_offline())
                if admitted:
                    _post(url, closed, float(timeout))
            except Exception:  # noqa: BLE001
                logger.debug("Automatic stats unavailable", exc_info=True)

        t = threading.Thread(
            target=send, args=(),
            daemon=True, name="stats-post",
        )
        t.start()
        return True
    except Exception as e:  # noqa: BLE001
        logger.debug("post_stats_async skipped (ignored): %s", e)
        return False
