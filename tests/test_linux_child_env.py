"""Launch policy for the Linux-only PyInstaller runtime hook."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

LINUX = Path(__file__).resolve().parents[1] / "platform/linux"


@pytest.mark.parametrize("original", [None, "/opt/می‌روم:/中文"])
def test_child_environment(monkeypatch, original):
    bundle = "/tmp/.mount_می‌روم 中文"
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.setattr(sys, "_MEIPASS", bundle, raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(subprocess, "Popen", subprocess.Popen)
    calls = []
    monkeypatch.setattr(subprocess.Popen, "__init__", lambda self, args, **kw: calls.append(kw))
    monkeypatch.setenv("LD_LIBRARY_PATH", bundle + (":" + original if original else ""))
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    if original:
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", original)
    monkeypatch.setenv("APPIMAGE", "/opt/中文.AppImage")
    monkeypatch.setenv("APPDIR", "/tmp/.mount_می‌روم")
    monkeypatch.setenv("_PYI_ARCHIVE_FILE", sys.executable)
    monkeypatch.setenv("TCL_LIBRARY", "/opt/می‌روم")
    monkeypatch.delenv("TK_LIBRARY", raising=False)
    runpy.run_path(str(LINUX / "rthook_children.py"))
    monkeypatch.setenv("TCL_LIBRARY", os.path.join(bundle, "_tcl_data"))
    monkeypatch.setenv("TK_LIBRARY", os.path.join(bundle, "_tk_data"))
    monkeypatch.setenv("SSL_CERT_FILE", os.path.join(bundle, "certifi", "cacert.pem"))
    monkeypatch.setenv("FONTCONFIG_PATH", bundle + "-other")
    before = os.environ.copy()
    subprocess.Popen(["xdg-open", "中文"])
    external = calls.pop()["env"]
    assert external.get("LD_LIBRARY_PATH") == original
    assert external["TCL_LIBRARY"] == "/opt/می‌روم"
    assert external["FONTCONFIG_PATH"] == bundle + "-other"
    assert not {"APPIMAGE", "APPDIR", "LD_LIBRARY_PATH_ORIG", "TK_LIBRARY", "_PYI_ARCHIVE_FILE", "SSL_CERT_FILE"} & external.keys()
    subprocess.Popen([sys.executable, "--worker"], env=before)
    assert calls.pop()["env"] == os.environ == before
    explicit = {"LD_LIBRARY_PATH": "/opt/private", "SSL_CERT_FILE": "/etc/中文"}
    subprocess.Popen(["ffmpeg"], env=explicit)
    assert calls.pop()["env"] == explicit
    subprocess.Popen(["deno"], env={b"LANG": b"C", b"LD_LIBRARY_PATH": os.fsencode(bundle)})
    assert calls.pop()["env"] == {"LANG": "C"}


@pytest.mark.parametrize("before", [None, "/etc/corporate.pem"])
def test_the_apps_own_ca_file_stays_with_the_app(monkeypatch, before):
    monkeypatch.setattr(os, "environ", {} if before is None else {"REQUESTS_CA_BUNDLE": before})
    monkeypatch.setattr(sys, "_MEIPASS", "/tmp/bundle", raising=False)
    monkeypatch.setattr(subprocess, "Popen", subprocess.Popen)
    calls = []
    monkeypatch.setattr(subprocess.Popen, "__init__", lambda self, args, **kw: calls.append(kw))
    runpy.run_path(str(LINUX / "rthook_children.py"))
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/usr/lib/ssl/cert.pem")  # core.tls_trust at the start of the app
    for env in (None, dict(os.environ)):
        subprocess.Popen(["xdg-open", "/logs"], env=env)
        assert calls.pop()["env"].get("REQUESTS_CA_BUNDLE") == before
    subprocess.Popen([sys.executable, "--worker"])
    assert "env" not in calls.pop()  # a worker inherits the app's choice
    subprocess.Popen(["tool"], env={"REQUESTS_CA_BUNDLE": "/opt/chosen.pem"})
    assert calls.pop()["env"] == {"REQUESTS_CA_BUNDLE": "/opt/chosen.pem"}


def test_hook_wired_only_for_linux():
    assert "rthook_children.py" in (LINUX / "whisper_project_linux.spec").read_text("utf8")
    assert "rthook_children.py" not in (LINUX.parents[1] / "whisper_project_onedir.spec").read_text("utf8")
