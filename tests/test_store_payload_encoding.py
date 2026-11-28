"""The Store payload builder decodes git output as UTF-8 whatever the locale is."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
