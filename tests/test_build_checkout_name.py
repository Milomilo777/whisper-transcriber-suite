"""Exercise only the path assignments that precede Windows build cleanup."""
import os
from pathlib import Path
import subprocess

import pytest


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe expansion rules")
def test_build_paths_belong_to_checkout_with_exclamation_mark(tmp_path):
    root = tmp_path / "Studio!"
    root.mkdir()
    script = Path(__file__).resolve().parents[1] / "build.bat"
    lines = script.read_text(encoding="utf-8").splitlines()
    assignments = [
        line for line in lines[:lines.index('if "%1"=="clean" (')]
        if line.lower().startswith(("setlocal", "set "))
    ]
    probe = root / "paths.bat"
    probe.write_text(
        "\n".join(["@echo off", *assignments, "set REPO", "set DIST", ""]),
        encoding="ascii",
    )
    out = subprocess.check_output(
        ["cmd.exe", "/d", "/u", "/v:off", "/c", "paths.bat"],
        cwd=root, encoding="utf-16-le", timeout=5,
    )
    values = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    assert Path(values["REPO"]) / "build" == root / "build"
    assert Path(values["DIST"]) == root / "dist" / "WhisperTranscriberSuite"
