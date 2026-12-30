"""Models trained for one spoken language, suggested on the Transcribe tab (ADR 0015, 0026).

Each row is a model that, by a published comparison, beats
stock Whisper (or the earlier best open model) for that language, has a permissive (or
OpenMDW) licence, needs no Hugging Face login, and loads as published: CTranslate2 files at
the repo root for the ``faster_whisper`` engine, or a transformers model for the local
``nvidia_asr`` engine. The figures in ``claim`` come from the cited evaluation, never from
this app; a claim names who measured it when that is not the model's own author.

Choosing a row never happens on its own: the Transcribe tab offers it, and "Use it" calls
:func:`apply_language_model`, which also remembers the engine and model it replaced so
:func:`restore_previous` can switch back.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

ENGINE_WHISPER = "faster_whisper"
ENGINE_TRANSFORMERS = "nvidia_asr"
ENGINE_TINY = "tinyasr"
ENGINE_KIRINKI = "kirinki"
SMALL_ENGINES = (ENGINE_TINY, ENGINE_KIRINKI)
KIRINKI_LANGUAGE_KEY = "kirinki_language"
KIRINKI_LABEL = "Kirinki · Feanor Labs"

#: Config key holding the engine/model in use before "Use it" switched to a language model.
PREVIOUS_KEY = "language_model_previous"
#: Config key listing the models (``LanguageModel.model``) whose offer the user dismissed.
DISMISSED_KEY = "language_model_dismissed"
#: Config key: the language TinyASR was last chosen for (a :data:`TINY_LANGUAGES` key).
TINY_LANGUAGE_KEY = "tinyasr_language"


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
    hf_repo: str = ""  # a pinned CT2 row: supplies its own registry entry and never downloads unpinned
    revision: str = ""  # the commit of ``hf_repo`` core/model_manifest.json pins
    base: str = ""     # the Whisper size it was trained from (a registry slug): memory rules
    notices: tuple[str, ...] = ()
    #: faster-whisper options this model needs, from its own card; no other model gets them.
    decode: tuple[tuple[str, Any], ...] = ()
    #: (name, size, sha256) of each file, for a row published after this version (core.language_model_feed);
    #: the built-in rows have theirs in core/model_manifest.json.
    files: tuple[tuple[str, int, str], ...] = ()


class TinyLanguage(NamedTuple):
    """One language of TinyASR. The two rates are ours: wrong words (characters for Chinese, Japanese,
    Thai, Khmer, Lao and Burmese) in per cent on the same 50 FLEURS test clips, docs/evaluations/tinyasr."""
    model: str        # models/<model>.tzf.gz of the pinned release; some languages share one
    errors: float
    whisper: float | None  # Whisper Large v3 Turbo; None: Whisper does not know the language
    code: str = ""    # the model's own code where it is not the Whisper one


TINY_LANGUAGES: dict[str, TinyLanguage] = {
    "fa": TinyLanguage("fa", 7.3, 19.7),
    "af": TinyLanguage("nl-sv-no-da-is-af", 17.2, 30.7),
    "am": TinyLanguage("am", 18.2, 121.2),
    "ar": TinyLanguage("ar", 5.1, 10.3),
    "az": TinyLanguage("tr-az", 9.8, 21.1),
    "be": TinyLanguage("be", 12.2, 51.6),
    "bg": TinyLanguage("bg-sr-hr-bs-sl-mk", 7.8, 10.5),
    "bn": TinyLanguage("bn", 13.6, 88.4),
    "bs": TinyLanguage("bg-sr-hr-bs-sl-mk", 6.0, 13.1),
    "cs": TinyLanguage("pl-cs-sk", 8.3, 11.1),
    "da": TinyLanguage("nl-sv-no-da-is-af", 16.9, 13.5),
    "de": TinyLanguage("fr-de", 7.7, 3.3),
    "el": TinyLanguage("el", 8.5, 11.6),
    "en": TinyLanguage("en-ru-uk", 6.4, 4.5),
    "es": TinyLanguage("en-es-it-pt", 5.1, 3.0),
    "et": TinyLanguage("hu-fi-et", 12.0, 19.2),
    "fi": TinyLanguage("hu-fi-et", 8.5, 6.6),
    "fr": TinyLanguage("fr-de", 8.8, 6.8),
    "gu": TinyLanguage("gu-bn-pa-si-or-as", 19.4, 79.9),
    "he": TinyLanguage("he", 22.1, 29.9),
    "hi": TinyLanguage("hi-mr-ur", 10.2, 31.1),
    "hr": TinyLanguage("bg-sr-hr-bs-sl-mk", 8.3, 11.4),
    "hu": TinyLanguage("hu-fi-et", 14.0, 14.8),
    "hy": TinyLanguage("ka-hy", 6.7, 46.1),
    "id": TinyLanguage("id-ms", 4.7, 6.7),
    "is": TinyLanguage("nl-sv-no-da-is-af", 10.6, 21.0),
    "it": TinyLanguage("en-es-it-pt", 4.8, 2.9),
    "ja": TinyLanguage("ja", 6.9, 4.8),
    "ka": TinyLanguage("ka-hy", 13.5, 103.2),
    "kk": TinyLanguage("kk-ky", 11.6, 19.9),
    "km": TinyLanguage("en-km", 8.0, 93.0),
    "kn": TinyLanguage("ta-te-kn-ml", 17.0, 70.2),
    "ko": TinyLanguage("ko", 3.7, 3.8),
    "ky": TinyLanguage("kk-ky", 10.8, None),
    "lo": TinyLanguage("th-lo", 12.8, 134.8),
    "lt": TinyLanguage("lt-lv", 9.9, 26.3),
    "lv": TinyLanguage("lt-lv", 6.0, 19.6),
    "mk": TinyLanguage("bg-sr-hr-bs-sl-mk", 5.6, 19.6),
    "ml": TinyLanguage("ta-te-kn-ml", 19.6, 97.9),
    "mn": TinyLanguage("mn", 13.9, 93.6),
    "mr": TinyLanguage("hi-mr-ur", 19.2, 81.4),
    "ms": TinyLanguage("id-ms", 8.6, 6.9),
    "my": TinyLanguage("my", 5.7, 97.2),
    "nl": TinyLanguage("nl-sv-no-da-is-af", 12.9, 6.8),
    "no": TinyLanguage("nl-sv-no-da-is-af", 13.6, 10.7, "no-Bokmål"),
    "pa": TinyLanguage("gu-bn-pa-si-or-as", 17.5, 88.7),
    "pl": TinyLanguage("pl-cs-sk", 8.5, 6.7),
    "pt": TinyLanguage("en-es-it-pt", 6.3, 4.3),
    "ro": TinyLanguage("ro-sq", 11.8, 11.5),
    "ru": TinyLanguage("en-ru-uk", 7.7, 5.7),
    "sk": TinyLanguage("pl-cs-sk", 5.5, 10.0),
    "sl": TinyLanguage("bg-sr-hr-bs-sl-mk", 11.6, 23.0),
    "sr": TinyLanguage("bg-sr-hr-bs-sl-mk", 6.8, 11.9),
    "sv": TinyLanguage("nl-sv-no-da-is-af", 15.1, 8.7),
    "ta": TinyLanguage("ta-te-kn-ml", 24.9, 67.6),
    "te": TinyLanguage("ta-te-kn-ml", 20.4, 83.0),
    "tg": TinyLanguage("tg", 8.7, 125.7),
    "th": TinyLanguage("th-lo", 11.4, 14.8),
    "tr": TinyLanguage("tr-az", 5.6, 5.8),
    "uk": TinyLanguage("en-ru-uk", 6.5, 6.4),
    "ur": TinyLanguage("hi-mr-ur", 14.2, 21.7),
    "vi": TinyLanguage("vi", 6.0, 10.1),
    "zh": TinyLanguage("zh", 10.1, 9.3, "zh-Hans"),
}

# Explicit desktop choice only. Never a primary model, even if a feed withdraws
# the primary model of the language. The user obtains the files separately.
TINY_MODELS = {
    code: LanguageModel(code, "TinyASR", ENGINE_TINY, f"tinyasr-{code}", 0.04, "GPL-3.0-or-later", "",
                        "https://github.com/dkaraush/tinyasr")
    for code in TINY_LANGUAGES
}


# Feanor Labs' FLEURS model card (CER for Japanese and Korean, WER otherwise).
KIRINKI_RATES = {"en": 4.80, "es": 3.15, "fr": 5.93, "de": 4.92, "it": 2.44,
                 "pt": 4.36, "pl": 7.85, "ja": 5.01, "ko": 2.70}
KIRINKI_MODELS = {
    code: LanguageModel(code, KIRINKI_LABEL, ENGINE_KIRINKI, f"kirinki-{code}", 0.133, "Apache-2.0",
                        "", "https://huggingface.co/FeanorLabs/Kirinki-Global")
    for code in KIRINKI_RATES
}


def kirinki_language(tag: str | None) -> str:
    code = tiny_language(tag)
    return code if code in KIRINKI_MODELS else ""


def kirinki_row(cfg: Mapping[str, Any]) -> LanguageModel:
    return KIRINKI_MODELS.get(kirinki_language(str(cfg.get(KIRINKI_LANGUAGE_KEY) or "")), KIRINKI_MODELS["en"])


def tiny_language(tag: str | None) -> str:
    """The :data:`TINY_LANGUAGES` key for a picker or media language tag, "" for Auto or another language."""
    from .language_prior import normalize_whisper_language

    if (tag or "").lower().replace("_", "-").startswith(("zh-hant", "zh-tw", "zh-hk")):
        return ""  # the row is for the simplified script
    # Whisper's own list lacks a few languages TinyASR writes (Kyrgyz).
    code = normalize_whisper_language(tag) or normalize(tag)
    return code if code in TINY_LANGUAGES else ""


def tiny_row(cfg: Mapping[str, Any]) -> LanguageModel:
    """The TinyASR row the config names; Persian, the first one, when it names none."""
    return TINY_MODELS.get(tiny_language(str(cfg.get(TINY_LANGUAGE_KEY) or "")), TINY_MODELS["fa"])


def tiny_suggested(code: str) -> bool:
    """Whether the Transcribe tab offers TinyASR for ``code``: only where it made no more mistakes than
    Whisper Large v3 Turbo. The other languages are in Advanced settings, with both rates."""
    row = TINY_LANGUAGES.get(code)
    return row is not None and (row.whisper is None or row.errors <= row.whisper)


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
    "ru": LanguageModel(
        language="ru", name="Podlodka Whisper Turbo Russian", engine=ENGINE_WHISPER,
        model="podlodka-large-v3-turbo-ru", base="large-v3-turbo", size_gb=1.62, licence="Apache-2.0",
        hf_repo="bond005/whisper-podlodka-turbo-ct2", revision="368d2715ca846ff4f2c62285abe455be3dbc32d5",
        claim=("5.2% word errors on Common Voice Russian against 6.6% for Whisper Large v3 Turbo "
               "(far microphone: 11.6% against 20.1%), measured by the model's author"),
        source="https://huggingface.co/bond005/whisper-podlodka-turbo",
    ),
    "hi": LanguageModel(
        language="hi", name="Vaani Whisper Large v3 Hindi", engine=ENGINE_WHISPER,
        model="vaani-large-v3-hi", base="large-v3", size_gb=3.09, licence="Apache-2.0",
        hf_repo="itsskofficial/livewhisper-hi-vaani", revision="29659c4e25d29ac27dd70ce15f05045aba23ba14",
        claim=("10.3% word errors on FLEURS Hindi against 26.5% for Whisper Large v3, "
               "measured by the person who converted the files"),
        source="https://huggingface.co/itsskofficial/livewhisper-hi-vaani",
    ),
    "tr": LanguageModel(
        language="tr", name="Whisper Large v3 Turkish (turkmedstt)", engine=ENGINE_WHISPER,
        model="turkmedstt-large-v3-tr", base="large-v3", size_gb=1.55, licence="Apache-2.0",
        hf_repo="altintasutku/whisper-large-v3-turkish-ct2-int8", revision="ed12e3844616ad7fa77b79ea44f92f8dfdbecf99",
        claim=("7.9% word errors against 12.1% for Whisper Large v3, measured by the model's authors "
               "on their own Turkish test set"),
        source="https://huggingface.co/turkmedstt/whisper-large-v3-turkish-general",
    ),
    "ko": LanguageModel(
        language="ko", name="BuzzASR Korean", engine=ENGINE_WHISPER,
        model="buzzasr-large-v3-ko", base="large-v3", size_gb=3.09, licence="MIT",
        hf_repo="SiliconDioxide/faster-whisper-buzzasr-korean", revision="1a2782487237f652b119c4b9e8b0c8825c873a86",
        claim=("4.2% character errors on Common Voice Korean against 6.0% for Whisper Large v3 "
               "(FLEURS: 5.2% against 5.3%), measured by the model's authors"),
        source="https://huggingface.co/BuzzASR/korean",
    ),
    "bn": LanguageModel(
        language="bn", name="Tugstugi Whisper Medium Bengali", engine=ENGINE_WHISPER,
        model="tugstugi-medium-bn", base="medium", size_gb=1.53, licence="Apache-2.0",
        hf_repo="itsskofficial/livewhisper-bn-medium", revision="cbc4ed2f7d90b70b861787936c31c32d107ba66e",
        claim=("20.9% word errors on FLEURS Bengali against 73.3% for Whisper Large v3, "
               "measured by the person who converted the files"),
        source="https://huggingface.co/itsskofficial/livewhisper-bn-medium",
    ),
    "ta": LanguageModel(
        language="ta", name="Whisper Medium Tamil (vasista22)", engine=ENGINE_WHISPER,
        model="vasista22-medium-ta", base="medium", size_gb=1.53, licence="Apache-2.0",
        hf_repo="itsskofficial/livewhisper-ta-medium", revision="97467835675438d48089c322fdcca131abb5df77",
        claim=("23.2% word errors on FLEURS Tamil against 56.9% for Whisper Large v3, "
               "measured by the person who converted the files"),
        source="https://huggingface.co/itsskofficial/livewhisper-ta-medium",
    ),
    "te": LanguageModel(
        language="te", name="Whisper Medium Telugu (vasista22)", engine=ENGINE_WHISPER,
        model="vasista22-medium-te", base="medium", size_gb=1.53, licence="Apache-2.0",
        hf_repo="itsskofficial/livewhisper-te-medium", revision="80139984ee114e49b00a5cee16565a55bf80acd2",
        claim=("37.1% word errors on FLEURS Telugu against 74.4% for Whisper Large v3, "
               "measured by the person who converted the files. About one word in three is still wrong"),
        source="https://huggingface.co/itsskofficial/livewhisper-te-medium",
    ),
    "mr": LanguageModel(
        language="mr", name="IndicWhisper Marathi (AI4Bharat)", engine=ENGINE_WHISPER,
        model="indicwhisper-medium-mr", base="medium", size_gb=1.53, licence="MIT",
        hf_repo="itsskofficial/livewhisper-mr-indicwhisper", revision="4232c3a83d56e4bc6e285a49499a06bf6dbab33c",
        claim=("26.5% word errors on FLEURS Marathi against 83.1% for Whisper Large v3, "
               "measured by the person who converted the files"),
        source="https://huggingface.co/itsskofficial/livewhisper-mr-indicwhisper",
    ),
    "kn": LanguageModel(
        language="kn", name="Whisper Medium Kannada (vasista22)", engine=ENGINE_WHISPER,
        model="vasista22-medium-kn", base="medium", size_gb=1.53, licence="Apache-2.0",
        hf_repo="itsskofficial/livewhisper-kn-medium", revision="029beb6ca293362506b491afc2c85cd860b6fed3",
        claim=("32.3% word errors on FLEURS Kannada against 67.4% for Whisper Large v3, "
               "measured by the person who converted the files. About one word in three is still wrong"),
        source="https://huggingface.co/itsskofficial/livewhisper-kn-medium",
    ),
    "fi": LanguageModel(
        language="fi", name="Whisper Large v3 Finnish (Finnish-NLP)", engine=ENGINE_WHISPER,
        model="finnish-nlp-large-v3-fi", base="large-v3", size_gb=3.09, licence="Apache-2.0",
        hf_repo="Finnish-NLP/whisper-large-finnish-v3-ct2", revision="a9270aadbe57a6f6d0e216b4da7cac31bff37f36",
        claim=("8.2% word errors on Common Voice Finnish against 10.8% for Whisper Large v3 "
               "(FLEURS: 8.2% against 9.6%), measured by the model's authors"),
        source="https://huggingface.co/Finnish-NLP/whisper-large-finnish-v3",
    ),
    "no": LanguageModel(
        language="no", name="NB-Whisper Large (National Library of Norway)", engine=ENGINE_WHISPER,
        model="nb-whisper-large-no", base="large-v3", size_gb=3.09, licence="Apache-2.0",
        hf_repo="Necklace/faster-nb-whisper-large", revision="2909b028ff9456a95167d38a060ef10eefb4d44c",
        claim=("6.6% word errors on FLEURS Norwegian (Bokmål) against 10.4% for Whisper Large v3, "
               "measured by the model's authors"),
        source="https://arxiv.org/abs/2402.01917",
    ),
    "da": LanguageModel(
        language="da", name="Edda v0.2", engine=ENGINE_WHISPER, model="edda-v0.2-turbo-da",
        base="large-v3-turbo", size_gb=1.62, licence="Apache-2.0",
        hf_repo="ChristianESP16/edda-v0.2-ct2", revision="62469b58091bfbab0ef64ca8cac35da6a3054838",
        claim=("7.0% word errors on FLEURS Danish against 12.4% for Whisper Large v3, "
               "measured by RyeAI's Danish leaderboard"),
        source="https://huggingface.co/spaces/RyeAI/danish-asr-leaderboard",
    ),
    "sk": LanguageModel(
        language="sk", name="KInIT Whisper Large v3", engine=ENGINE_WHISPER, model="kinit-large-v3-sk",
        base="large-v3", size_gb=3.09, licence="Apache-2.0",
        hf_repo="marianslugcut/whisper-large-v3-sk-ct2", revision="c51879a1620791d818dbb52872b076370ca13492",
        claim=("7.7% word errors on Common Voice Slovak against 19.7% for Whisper Large v3, "
               "measured by the model's authors"),
        source="https://huggingface.co/kinit/whisper-large-v3-sk",
    ),
}


CT2_RUNTIME_FILES = frozenset({"model.bin", "config.json", "preprocessor_config.json",
                               "tokenizer.json", "vocabulary.json"})

# Pinned for the evaluation tool (docs/evaluations/language-models), offered nowhere: the published
# gain is small (Lithuanian) or the language already has a primary row (Thai).
CANDIDATES = (
    LanguageModel(
        language="lt", name="BuzzASR", engine=ENGINE_WHISPER, model="buzzasr-large-v3-lt",
        hf_repo="LukeJacob2023/buzzasr-lithuanian-ct2", revision="3703aec2b2e55d62b7ef43941fb6e409d797f34a",
        base="large-v3", size_gb=3.09, licence="MIT",
        claim="BuzzASR · FLEURS lt · CER\nBuzzASR 4.81% / Whisper Large v3 6.24%",
        source="https://huggingface.co/BuzzASR/lithuanian",
    ),
    LanguageModel(
        language="th", name="Typhoon Whisper Turbo", engine=ENGINE_WHISPER, model="typhoon-whisper-turbo-th",
        hf_repo="sub247/typhoon-whisper-turbo-ct2", revision="3322777153e1f149aa2c1988db6b460c1621753c",
        base="large-v3-turbo", size_gb=1.62, licence="MIT",
        claim="Lomasub · thai_asr_corrected · TVSpeech · CER\nTyphoon Turbo 4.65% / Whisper Large v3 10.48%",
        source="https://huggingface.co/lomasub/lomasub-open",
        notices=("https://opentyphoon.ai/tac", "https://opentyphoon.ai/privacy"),
    ),
)


def registry_entry(row: LanguageModel) -> dict[str, Any]:
    """The model catalog entry of a pinned row (also used by the benchmark's isolated folder)."""
    return {
        "label": f"{row.name} · {row.language.upper()} (~{row.size_gb:.1f} GB)",
        "name": f"faster-whisper-{row.model}",
        "hf_repo": row.hf_repo,
        "language": row.language,
        "approx_size_gb": row.size_gb,
        "info": "\n".join((f"{row.name} · {row.language.upper()} · {row.licence}",
                           f"https://huggingface.co/{row.hf_repo}", *row.notices)),
    }


# Rows published after this version (core.language_model_feed). A row seen once stays known to this
# process, so a job or a config that names it keeps working when the list changes.
_KNOWN_ONLINE: dict[str, LanguageModel] = {}
_ONLINE_OFFERS: frozenset[str] = frozenset()
_WITHDRAWN: frozenset[str] = frozenset()


def remember(row: LanguageModel) -> None:
    """Know a published row (it can run and be left) without offering it."""
    global _KNOWN_ONLINE
    if _KNOWN_ONLINE.get(row.model) != row:
        _KNOWN_ONLINE = {**_KNOWN_ONLINE, row.model: row}


def set_online(rows: tuple[LanguageModel, ...], withdrawn: frozenset[str]) -> None:
    """Offer the published ``rows`` and stop offering the ``withdrawn`` slugs, built-in ones included."""
    global _ONLINE_OFFERS, _WITHDRAWN
    for row in rows:
        remember(row)
    _ONLINE_OFFERS = frozenset(row.model for row in rows)
    _WITHDRAWN = withdrawn


def desktop_models() -> tuple[LanguageModel, ...]:
    """Installed catalog and feed rows. Separate external engines have no feed row."""
    return (*LANGUAGE_MODELS.values(), *_KNOWN_ONLINE.values())


def offered_models() -> tuple[LanguageModel, ...]:
    """The rows to suggest: all but the withdrawn ones, the built-in row of a language first."""
    return tuple(row for row in desktop_models() if row.model not in _WITHDRAWN
                 and (row.model in _ONLINE_OFFERS or row.model not in _KNOWN_ONLINE))


def primary_models() -> dict[str, LanguageModel]:
    """The first offered row of each language: the one the web page and web jobs use."""
    return {row.language: row for row in reversed(offered_models())}


def pinned_models() -> tuple[LanguageModel, ...]:
    """The rows that download only their pinned files (core/model_manifest.json or the row itself)."""
    return tuple(row for row in desktop_models() if row.hf_repo)


#: Languages whose row is the quick start's "Best" pick (ADR 0015, amended 2026-10-26, and 0026).
#: Persian: a 73-second phone call took 10.6 s on a CPU with this model against 383 s for Whisper Large v3,
#: which lost most of the speech (ADR 0016). Russian, Finnish and Norwegian: the published win comes with
#: subtitle times shown or described by the model's authors; the other rows say nothing about times, so they
#: stay an offer on the Transcribe tab. Picking the language and "Best" is the click that switches.
QUICK_START_BEST = frozenset({"fa", "ru", "fi", "no"})
#: Below this much memory the quick start keeps Whisper (the transformers engine plus the model's weights).
QUICK_START_MIN_RAM_GB = 8.0
#: The local transformers engine's one-time install ("about 1 GB more", the Transcribe tab's "Use it" prompt).
TRANSFORMERS_ENGINE_GB = 1.0


def quick_start_best(language: str | None, ram_gb: float = 0.0, *, instead_of: str = "",
                     engine: str = ENGINE_WHISPER) -> LanguageModel | None:
    """The language model the quick start's "Best" uses for ``language``, or None (Whisper).

    ``ram_gb`` 0 means unknown: the model is kept, as for Whisper sizes (core.hardware.fit_model_to_ram).
    ``instead_of`` is the Whisper model "Best" means on this computer and ``engine`` the engine
    that would run it: a Whisper row is used only when it is not heavier than that."""
    code = normalize(language)
    row = LANGUAGE_MODELS.get(code)
    if code not in QUICK_START_BEST or row is None or row.model in _WITHDRAWN:
        return None
    if row.engine == ENGINE_WHISPER:
        from .hardware import estimate_model_ram_mb

        # Another engine (mlx-whisper on Apple silicon) uses the graphics chip these files cannot use.
        if engine != ENGINE_WHISPER:
            return None
        needs = estimate_model_ram_mb(row.model)
        usual = estimate_model_ram_mb(instead_of or "large-v3")
        return row if needs is not None and usual is not None and needs <= usual else None
    if 0 < ram_gb < QUICK_START_MIN_RAM_GB:
        return None
    return row if can_offer(row) else None


def can_offer(row: LanguageModel) -> bool:
    if row.engine in SMALL_ENGINES:
        from .distribution import is_store_build
        return not is_store_build()
    if row.engine == ENGINE_WHISPER:
        return True
    from . import optional_deps
    if optional_deps.can_install():
        return True
    from .backends.nvidia_asr import _deps_available
    return _deps_available() and not optional_deps.outdated(ENGINE_TRANSFORMERS)


_ALIASES = {"iw": "he", "jw": "jv"}  # legacy codes in the app's language list


def normalize(code: str | None) -> str:
    """The language subtag of a picker code: ``"zh-Hans,zh-CN"`` -> ``"zh"``, ``"pt-BR"`` ->
    ``"pt"``, ``"iw"`` -> ``"he"``; ``""`` for Auto / empty. (The transcriber has a fuller
    version; this one avoids importing it.)"""
    first = (code or "").strip().lower().replace("_", "-").split(",", 1)[0]
    language = first.split("-", 1)[0].strip()
    return _ALIASES.get(language, language)


def for_language(language: str | None) -> LanguageModel | None:
    """First offered row for a picker code, or None for Auto or an unlisted language."""
    return primary_models().get(normalize(language))


def active(cfg: dict[str, Any]) -> LanguageModel | None:
    """The row whose model the config runs now, or None when a general model is in use."""
    engine = str(cfg.get("transcribe_backend") or ENGINE_WHISPER).strip().lower()
    if engine == ENGINE_KIRINKI:
        return kirinki_row(cfg)
    if engine == ENGINE_TINY:
        return tiny_row(cfg)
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


def startup_language(cfg: dict[str, Any]) -> str:
    """The Language box after a launch: Auto, unless the saved engine knows one language only."""
    engine = str(cfg.get("transcribe_backend") or "").strip().lower()
    if engine not in SMALL_ENGINES:
        return "Auto"
    from app.domain.languages import SUBTITLE_LANGUAGES

    wanted = (kirinki_row(cfg) if engine == ENGINE_KIRINKI else tiny_row(cfg)).language
    return next(name for name, tag in SUBTITLE_LANGUAGES if tag and tiny_language(tag) == wanted)


def suggestions(cfg: dict[str, Any], language: str | None) -> list[tuple[str, LanguageModel]]:
    """What the Transcribe tab says for ``language``: "offer" rows to use, "leave" for the one in use.

    The model in use always keeps its way back, whatever language is picked. Offers the user
    dismissed (:data:`DISMISSED_KEY`) are left out."""
    current = active(cfg)
    if current is not None:
        # The desktop draws the hint at startup, before a hub change can
        # erase the distinction between a derived path and an override.
        _migrate_previous_path(cfg)
    code = normalize(language)
    dismissed = cfg.get(DISMISSED_KEY)
    dismissed = dismissed if isinstance(dismissed, list) else []
    actions = [("leave" if row == current else "offer", row) for row in offered_models()
               if row.language == code and (row == current or (row.model not in dismissed and can_offer(row)))]
    picked = tiny_language(language)
    tiny = TINY_MODELS.get(picked)
    if current is None and picked in KIRINKI_MODELS:
        small = KIRINKI_MODELS[picked]
        if small.model not in dismissed and can_offer(small):
            actions = [*actions[:1], ("offer", small)]
    elif (tiny is not None and tiny != current and can_offer(tiny) and tiny.model not in dismissed
            and tiny_suggested(tiny.language)):
        if current is not None and current.engine in SMALL_ENGINES and (
                current.engine == ENGINE_TINY or picked not in KIRINKI_MODELS):
            actions = [("offer", tiny)]  # already the engine in use: the other language, then the way back
        elif current is None and len(actions) < 2:
            actions.append(("offer", tiny))
    if current is not None and ("leave", current) not in actions:
        actions.insert(1, ("leave", current))
    return actions


def previous_is_whisper(cfg: dict[str, Any]) -> bool:
    """True when the way back from a language model leads to Whisper: always, unless the engine it
    replaced (or would replace, while none is in use) is another one."""
    previous = cfg if active(cfg) is None else cfg.get(PREVIOUS_KEY)
    engine = previous.get("transcribe_backend") if isinstance(previous, dict) else None
    return str(engine or ENGINE_WHISPER) in (ENGINE_WHISPER, "mlx_whisper", "whisper_cpp")


def suggestion(cfg: dict[str, Any], language: str | None) -> tuple[str, LanguageModel] | None:
    """The primary action on the Transcribe tab, if any."""
    return next(iter(suggestions(cfg, language)), None)


def apply_language_model(cfg: dict[str, Any], row: LanguageModel) -> dict[str, Any]:
    """Switch ``cfg`` (in place) to ``row``; returns ``cfg``.

    Remembers the engine and models in use before, unless a language model was already
    active (then the remembered general setup stays the one to go back to).
    """
    from .model_manager import DEFAULT_MODEL_SLUG

    if row not in desktop_models() and not (row.engine in SMALL_ENGINES and can_offer(row)):
        raise ValueError("This language model is not offered")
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
            **({"model_choice": cfg["model_choice"]} if cfg.get("model_choice") else {}),
        }
    # A published row travels with the choice: the next start knows it without the online list.
    memory = {key: value for key, value in cfg[PREVIOUS_KEY].items() if key != "row"}
    if row.files:
        from .language_model_feed import to_raw

        memory["row"] = to_raw(row)
    cfg[PREVIOUS_KEY] = memory
    cfg["model_choice"] = "language_offer"
    cfg["transcribe_backend"] = row.engine
    if row.engine == ENGINE_WHISPER:
        _set_whisper_model(cfg, row.model)
    elif row.engine == ENGINE_TRANSFORMERS:
        cfg["nvidia_asr_model_id"] = row.model
    elif row.engine == ENGINE_KIRINKI:
        cfg[KIRINKI_LANGUAGE_KEY] = row.language
    elif row.engine == ENGINE_TINY:
        cfg[TINY_LANGUAGE_KEY] = row.language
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
    cfg.pop("model_choice", None)  # no memory of how the general model was picked: unknown
    if prev.get("model_choice"):
        cfg["model_choice"] = str(prev["model_choice"])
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
    if row.engine == ENGINE_KIRINKI:
        from .backends.kirinki_be import Kirinki
        return Kirinki(row.language).is_ready()
    if row.engine == ENGINE_TINY:
        from .backends.tinyasr import TinyASR
        return TinyASR(row.language).is_ready()
    if row.engine == ENGINE_WHISPER:
        try:
            from pathlib import Path

            from .hub import model_weights_present
            from .model_manager import _hf_download_unfinished

            folder = whisper_model_folder(cfg, row)
            # model.bin can be complete while a tokenizer file of the same download is not.
            return (model_weights_present(folder or None) and not _hf_download_unfinished(Path(folder))
                    and not _hf_download_unfinished(Path(folder), row.hf_repo))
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
    row = for_language(language)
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


def running_row(model: str) -> LanguageModel | None:
    """The Whisper-engine row that ``model`` runs, or None for a general model.

    ``model`` is what the transcriber knows of the running model: a registry slug (web jobs) or the
    name of its folder under the model folder (the desktop's ``config["model"]["name"]``)."""
    from .model_manager import MODEL_REGISTRY

    for row in desktop_models():
        if row.engine != ENGINE_WHISPER:
            continue
        entry = registry_entry(row) if row.hf_repo else MODEL_REGISTRY.get(row.model, {})
        if model and model in (row.model, entry.get("name")):
            return row
    return None
