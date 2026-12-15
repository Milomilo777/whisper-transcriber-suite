"""A successful source update should leave new code and an importable GUI."""

import json
from pathlib import Path
import sys

import pytest

from core.updates import update_command
from tests.core.test_update_entrypoint_audit import _fake_py, _layout, _run


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows batch updater")


def test_failed_pull_is_not_a_successful_update(tmp_path):
    source, _, system, env = _layout(tmp_path, "diverged")
    (source / ".git").mkdir()
    # The existing synthetic launcher logs its arguments and rejects any
    # invocation without -3. Its Git invocation cannot contact a remote.
    _fake_py(tmp_path / "_launcher/git.exe", system / "Scripts/python.exe")
    result = _run(source, update_command(source, sys_platform="win32"), env)
    calls = Path(env["WTS_FAKE_PY_LOG"]).read_text().splitlines()
    assert any(json.loads(line)[-2:] == ["pull", "--ff-only"] for line in calls)
    assert len((source / "pip-calls.jsonl").read_text().splitlines()) == 2
    assert (source / "sanity-call.json").is_file()
    assert result.returncode == 1, result.stdout
    assert b"update complete" not in result.stdout


def test_broken_gui_import_fails_verification(tmp_path):
    source, _, _, env = _layout(tmp_path, "no-tk")
    app = source / "app"
    # The shared fixture includes the real lazy package entry point.
    (app / "app.py").write_text("import tkinter\nclass App: pass\n", encoding="utf-8")
    (source / "tkinter.py").write_text(
        'raise ModuleNotFoundError("Tk is missing")\n', encoding="utf-8",
    )
    result = _run(source, update_command(source, sys_platform="win32"), env)
    assert (source / "pip-calls.jsonl").is_file()
    assert b"Tk is missing" in result.stderr
    assert result.returncode == 1, result.stdout
    assert b"update complete" not in result.stdout


def test_missing_git_cannot_report_a_source_update(tmp_path):
    source, _, _, env = _layout(tmp_path, "no git")
    (source / ".git").write_text("gitdir: ../worktree", encoding="utf-8")
    result = _run(source, update_command(source, sys_platform="win32"), env)
    assert b"git is not on PATH" in result.stdout
    assert len((source / "pip-calls.jsonl").read_text().splitlines()) == 2
    assert (source / "sanity-call.json").is_file()
    assert result.returncode == 1, result.stdout
    assert b"update complete" not in result.stdout
