"""Uninstalling a retired source tree should leave the active one usable."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.skipif(sys.platform != "linux", reason="Linux desktop installer")
@pytest.mark.parametrize("old_name", ["old", "old\nType=Application\nx"])
@pytest.mark.parametrize("install_locale,remove_locale,new_name", [
    ("C", "C", "new checkout"),
    ("C", "C.UTF-8", "new café checkout"),
    ("C.UTF-8", "C", "new café checkout"),
])
def test_old_checkout_does_not_uninstall_new_launchers(tmp_path, old_name, install_locale, remove_locale, new_name):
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
            ["bash", "platform/linux/" + script], cwd=root,
            env={**env, "LC_ALL": install_locale if script == "install.sh" else remove_locale},
            check=True, timeout=10,
        )

    old, new = tmp_path / old_name, tmp_path / new_name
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
    escaped = subprocess.check_output(["bash", "-c", 'printf %q "$1"', "_", str(new)],
                                      env={**env, "LC_ALL": "C"})
    assert all(b"REPO_ROOT=" + escaped in before[path] for path in files[:2])
    assert b"Icon=" + os.fsencode(new) + b"/assets/whisper.png" in before[files[2]]
    run(old, "uninstall.sh")
    assert (new / ".venv/bin/python").is_file()
    assert {path: path.read_bytes() for path in files if path.is_file()} == before
    run(new, "uninstall.sh")
    assert not any(path.exists() for path in files)

    if install_locale == "C.UTF-8":
        # The previous installer quoted paths in its native locale. Recreate
        # its owner line and remove the launcher from a C-locale session.
        quoted = subprocess.check_output(
            ["bash", "-c", 'printf %q "$1"', "_", str(new)], env={**env, "LC_ALL": install_locale},
        )
        files[1].write_bytes(b"#!/usr/bin/env bash\nREPO_ROOT=" + quoted + b"\n")
        run(new, "uninstall.sh")
        assert not files[1].exists()
