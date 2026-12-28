"""Native libraries read thread counts before the worker can report errors."""
import os
import subprocess
import sys

import pytest

from core import hardware


@pytest.mark.parametrize("value", [
    "auto", "\u06f2", "", "0", "-1", "1_2", "2.5", "2,0", "1,", "2147483648",
    pytest.param("9" * 5000, id="long"),
])
def test_unusable_thread_counts_are_ignored_together(monkeypatch, caplog, value):
    names = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")
    for name in names:
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    env = hardware.transcription_worker_env()
    assert env["OPENBLAS_NUM_THREADS"] == "4"
    assert all(name not in env for name in names if name != "OPENBLAS_NUM_THREADS")
    assert all(os.environ[name] == value for name in names)
    assert len(caplog.messages) == 1
    assert all(name in caplog.messages[0] for name in names)
    assert "auto" not in caplog.messages[0]


def test_explicit_thread_counts_and_openmp_levels_survive(monkeypatch, caplog):
    valid = {"OMP_NUM_THREADS": " 02, 4 ", "OPENBLAS_NUM_THREADS": "9",
             "MKL_NUM_THREADS": "16", "NUMEXPR_NUM_THREADS": "3"}
    for name, value in valid.items():
        monkeypatch.setenv(name, value)
    env = hardware.transcription_worker_env()
    assert valid.items() <= env.items()
    assert not caplog.messages


def test_only_openmp_permits_a_list(monkeypatch, caplog):
    monkeypatch.setenv("OMP_NUM_THREADS", "2,4")
    monkeypatch.setenv("MKL_NUM_THREADS", "2,4")
    env = hardware.transcription_worker_env()
    assert env["OMP_NUM_THREADS"] == "2,4"
    assert "MKL_NUM_THREADS" not in env
    assert "MKL_NUM_THREADS" in caplog.text and "OMP_NUM_THREADS" not in caplog.text


def test_direct_worker_filters_before_transcriber_import():
    # Stop at the import boundary without loading a model.
    script = """
import os, runpy, sys
class Stop:
    def find_spec(self, fullname, *args):
        if fullname == "core.transcriber":
            assert "OMP_NUM_THREADS" not in os.environ
            assert os.environ["MKL_NUM_THREADS"] == "2"
            sys.exit(0)
sys.meta_path.insert(0, Stop())
runpy.run_module("core.worker", run_name="__main__")
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, timeout=20,
        env=dict(os.environ, OMP_NUM_THREADS="auto", MKL_NUM_THREADS="2"),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr.count(b"OMP_NUM_THREADS") == 1


@pytest.mark.parametrize("bundled", ["ffmpeg", "ffprobe", "yt-dlp", "deno", None])
def test_worker_tool_path_reaches_helpers_and_children(monkeypatch, tmp_path, bundled):
    import shutil
    from core import paths, worker, offline

    names = ("ffmpeg", "ffprobe", "yt-dlp", "deno")
    folder = tmp_path / "فارسی‌ تست 中文" / "bin"
    fallback = tmp_path / "system"
    for root in (fallback, folder):
        root.mkdir(parents=True)
        for name in names:
            if root == folder and name != bundled:
                continue
            tool = root / (name + ".exe" if os.name == "nt" else name)
            tool.touch()
            if root == fallback:
                tool.chmod(0o755)
    monkeypatch.setattr(paths, "bin_dir", lambda: str(folder))
    monkeypatch.setenv("PATH", str(fallback))
    for attr in ("_utf8_stdio", "_install_log_filters", "_begin_session", "_end_session", "_report_background_failure"):
        monkeypatch.setattr(worker, attr, lambda: None)
    monkeypatch.setattr(offline, "install_network_guard", lambda: None)
    expected = os.pathsep.join(map(str, (folder, fallback))) if bundled else str(fallback)
    seen = []

    def run():
        seen.append(os.environ["PATH"])
        seen.extend(os.path.dirname(shutil.which(name) or "") for name in names)
        seen.append(subprocess.check_output(
            [sys.executable, "-c", "import os; print(ascii(os.environ['PATH']))"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), text=True, timeout=20).strip())
        return 0

    monkeypatch.setattr(worker, "_main", run)
    assert worker.main() == 0
    assert seen == [expected, *(str(folder if n == bundled else fallback) for n in names), ascii(expected)]
