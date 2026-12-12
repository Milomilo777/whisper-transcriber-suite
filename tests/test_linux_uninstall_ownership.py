"""Uninstalling a retired source tree should leave the active one usable."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.skipif(sys.platform != "linux", reason="Linux desktop installer")
def test_old_checkout_does_not_uninstall_new_launchers(tmp_path):
    home = tmp_path / "profile"
    home.mkdir()
    source = Path(__file__).resolve().parents[1] / "platform/linux"
    startup = tmp_path / "stub-dependencies.sh"
    startup.write_text(
        """
python3() {
    if [[ $1 == -m && $2 == venv ]]; then
        mkdir -p "$3/bin"
        printf 'deactivate() { :; }\\n' > "$3/bin/activate"
        touch "$3/bin/python"
    fi
}
python() { :; }
ffmpeg() { :; }
ffprobe() { :; }
""",
        encoding="utf-8",
    )
    env = {"HOME": str(home), "PATH": os.defpath, "BASH_ENV": str(startup)}

    def run(root, script):
        subprocess.run(
            ["bash", "platform/linux/" + script], cwd=root, env=env,
            check=True, timeout=10,
        )

    old, new = tmp_path / "old", tmp_path / "new"
    for root in (old, new):
        shutil.copytree(source, root / "platform/linux")
        (root / "gui.py").touch()
        run(root, "install.sh")

    files = [
        home / ".local/bin/whisper-transcriber-suite",
        home / ".local/bin/whisper-transcribe",
        home / ".local/share/applications/whisper-transcriber-suite.desktop",
    ]
    before = {path: path.read_bytes() for path in files}
    assert all(os.fsencode(new) in data for data in before.values())
    run(old, "uninstall.sh")
    assert (new / ".venv/bin/python").is_file()
    assert {path: path.read_bytes() for path in files if path.is_file()} == before
    run(new, "uninstall.sh")
    assert not any(path.exists() for path in files)
