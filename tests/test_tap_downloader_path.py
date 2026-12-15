"""Check the personal tap launcher with no global downloader on PATH."""

import os
from pathlib import Path
import subprocess
from textwrap import dedent

import pytest

from core import paths


@pytest.mark.skipif(os.name != "posix", reason="Bash launcher")
@pytest.mark.parametrize("command", ["whisper-transcriber-suite", "whisper-transcribe"])
def test_tap_gui_can_find_its_own_yt_dlp(tmp_path, monkeypatch, command):
    root = Path(__file__).resolve().parents[1]
    formula = (root / "platform/macos/homebrew/whisper-transcriber-suite.rb").read_text(
        encoding="utf-8",
    )
    marker = f'(bin/"{command}").write <<~SH\n'
    launcher = dedent(formula.split(marker, 1)[1].split("\n    SH", 1)[0])
    libexec = tmp_path / "tap prefix/libexec"
    venv = libexec / "venv/bin"
    venv.mkdir(parents=True)
    downloader = venv / "yt-dlp"
    downloader.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    downloader.chmod(0o755)
    # The interpreter stand-in checks the same command lookup as the GUI.
    monkeypatch.setattr(paths, "resource_base", lambda: str(libexec))
    python = venv / "python"
    python.write_text('#!/bin/bash\ncommand -v "$TOOL"\n', encoding="utf-8")
    python.chmod(0o755)
    result = subprocess.run(
        ["/bin/bash", "-c", launcher.replace("#{libexec}", str(libexec))],
        cwd=tmp_path, capture_output=True, text=True, timeout=5,
        env={"PATH": str(tmp_path), "TOOL": paths.bundled_binary("yt-dlp")},
    )
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()).samefile(downloader)
