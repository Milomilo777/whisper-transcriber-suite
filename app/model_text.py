"""Interface-language text for what ``core.model_manager`` returns in English."""
from __future__ import annotations

import re
from typing import Any

from app import i18n
from app.i18n import _

_SIZE_RE = re.compile(r"about (\d+(?:\.\d+)?) (MB|GB)")


def localize_size_text(text: str) -> str:
    """Translate the "about 500 MB" / "about 1.5 GB" text of ``approx_download_size_text``.

    The core module has no translation, so the interface calls this on what it returns.
    Any other text (including "") is returned unchanged.
    """
    match = _SIZE_RE.fullmatch(text)
    if match is None:
        return text
    if match.group(2) == "MB":
        return _("about {size} MB", size=match.group(1))
    return _("about {size} GB", size=match.group(1))


def localize_model_label(config: dict[str, Any], slug: str, label: str) -> str:
    """A catalog label for the interface language.

    English shows the catalog's own label ("Large v3 — best accuracy (~3 GB)"); any
    other language its name, the only language it writes (if so) and the download size.
    """
    if i18n.current_language() == "en":
        return label
    from app.dialogs.quick_start import language_name_for
    from app.domain.languages import subtitle_language_label
    from core.model_manager import MODEL_REGISTRY, approx_download_size_text, is_english_only

    details = [localize_size_text(approx_download_size_text(config, slug))]
    only = "en" if is_english_only(config, slug) else str(
        MODEL_REGISTRY.get(slug, {}).get("language") or "")
    if only:
        language = subtitle_language_label(language_name_for(only)) or only
        details.insert(0, _("Model for {language}", language=language))
    return " · ".join(part for part in [label.split(" — ")[0].strip(), *details] if part)
