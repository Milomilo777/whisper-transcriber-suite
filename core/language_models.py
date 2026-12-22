"""Models trained for one spoken language, suggested on the Transcribe tab (ADR 0015).

Each row is a model that, by a published comparison, beats
stock Whisper (or the earlier best open model) for that language, has a permissive (or
OpenMDW) licence, needs no Hugging Face login, and loads as published: CTranslate2 files at
the repo root for the ``faster_whisper`` engine, or a transformers model for the local
``nvidia_asr`` engine. The figures in ``claim`` come from the cited evaluation.

Choosing a row never happens on its own: the Transcribe tab offers it, and "Use it" calls
:func:`apply_language_model`, which also remembers the engine and model it replaced so
:func:`restore_previous` can switch back.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

ENGINE_WHISPER = "faster_whisper"
ENGINE_TRANSFORMERS = "nvidia_asr"

#: Config key holding the engine/model in use before "Use it" switched to a language model.
PREVIOUS_KEY = "language_model_previous"


@dataclass(frozen=True)
class LanguageModel:
    language: str  # Whisper language code
    name: str      # short display name
    engine: str    # ENGINE_WHISPER (``model`` = registry slug) or ENGINE_TRANSFORMERS (``model`` = HF repo id)
    model: str
    size_gb: float
    licence: str
    claim: str
    source: str    # where the claim is published
    hf_repo: str = ""  # new CT2 rows also supply their own registry entry
    notices: tuple[str, ...] = ()
    #: faster-whisper options this model needs, from its own card; no other model gets them.
    decode: tuple[tuple[str, Any], ...] = ()


# One primary per language for the existing web/LAN and quick-start policies.
LANGUAGE_MODELS: dict[str, LanguageModel] = {
    "fa": LanguageModel(
        language="fa",
        name="Nemotron ASR Persian",
        engine=ENGINE_TRANSFORMERS,
        model="mehdi-hf/nemotron-asr-streaming-farsi",
        size_gb=2.5,
        licence="OpenMDW-1.1",
        claim=("8.8% word errors on FLEURS Persian against 24.2% for NVIDIA's earlier Persian model, "
               "and 26.0% against 54.4% on conversational speech (films, YouTube)"),
        source="https://huggingface.co/mehdi-hf/nemotron-asr-streaming-farsi",
    ),
    "zh": LanguageModel(
        language="zh",
        name="Belle Whisper Large v3 Turbo Chinese",
        engine=ENGINE_WHISPER,
        model="belle-large-v3-turbo-zh",
        size_gb=1.62,
        licence="Apache-2.0",
        claim="3.1% character errors on AISHELL-1 against 8.1% for Whisper Large v3",
        source="https://huggingface.co/BELLE-2/Belle-whisper-large-v3-turbo-zh",
    ),
    "ja": LanguageModel(
        language="ja",
        name="Kotoba-Whisper v2.0",
        engine=ENGINE_WHISPER,
        model="kotoba-whisper-v2.0",
        size_gb=1.52,
        licence="MIT",
        claim=("11.6% character errors on ReazonSpeech against 14.9% for Whisper Large v3, "
               "about 6x faster"),
        source="https://huggingface.co/kotoba-tech/kotoba-whisper-v2.0",
        # From the card of the CT2 files. On long recordings the library's defaults (30 s windows, the
        # previous text as prompt) made this distilled model skip most of the speech in published tests.
        decode=(("chunk_length", 15), ("condition_on_previous_text", False)),
    ),
    "de": LanguageModel(
        language="de",
        name="Whisper Large v3 Turbo German (primeline)",
        engine=ENGINE_WHISPER,
        model="primeline-large-v3-turbo-de",
        size_gb=1.62,
        licence="Apache-2.0",
        claim="2.6% word errors over its German test sets against 3.3% for Whisper Large v3",
        source="https://huggingface.co/primeline/whisper-large-v3-turbo-german",
    ),
    "th": LanguageModel(
        language="th",
        name="Thonburian Whisper Large v3 Thai",
        engine=ENGINE_WHISPER,
        model="thonburian-large-v3-th",
        size_gb=3.09,
        licence="MIT",
        claim="13.9% word errors on FLEURS Thai against 24.1% for Whisper Large v3",
        source="https://huggingface.co/nectec/Pathumma-whisper-th-large-v3",
    ),
    "sv": LanguageModel(
        language="sv",
        name="KB-Whisper Large (National Library of Sweden)",
        engine=ENGINE_WHISPER,
        model="kb-whisper-large-sv",
        size_gb=3.09,
        licence="Apache-2.0",
        claim=("4.1% word errors on Common Voice Swedish against 9.5% for Whisper Large v3 "
               "(FLEURS: 5.4% against 7.8%)"),
        source="https://huggingface.co/KBLab/kb-whisper-large",
    ),
    "he": LanguageModel(
        language="he",
        name="ivrit.ai Whisper Large v3 Turbo Hebrew",
        engine=ENGINE_WHISPER,
        model="ivrit-large-v3-turbo-he",
        size_gb=1.62,
        licence="Apache-2.0",
        claim="18.1% word errors on FLEURS Hebrew against 26.2% for Whisper Large v3 (ivrit.ai's leaderboard)",
        source="https://huggingface.co/spaces/ivrit-ai/hebrew-transcription-leaderboard",
    ),
}


# Add a slug only after measuring the pinned conversion and reviewing the results
# (docs/evaluations/language-models). Approval enables a desktop choice only.
APPROVED_LANGUAGE_MODEL_SLUGS: frozenset[str] = frozenset()
CT2_RUNTIME_FILES = frozenset({"model.bin", "config.json", "preprocessor_config.json",
                               "tokenizer.json", "vocabulary.json"})

CANDIDATES = (
    LanguageModel(
        language="da", name="Edda v0.2", engine=ENGINE_WHISPER, model="edda-v0.2-turbo-da",
        hf_repo="ChristianESP16/edda-v0.2-ct2", size_gb=1.62, licence="Apache-2.0",
        claim="RyeAI · FLEURS da · WER\nEdda v0.2 6.99% / Whisper Large v3 12.36%",
        source="https://huggingface.co/spaces/RyeAI/danish-asr-leaderboard",
    ),
    LanguageModel(
        language="sk", name="KInIT Whisper Large v3", engine=ENGINE_WHISPER, model="kinit-large-v3-sk",
        hf_repo="marianslugcut/whisper-large-v3-sk-ct2", size_gb=3.09, licence="Apache-2.0",
        claim="KInIT · Common Voice 24 sk · WER\nKInIT 7.68% / Whisper Large v3 19.70%",
        source="https://huggingface.co/kinit/whisper-large-v3-sk",
    ),
    LanguageModel(
        language="lt", name="BuzzASR", engine=ENGINE_WHISPER, model="buzzasr-large-v3-lt",
        hf_repo="LukeJacob2023/buzzasr-lithuanian-ct2", size_gb=3.09, licence="MIT",
        claim="BuzzASR · FLEURS lt · CER\nBuzzASR 4.81% / Whisper Large v3 6.24%",
        source="https://huggingface.co/BuzzASR/lithuanian",
    ),
    LanguageModel(
        language="th", name="Typhoon Whisper Turbo", engine=ENGINE_WHISPER, model="typhoon-whisper-turbo-th",
        hf_repo="sub247/typhoon-whisper-turbo-ct2", size_gb=1.62, licence="MIT",
        claim="Lomasub · thai_asr_corrected · TVSpeech · CER\nTyphoon Turbo 4.65% / Whisper Large v3 10.48%",
        source="https://huggingface.co/lomasub/lomasub-open",
        notices=("https://opentyphoon.ai/tac", "https://opentyphoon.ai/privacy"),
    ),
)


def candidate_entry(row: LanguageModel) -> dict[str, Any]:
    """One source for the desktop catalog and the benchmark's isolated model folder."""
    return {
        "label": f"{row.name} · {row.language.upper()} (~{row.size_gb:.1f} GB)",
        "name": f"faster-whisper-{row.model}",
        "hf_repo": row.hf_repo,
        "language": row.language,
        "approx_size_gb": row.size_gb,
        "info": "\n".join((f"{row.name} · {row.language.upper()} · {row.licence}",
                           f"https://huggingface.co/{row.hf_repo}", *row.notices)),
    }


def desktop_models() -> tuple[LanguageModel, ...]:
    """Existing models first, including the original Thai choice."""
    return (*LANGUAGE_MODELS.values(), *(r for r in CANDIDATES if r.model in APPROVED_LANGUAGE_MODEL_SLUGS))


#: Languages whose row is the quick start's "Best quality" pick (ADR 0015, amended 2026-10-26). Persian: a
#: 73-second phone call took 10.6 s on a CPU with this model against 383 s for Whisper Large v3, which lost most of
#: the speech (ADR 0016); and in the usage statistics no run used the model while it was only offered on the
#: Transcribe tab. Picking the language and "Best quality" in the quick start is the click that switches.
QUICK_START_BEST = frozenset({"fa"})
#: Below this much memory the quick start keeps Whisper (the transformers engine plus the model's weights).
QUICK_START_MIN_RAM_GB = 8.0
#: The local transformers engine's one-time install ("about 1 GB more", the Transcribe tab's "Use it" prompt).
TRANSFORMERS_ENGINE_GB = 1.0


def quick_start_best(language: str | None, ram_gb: float = 0.0) -> LanguageModel | None:
    """The language model the quick start's "Best quality" uses for ``language``, or None (Whisper). ``ram_gb`` 0
    means unknown: the model is kept, as for Whisper sizes (core.hardware.fit_model_to_ram)."""
    code = normalize(language)
    if code not in QUICK_START_BEST or (0 < ram_gb < QUICK_START_MIN_RAM_GB):
        return None
    row = LANGUAGE_MODELS.get(code)
    if row is not None and row.engine == ENGINE_TRANSFORMERS:
        from . import optional_deps
        if not optional_deps.can_install():
            from .backends.nvidia_asr import _deps_available
            if not _deps_available() or optional_deps.outdated(ENGINE_TRANSFORMERS):
                return None
    return row


_ALIASES = {"iw": "he", "jw": "jv"}  # legacy codes in the app's language list


def normalize(code: str | None) -> str:
    """The language subtag of a picker code: ``"zh-Hans,zh-CN"`` -> ``"zh"``, ``"pt-BR"`` ->
    ``"pt"``, ``"iw"`` -> ``"he"``; ``""`` for Auto / empty. (The transcriber has a fuller
    version; this one avoids importing it.)"""
    first = (code or "").strip().lower().replace("_", "-").split(",", 1)[0]
    language = first.split("-", 1)[0].strip()
    return _ALIASES.get(language, language)


def for_language(language: str | None) -> LanguageModel | None:
    """First desktop choice for a picker code, or None for Auto or an unlisted language."""
    code = normalize(language)
    return next((r for r in desktop_models() if r.language == code), None)


def active(cfg: dict[str, Any]) -> LanguageModel | None:
    """The row whose model the config runs now, or None when a general model is in use."""
    engine = str(cfg.get("transcribe_backend") or ENGINE_WHISPER).strip().lower()
    for row in desktop_models():
        if row.engine != engine:
            continue
        if engine == ENGINE_WHISPER and str(cfg.get("whisper_model") or "") == row.model:
            return row
        if engine == ENGINE_TRANSFORMERS and str(cfg.get("nvidia_asr_model_id") or "").strip().lower() == row.model.lower():
            return row
    return None


def _migrate_previous_path(cfg: dict[str, Any]) -> None:
    """Normalize 2.5.1 switch-back memory while the original hub is still known."""
    from pathlib import Path

    from .config import LoadedConfig
    from .hub import model_folder_for

    if not isinstance(cfg, LoadedConfig) or not cfg._config_baseline:
        return
    previous = cfg.get(PREVIOUS_KEY)
    if not isinstance(previous, dict) or previous != cfg._config_baseline.get(PREVIOUS_KEY):
        return
    path = previous.get("model_path")
    model = previous.get("model")
    hub = cfg._config_baseline.get("hub_folder")
    if not (isinstance(path, str) and path and isinstance(model, dict)
            and isinstance(hub, str) and hub.strip()):
        return
    # Lexical comparison only: drawing the hint must not probe the network.
    try:
        if Path(path) == model_folder_for(hub, model.get("name", "")):
            cfg[PREVIOUS_KEY] = {**previous, "model_path": ""}
    except ValueError:
        return


def suggestions(cfg: dict[str, Any], language: str | None) -> list[tuple[str, LanguageModel]]:
    """Keep the active trial's Switch back in its own slot, even for the same language."""
    current = active(cfg)
    if current is not None:
        # The desktop draws the hint at startup, before a hub change can
        # erase the distinction between a derived path and an override.
        _migrate_previous_path(cfg)
    code = normalize(language)
    choices = [r for r in desktop_models() if r.language == code]
    if not choices:
        return [("leave", current)] if current else []
    if len(choices) == 1 and choices[0] == current and current not in CANDIDATES:
        return []  # preserve the original single-model hint
    return [("leave" if row == current else "offer", row) for row in choices]


def suggestion(cfg: dict[str, Any], language: str | None) -> tuple[str, LanguageModel] | None:
    """The primary action on the Transcribe tab, if any."""
    return next(iter(suggestions(cfg, language)), None)


def apply_language_model(cfg: dict[str, Any], row: LanguageModel) -> dict[str, Any]:
    """Switch ``cfg`` (in place) to ``row``; returns ``cfg``.

    Remembers the engine and models in use before, unless a language model was already
    active (then the remembered general setup stays the one to go back to).
    """
    from .model_manager import DEFAULT_MODEL_SLUG

    if row in CANDIDATES and row.model not in APPROVED_LANGUAGE_MODEL_SLUGS:
        raise ValueError("This language model has not been approved")
    remembered = cfg.get(PREVIOUS_KEY)
    if active(cfg) is not None and isinstance(remembered, dict):
        # From one language model to another: go back to the general setup first, so the
        # first model's key on the other engine (a Persian nvidia_asr_model_id under a Chinese
        # Whisper model, or the reverse) does not linger; then keep the same memory.
        restore_previous(cfg)
        cfg[PREVIOUS_KEY] = remembered
    elif active(cfg) is None:
        from .config import _persistable_model_path

        cfg[PREVIOUS_KEY] = {
            "transcribe_backend": str(cfg.get("transcribe_backend") or ENGINE_WHISPER),
            "whisper_model": str(cfg.get("whisper_model") or DEFAULT_MODEL_SLUG),
            "model": cfg.get("model"),
            "model_path": _persistable_model_path(cfg),
            "nvidia_asr_model_id": str(cfg.get("nvidia_asr_model_id") or ""),
        }
    cfg["transcribe_backend"] = row.engine
    if row.engine == ENGINE_WHISPER:
        _set_whisper_model(cfg, row.model)
    else:
        cfg["nvidia_asr_model_id"] = row.model
    return cfg


def restore_previous(cfg: dict[str, Any]) -> dict[str, Any]:
    """Undo :func:`apply_language_model` (in place): back to the remembered engine and models,
    or to Whisper with the default model when nothing usable was remembered. Returns ``cfg``."""
    from .model_manager import DEFAULT_MODEL_SLUG

    prev = cfg.pop(PREVIOUS_KEY, None)
    prev = prev if isinstance(prev, dict) else {}
    engine = str(prev.get("transcribe_backend") or ENGINE_WHISPER)
    slug = str(prev.get("whisper_model") or DEFAULT_MODEL_SLUG)
    nvidia_id = str(prev.get("nvidia_asr_model_id") or "")
    remembered = {"transcribe_backend": engine, "whisper_model": slug, "nvidia_asr_model_id": nvidia_id}
    if active(remembered) is not None:
        # The remembered setup is itself a language model (hand-edited or an older build):
        # never go "back" to one; Whisper with the default model instead.
        engine, slug, nvidia_id, prev = ENGINE_WHISPER, DEFAULT_MODEL_SLUG, "", {}
    if any(r.engine == ENGINE_WHISPER and r.model == slug for r in desktop_models()):
        slug = DEFAULT_MODEL_SLUG  # the remembered Whisper model is a one-language one
    if any(r.engine == ENGINE_TRANSFORMERS and r.model.lower() == nvidia_id.lower() for r in desktop_models()):
        nvidia_id = ""
    cfg["transcribe_backend"] = engine
    _set_whisper_model(cfg, slug)
    # A dormant language-specific slug can be reset even when the remembered
    # engine was general. Its entry and weights belong to that slug together.
    if str(prev.get("whisper_model") or "") == slug:
        if prev.get("model"):
            cfg["model"] = prev["model"]
        if prev.get("model_path"):
            cfg["model_path"] = str(prev["model_path"])
    if nvidia_id:
        cfg["nvidia_asr_model_id"] = nvidia_id
    else:
        cfg.pop("nvidia_asr_model_id", None)  # the config default (Parakeet) applies again
    return cfg


def _set_whisper_model(cfg: dict[str, Any], slug: str) -> None:
    """The three keys the model picker writes for a registry slug (see ``App._on_model_selected``)."""
    from .model_manager import catalog_resolve_entry

    cfg["whisper_model"] = slug
    entry = catalog_resolve_entry(cfg, slug)
    if entry:
        cfg["model"] = entry
    cfg["model_path"] = ""


def whisper_model_folder(cfg: dict[str, Any] | None, row: LanguageModel) -> str:
    """The folder a Whisper-engine row's CTranslate2 files live in under the configured model
    folder (ADR 0018), or "" for a transformers row or an unknown slug."""
    if row.engine != ENGINE_WHISPER:
        return ""
    from .hub import default_hub_folder, model_folder_for
    from .model_manager import catalog_resolve_entry

    entry = catalog_resolve_entry(cfg, row.model)
    if not entry:
        return ""
    hub_folder = str((cfg or {}).get("hub_folder") or "").strip() or str(default_hub_folder())
    return str(model_folder_for(hub_folder, entry["name"]))


def installed_here(row: LanguageModel, cfg: dict[str, Any] | None = None) -> bool:
    """True when ``row`` can run on this computer without a download (web/LAN jobs, ADR 0016/0018).

    A Whisper-engine row: its ``model.bin`` is in its folder under the configured model folder.
    A transformers-engine row: the engine's libraries are installed in versions that fit their pins
    (an older copy would be upgraded on load, a download) and the model's files are in the Hugging
    Face cache (config plus weights). Never downloads, never raises.
    """
    if row.engine == ENGINE_WHISPER:
        try:
            from pathlib import Path

            from .hub import model_weights_present
            from .model_manager import _hf_download_unfinished

            folder = whisper_model_folder(cfg, row)
            # model.bin can be complete while a tokenizer file of the same download is not.
            return model_weights_present(folder or None) and not _hf_download_unfinished(Path(folder))
        except Exception:  # noqa: BLE001 - a probe must never break a request
            return False
    try:
        from . import optional_deps
        from .backends.nvidia_asr import _deps_available
        from .language_model_fetch import transformer_snapshot
        from .storage import selected_root

        if not _deps_available() or optional_deps.outdated(ENGINE_TRANSFORMERS):
            return False
        return transformer_snapshot(row.model, selected_root()) is not None
    except Exception:  # noqa: BLE001 - a probe must never break a request
        return False


def web_job_model(cfg: dict[str, Any], language: str | None, second_language: str = "") -> LanguageModel | None:
    """The language model a web/LAN job in ``language`` should run on, or None (ADR 0016, 0018).

    None for auto-detect, a mixed-language pair, a language without a row, a model not installed
    here, a server already running that model as its general one (no switch needed), or a server
    not on the Whisper engine: on the transformers engine the server keeps its own model in the
    engine cache, and a second one would break the one-model rule.
    """
    row = LANGUAGE_MODELS.get(normalize(language))
    if row is None or second_language:
        return None
    engine = str(cfg.get("transcribe_backend") or ENGINE_WHISPER).strip().lower()
    current = active(cfg)
    if engine != ENGINE_WHISPER or (current and current.language == row.language):
        return None
    return row if installed_here(row, cfg) else None


def by_model(model_id: str) -> LanguageModel | None:
    """The row whose ``model`` is ``model_id`` (a registry slug or a Hugging Face repo id)."""
    wanted = (model_id or "").strip().lower()
    return next((r for r in desktop_models() if r.model.lower() == wanted), None) if wanted else None


def decode_options(model: str) -> dict[str, Any]:
    """The faster-whisper options the Whisper model ``model`` needs, or ``{}`` for any other model.

    ``model`` is what the transcriber knows of the running model: a registry slug (web jobs) or the
    name of its folder under the model folder (the desktop's ``config["model"]["name"]``)."""
    from .model_manager import MODEL_REGISTRY

    for row in desktop_models():
        if row.decode and row.engine == ENGINE_WHISPER and model in (
                row.model, MODEL_REGISTRY.get(row.model, {}).get("name")):
            return dict(row.decode)
    return {}
