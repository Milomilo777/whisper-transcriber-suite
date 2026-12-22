"""What a person reads when Work offline refused something.

``core.offline`` words its refusals in English for the log, the command line and the server. The
interface shows one translated sentence instead, and keeps it apart from other errors by its type.
"""
from __future__ import annotations

from app.i18n import _, pgettext
from core import offline


class RefusalText(str):
    """The translated sentence; ``english`` is the refusal's own text, for the log."""

    english: str


def refusal_text(english: str = "") -> RefusalText:
    # The two names are the menu's own, so the sentence matches what the menu shows.
    text = RefusalText(_("This needs the internet. Turn off {file} > {switch} first.",
                         file=pgettext("menu", "File"), switch=_("Work offline")))
    text.english = english or str(text)
    return text


def shown_error(error: BaseException | str) -> str:
    """The text of ``error`` for the screen: :class:`RefusalText` for a Work offline refusal."""
    text = str(error)
    refused = offline.is_refusal(error) if isinstance(error, BaseException) else offline.names_refusal(error)
    return refusal_text(text) if refused else text


def english_error(text: str) -> str:
    """``text`` as :func:`shown_error` got it, for a line in the log."""
    return text.english if isinstance(text, RefusalText) else text
