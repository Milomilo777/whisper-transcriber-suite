"""Run the Linux updater with fake Git and virtualenv commands only."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest


def _bash() -> str:
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            # Git for Windows exposes git.exe from cmd/, bin/ or ucrt64/bin/.
            for parent in Path(git).parents:
                candidate = parent / "bin" / "bash.exe"
                if candidate.is_file():
                    return str(candidate)
        pytest.skip("Git Bash is required to exercise the Linux updater on Windows")
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Bash is required to exercise the Linux updater")
    return bash


def _shell_path(path: Path) -> str:
    value = path.as_posix()
    if os.name == "nt":
        return f"/{value[0].lower()}{value[2:]}"
    return value


def _write_script(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(0o755)


@pytest.fixture
def run_update(tmp_path):
    bash = _bash()
    root = tmp_path / "checkout with spaces"
    script = root / "platform" / "linux" / "update.sh"
    source = Path(__file__).resolve().parents[1] / "platform/linux"
    for name in ("update.sh", "launchers.sh"):
        _write_script(script.with_name(name), (source / name).read_text(encoding="utf-8"))
    home = tmp_path / "home"
    home.mkdir()
    (root / "requirements.txt").write_text("", encoding="utf-8")
    trace = tmp_path / "trace.txt"
    fake_bin = tmp_path / "fake-bin"
    _write_script(fake_bin / "git", """#!/bin/bash
printf 'git:%s\\n' "$*" >> "$TRACE_FILE"
exit "$GIT_RESULT"
""")
    python = root / ".venv/bin/python"
    _write_script(python, """#!/bin/bash
printf 'python:%s\\n' "$*" >> "$TRACE_FILE"
if [ "$PIP_FAIL_AT" = wheel ] && [ "${*: -1}" = wheel ]; then exit 23; fi
if [ "$PIP_FAIL_AT" = requirements ] && [ "${*: -1}" = yt-dlp ]; then exit 23; fi
if [ "$PIP_FAIL_AT" = models ] && [ "${*: -1}" = diarization-embedding ]; then exit 1; fi
""")
    _write_script(root / ".venv/bin/activate", """printf 'activate\\n' >> "$TRACE_FILE"
export PATH="$FAKE_VENV_BIN:$PATH"
deactivate() { printf 'deactivate\\n' >> "$TRACE_FILE"; }
""")
    startup = tmp_path / "fake-commands.sh"
    _write_script(startup, """git() { "$FAKE_GIT" "$@"; }
python() { "$FAKE_PYTHON" "$@"; }
""")

    def run(*, checkout="directory", git_result=0, venv=True, pip_fail_at="none"):
        if checkout == "directory":
            (root / ".git").mkdir()
        elif checkout == "file":
            (root / ".git").write_text("gitdir: unused\n", encoding="utf-8")
        if not venv:
            python.unlink()
        env = {
            **os.environ,
            "HOME": _shell_path(home),
            "PATH": f"{_shell_path(fake_bin)}:/usr/bin:/bin",
            "TRACE_FILE": _shell_path(trace),
            "FAKE_VENV_BIN": _shell_path(python.parent),
            "FAKE_GIT": _shell_path(fake_bin / "git"),
            "FAKE_PYTHON": _shell_path(python),
            "GIT_RESULT": str(git_result),
            "PIP_FAIL_AT": pip_fail_at,
            # Bind exact fake commands, independent of Git Bash's PATH setup.
            "BASH_ENV": _shell_path(startup),
            "ENV": "",
        }
        result = subprocess.run(
            [bash, "--noprofile", "--norc", _shell_path(script)],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            cwd=tmp_path, env=env, capture_output=True, text=True,
            encoding="utf-8", timeout=10,
        )
        events = trace.read_text(encoding="utf-8").splitlines() if trace.exists() else []
        return result, events

    return run


@pytest.mark.parametrize("checkout", ["directory", "file"])
def test_failed_pull_stops_before_virtualenv_activation(run_update, checkout):
    result, events = run_update(checkout=checkout, git_result=37)
    assert result.returncode == 37
    assert events == ["git:pull --ff-only"]
    assert "dependencies updated" not in result.stdout


@pytest.mark.parametrize("checkout", ["directory", "file", "none"])
def test_successful_update_preserves_dependency_steps(run_update, checkout):
    result, events = run_update(checkout=checkout)
    assert result.returncode == 0, result.stderr
    if checkout != "none":
        assert events.pop(0) == "git:pull --ff-only"
    assert events[0:2] == ["activate", "python:-m pip install --upgrade pip wheel"]
    assert events[2].startswith("python:-m pip install --upgrade -r ")
    assert events[2].endswith("/requirements.txt yt-dlp")
    assert events[3].endswith("--select diarization-segmentation --select diarization-embedding")
    assert events[4:] == ["deactivate"]
    assert "dependencies updated" in result.stdout


def test_the_update_ends_well_without_the_speaker_label_models(run_update):
    result, events = run_update(pip_fail_at="models")
    assert result.returncode == 0 and events[-1] == "deactivate"
    assert "speaker labels stay off" in result.stderr and "dependencies updated" in result.stdout


def _old_install(tmp_path, own, legacy):
    """Exact install.sh outputs from v2.5.1 (literal paths) or v2.7.0 (quoted paths)."""
    root = tmp_path / ("checkout with spaces" if own else "another checkout")
    entry = tmp_path / "home/.local/share/applications/whisper-transcriber-suite.desktop"
    gui, cli = (tmp_path / "home/.local/bin" / name for name in ("whisper-transcriber-suite", "whisper-transcribe"))
    repo = _shell_path(root)
    quoted = repo.replace(" ", "\\ ")
    _write_script(entry, f"""[Desktop Entry]
Type=Application
Name=Whisper Transcriber Suite
Comment=Offline transcription + subtitle downloader
Exec="{_shell_path(gui)}"
Icon={repo}/assets/whisper.png
Terminal=false
Categories=AudioVideo;Audio;Utility;
""")
    for path, arg in ((gui, ""), (cli, "transcribe ")):
        if legacy:
            body = (f'export PATH="{repo}/bin:{repo}/.venv/bin:$PATH"\n'
                    f'exec "{repo}/.venv/bin/python" "{repo}/gui.py" {arg}"$@"\n')
        else:
            body = (f'REPO_ROOT={quoted}\nVENV={quoted}/.venv\n'
                    'export PATH="$REPO_ROOT/bin:$VENV/bin:$PATH"\n'
                    f'exec "$VENV/bin/python" "$REPO_ROOT/gui.py" {arg}"$@"\n')
        _write_script(path, "#!/usr/bin/env bash\n" + body)
    return root, entry, gui, cli


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("own", [True, False])
def test_update_refreshes_only_the_launchers_of_its_own_checkout(run_update, tmp_path, own, legacy):
    """An installation made before the window had a class keeps a grey dock icon otherwise."""
    root, entry, gui, cli = _old_install(tmp_path, own, legacy)
    owner = "REPO_ROOT=" + _shell_path(root).replace(" ", "\\ ")
    before = {path: path.read_text(encoding="utf-8") for path in (entry, gui, cli)}

    result, _events = run_update()
    assert result.returncode == 0, result.stderr
    after = {path: path.read_text(encoding="utf-8") for path in before}
    if not own:
        assert after == before
        return
    assert "StartupWMClass=Whispertranscribersuite" in after[entry].splitlines()
    assert f"Icon={_shell_path(root)}/assets/whisper.png" in after[entry].splitlines()
    assert after[gui].splitlines()[1:] == [
        owner, owner.replace("REPO_ROOT=", "VENV=") + "/.venv", 'export PATH="$REPO_ROOT/bin:$VENV/bin:$PATH"',
        'exec "$VENV/bin/python" "$REPO_ROOT/gui.py" "$@"']
    assert after[cli] == after[gui].replace('gui.py" ', 'gui.py" transcribe ')


@pytest.mark.parametrize("legacy", [True, False])
def test_update_preserves_local_launcher_changes(run_update, tmp_path, legacy):
    _, entry, gui, cli = _old_install(tmp_path, True, legacy)
    entry.write_bytes(entry.read_bytes() + b"NoDisplay=true\n")
    override = 'export WTS_PROFILE_DIR="$HOME/نمایه"\ntouch "$HOME/executed"\n'
    gui.write_bytes(gui.read_bytes().replace(b"exec ", override.encode() + b"exec "))
    cli.write_bytes(cli.read_bytes() + b"\n")
    before = {path: path.read_bytes() for path in (entry, gui, cli)}
    result, _events = run_update()
    assert result.returncode == 0, result.stderr
    assert {path: path.read_bytes() for path in before} == before
    assert not (tmp_path / "home/executed").exists()


def test_update_checks_each_launcher_independently(run_update, tmp_path):
    _, entry, gui, cli = _old_install(tmp_path, True, True)
    gui.write_bytes(cli.read_bytes())  # A valid generated command in the wrong location.
    before = gui.read_bytes()
    result, _events = run_update()
    assert result.returncode == 0, result.stderr
    assert gui.read_bytes() == before
    assert b"StartupWMClass=Whispertranscribersuite\n" in entry.read_bytes()
    assert b"REPO_ROOT=" in cli.read_bytes()


@pytest.mark.parametrize("fail_replace", [True, False])
def test_refresh_does_not_truncate_linked_or_unreplaceable_files(run_update, tmp_path, fail_replace):
    _, entry, gui, cli = _old_install(tmp_path, True, True)
    paths = (entry, gui, cli)
    before = {path: path.read_bytes() for path in paths}
    for path in paths:
        os.link(path, tmp_path / path.name)
    if fail_replace:
        with (tmp_path / "fake-commands.sh").open("a", encoding="utf-8", newline="\n") as startup:
            startup.write("mv() { return 23; }\n")
    result, _events = run_update()
    assert result.returncode == (23 if fail_replace else 0), result.stderr
    assert {path: (tmp_path / path.name).read_bytes() for path in paths} == before
    assert all((path.read_bytes() == before[path]) == fail_replace for path in paths)
    assert set(p for p in (tmp_path / "home").rglob("*") if p.is_file()) == set(paths)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs folder permissions that bind this user")
def test_a_read_only_folder_does_not_fail_the_update(run_update, tmp_path):
    _, entry, gui, cli = _old_install(tmp_path, True, True)
    before = entry.read_bytes()
    entry.parent.chmod(0o555)
    try:
        result, _events = run_update()
    finally:
        entry.parent.chmod(0o755)
    assert result.returncode == 0 and "cannot write to" in result.stderr
    assert entry.read_bytes() == before and b"REPO_ROOT=" in gui.read_bytes()


def test_refresh_preserves_an_edit_during_staging(run_update, tmp_path):
    _, entry, gui, cli = _old_install(tmp_path, True, True)
    before = {path: path.read_bytes() for path in (entry, gui, cli)}
    with (tmp_path / "fake-commands.sh").open("a", encoding="utf-8", newline="\n") as startup:
        startup.write('chmod() { command chmod "$@"; echo "# edit" >> "${1#--reference=}"; }\n')
    result, _events = run_update()
    assert result.returncode == 0, result.stderr
    for path, original in before.items():
        assert path.read_bytes() == original + b"# edit\n"
    assert set(p for p in (tmp_path / "home").rglob("*") if p.is_file()) == set(before)


def test_update_adds_no_launcher_that_is_not_there(run_update, tmp_path):
    result, _events = run_update()
    assert result.returncode == 0, result.stderr
    assert not list((tmp_path / "home").iterdir())


def test_missing_virtualenv_retains_failure(run_update):
    result, events = run_update(venv=False)
    assert result.returncode == 1
    assert events == ["git:pull --ff-only"]
    assert "no virtualenv found" in result.stderr


@pytest.mark.parametrize("pip_fail_at", ["wheel", "requirements"])
def test_dependency_failure_retains_exit_status(run_update, pip_fail_at):
    result, events = run_update(pip_fail_at=pip_fail_at)
    assert result.returncode == 23
    assert events[:2] == ["git:pull --ff-only", "activate"]
    assert len(events) == (3 if pip_fail_at == "wheel" else 4)
    assert all(event.startswith("python:-m pip install --upgrade ") for event in events[2:])
    assert "dependencies updated" not in result.stdout
