"""The Windows source launcher survives a pull that replaces it while it runs."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# Every release up to 2.6.0 pulls inside a block that ends at this byte; cmd then
# reads the pulled launcher from here.
RELEASED_RESUME_OFFSET = 1419


def _launcher() -> bytes:
    text = (ROOT / "run_from_source.bat").read_bytes()
    return text.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


@pytest.mark.parametrize("resume_at", [RELEASED_RESUME_OFFSET, None])
@pytest.mark.skipif(os.name != "nt", reason="cmd.exe launcher")
def test_launcher_replaced_by_its_own_pull_still_starts(tmp_path: Path, resume_at: int | None) -> None:
    """``resume_at`` None: the launcher of this release pulls a different next one."""
    new = _launcher()
    if resume_at is None:
        old = new.replace(b"git pull --ff-only\r\n", b'call "%STUB%"     \r\n')
        assert old != new
        new = b"".join(row for row in new.splitlines(True) if not row.startswith(b"REM "))
    else:
        head = b'@echo off\r\nif 1==1 (\r\n    call "%STUB%"\r\n'
        filler = resume_at - len(head) - len(b")\r\n") - len(b"rem \r\n")
        old = head + b"rem " + b"-" * filler + b"\r\n)\r\n"
        assert len(old) == resume_at
    (tmp_path / "platform/windows").mkdir(parents=True)
    (tmp_path / "platform/windows/source_env.bat").write_bytes(
        b"@echo SETUP_DONE\r\n@exit /b 1\r\n")  # stops the launcher before Python
    (tmp_path / ".git").mkdir()
    launcher = tmp_path / "run_from_source.bat"
    launcher.write_bytes(old)
    (tmp_path / "new.bat").write_bytes(new)
    stub = tmp_path / "stub.cmd"
    stub.write_text(f'@copy /y "{tmp_path / "new.bat"}" "{launcher}" >nul\n', encoding="mbcs")

    result = subprocess.run(
        ["cmd", "/d", "/c", str(launcher)], cwd=tmp_path, env=dict(os.environ, STUB=str(stub)),
        stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert "SETUP_DONE" in result.stdout, (result.stdout, result.stderr)
    assert "not recognized" not in result.stderr
