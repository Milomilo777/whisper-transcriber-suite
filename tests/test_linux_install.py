"""Run the Linux installer with fake Python commands; check what a desktop needs from it."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from tests.test_linux_update import _bash, _shell_path

ROOT = Path(__file__).resolve().parents[1]
STUBS = """
python3() {
    if [[ $1 == -m && $2 == venv ]]; then
        mkdir -p "$3/bin"
        printf 'deactivate() { :; }\\n' > "$3/bin/activate"
    fi
}
python() { [[ "$*" != *sounddevice* ]] || return "$SOUND_STATUS"; }
ffmpeg() { :; }
ffprobe() { :; }
"""


def _install(tmp_path: Path, sound_status: int) -> tuple[str, str]:
    root, home = tmp_path / "app", tmp_path / "home"
    shutil.copytree(ROOT / "platform/linux", root / "platform/linux")
    (root / "gui.py").touch()
    home.mkdir()
    (tmp_path / "stubs.sh").write_text(STUBS, encoding="utf-8", newline="\n")
    bash = _bash()
    path = str(Path(bash).parents[1] / "usr" / "bin") if sys.platform == "win32" else "/usr/bin:/bin"
    done = subprocess.run(
        [bash, "platform/linux/install.sh"], cwd=root, timeout=60, check=True, capture_output=True,
        encoding="utf-8",
        env={"HOME": _shell_path(home), "PATH": path, "SOUND_STATUS": str(sound_status),
             "BASH_ENV": _shell_path(tmp_path / "stubs.sh")},
    )
    entry = home / ".local/share/applications/whisper-transcriber-suite.desktop"
    return done.stderr, entry.read_text(encoding="utf-8")


@pytest.mark.parametrize("status", [0, 1])
def test_installer_names_the_missing_microphone_library(tmp_path, status):
    warnings, _entry = _install(tmp_path, status)
    assert ("sudo apt install libportaudio2" in warnings) == bool(status)
