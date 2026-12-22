"""Language-model rows published between releases (ADR 0026).

The app-level online config (``core.config``: one small JSON file from the project's website, with a
cached copy, no request while Work offline is on, none at all with an empty ``config_url``) may carry::

    "language_models": {"rows": [...], "withdrawn": ["slug", ...]}

A row names one Hugging Face repository at one commit, with the size and SHA-256 of each file the engine
needs, so the bytes a user downloads are the published ones or nothing. Everything here is untrusted
input: a row with anything unexpected in it is dropped whole and logged, never repaired, and the built-in
rows always stay. A withdrawn model is no longer offered; a computer that uses it keeps it and its way back.

``tools/build_language_model_feed.py`` writes and checks the file with the same rules.
"""
from __future__ import annotations

import logging
import re
import urllib.parse
from typing import Any

from . import language_models as lm

logger = logging.getLogger(__name__)

MAX_ROWS = 60
_TEXT_LIMITS = {"name": 60, "licence": 20, "claim": 300, "source": 200}
_KEYS = frozenset({"language", "engine", "model", "base", "hf_repo", "revision", "files", *_TEXT_LIMITS})
_OPTIONAL_KEYS = frozenset({"notices", "decode"})
LICENCES = frozenset({"Apache-2.0", "MIT", "BSD-3-Clause", "CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0"})
#: Where a published figure may be read. The address is shown, never fetched.
SOURCE_HOSTS = frozenset({"huggingface.co", "arxiv.org", "github.com"})
BASES = frozenset({"small", "medium", "large-v3", "large-v3-turbo"})
_SLUG = re.compile(r"[a-z0-9]+(?:[.-][a-z0-9]+)+")
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
_WEIGHTS_BYTES = (100_000_000, 7_000_000_000)
_MAX_SMALL_FILE_BYTES = 20_000_000


def _text(raw: dict[str, Any], key: str) -> str:
    value = raw[key]
    if (not isinstance(value, str) or not value or value != value.strip()
            or len(value) > _TEXT_LIMITS[key] or not value.isprintable()):
        raise ValueError(f"{key} must be one line of at most {_TEXT_LIMITS[key]} characters")
    return value


def _https_url(value: Any, hosts: frozenset[str] | None = None) -> str:
    if (not isinstance(value, str) or len(value) > _TEXT_LIMITS["source"] or not value.isascii()
            or not re.fullmatch(r"https://[a-z0-9.-]+/\S*", value)):
        raise ValueError("an address must be a plain https link")
    if hosts is not None and urllib.parse.urlsplit(value).hostname not in hosts:
        raise ValueError(f"the source must be on {', '.join(sorted(hosts))}")
    return value


def _decode(value: Any) -> tuple[tuple[str, Any], ...]:
    allowed = {"chunk_length": lambda v: type(v) is int and 5 <= v <= 30,
               "condition_on_previous_text": lambda v: type(v) is bool}
    if not isinstance(value, dict) or not all(k in allowed and allowed[k](v) for k, v in value.items()):
        raise ValueError("unknown decode option or value")
    return tuple(sorted(value.items()))


def parse_row(raw: Any, *, in_use: bool = False) -> lm.LanguageModel:
    """One published row, or ValueError with the reason it cannot be used.

    ``in_use``: the row a user chose earlier, which stays good when a later version of the app
    ships its repository under another slug."""
    from .language_prior import normalize_whisper_language
    from .model_download import parse_entry
    from .model_manager import MODEL_REGISTRY

    if not isinstance(raw, dict) or not _KEYS <= raw.keys() or raw.keys() - _KEYS - _OPTIONAL_KEYS:
        raise ValueError("missing or unknown keys")
    if raw["engine"] != lm.ENGINE_WHISPER:
        raise ValueError("only faster_whisper models can be published here")
    language = raw["language"]
    if (not isinstance(language, str) or normalize_whisper_language(language) != language
            or lm.normalize(language) != language):
        raise ValueError("unknown language code")
    slug = raw["model"]
    if not isinstance(slug, str) or len(slug) > 60 or not _SLUG.fullmatch(slug):
        raise ValueError("invalid model slug")
    if raw["base"] not in (BASES if isinstance(raw["base"], str) else ()):
        raise ValueError("unknown base model")
    if ("turbo" in slug) != ("turbo" in raw["base"]) or re.search(r"distil|\.en", slug):
        # core.translate_task reads "turbo" and the English-only marks from the slug.
        raise ValueError("the slug does not match the base model")
    repo = raw["hf_repo"]
    if not isinstance(repo, str) or not _REPO.fullmatch(repo) or ".." in repo:
        raise ValueError("invalid Hugging Face repository")
    if slug in MODEL_REGISTRY or not in_use and repo.lower() in {
            str(entry.get("hf_repo") or "").lower() for entry in MODEL_REGISTRY.values()}:
        raise ValueError("this version already has that model")
    files = raw["files"]
    if not isinstance(files, dict) or files.keys() != lm.CT2_RUNTIME_FILES:
        raise ValueError(f"files must be exactly {', '.join(sorted(lm.CT2_RUNTIME_FILES))}")
    entry = parse_entry({"commit": raw["revision"], "files": files})
    if any(not isinstance(info, dict) or info.keys() != {"size", "sha256"} for info in files.values()):
        raise ValueError("a file has only a size and a sha256")
    if not _WEIGHTS_BYTES[0] <= entry.files["model.bin"].size <= _WEIGHTS_BYTES[1] or any(
            not 0 < info.size <= _MAX_SMALL_FILE_BYTES
            for name, info in entry.files.items() if name != "model.bin"):
        raise ValueError("implausible file size")
    if raw["licence"] not in (LICENCES if isinstance(raw["licence"], str) else ()):
        raise ValueError("unknown licence")
    notices = raw.get("notices", [])
    if not isinstance(notices, list) or len(notices) > 3:
        raise ValueError("notices must be a list of at most 3 links")
    return lm.LanguageModel(
        language=language, name=_text(raw, "name"), engine=lm.ENGINE_WHISPER, model=slug,
        size_gb=round(sum(info.size for info in entry.files.values()) / 1e9, 2),
        licence=_text(raw, "licence"), claim=_text(raw, "claim"),
        source=_https_url(raw["source"], SOURCE_HOSTS), hf_repo=repo, revision=entry.commit, base=raw["base"],
        notices=tuple(_https_url(notice) for notice in notices), decode=_decode(raw.get("decode", {})),
        files=tuple(sorted((name, info.size, info.sha256) for name, info in entry.files.items())),
    )


def to_raw(row: lm.LanguageModel) -> dict[str, Any]:
    """The JSON form of a published row (the inverse of :func:`parse_row`)."""
    raw: dict[str, Any] = {key: getattr(row, key) for key in sorted(_KEYS - {"files"})}
    raw["files"] = {name: {"size": size, "sha256": digest} for name, size, digest in row.files}
    if row.notices:
        raw["notices"] = list(row.notices)
    if row.decode:
        raw["decode"] = dict(row.decode)
    return raw


def parse_feed(raw: Any) -> tuple[tuple[lm.LanguageModel, ...], frozenset[str], list[str]]:
    """``(rows, withdrawn slugs, problems)``. One row per language: the first good one wins.

    A row whose slug this version ships is skipped without a word: older versions still need it."""
    if raw is None:
        return (), frozenset(), []
    if not isinstance(raw, dict):
        return (), frozenset(), ["the feed is not an object"]
    problems: list[str] = [f"unknown key {str(key)[:40]!r}" for key in raw if key not in ("rows", "withdrawn")]
    rows: dict[str, lm.LanguageModel] = {}
    listed = raw.get("rows", [])
    if not isinstance(listed, list) or len(listed) > MAX_ROWS:
        problems.append(f"rows is not a list of at most {MAX_ROWS}")
        listed = []
    shipped = {row.model for row in lm.LANGUAGE_MODELS.values()}
    for number, item in enumerate(listed, 1):
        if isinstance(item, dict) and isinstance(item.get("model"), str) and item["model"] in shipped:
            continue
        try:
            row = parse_row(item)
            if row.language in rows or any(
                    row.model == other.model or row.hf_repo.lower() == other.hf_repo.lower()
                    for other in rows.values()):
                raise ValueError("a second row for the same language, slug or repository")
        except (ValueError, TypeError, RecursionError) as exc:
            problems.append(f"row {number}: {exc}")
            continue
        rows[row.language] = row
    names = raw.get("withdrawn", [])
    if not isinstance(names, list) or len(names) > MAX_ROWS or not all(isinstance(n, str) for n in names):
        problems.append(f"withdrawn is not a list of at most {MAX_ROWS} slugs")
        names = []
    return tuple(rows.values()), frozenset(names), problems


def install(online: dict[str, Any] | None, previous: Any) -> None:
    """Take over what one config load found. Never raises.

    ``online`` is the online config, or None when this load did not look at it (the offers then stay as
    they are). ``previous`` is the user's ``language_model_previous``: it carries the published row in use,
    so the model keeps its pinned files and its way back when the feed is gone."""
    try:
        if isinstance(previous, dict) and previous.get("row") is not None:
            try:
                lm.remember(parse_row(previous["row"], in_use=True))
            except (ValueError, TypeError, RecursionError) as exc:
                logger.debug("Remembered language model not used: %s", exc)
        if online is not None:
            rows, withdrawn, problems = parse_feed(online.get("language_models"))
            for problem in problems:
                logger.info("Published language models: %s", problem)
            lm.set_online(rows, withdrawn)
    except Exception:  # noqa: BLE001 - an optional list must never stop a config load
        logger.warning("Could not read the published language models", exc_info=True)
