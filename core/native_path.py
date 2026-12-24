"""Paths as native libraries can open them on Windows.

A few of them cannot open every path Python can, and then end the whole
process. The 8.3 short name has English letters only and stays under the old
length limit, so it is what such a library gets.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable


def _short_name(path: str) -> str:
    """The 8.3 form of an existing *path*, or "" when Windows cannot tell."""
    import ctypes

    # The prefix lets the call take a path over 260 characters.
    if not path.startswith("\\\\"):
        path = "\\\\?\\" + os.path.abspath(path)
    buffer = ctypes.create_unicode_buffer(32768)
    if not getattr(ctypes, "windll").kernel32.GetShortPathNameW(path, buffer, len(buffer)):
        return ""
    return buffer.value.removeprefix("\\\\?\\")


def native_path(path: Path, library: str, opens: Callable[[str], bool]) -> Path:
    """*path*, or its short name when *library* cannot open it as written.

    *opens* says which paths the library handles. Raises RuntimeError when
    neither name will do, so the library is never handed such a path. A drive
    with 8.3 names turned off gives the long name back.
    """
    if sys.platform != "win32" or opens(str(path)):
        return path
    short = _short_name(str(path))
    if short and opens(short):
        return Path(short)
    raise RuntimeError(
        f"{library} cannot use this folder: {path}. Use a shorter path with English letters only on this drive."
    )
