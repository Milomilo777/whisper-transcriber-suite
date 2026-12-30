"""Engine picker registry + cheap availability probes.

Single source of truth shared by the Transcribe-tab engine picker and the
Advanced dialog's backend combobox, so the two never drift. Also resolves the
*effective default* engine: cloud STT only when the user has configured their
own service-account JSON, otherwise fully offline on faster-whisper. No build
ships a credential any more — see :func:`default_engine` and ``SECURITY.md``.

Pure: no Tkinter, no network. The import-based runtime probes are cheap when a
dependency is missing (ImportError fires immediately) but can be slow when a
heavy native lib IS installed, so GUI callers should compute cloud-engine
statuses lazily (on selection / dialog open) rather than eagerly at every
startup — see the ``deep`` flag on :func:`engine_status`.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .. import distribution
from .._gc_import_guard import gc_disabled_import
from . import mlx_whisper_be as _mlx

# (friendly label, transcribe_backend value) — also the display order. Offline
# engines stay first; the two cloud options spell out their auth model so a
# non-technical user can tell them apart (a pasted key vs a downloaded file).
# Local engines first; the two optional cloud engines (they upload audio and
# almost nobody uses them) sit at the bottom of both pickers.
_APPLE_SILICON_CHOICE = (
    "Apple silicon (MLX) — offline, fast on M-series Macs",
    "mlx_whisper",
)


def engine_choices(apple_silicon: bool) -> list[tuple[str, str]]:
    """The picker entries; the MLX engine is listed only on an Apple-silicon Mac."""
    if distribution.is_store_build():
        return [entry for entry in _BASE_CHOICES if entry[1] == "faster_whisper"]
    choices = list(_BASE_CHOICES)
    if apple_silicon:
        choices.insert(1, _APPLE_SILICON_CHOICE)
    return choices


_BASE_CHOICES: list[tuple[str, str]] = [
    ("Faster-Whisper — offline, default", "faster_whisper"),
    ("whisper.cpp — offline, low-end CPUs", "whisper_cpp"),
    ("Kirinki · Feanor Labs", "kirinki"),
    ("TinyASR · Telegram", "tinyasr"),
    (
        "NVIDIA Parakeet TDT v3 — local, multilingual (transformers)",
        "nvidia_asr",
    ),
    ("ElevenLabs Scribe", "scribe"),
    ("Gemini cloud — simple API key", "cloud_stt"),
    (
        "Google Cloud Speech-to-Text — service account (60 min/mo free)",
        "google_cloud_stt",
    ),
]
ENGINE_CHOICES: list[tuple[str, str]] = engine_choices(_mlx.is_apple_silicon())
LABEL_TO_VALUE: dict[str, str] = {label: value for label, value in ENGINE_CHOICES}
VALUE_TO_LABEL: dict[str, str] = {value: label for label, value in ENGINE_CHOICES}
KNOWN_ENGINES: frozenset[str] = frozenset(value for _label, value in ENGINE_CHOICES)

# Where get_backend() lands when a stored value is unknown/empty.
FALLBACK_ENGINE = "faster_whisper"


def normalise_engine(value: Any) -> str:
    """Map any stored/raw backend value to a known engine, else the fallback."""
    name = str(value or "").strip().lower()
    return name if name in KNOWN_ENGINES else FALLBACK_ENGINE


def uses_whisper_catalog(value: Any) -> bool:
    """Only these loaders need a model from the desktop Whisper picker."""
    return normalise_engine(value) in ("faster_whisper", "mlx_whisper")


# --------------------------------------------------------------- credentials


def bundled_gcloud_key_path() -> str:
    """Path to a build-bundled Google Cloud key, or ``""`` — no google libs."""
    try:
        from .google_cloud_stt import bundled_credentials_path

        return bundled_credentials_path()
    except Exception:  # noqa: BLE001
        return ""


def gcloud_key_path(cfg: Mapping[str, Any]) -> str:
    """The credentials path Google Cloud STT would actually use.

    The user-selected JSON if it is set and present on disk, else the
    build-bundled key, else ``""``. Pure filesystem checks — no google libs.
    """
    explicit = str(cfg.get("gcloud_stt_credentials_json") or "").strip()
    if explicit and os.path.isfile(explicit):
        return explicit
    return bundled_gcloud_key_path()


def has_gcloud_key(cfg: Mapping[str, Any]) -> bool:
    """True iff Google Cloud STT has a usable service-account key available."""
    return bool(gcloud_key_path(cfg))


def default_engine(cfg: Mapping[str, Any] | None = None) -> str:
    """The engine to use when the user has not chosen one.

    Cloud STT is the default ONLY when the user has configured their own
    service-account JSON. A key merely sitting next to the app is explicitly
    NOT enough: builds used to bundle a maintainer-owned key, and honouring it
    here meant a fresh install silently transcribed through one shared cloud
    account nobody opted into. That bundling is removed and revoked (see
    ``SECURITY.md``); this function stays deliberately blind to it so
    re-introducing a key file can never flip anyone's default again.

    Everything else stays offline on faster-whisper.
    """
    if distribution.is_store_build():
        return FALLBACK_ENGINE
    explicit = str((cfg or {}).get("gcloud_stt_credentials_json") or "").strip()
    if explicit and os.path.isfile(explicit):
        return "google_cloud_stt"
    if cfg is not None and _mlx.auto_selected(cfg):
        # An M-series Mac with the Apple-silicon engine usable (core.config applies the
        # same rule to a loaded config); everywhere else this stays faster-whisper.
        return "mlx_whisper"
    return FALLBACK_ENGINE


# --------------------------------------------------------------- availability


@dataclass(frozen=True)
class EngineStatus:
    """Whether one engine can transcribe right now.

    ``ready``   — usable immediately with the current config/install.
    ``detail``  — short human note: the blocking reason when not ready, or an
                  informational hint (e.g. a pending download) when ready.
    ``blocked`` — when not ready, True iff the engine stays unusable until
                  the USER does something (paste an API key, install a
                  package with no on-demand installer). False means the gap
                  resolves automatically on first use (model download,
                  on-demand pip install), so it is a setup wait, not a dead
                  end. The pickers mark only blocked engines as unavailable;
                  both classes still show their reason inline.
    """

    value: str
    ready: bool
    detail: str = ""
    blocked: bool = False


def _faster_whisper_model_present(cfg: Mapping[str, Any]) -> bool:
    """Check the worker's model folder without importing the heavy backend.

    Present means ``model.bin`` is there, not only the folder (a killed
    download leaves the folder without it).
    """
    try:
        from core.hub import default_hub_folder, model_folder_for, model_weights_present

        mp = str(cfg.get("model_path") or "").strip()
        if mp:
            # Runtime configuration already resolves unavailable drives.
            # A second copy in the hub cannot satisfy an explicit override.
            return model_weights_present(mp)
        model_info = cfg.get("model") or {}
        name = ""
        if isinstance(model_info, dict):
            name = str(model_info.get("name") or "").strip()
        if not name:
            name = str(cfg.get("whisper_model") or "").strip()
        if not name:
            name = "faster-whisper-large-v3"
        hub = str(cfg.get("hub_folder") or "").strip() or str(default_hub_folder())
        return model_weights_present(model_folder_for(hub, name))
    except Exception:  # noqa: BLE001
        return False


def _faster_whisper_status(cfg: Mapping[str, Any]) -> EngineStatus:
    """Cheap status: model presence only — no heavy import (startup-safe)."""
    present = _faster_whisper_model_present(cfg)
    if present:
        return EngineStatus("faster_whisper", True, "")
    size = ""
    try:
        from core.model_manager import DEFAULT_MODEL_SLUG, approx_download_size_text

        slug = str(cfg.get("whisper_model") or DEFAULT_MODEL_SLUG)
        size = approx_download_size_text(dict(cfg), slug)
    except Exception:  # noqa: BLE001 -- a size hint must never break the probe
        size = ""
    detail = f"model downloads on first run ({size})" if size else "model downloads on first run"
    return EngineStatus("faster_whisper", True, detail)


def _faster_whisper_status_deep(cfg: Mapping[str, Any]) -> EngineStatus:
    """Honest readiness: the model must already be on disk AND the
    ``faster_whisper`` package must import cleanly.

    Unlike the cheap probe (which always reports ``ready=True`` because the
    model can download on first run), the deep probe is meant to answer
    "can I transcribe right now, with no extra wait/setup" — so a
    not-yet-downloaded model is reported as NOT ready.
    """
    try:
        import faster_whisper  # noqa: F401
    except Exception as e:  # noqa: BLE001
        return EngineStatus(
            "faster_whisper",
            False,
            f"faster-whisper not installed ({e})",
            blocked=True,
        )
    if not _faster_whisper_model_present(cfg):
        return EngineStatus("faster_whisper", False, "Model not downloaded yet")
    return EngineStatus("faster_whisper", True, "")


def _mlx_status_light(cfg: Mapping[str, Any]) -> EngineStatus:
    """Cheap status: the package is on disk and the model has an MLX twin (no import)."""
    if not _mlx.is_apple_silicon():
        return EngineStatus("mlx_whisper", False, _mlx.availability_reason(), blocked=True)
    if not _mlx.package_installed():
        return EngineStatus("mlx_whisper", False, "mlx-whisper Python package not installed",
                            blocked=True)
    if not _mlx.supports_model(cfg):
        return EngineStatus("mlx_whisper", False,
                            "this Whisper model has no Apple-silicon version", blocked=True)
    if _mlx.model_present(cfg):
        return EngineStatus("mlx_whisper", True, "")
    size = ""
    try:
        from core.model_manager import _fmt_bytes

        size = f" (about {_fmt_bytes(_mlx.approx_bytes_for(cfg))})"
    except Exception:  # noqa: BLE001 -- a size hint must never break the probe
        size = ""
    return EngineStatus("mlx_whisper", True, f"model downloads on first run{size}")


def _mlx_status_deep(cfg: Mapping[str, Any]) -> EngineStatus:
    """Honest readiness: the package must actually import."""
    st = _mlx_status_light(cfg)
    if st.blocked:
        return st
    if not _mlx.package_importable():
        return EngineStatus("mlx_whisper", False, "mlx-whisper could not be loaded",
                            blocked=True)
    return st


def _whisper_cpp_status(cfg: Mapping[str, Any], *, deep: bool = True) -> EngineStatus:
    try:
        from . import whisper_cpp

        if deep and whisper_cpp.processor_blocked():
            return EngineStatus("whisper_cpp", False, whisper_cpp.PROCESSOR_ERROR, blocked=True)
        if deep and not whisper_cpp.is_available():
            return EngineStatus(
                "whisper_cpp", False, whisper_cpp.availability_reason(), blocked=True
            )
        folder = str(cfg.get("hub_folder") or "") if "hub_folder" in cfg else None
        if not whisper_cpp.default_model_present(whisper_cpp.model_path_for_load(folder)):
            return EngineStatus("whisper_cpp", False, "Model not downloaded yet", blocked=True)
        return EngineStatus("whisper_cpp", True, "")
    except Exception as e:  # noqa: BLE001
        return EngineStatus("whisper_cpp", False, str(e) or "unavailable", blocked=True)


def _scribe_status(cfg: Mapping[str, Any]) -> EngineStatus:
    from app.i18n import _
    if str(cfg.get("scribe_api_key") or "").strip():
        return EngineStatus("scribe", True, "")
    return EngineStatus("scribe", False, _("Enter your ElevenLabs API key in Advanced settings."), blocked=True)


def _cloud_stt_status(cfg: Mapping[str, Any]) -> EngineStatus:
    if str(cfg.get("cloud_stt_api_key") or "").strip():
        return EngineStatus("cloud_stt", True, "")
    return EngineStatus(
        "cloud_stt",
        False,
        "paste a Gemini API key in Advanced settings",
        blocked=True,
    )


def _import_transformers() -> None:
    """Isolated so tests can monkeypatch the real-import step directly
    instead of fighting sys.modules / import machinery.

    ``transformers``/``torch`` is a heavy C-extension package -- see
    core/_gc_import_guard.py for why the import runs under a shared,
    process-wide GC-disable guard.
    """
    with gc_disabled_import():
        import transformers  # type: ignore  # noqa: F401


def _nvidia_asr_missing_status() -> EngineStatus:
    """transformers is absent: installable on first use, except in a frozen
    build (the macOS .app) that has no pip."""
    from .. import optional_deps

    if not optional_deps.can_install():
        return EngineStatus(
            "nvidia_asr", False, optional_deps.FROZEN_INSTALL_MESSAGE, blocked=True,
        )
    return EngineStatus(
        "nvidia_asr",
        False,
        "transformers + torch install on first use",
    )


def _nvidia_asr_light_status() -> EngineStatus:
    """Cheap check for the always-on status line: the package is on disk (no import)."""
    import importlib.util

    try:
        have = importlib.util.find_spec("transformers") is not None
    except Exception:  # noqa: BLE001 -- find_spec can raise on broken installs
        have = False
    return EngineStatus("nvidia_asr", True, "") if have else _nvidia_asr_missing_status()


def _nvidia_asr_status(cfg: Mapping[str, Any]) -> EngineStatus:
    # Local transformers backend: ready once the transformers package is
    # importable (it pulls torch). Both install on first use, so a fresh
    # checkout reports "installs on first use" rather than a hard failure.
    # The model itself downloads on first run (like faster-whisper).
    #
    # find_spec only proves the package's files are ON DISK — it does NOT
    # catch a tokenizers/transformers version clash (find_spec succeeds,
    # then "import transformers" itself raises from transformers' own
    # internal dependency_versions_check). So once find_spec says present,
    # actually try the import too — same honest-probe pattern as
    # _faster_whisper_status_deep, and it is what lets this clash show up
    # in the status line BEFORE the user starts a transcription.
    import importlib.util

    try:
        have = importlib.util.find_spec("transformers") is not None
    except Exception:  # noqa: BLE001 — find_spec can raise on broken installs
        have = False
    if not have:
        return _nvidia_asr_missing_status()
    try:
        _import_transformers()
    except Exception as e:  # noqa: BLE001
        from .nvidia_asr import friendly_load_error

        # find_spec said the package is present, so the on-demand installer
        # short-circuits and would skip it — a broken install needs the user
        # (or a repair reinstall), not just a retry.
        return EngineStatus(
            "nvidia_asr", False, friendly_load_error(e), blocked=True
        )
    return EngineStatus("nvidia_asr", True, "")


def _google_cloud_stt_status(cfg: Mapping[str, Any]) -> EngineStatus:
    return google_cloud_runtime_status(has_gcloud_key(cfg))


def google_cloud_runtime_status(have_key: bool) -> EngineStatus:
    """Check the client import using only the parent's credential-presence result."""
    if not have_key:
        return EngineStatus(
            "google_cloud_stt",
            False,
            "add a service-account JSON in Advanced settings",
            blocked=True,
        )

    from .. import optional_deps

    try:
        from . import google_cloud_stt as gcs

        runtime = gcs.runtime_available()
    except Exception:  # noqa: BLE001
        runtime = False
    if not runtime:
        if not optional_deps.can_install():
            return EngineStatus(
                "google_cloud_stt", False, optional_deps.FROZEN_INSTALL_MESSAGE, blocked=True,
            )
        return EngineStatus(
            "google_cloud_stt",
            False,
            "Google Cloud client not installed (installs on first use)",
        )
    return EngineStatus("google_cloud_stt", True, "")


def _kirinki_status(cfg: Mapping[str, Any]) -> EngineStatus:
    from .kirinki_be import Kirinki

    try:
        Kirinki().load()
    except (OSError, RuntimeError) as e:
        from app.offline_text import shown_error
        return EngineStatus("kirinki", False, shown_error(e), blocked=True)
    return EngineStatus("kirinki", True, "")


def _tinyasr_status(cfg: Mapping[str, Any]) -> EngineStatus:
    from ..language_models import tiny_row
    from .tinyasr import TinyASR

    try:
        TinyASR(tiny_row(cfg).language).load()
    except (OSError, RuntimeError) as e:
        from app.offline_text import shown_error
        return EngineStatus("tinyasr", False, shown_error(e), blocked=True)
    return EngineStatus("tinyasr", True, "")


_PROBES: dict[str, Callable[[Mapping[str, Any]], EngineStatus]] = {
    "kirinki": _kirinki_status,
    "tinyasr": _tinyasr_status,
    "faster_whisper": _faster_whisper_status_deep,
    "mlx_whisper": _mlx_status_deep,
    "whisper_cpp": _whisper_cpp_status,
    "scribe": _scribe_status,
    "cloud_stt": _cloud_stt_status,
    "google_cloud_stt": _google_cloud_stt_status,
    "nvidia_asr": _nvidia_asr_status,
}


def engine_status(value: Any, cfg: Mapping[str, Any], *, deep: bool = True) -> EngineStatus:
    """Readiness of one engine.

    ``deep=True`` runs the honest import-based probes (used by the Advanced
    dialog + tests). ``deep=False`` is the cheap path for the always-on
    Transcribe-tab status line: it does NO heavy import at startup — cloud
    readiness keys off the credential, whisper.cpp and Faster-Whisper
    check their model files.
    """
    engine = normalise_engine(value)
    if not deep:
        if engine in ("tinyasr", "kirinki"):
            from app.i18n import _
            return EngineStatus(engine, False, _("Checking model…"))
        if engine == "google_cloud_stt":
            if has_gcloud_key(cfg):
                return EngineStatus(engine, True, "")
            return EngineStatus(
                engine,
                False,
                "add a service-account JSON in Advanced settings",
                blocked=True,
            )
        if engine == "scribe":
            return _scribe_status(cfg)
        if engine == "cloud_stt":
            return _cloud_stt_status(cfg)
        if engine == "faster_whisper":
            return _faster_whisper_status(cfg)
        if engine == "whisper_cpp":
            return _whisper_cpp_status(cfg, deep=False)
        if engine == "nvidia_asr":
            return _nvidia_asr_light_status()
        if engine == "mlx_whisper":
            return _mlx_status_light(cfg)
        return EngineStatus(engine, True, "")
    probe = _PROBES.get(engine)
    return probe(cfg) if probe else EngineStatus(engine, True, "")


def engine_statuses(cfg: Mapping[str, Any]) -> dict[str, EngineStatus]:
    """Deep status of every engine, keyed by backend value (for tests/audits)."""
    return {value: _PROBES[value](cfg) for _label, value in ENGINE_CHOICES}


def isolated_engine_status(
    value: str, cfg: Mapping[str, Any], *, current: Callable[[], bool] | None = None,
) -> EngineStatus:
    """Check native readiness in a disposable process so Tk never shares its import lock."""
    from ..hardware_probe import query

    engine = normalise_engine(value)
    if engine == "scribe":
        return _scribe_status(cfg)
    if engine == "cloud_stt":
        # This engine only checks that a key was entered. Keep it in memory.
        return _cloud_stt_status(cfg)
    model = cfg.get("model")
    probe_cfg: dict[str, Any] = {
        key: str(cfg.get(key) or "")
        for key in ("model_path", "whisper_model", "hub_folder", "tinyasr_language")
    }
    if isinstance(model, dict):
        probe_cfg["model"] = {"name": str(model.get("name") or "")}
    request = {"engine": engine, "config": probe_cfg}
    if engine == "google_cloud_stt":
        request["google_cloud_credentials_present"] = has_gcloud_key(cfg)
    result = query("engine", request=request, current=current)
    return EngineStatus(**result)


# ------------------------------------------------------- picker presentation
#
# Shared by the Transcribe tab's Engine dropdown and the Advanced dialog's
# Engine combobox so the two render readiness identically and can never drift
# (the same reason ENGINE_CHOICES lives here). A ``ttk.Combobox`` cannot grey
# out one entry while leaving the others live, so an entry that cannot run
# until the user acts is marked in its label text instead, and every caller
# maps the (possibly marked) label back to the engine value through
# :func:`engine_value_for_label`.

#: Suffix a picker entry gets while that engine is blocked. Chosen over a
#: leading marker so labels still alphabetise/read naturally. No word beside the
#: sign: engine names are the same in every language, and the status line says why.
UNAVAILABLE_MARK = "  ⚠"


@dataclass(frozen=True)
class EngineOption:
    """One engine as the pickers need it: stable label + live readiness."""

    value: str
    label: str
    ready: bool
    blocked: bool
    reason: str

    @property
    def display_label(self) -> str:
        """The combobox label — plain, or marked while blocked."""
        return f"{self.label}{UNAVAILABLE_MARK}" if self.blocked else self.label


def engine_options(
    cfg: Mapping[str, Any],
    *,
    deep: bool = False,
    statuses: Mapping[str, EngineStatus] | None = None,
) -> list[EngineOption]:
    """Every engine + readiness, in ENGINE_CHOICES display order.

    ``deep=False`` (the default) runs only the cheap probes, so it is safe
    to call on the Tk main thread. ``statuses`` lets a caller overlay
    already-computed results (e.g. cached deep probes) instead of paying for
    them again.
    """
    override = statuses or {}
    options: list[EngineOption] = []
    for label, value in ENGINE_CHOICES:
        st = override.get(value) or engine_status(value, cfg, deep=deep)
        options.append(
            EngineOption(
                value=value,
                label=label,
                ready=st.ready,
                blocked=st.blocked,
                reason="" if st.ready else (st.detail or "unavailable"),
            )
        )
    return options


def engine_value_for_label(label: Any) -> str | None:
    """Map a picker label — plain OR :data:`UNAVAILABLE_MARK`-suffixed — to
    its engine value.

    Returns ``None`` for anything unknown so callers can fall back
    explicitly (e.g. to ``FALLBACK_ENGINE``) instead of silently guessing.
    """
    text = str(label or "").strip()
    text = text.removesuffix(UNAVAILABLE_MARK).rstrip()
    return LABEL_TO_VALUE.get(text)


def format_engine_status(
    st: EngineStatus, *, action_hint: str = "(set up in Advanced settings…)"
) -> str:
    """One-line human status text for an :class:`EngineStatus`.

    Shared by the Transcribe tab's status label and the Advanced dialog's
    warning row so the two surfaces word the same state the same way. Only
    a *blocked* engine gets the "go set it up" pointer; an engine that
    resolves itself on first use (model download, on-demand install) says
    what is pending without sending the user on a chase.
    """
    if st.ready:
        return "✓ Ready" + (f" — {st.detail}" if st.detail else "")
    if st.blocked:
        hint = f"  {action_hint}" if action_hint else ""
        return f"⚠ {st.detail or 'unavailable'}{hint}"
    return f"⚠ {st.detail or 'not ready yet'}"


def engine_status_summary(
    cfg: Mapping[str, Any],
    *,
    deep: bool = False,
    statuses: Mapping[str, EngineStatus] | None = None,
) -> str:
    """Multi-line hover text: what each engine's readiness is right now."""
    lines = ["Engine readiness on this machine:"]
    for opt in engine_options(cfg, deep=deep, statuses=statuses):
        if opt.ready:
            lines.append(f"• {opt.label}: ready")
        else:
            lines.append(f"• {opt.label}: {opt.reason}")
    return "\n".join(lines)
