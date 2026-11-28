"""The Store payload builder decodes git output as UTF-8 whatever the locale is."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
STORE = REPO / "platform/windows/store"

# 'э' (U+044D) is the UTF-8 bytes D1 8D and 0x8D is undefined in Windows'
# cp1252, so a git status that is not decoded as UTF-8 fails on this name.
POISON_NAME = "э.txt"


class SourceRevisionEncodingTests(unittest.TestCase):
    def test_git_status_with_non_ascii_path_decodes_as_utf8(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / "repo"
            repo.mkdir()

            def git(*arguments: str) -> None:
                subprocess.run(["git", "-C", str(repo), *arguments],
                               check=True, capture_output=True)

            git("init")
            git("config", "user.email", "test@example.com")
            git("config", "user.name", "Test")
            git("config", "core.quotepath", "false")
            (repo / "keep.txt").write_text("committed\n", encoding="utf-8")
            git("add", "keep.txt")
            git("commit", "-m", "fixture")
            (repo / POISON_NAME).write_text("untracked\n", encoding="utf-8")
            expected = subprocess.run(
                ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
                check=True, capture_output=True).stdout.rstrip(b"\r\n")
            driver = (
                "import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location('builder', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(module)\n"
                "revision, status = module._source_revision(sys.argv[2])\n"
                "sys.stdout.buffer.write(status.encode('utf-8'))\n"
            )
            # -X utf8=0 reproduces a release machine whose Python still uses the
            # legacy Windows code page instead of UTF-8 mode.
            result = subprocess.run(
                [sys.executable, "-X", "utf8=0", "-c", driver,
                 str(STORE / "build_payload.py"), str(repo)],
                capture_output=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
            self.assertTrue(result.stdout.rstrip(b"\r\n").endswith(expected),
                            f"git status mojibake: {result.stdout!r} vs {expected!r}")


class PyInstallerChildEncodingTests(unittest.TestCase):
    """pyinstaller.log is read back as UTF-8, so the child must write UTF-8."""

    def build(self) -> tuple[dict, list[tuple[list, dict]]]:
        def load(name: str, path: Path):
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module

        payload_builder = load("store_payload_builder_encoding_child", STORE / "build_payload.py")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source"
            (source / "platform/windows/store").mkdir(parents=True)
            (source / "core").mkdir()
            (source / "whisper_project_onedir.spec").write_bytes(
                (REPO / "whisper_project_onedir.spec").read_bytes())
            (source / "platform/windows/store/whisper_project_store.spec").write_bytes(
                (STORE / "whisper_project_store.spec").read_bytes())
            (source / "platform/windows/store/runtime_hook.py").write_text("# hook\n", encoding="utf-8")
            (source / "core/distribution.py").write_text("# policy\n", encoding="utf-8")
            for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
                (source / name).write_bytes((REPO / name).read_bytes())
            (root / "python.exe").write_bytes(b"python fixture")
            (root / "makeappx.exe").write_bytes(b"SDK fixture")
            options = dict(repo_root=source, python=root / "python.exe",
                build_dir=root / "build", dist_dir=root / "dist", work_dir=root / "work",
                makeappx=root / "makeappx.exe", sdk_version="10.0.0.0", download_policy="retain")
            calls = []

            def fake_run(command, **kwargs):
                calls.append((command, kwargs))
                if command[:2] == ["git", "rev-parse"]:
                    return subprocess.CompletedProcess(command, 0, "a" * 40 + "\n", "")
                if command[:2] == ["git", "status"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if command[:2] == ["git", "show"]:
                    return subprocess.CompletedProcess(command, 0, "1794300000\n", "")
                if "-c" in command:
                    probe = json.dumps({"python": "3.11.10", "platform": "win32",
                                        "dependencies": {"pyinstaller": "6.22.3"}})
                    return subprocess.CompletedProcess(command, 0, probe, "")
                payload = options["dist_dir"] / "WhisperTranscriberSuite"
                payload.mkdir(parents=True)
                (payload / "WhisperTranscriberSuite.exe").write_bytes(b"MZfixture")
                (payload / "STORE_BUILD.json").write_bytes(
                    Path(kwargs["env"]["WTS_STORE_MARKER_PATH"]).read_bytes())
                for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
                    (payload / name).write_bytes((source / name).read_bytes())
                return subprocess.CompletedProcess(command, 0)

            with patch.object(payload_builder.subprocess, "run", side_effect=fake_run):
                receipt = payload_builder.build_payload(**options)
        return receipt, calls

    def test_pyinstaller_child_writes_utf8_logs(self):
        # A release machine need not set PYTHONUTF8 itself; the builder must.
        ambient = {key: value for key, value in os.environ.items()
                   if key not in ("PYTHONUTF8", "PYTHONIOENCODING", "PYTHONLEGACYWINDOWSSTDIO")}
        with patch.dict(os.environ, ambient, clear=True):
            receipt, calls = self.build()
        self.assertEqual(receipt["status"], "built")
        command, kwargs = next(call for call in calls if call[0][1:3] == ["-m", "PyInstaller"])
        self.assertEqual(kwargs["env"].get("PYTHONUTF8"), "1")


if __name__ == "__main__":
    unittest.main()
