"""A source reinstall must not delete the Python it is about to invoke."""

import os
from pathlib import Path
import subprocess

import pytest


@pytest.mark.skipif(os.name != "posix", reason="Bash installer")
def test_source_reinstall_preserves_interpreter_on_failed_rebuild(tmp_path):
    relative = Path("platform/macos/install.command")
    source = (Path(__file__).resolve().parents[1] / relative).read_text(encoding="utf-8")
    setup, boundary, _ = source.partition('. "$VENV/bin/activate"')
    assert boundary
    script = tmp_path / relative
    script.parent.mkdir(parents=True)
    script.write_text("xattr() { :; }\n" + setup, encoding="utf-8")
    (tmp_path / "gui.py").touch()
    selected = tmp_path / ".venv/bin/python"
    selected.parent.mkdir(parents=True)
    selected.write_text(
        '#!/bin/sh\n'
        'case "$2" in\n'
        '  *version_info*) echo 3.11 ;;\n'
        '  *executable*) echo "$0" ;;\n'
        '  *TkVersion*) echo 8.6 ;;\n'
        '  *) exit 1 ;;\n'
        'esac\n',
        encoding="utf-8",
    )
    selected.chmod(0o755)
    original = selected.read_bytes()
    result = subprocess.run(
        ["/bin/bash", str(script)], cwd=tmp_path, capture_output=True,
        env={"HOME": str(tmp_path), "PYTHON": str(selected), "PATH": "/usr/bin:/bin"},
    )
    assert result.returncode != 0
    assert b"outside" in result.stderr
    assert selected.is_file(), result.stderr
    assert selected.read_bytes() == original
