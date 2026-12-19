"""Bounded retry for one transient Tcl start-up fault, used by ``tests/conftest.py``.

On Windows a full hermetic run (about 130-140 ``tk.Tk()`` roots into the run) occasionally
fails inside ``tk.Tk()`` itself with ``Can't find a usable init.tcl ... couldn't read file
".../init.tcl"``, although the file is readable from Python in the same process and every
affected test passes alone. The read fails transiently inside Tcl, before any test code runs.

The same fault surfaces under four spellings, depending on which library script Tcl failed to
read first: the ``init.tcl`` message above, ``Can't find a usable tk.tcl ...`` and the follow-on
``invalid command name "tcl_findLibrary"`` (``init.tcl`` defines that command, so it only appears
when ``init.tcl`` was not read), and a bare ``couldn't read file`` for another script in Tcl's or
Tk's own library folder (``auto.tcl`` on the Windows 3.11 runner). All are retried; they are one fault.

Only those errors are retried, at most ``MAX_TRIES`` attempts in total. Any other
``TclError`` (for example "no display name") propagates at once. Every retry is printed and
counted; ``tests/conftest.py`` reports the count in the pytest summary, so the fault is never
hidden. After the last attempt the original error is raised unchanged.
"""
from __future__ import annotations

import re
import sys
import time
from typing import Any, Callable

MAX_TRIES = 3
_MARKERS = ("init.tcl", "tk.tcl", 'invalid command name "tcl_findLibrary"')
_LIBRARY_SCRIPT = re.compile(r"""couldn't read file "[^"]*/t(?:cl|k)[0-9]+[.][0-9]+/[^"]*[.]tcl\"""")

retries: list[str] = []


def is_init_tcl_error(exc: BaseException) -> bool:
    """True only for the Tcl "cannot read its library script" start-up error."""
    if type(exc).__name__ != "TclError":
        return False
    text = str(exc)
    if any(marker in text for marker in _MARKERS):
        return True
    return _LIBRARY_SCRIPT.search(text.replace("\\", "/")) is not None


def wrap_init(original: Callable[..., Any]) -> Callable[..., Any]:
    """Return a ``Tk.__init__`` replacement that retries the init.tcl error."""

    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        for attempt in range(1, MAX_TRIES + 1):
            try:
                return original(self, *args, **kwargs)
            except Exception as exc:  # noqa: BLE001 — re-raised unless it is the one known fault
                if not is_init_tcl_error(exc) or attempt == MAX_TRIES:
                    raise
                first_line = str(exc).splitlines()[0][:120]
                retries.append(first_line)
                print(
                    f"[tk-init-retry] tk.Tk() failed ({first_line}); "
                    f"retry {attempt}/{MAX_TRIES - 1}",
                    file=sys.stderr,
                )

    wrapper.__wrapped__ = original  # type: ignore[attr-defined]
    return wrapper


def is_sv_ttk_read_error(exc: BaseException) -> bool:
    """The same transient Tcl read fault, hit while sv_ttk sources one of its scripts: ``sv.tcl``
    or a theme file it sources in turn (``theme/dark.tcl`` failed this way on the Windows 3.11
    runner, CI runs of 2026-10-20)."""
    if type(exc).__name__ != "TclError":
        return False
    text = str(exc).replace("\\", "/")
    quoted = text.split('"')
    return ("couldn't read file" in text and len(quoted) >= 3
            and "/sv_ttk/" in quoted[1] and quoted[1].endswith(".tcl"))


def _resume_sv_ttk_load(style: Any) -> None:
    """Finish a half-done ``sv.tcl`` load without creating anything twice.

    ``sv.tcl`` sources ``theme/light.tcl`` and then ``theme/dark.tcl``; each creates its ttk theme,
    and Tk cannot delete or re-create one ("Theme sun-valley-light already exists"). When the read
    fault hits ``dark.tcl``, the light theme is already there, so sourcing ``sv.tcl`` again fails
    for a new reason (CI, Windows 3.11). This evaluates ``sv.tcl`` minus the ``source`` lines of
    the themes that already exist.
    """
    import re

    import sv_ttk

    path = str(sv_ttk.TCL_THEME_FILE_PATH)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    existing = set(style.theme_names())
    for name in ("light", "dark"):
        if f"sun-valley-{name}" in existing:
            text = re.sub(rf"^source .*theme {name}\.tcl\]\s*$", "", text, flags=re.M)
    previous = style.tk.call("info", "script")
    style.tk.call("info", "script", path)  # sv.tcl locates its theme folder through [info script]
    try:
        style.tk.eval(text)
    finally:
        style.tk.call("info", "script", previous)
    style.master._sv_ttk_loaded = True


def wrap_sv_ttk_load(original: Callable[..., Any]) -> Callable[..., Any]:
    """Return an ``sv_ttk._load_theme`` replacement that retries the sv.tcl read fault.

    Seen on the Windows CI runners ("couldn't read file .../sv_ttk/sv.tcl: No error"), the same
    fault as the init.tcl one above; counted and reported the same way. A retry after a
    partial load resumes instead of sourcing ``sv.tcl`` again (see ``_resume_sv_ttk_load``).
    """
    def wrapper(style: Any) -> Any:
        saw_read_fault = False
        for attempt in range(1, MAX_TRIES + 1):
            try:
                names = style.theme_names() if attempt > 1 and hasattr(style, "theme_names") else ()
                if any(n.startswith("sun-valley-") for n in names):
                    return _resume_sv_ttk_load(style)
                return original(style)
            except Exception as exc:  # noqa: BLE001 - re-raised unless it is the known fault
                # After the read fault, the next attempt on a Windows runner has raised a
                # TclError with no message at all (CI run 38032814098); same fault, retry it.
                known = is_sv_ttk_read_error(exc) or (
                    saw_read_fault and type(exc).__name__ == "TclError" and not str(exc).strip())
                if not known or attempt == MAX_TRIES:
                    raise
                saw_read_fault = True
                time.sleep(0.2 * attempt)
                first_line = (str(exc).splitlines() or ["TclError with no message"])[0][:120]
                retries.append(first_line)
                print(f"[tk-init-retry] sv_ttk theme load failed ({first_line}); "
                      f"retry {attempt}/{MAX_TRIES - 1}", file=sys.stderr)

    wrapper.__wrapped__ = original  # type: ignore[attr-defined]
    return wrapper
