"""build.bat must run a PyInstaller spec that exists and builds the tree it then checks."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _spec_names() -> list[str]:
    script = (ROOT / "build.bat").read_text(encoding="utf-8", errors="replace")
    return re.findall(r"pyinstaller\b[^\r\n]*?%REPO%([\w.-]+\.spec)", script, flags=re.IGNORECASE)


def test_build_bat_names_one_spec_that_exists() -> None:
    names = _spec_names()
    assert len(names) == 1, f"build.bat should run exactly one spec, found {names}"
    assert (ROOT / names[0]).is_file(), f"build.bat names {names[0]}, which is not in the repo"


def test_build_bat_spec_produces_the_tree_build_bat_verifies() -> None:
    # build.bat checks dist\WhisperTranscriberSuite\WhisperTranscriberSuite.exe with bin\ beside
    # it: a onedir bundle whose folder and exe carry that name and whose layout is flat.
    spec = (ROOT / _spec_names()[0]).read_text(encoding="utf-8")
    assert "COLLECT(" in spec, "build.bat verifies a folder build; the spec has no COLLECT step"
    assert spec.count("name='WhisperTranscriberSuite'") >= 2, "the exe and the folder must be named WhisperTranscriberSuite"
    assert "contents_directory='.'" in spec, "bin\\ must sit beside the exe, as build.bat checks"
