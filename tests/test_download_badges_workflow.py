"""Exercise the workflow shell step with a fake generator and a local Git remote."""
import os
import re
from pathlib import Path
import shutil
import subprocess
from textwrap import dedent

import pytest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/download-badges.yml"


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True, timeout=30,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).strip()


@pytest.fixture
def repos(tmp_path):
    bash = shutil.which("bash")
    if os.name == "nt":
        git_bash = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
        if git_bash.is_file():
            bash = str(git_bash)
    if not bash or not shutil.which("git"):
        pytest.skip("Git and Bash are required to exercise the workflow step")

    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    git(tmp_path, "init", "--bare", "--initial-branch=master", str(remote))
    git(tmp_path, "clone", str(remote), str(work))
    git(work, "config", "user.name", "Test Author")
    git(work, "config", "user.email", "test@example.invalid")
    (work / "site").mkdir()
    (work / "site/index.html").write_text('<strong data-auto="downloads">42</strong>', encoding="utf-8")
    git(work, "add", "site/index.html")
    git(work, "commit", "--allow-empty", "-m", "Initial commit")
    git(work, "push", "origin", "master")
    return bash, work, remote


def refresh(repos, extra="", *, event="workflow_dispatch", schedule=""):
    bash, work, _ = repos
    step = dedent(WORKFLOW.read_text(encoding="utf-8").split("        run: |\n", 1)[1])
    generator = dedent('''\
        python() {
          [[ "$1" == -B ]] && shift
          [[ "$1" == tools/download_badges.py && "$2" == test/repo && "$3" == docs/badges ]] || return 10
          mkdir -p -- "$3"
          printf '<svg/>\\n' > "$3/total.svg"
    ''') + f"  {extra}\n}}\n"
    return subprocess.run(
        [bash, "-s"], input=generator + "\n" + step,
        env={**os.environ, "GITHUB_REPOSITORY": "test/repo",
             "GITHUB_EVENT_NAME": event, "SCHEDULE": schedule}, cwd=work,
        text=True, capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def test_workflow_pushes_badges_after_master_advances(repos, tmp_path):
    _, _, remote = repos
    concurrent = tmp_path / "concurrent"
    git(tmp_path, "clone", str(remote), str(concurrent))
    (concurrent / "unrelated.txt").write_text("concurrent change", encoding="utf-8")
    git(concurrent, "add", "unrelated.txt")
    git(concurrent, "-c", "user.name=Test Author", "-c", "user.email=test@example.invalid",
        "commit", "-m", "Concurrent change")
    git(concurrent, "push", "origin", "master")

    result = refresh(repos)
    assert result.returncode == 0, result.stderr
    assert git(remote, "rev-parse", "master^") == git(concurrent, "rev-parse", "HEAD")
    assert git(remote, "diff-tree", "--no-commit-id", "--name-only", "-r", "master") == "docs/badges/total.svg"
    assert git(remote, "log", "-1", "--format=%an %s", "master").startswith("github-actions[bot] [skip ci] ")

    latest = git(remote, "rev-parse", "master")
    noop = refresh(repos)
    assert noop.returncode == 0, noop.stderr
    assert git(remote, "rev-parse", "master") == latest


@pytest.mark.parametrize("extra", ["touch unrelated.txt", "touch unrelated.txt; git add unrelated.txt"])
def test_workflow_refuses_unrelated_changes(repos, extra):
    _, _, remote = repos
    result = refresh(repos, extra)
    assert result.returncode != 0
    assert "outside docs/badges/" in result.stderr
    assert git(remote, "log", "-1", "--format=%s", "master") == "Initial commit"


def test_workflow_does_not_publish_after_generator_failure(repos):
    _, _, remote = repos
    result = refresh(repos, "return 31")
    assert result.returncode == 31
    assert git(remote, "log", "-1", "--format=%s", "master") == "Initial commit"


def test_workflow_refuses_to_replay_a_replaced_master_history(repos):
    _, _, remote = repos
    original = git(remote, "rev-parse", "master")
    replacement = git(remote, "-c", "user.name=Test Author", "-c", "user.email=test@example.invalid",
                      "commit-tree", "master^{tree}", "-m", "Replacement history")
    git(remote, "update-ref", "refs/heads/master", replacement, original)

    result = refresh(repos)
    assert result.returncode != 0
    assert "master history changed" in result.stderr
    assert git(remote, "rev-parse", "master") == replacement


def test_workflow_limits_push_attempts(repos):
    _, _, remote = repos
    # Reject actual pushes at the local remote. A git() shell function can
    # trip Bash 3.2's errexit on an earlier, expected nonzero diff status.
    hook = remote / "hooks" / "pre-receive"
    hook.write_bytes(b"#!/bin/sh\ncat >/dev/null\necho 'simulated rejected push' >&2\nexit 43\n")
    hook.chmod(0o755)
    result = refresh(repos)
    assert result.returncode != 0
    assert result.stderr.count("simulated rejected push") == 3, result.stderr
    assert git(remote, "log", "-1", "--format=%s", "master") == "Initial commit"


@pytest.mark.parametrize("event, schedule, deploy", [
    ("schedule", "23 0 * * *", True),
    ("schedule", "23 2-22/2 * * *", False),
    ("release", "", False),
    ("workflow_dispatch", "23 0 * * *", False),
])
def test_daily_deploy_slot(repos, event, schedule, deploy):
    _, _, remote = repos
    result = refresh(repos, '[[ "$4" == --site && "$5" == site ]] || return 11; echo updated >> site/index.html',
                     event=event, schedule=schedule)
    assert result.returncode == 0, result.stderr
    assert "updated" in git(remote, "show", "master:site/index.html")
    assert git(remote, "log", "-1", "--format=%s").startswith("[skip ci] ") is not deploy
    if deploy:
        # Earlier skipped commits may contain changes even when the daily snapshot is identical.
        tip = git(remote, "rev-parse", "master")
        assert refresh(repos, event=event, schedule=schedule).returncode == 0
        assert git(remote, "rev-parse", "master^") == tip
        assert not git(remote, "log", "-1", "--format=%s").startswith("[skip ci]")


def test_rejects_unrelated_site_page(repos):
    result = refresh(repos, "mkdir -p site/try; touch site/try/index.html")
    assert result.returncode != 0
    assert "outside docs/badges/" in result.stderr


def test_daily_schedule_is_wired_to_the_shell():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert re.findall(r'^    - cron: "([^"]+)"', workflow, re.M) == ["23 0 * * *", "23 2-22/2 * * *"]
    assert "          SCHEDULE: ${{ github.event.schedule }}\n" in workflow
