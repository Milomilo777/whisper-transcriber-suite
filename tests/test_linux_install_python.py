"""Run the installer up to venv creation, isolating it from the host's Python versions."""
from pathlib import Path
import os
import subprocess
import sys

import pytest

from tests.test_linux_update import _bash, _shell_path, _write_script


def _run(tmp_path, versions, explicit="", existing=None, tk=True):
    root = tmp_path / "checkout with spaces"
    source = Path(__file__).resolve().parents[1] / "platform/linux"
    for name in ("install.sh", "launchers.sh"):
        _write_script(root / "platform/linux" / name, (source / name).read_text(encoding="utf-8"))
    (root / "gui.py").touch()
    # The only external command the installer needs before Python is dirname.
    startup = tmp_path / "startup.sh"
    _write_script(startup, 'dirname() { echo "${1%/*}"; }\nPATH="$FAKE_BIN"\n')
    for name, minor in versions.items():
        _write_script(tmp_path / "bin" / name, f"""#!/bin/bash
if [[ $1 == -m && $2 == venv ]]; then echo "venv:${{0##*/}}"; exit 42; fi
if [[ $2 == 'import tkinter' ]]; then exit {0 if tk else 1}; fi
exec "$HOST_PY" -S -c "import sys;sys.version_info=(3,{minor});$2" "${{@:3}}"
""")
    if existing:
        _write_script(root / ".venv/bin/python", f'#!/bin/bash\nexec "$FAKE_BIN/{existing}" "$@"\n')
    return subprocess.run(
        [_bash(), "platform/linux/install.sh"], cwd=root, timeout=20, capture_output=True,
        encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={"HOME": _shell_path(tmp_path), "BASH_ENV": _shell_path(startup), "PYTHON": explicit,
             "HOST_PY": _shell_path(Path(sys.executable)), "FAKE_BIN": _shell_path(tmp_path / "bin")},
    )


@pytest.mark.parametrize("versions,explicit,chosen", [
    ({"python3": 12, "python3.13": 13}, "", "python3"),
    ({"python3": 15, "python3.13": 13, "python3.12": 12}, "", "python3.13"),
    ({"python3": 15, "python3.13": 15, "python3.12": 12, "python3.11": 11}, "", "python3.12"),
    ({"python3": 15, "python3.11": 11, "python3.14": 14}, "", "python3.11"),
    ({"python3.14": 14}, "", "python3.14"),
    ({"python3": 13, "custom python": 15}, "custom python", "custom python"),
])
def test_interpreter_used_for_venv(tmp_path, versions, explicit, chosen):
    result = _run(tmp_path, versions, explicit)
    assert result.returncode == 42, result.stderr
    assert f"venv:{chosen}" in result.stdout.splitlines()
    if explicit:
        assert "3.15" in result.stderr


@pytest.mark.parametrize("versions,explicit", [
    ({"python3": 15}, ""),
    ({"python3": 10}, ""),
    ({"python3": 13}, "missing"),
])
def test_no_usable_interpreter_stops_before_venv(tmp_path, versions, explicit):
    result = _run(tmp_path, versions, explicit)
    assert result.returncode == 1 and "venv:" not in result.stdout
    assert "dnf install python3.13" in result.stderr and "PYTHON=python3.13" in result.stderr


def test_retry_with_stale_venv_preserves_it_and_explains_recovery(tmp_path):
    result = _run(tmp_path, {"python3": 15, "python3.13": 13}, existing="python3")
    assert result.returncode == 1 and "venv:" not in result.stdout
    assert ".venv" in result.stderr and "rename" in result.stderr
    assert (tmp_path / "checkout with spaces/.venv/bin/python").exists()


def test_retry_with_matching_venv_still_works(tmp_path):
    result = _run(tmp_path, {"python3": 13}, existing="python3")
    assert result.returncode == 42, result.stderr


def test_broken_venv_is_not_reused(tmp_path):
    folder = tmp_path / "checkout with spaces/.venv"
    folder.mkdir(parents=True)
    (folder / "pyvenv.cfg").touch()
    result = _run(tmp_path, {"python3": 13})
    assert result.returncode == 1 and "rename" in result.stderr


@pytest.mark.parametrize("versions,package", [
    ({"python3": 13}, "python3-tkinter"),
    ({"python3": 15, "python3.13": 13}, "python3.13-tkinter"),
    ({"python3.13": 13}, "python3.13-tkinter"),
])
def test_fedora_package_of_the_window_library_fits_the_python(tmp_path, versions, package):
    result = _run(tmp_path, versions, tk=False)
    assert result.returncode == 42 and f"dnf install {package}\n" in result.stderr
