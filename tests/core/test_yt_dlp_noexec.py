"""Onefile yt-dlp needs an executable extraction directory on Linux."""
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from app.services.download_service import DownloadService
from core import js_runtime, server, yt_dlp_update as ydu


@pytest.fixture
def cache(monkeypatch, tmp_path):
    root = tmp_path / "cache with spaces"
    monkeypatch.setattr(ydu, "user_cache_dir", lambda: root)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(os, "ST_NOEXEC", 8, raising=False)
    monkeypatch.setattr(os, "statvfs", lambda path: SimpleNamespace(
        f_flag=10 if Path(path) == tmp_path else 2), raising=False)
    return root


@pytest.mark.parametrize("launch", ["probe", "server", "captions", "plan", "media"])
def test_noexec_launch(monkeypatch, tmp_path, cache, launch):
    seen = []

    def start(cmd, *, env=None, **kw):
        path = Path((env or os.environ)["TMPDIR"])
        assert cache in path.parents and path.is_dir()
        assert os.environ["TMPDIR"] == str(tmp_path)
        if os.name == "posix":
            assert path.stat().st_mode & 0o777 == 0o700
        if launch == "server":
            assert env["HTTPS_PROXY"] == proxy.url and env["NO_PROXY"] == ""
        elif launch != "probe":
            assert env["PYTHONUTF8"] == "1"
        (path / "unfinished").touch()
        seen.append(path)
        return SimpleNamespace(stdout=[], returncode=0, wait=lambda: 0, communicate=lambda **kw: ("", ""))

    monkeypatch.setattr(subprocess, "Popen", start)
    service = DownloadService(SimpleNamespace(entry_file=__file__))
    task = SimpleNamespace(folder=str(tmp_path))
    cmd = ["yt-dlp", "-o", str(tmp_path / "video")]
    if launch == "probe":
        ydu.run_killing_tree(["yt-dlp", "--version"], timeout=5)
    elif launch == "server":
        proxy = SimpleNamespace(url="http://127.0.0.1:1234")
        monkeypatch.setattr(server, "shared_proxy", lambda: proxy)
        monkeypatch.setattr(server.lanfetch, "is_lan_direct_url", lambda url: False)
        monkeypatch.setattr(ydu, "resolve_yt_dlp_path", lambda: "yt-dlp")
        monkeypatch.setattr(js_runtime, "yt_dlp_js_args", lambda path: [])
        with pytest.raises(RuntimeError, match="produced no file"):
            server._download_url("https://example.org/v", str(tmp_path))
    elif launch == "captions":
        service._collect_subtitles(task, cmd, None)
    elif launch == "plan":
        service._plan_pass(task, cmd)
    else:
        monkeypatch.setattr(service, "_plan_pass", lambda *args: None)
        monkeypatch.setattr(service, "_claim_names", lambda *args, **kw: (cmd, None, {}, 0))
        service._run_media_locked(task, cmd, None)
    assert len(seen) == 1 and not seen[0].exists()


@pytest.mark.parametrize("case", ["darwin", "exec", "unknown", "cache_noexec"])
def test_environment_unchanged(monkeypatch, cache, case):
    if case == "darwin":
        monkeypatch.setattr(sys, "platform", "darwin")
    elif case == "unknown":
        monkeypatch.setattr(os, "statvfs", lambda _: (_ for _ in ()).throw(OSError()))
    else:
        monkeypatch.setattr(os, "statvfs", lambda _: SimpleNamespace(f_flag=2 if case == "exec" else 8))
    original = {"TMPDIR": os.environ["TMPDIR"]}
    with ydu.child_environment(original) as env:
        assert env is original and env["TMPDIR"] == os.environ["TMPDIR"]
    if case != "cache_noexec":
        assert not cache.exists()


def test_noexec_cleanup_on_error(cache):
    with pytest.raises(OSError, match="launch failed"), ydu.child_environment() as env:
        path = Path(env["TMPDIR"])
        assert cache in path.parents and path.exists()
        raise OSError("launch failed")
    assert not path.exists()
