"""The installed Windows app's sender identity belongs to its shortcuts and GUI."""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import app
from app import desktop_alert
from core import distribution, hub, updates


@pytest.mark.parametrize("platform,store,installed", [
    ("win32", False, True), ("win32", True, True), ("linux", False, True),
    ("win32", False, False),
])
def test_only_the_installer_uses_the_shortcut_identity_before_tk(
        monkeypatch, tmp_path, platform, store, installed):
    monkeypatch.setattr(desktop_alert, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(distribution, "is_store_build", lambda: store)
    monkeypatch.setattr(hub, "resolve_app_dir", lambda: tmp_path)
    if installed:
        (tmp_path / "unins000.exe").touch()
    else:
        (tmp_path / updates.PORTABLE_LAUNCHER).touch()
    shell = Mock()
    register = shell.SetCurrentProcessExplicitAppUserModelID
    register.return_value = 0
    monkeypatch.setattr(desktop_alert.ctypes, "WinDLL", lambda name: shell, raising=False)

    class BeforeTk(Exception):
        pass

    with pytest.raises(BeforeTk):
        app._run_window(Mock(side_effect=BeforeTk), Mock(), None)
    if platform != "win32" or store or not installed:
        register.assert_not_called()
        return
    register.assert_called_once()
    identity, = register.call_args.args
    assert identity and " " not in identity
    for installer in ("installer.iss", "installer_embed.iss"):
        script = (Path(__file__).resolve().parents[2] / installer).read_text(encoding="utf-8")
        launchers = [line for line in script.splitlines()
                     if line.startswith("Name: ") and 'Filename: "{app}' in line]
        assert len(launchers) == 2
        assert all(f'AppUserModelID: "{identity}"' in line for line in launchers)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Shell")
def test_windows_reads_the_identity_back_in_an_isolated_process(tmp_path):
    (tmp_path / "unins000.exe").touch()
    probe = """
import ctypes
import sys
from pathlib import Path
from app import desktop_alert
from core import hub
hub.resolve_app_dir = lambda: Path(sys.argv[1])
desktop_alert.identify_windows_app()
value = ctypes.c_wchar_p()
shell = ctypes.WinDLL("shell32")
assert shell.GetCurrentProcessExplicitAppUserModelID(ctypes.byref(value)) == 0
try:
    assert value.value == "WhisperTranscriberSuite.Desktop"
finally:
    ctypes.WinDLL("ole32").CoTaskMemFree(value)
"""
    subprocess.run([sys.executable, "-c", probe, str(tmp_path)], check=True,
                   cwd=Path(__file__).resolve().parents[2], timeout=60,
                   creationflags=subprocess.CREATE_NO_WINDOW)
