"""The Transcribe tab's Accuracy levels: Fast, Balanced and Best as Whisper model slugs.

One level is a model pick for the spoken language and this computer
(``core.hardware.model_for_computer``, shared with Quick start and "Check this computer"):

* ``fast``: the language's measured "fast" pick (Small, about 0.5 GB);
* ``best``: the language's measured "best" pick (Large v3, or Large v3 Turbo where it measured
  better or where Large v3 would run on a processor that is too slow for it);
* ``balanced``: Large v3 Turbo. Where Best already is Turbo (Arabic, Chinese, Russian,
  Spanish, most computers without a GPU) the two levels name the same model and the tab
  shows Best only: Medium would be both slower and less accurate than Turbo.

Pure functions, no Tk and no config writes: the tab maps a level to a slug and picks it the
way the model picker does, and shows the level whose slug the saved model equals. A saved
model that matches no level (an English-only twin, a model trained for one language, a
catalog model picked in Advanced settings) is "Custom" and is never rewritten.
"""
from __future__ import annotations

from .hardware import Computer, fit_model_to_ram, model_for_computer
from .language_models import normalize

LEVELS: tuple[str, ...] = ("fast", "balanced", "best")

BALANCED_MODEL = "large-v3-turbo"


def models_by_level(
    language: str | None, computer: Computer = Computer(), *, translate: bool = False,
) -> dict[str, str]:
    """``{level: slug}`` for ``language`` (a Whisper code, ``"auto"`` or empty) on
    ``computer``; with ``translate`` Best is a model that can translate to English."""
    code = normalize(language)
    return {
        "fast": model_for_computer(code, "fast", computer),
        "balanced": fit_model_to_ram(BALANCED_MODEL, computer.ram_gb),
        "best": model_for_computer(code, "best", computer, translate=translate),
    }


def model_for_level(
    language: str | None, level: str, computer: Computer = Computer(), *, translate: bool = False,
) -> str:
    """The slug ``level`` stands for; ``ValueError`` for a level outside :data:`LEVELS`."""
    if level not in LEVELS:
        raise ValueError(f"level must be one of {LEVELS}, not {level!r}")
    return models_by_level(language, computer, translate=translate)[level]


def level_for_model(
    slug: str, language: str | None, computer: Computer = Computer(), *, translate: bool = False,
) -> str | None:
    """The level whose model is ``slug`` (the first in :data:`LEVELS` when two levels share
    a model), or ``None`` when no level has it (a "Custom" pick)."""
    picks = models_by_level(language, computer, translate=translate)
    return next((level for level in LEVELS if picks[level] == slug), None)
