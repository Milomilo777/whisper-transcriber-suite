"""Run the Linux installer with fake Python commands; check what a desktop needs from it."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import sys
import tkinter as tk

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
python() {
    [[ "$*" != *sounddevice* ]] || return "$SOUND_STATUS"
    [[ "$*" != *diarization* ]] || { echo "models: $*" >&2; return "$SOUND_STATUS"; }
}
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


@pytest.mark.parametrize("status", [0, 1])
def test_installer_fetches_the_speaker_label_models(tmp_path, status):
    # Nothing did, so speaker labels never worked; without a network the installation still ends well.
    warnings, _entry = _install(tmp_path, status)
    called = next(line for line in warnings.splitlines() if line.startswith("models: "))
    root = _shell_path(tmp_path / "app")
    assert called.split()[1:] == [f"{root}/tools/fetch_windows_build_deps.py", "--root", root,
                                  "--select", "diarization-segmentation", "--select", "diarization-embedding"]
    assert ("speaker labels stay off" in warnings) == bool(status)


def test_desktop_entries_match_the_window_class(tmp_path, monkeypatch):
    from app import app as gui

    seen: list[dict[str, str]] = []

    class Stop(Exception):
        pass

    def init(self, *args, **kwargs):
        seen.append(kwargs)
        raise Stop

    monkeypatch.setattr(tk.Tk, "__init__", init)
    for platform in ("linux", "win32", "darwin"):
        monkeypatch.setattr(sys, "platform", platform)
        with pytest.raises(Stop):
            gui.App()
    monkeypatch.undo()
    assert seen == [{"className": "Whispertranscribersuite"}, {}, {}]

    check = (ROOT / "platform/linux/check_container.sh").read_text(encoding="utf-8")
    assert f"--class '^{seen[0]['className']}$'" in check
    line = f"StartupWMClass={seen[0]['className']}"
    assert line in _install(tmp_path, 0)[1].splitlines()
    build = (ROOT / "platform/linux/build_appimage.sh").read_text(encoding="utf-8")
    image_entry = re.search(r"<<'DESKTOP'\n(.*?)\nDESKTOP\n", build, re.S)
    assert image_entry and line in image_entry.group(1).splitlines()


def test_linux_media_handlers():
    linux = ROOT / "platform/linux"
    for script in ("launchers.sh", "build_appimage.sh"):
        text = (linux / script).read_text(encoding="utf-8")
        assert "MimeType=audio/mpeg;" in text and "video/mp4;" in text
        assert " %F" in text
