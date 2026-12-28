"""Tests for core.optional_deps (on-demand optional dependency mechanism)."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import optional_deps

from tests.timing import HANG_TIMEOUT


@pytest.mark.parametrize("first_feature", ["voice_clone", "nvidia_asr"])
@pytest.mark.parametrize("resource", [
    "numpy-2.4.6.dist-info/licenses/numpy/fft/pocketfft",
    "numpy.egg-info/licenses",
    "numpy-2.4.6.data/data",
    "_sounddevice_data/portaudio-binaries/.github",
    "assets/fonts",
    "google/cloud/speech/resources/deep/assets",
    "google/cloud/.github",
])
def test_optional_wheel_reinstall_replaces_resources_and_preserves_namespaces(
    monkeypatch, tmp_path, resource, first_feature,
):
    deps = optional_deps
    dest = tmp_path / "pylibs"
    monkeypatch.setattr(deps, "extras_dir", lambda: str(dest))
    monkeypatch.setattr(deps, "can_install", lambda: True)
    feature_module = {"voice_clone": "omnivoice", "nvidia_asr": "transformers"}
    monkeypatch.setattr(deps, "is_available", lambda feature: (dest / feature_module[feature]).is_dir())
    monkeypatch.setattr(deps.offline, "is_offline", lambda: False)
    monkeypatch.setattr(deps, "_has_room", lambda *args: True)
    old_resource = "assets/images" if resource == "assets/fonts" else resource
    installs = iter([
        [f"{old_resource}/obsolete.txt", f"{feature_module[first_feature]}/__init__.py",
         "torch/obsolete.py", "nvidia/cudnn/__init__.py",
         "google/cloud/storage/__init__.py"],
        [f"{resource}/LICENSE.txt", "omnivoice/__init__.py", "torch/current.py", "nvidia/cublas/__init__.py"],
    ])

    def pip(cmd, **kwargs):
        stage = Path(cmd[cmd.index("--target") + 1])
        for name in ["torch/__init__.py", *next(installs)]:
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"package bytes")
        if resource.startswith("_sounddevice_data/"):
            (stage / "_sounddevice_data" / "__init__.py").touch()
        return SimpleNamespace(stdout=iter(()), returncode=0, wait=lambda timeout=None: 0)

    messages = []
    monkeypatch.setattr(deps.subprocess, "Popen", pip)
    assert deps.install(first_feature, force=True, log_cb=messages.append), messages
    assert deps.install("voice_clone", force=(first_feature == "voice_clone"), log_cb=messages.append), messages
    assert (dest / resource / "LICENSE.txt").is_file()
    assert not (dest / old_resource / "obsolete.txt").exists()
    assert (dest / "torch/current.py").is_file()
    assert not (dest / "torch/obsolete.py").exists()
    assert (dest / "nvidia/cudnn/__init__.py").is_file()
    assert (dest / "nvidia/cublas/__init__.py").is_file()
    assert (dest / "google/cloud/storage/__init__.py").is_file()
    assert not (dest / deps._ROLLBACK_RECORD).exists()


def test_declared_namespace_journal_recovers_hidden_and_max_depth_units(tmp_path):
    deps = optional_deps
    staging, final = tmp_path / "staging", tmp_path / "pylibs"
    hidden = Path("google/cloud/.github")
    deep = Path("google/cloud/speech/resources")
    parents = deep.parents[:3]
    for root, marker in ((staging, b"staged"), (final, b"original")):
        for namespace in (*parents, deep):
            pkg = root / namespace
            pkg.mkdir(parents=True, exist_ok=True)
            (pkg / "__init__.py").write_text("# pkgutil.extend_path", encoding="utf-8")
        (root / hidden).mkdir()
        (root / hidden / "marker").write_bytes(marker)
        (root / deep / "marker").write_bytes(marker)

    units = deps._merge_units(str(staging), str(final))
    entries = {Path(dst).relative_to(final).as_posix(): True for _, dst in units}
    assert set(entries) == {hidden.as_posix(), deep.as_posix(),
                            *((parent / "__init__.py").as_posix() for parent in parents)}
    pid = os.getpid()
    deps._write_rollback_record(str(final), entries, pid)
    for affected in (hidden, deep):
        dest = deps._rollback_dest(str(final), affected.as_posix())
        os.rename(dest, deps._merge_path(dest, "bak", pid))

    assert deps._recover_install(str(final), None) == (True, 2)
    assert (final / hidden / "marker").read_bytes() == b"original"
    assert (final / deep / "marker").read_bytes() == b"original"
    assert not (final / deps._ROLLBACK_RECORD).exists()


def test_sequential_nvidia_wheels_share_native_bin_and_lib(monkeypatch, tmp_path):
    deps = optional_deps
    dest = tmp_path / "pylibs"
    monkeypatch.setattr(deps, "extras_dir", lambda: str(dest))
    monkeypatch.setattr(deps, "can_install", lambda: True)
    monkeypatch.setattr(deps.offline, "is_offline", lambda: False)
    monkeypatch.setattr(deps, "_has_room", lambda *args: True)
    modules = {"nvidia_asr": "transformers", "voice_clone": "omnivoice"}
    monkeypatch.setattr(deps, "is_available", lambda feature: (dest / modules[feature]).is_dir())
    wheels = iter([("transformers", "runtime", b"first wheel"),
                   ("omnivoice", "blas", b"second wheel")])

    def pip(cmd, **kwargs):
        stage = Path(cmd[cmd.index("--target") + 1])
        module, library, data = next(wheels)
        entries = [f"{module}/__init__.py", f"nvidia/cu13/bin/{library}.dll",
                   f"nvidia/cu13/lib/{library}.lib", "nvidia/cu13/bin/common.dll"]
        for name in entries:
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return SimpleNamespace(stdout=iter(()), returncode=0, wait=lambda timeout=None: 0)

    monkeypatch.setattr(deps.subprocess, "Popen", pip)
    assert deps.install("nvidia_asr", force=True)
    assert deps.install("voice_clone")
    cu13 = dest / "nvidia" / "cu13"
    assert (cu13 / "bin/runtime.dll").read_bytes() == b"first wheel"
    assert (cu13 / "lib/runtime.lib").read_bytes() == b"first wheel"
    assert (cu13 / "bin/blas.dll").read_bytes() == b"second wheel"
    assert (cu13 / "lib/blas.lib").read_bytes() == b"second wheel"
    assert (cu13 / "bin/common.dll").read_bytes() == b"second wheel"
    assert not (dest / deps._ROLLBACK_RECORD).exists()


@pytest.mark.parametrize("locked", [False, True])
@pytest.mark.parametrize("phase", ["publish", "verify"])
def test_failed_merge_restores_or_retains_every_displaced_package(monkeypatch, tmp_path, locked, phase):
    deps = optional_deps
    dest = tmp_path / "pylibs"
    package = dest / "bigpkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("# original", encoding="utf-8")
    (package / "version.py").write_text("# original version", encoding="utf-8")
    later = dest / "zzlater.py"
    later.write_text("# original later module", encoding="utf-8")
    monkeypatch.setattr(deps, "extras_dir", lambda: str(dest))
    monkeypatch.setattr(deps, "can_install", lambda: True)
    monkeypatch.setattr(deps, "is_available", lambda feature: False)
    monkeypatch.setattr(deps.offline, "is_offline", lambda: False)
    monkeypatch.setattr(deps, "_has_room", lambda *args: True)

    def pip(cmd, **kwargs):
        stage = Path(cmd[cmd.index("--target") + 1])
        new = stage / "bigpkg"
        new.mkdir()
        (new / "__init__.py").write_text("# new", encoding="utf-8")
        (new / "new_only.py").write_text("# complete new module", encoding="utf-8")
        (new / "locked.pyd").touch()
        (stage / "created.py").touch()
        (stage / "zzlater.py").touch()
        return SimpleNamespace(stdout=iter(()), returncode=0, wait=lambda timeout=None: 0)

    replace = os.replace

    def publish(src, dst):
        if phase == "publish" and Path(dst) == later and ".merge-" in Path(src).name:
            raise PermissionError("later package could not be published")
        if locked and Path(src) == package and ".rollback-new-" in Path(dst).name:
            raise PermissionError("Windows cannot move the loaded package either")
        return replace(src, dst)

    remove = deps._rm

    def partially_remove(path):
        if locked and Path(path) == package:
            (package / "__init__.py").unlink(missing_ok=True)
            return  # Windows can leave a directory with a loaded extension behind.
        return remove(path)

    monkeypatch.setattr(deps.subprocess, "Popen", pip)
    monkeypatch.setattr(deps.os, "replace", publish)
    monkeypatch.setattr(deps, "_rm", partially_remove)
    assert not deps.install("alignment")
    assert later.read_text(encoding="utf-8") == "# original later module"
    assert not (dest / "created.py").exists()
    if not locked:
        assert (package / "version.py").read_text(encoding="utf-8") == "# original version"
        return

    backup = dest / f".bigpkg.bak-{os.getpid()}"
    assert (backup / "version.py").is_file()
    assert (package / "__init__.py").read_text(encoding="utf-8") == "# new"
    assert (package / "new_only.py").is_file()
    assert (package / "locked.pyd").is_file()
    monkeypatch.setattr(deps, "is_available", lambda feature: True)
    monkeypatch.setattr(deps.subprocess, "Popen", lambda *a, **kw: pytest.fail("must refuse retry"))
    logs = []
    assert not deps.install("alignment", log_cb=logs.append)
    assert any("move" in line and str(package) in line for line in logs)
    monkeypatch.setattr(deps, "_pid_alive", lambda pid: False)
    assert deps.sweep_install_leftovers() == (0, 0)
    assert (backup / "version.py").is_file()

    package.rename(dest.parent / "quarantined-package")
    assert deps.sweep_install_leftovers() == (1, 0)
    assert (package / "version.py").read_text(encoding="utf-8") == "# original version"


def test_packages_for_known_features():
    assert optional_deps.packages_for("alignment") == ["stable-ts"]
    assert optional_deps.packages_for("whisper_backend") == ["openai-whisper"]


def test_packages_for_unknown_feature_is_empty():
    assert optional_deps.packages_for("nope") == []


def test_extras_dir_ends_in_pylibs():
    assert optional_deps.extras_dir().replace("\\", "/").endswith("/pylibs")


def test_is_available_unknown_feature_is_false():
    # An unknown feature has no module to probe → never available, no raise.
    assert optional_deps.is_available("definitely-not-a-real-feature") is False


def test_install_unknown_feature_is_noop_false():
    # No packages → nothing to install, returns False without spawning pip.
    assert optional_deps.install("nope") is False


class _FakeHangingProc:
    """A pip process that never finishes on its own (simulates a stalled
    PyPI / proxy black-hole) but exits cleanly once terminated."""

    def __init__(self):
        self.stdout = iter(())  # pump thread exits immediately
        self.returncode = None
        self._killed = False

    def wait(self, timeout=None):
        if self._killed:
            self.returncode = -9
            return self.returncode
        raise subprocess.TimeoutExpired(cmd="pip", timeout=timeout or 0.0)

    def terminate(self):
        self._killed = True

    def kill(self):
        self._killed = True


def test_install_cancel_terminates_pip_and_cleans_staging(monkeypatch, tmp_path):
    """[11]: a cancelled install must terminate pip, return False, and leave
    no half-written staging tree behind."""
    final = tmp_path / "pylibs"
    monkeypatch.setattr(optional_deps, "extras_dir", lambda: str(final))
    monkeypatch.setattr(optional_deps, "is_available", lambda feat: False)

    staged: dict = {}
    real_mkdtemp = optional_deps.tempfile.mkdtemp

    def rec_mkdtemp(*a, **k):
        p = real_mkdtemp(*a, **k)
        staged["path"] = p
        return p

    monkeypatch.setattr(optional_deps.tempfile, "mkdtemp", rec_mkdtemp)
    monkeypatch.setattr(
        optional_deps.subprocess, "Popen", lambda *a, **k: _FakeHangingProc()
    )

    ev = threading.Event()
    ev.set()  # pre-cancelled: the first poll iteration aborts
    ok = optional_deps.install("alignment", cancel_event=ev, timeout=60)

    assert ok is False
    assert "path" in staged
    assert not os.path.exists(staged["path"]), "staging tree must be cleaned up"


def test_install_timeout_aborts(monkeypatch, tmp_path):
    """[11]: a stalled pip is bounded by the timeout, not left to hang."""
    final = tmp_path / "pylibs"
    monkeypatch.setattr(optional_deps, "extras_dir", lambda: str(final))
    monkeypatch.setattr(optional_deps, "is_available", lambda feat: False)
    monkeypatch.setattr(
        optional_deps.subprocess, "Popen", lambda *a, **k: _FakeHangingProc()
    )
    # timeout=0 → the deadline is immediately in the past on the first poll.
    # (DEFAULT path uses a real 1800s cap; 0 disables only the deadline, so
    # pass a tiny positive value to exercise the timeout branch.)
    ok = optional_deps.install("alignment", timeout=0.01)
    assert ok is False


def test_install_refuses_in_a_frozen_app_without_running_pip(monkeypatch):
    """A PyInstaller .app has no pip: sys.executable is the app itself."""
    import sys

    from core import optional_deps

    monkeypatch.setattr(sys, "frozen", True, raising=False)

    def _no_popen(*_a, **_k):
        raise AssertionError("pip must not be started in a frozen app")

    monkeypatch.setattr(optional_deps.subprocess, "Popen", _no_popen)
    logged: list[str] = []
    assert optional_deps.can_install() is False
    assert optional_deps.install("alignment", log_cb=logged.append) is False
    assert logged == [optional_deps.FROZEN_INSTALL_MESSAGE]


# --- C2.51b M5: free disk space is checked before pip runs -----------------


def _usage(free_mb: float):
    import types

    return types.SimpleNamespace(total=10 ** 12, used=0, free=int(free_mb * 1024 * 1024))


def test_install_refuses_a_full_disk_before_pip(monkeypatch, tmp_path):
    final = tmp_path / "pylibs"
    monkeypatch.setattr(optional_deps, "extras_dir", lambda: str(final))
    monkeypatch.setattr(optional_deps, "is_available", lambda feat: False)
    monkeypatch.setattr(optional_deps, "can_install", lambda: True)
    monkeypatch.setattr(optional_deps.offline, "is_offline", lambda *a, **k: False)
    monkeypatch.setattr(optional_deps.shutil, "disk_usage", lambda _p: _usage(1000))

    def _no_popen(*_a, **_k):
        raise AssertionError("pip must not start on a full disk")

    monkeypatch.setattr(optional_deps.subprocess, "Popen", _no_popen)
    lines: list[str] = []
    assert optional_deps.install("alignment", log_cb=lines.append) is False
    assert any("Not enough free disk space" in line and str(final) in line for line in lines)


class _FinishedProc:
    """pip that already ran: it wrote a package into the staging dir."""

    def __init__(self, staging: str) -> None:
        pkg = os.path.join(staging, "bigpkg")
        os.makedirs(pkg)
        with open(os.path.join(pkg, "__init__.py"), "wb") as f:
            f.write(b"x" * (3 * 1024 * 1024))
        self.stdout = iter(())
        self.returncode = 0

    def wait(self, timeout=None):
        return 0


def test_merge_is_refused_when_the_staged_tree_does_not_fit(monkeypatch, tmp_path):
    final = tmp_path / "pylibs"
    monkeypatch.setattr(optional_deps, "extras_dir", lambda: str(final))
    monkeypatch.setattr(optional_deps, "is_available", lambda feat: False)
    monkeypatch.setattr(optional_deps, "can_install", lambda: True)
    monkeypatch.setattr(optional_deps.offline, "is_offline", lambda *a, **k: False)
    monkeypatch.setattr(optional_deps, "_FEATURE_SIZE_MB", {"alignment": 1})
    # Room for the up-front estimate, not for copying the 3 MB staged tree.
    monkeypatch.setattr(optional_deps, "_FREE_SPACE_MARGIN_MB", 0)
    monkeypatch.setattr(optional_deps.shutil, "disk_usage", lambda _p: _usage(2.5))
    staged: dict = {}

    def _popen(cmd, **_k):
        staging = cmd[cmd.index("--target") + 1]
        staged["path"] = staging
        staged["cmd"], staged["kwargs"] = cmd, _k
        return _FinishedProc(staging)

    monkeypatch.setattr(optional_deps.subprocess, "Popen", _popen)
    lines: list[str] = []
    assert optional_deps.install("alignment", log_cb=lines.append) is False
    assert any("Not enough free disk space" in line for line in lines)
    # pip gets no stdin, and --no-input so a private-index login prompt fails
    # cleanly instead of raising EOFError.
    assert "--no-input" in staged["cmd"]
    assert staged["kwargs"]["stdin"] is optional_deps.subprocess.DEVNULL
    assert not os.path.exists(staged["path"])
    assert not (final / "bigpkg").exists()


def test_unreadable_disk_usage_does_not_block_the_install(monkeypatch, tmp_path):
    def _boom(_p):
        raise OSError("no such volume")

    monkeypatch.setattr(optional_deps.shutil, "disk_usage", _boom)
    assert optional_deps._has_room("alignment", str(tmp_path), 10 ** 9, None) is True


def test_a_partial_install_does_not_need_the_whole_feature_size(monkeypatch, tmp_path):
    """A one-package install (``packages``, e.g. the outdated transformers from
    ``upgrade_plan``) must not be refused because the WHOLE feature (torch and
    librosa included) would not fit: the pre-pip estimate is a whole-feature
    number, and the merge below still checks the real staged tree."""
    final = tmp_path / "pylibs"
    monkeypatch.setattr(optional_deps, "extras_dir", lambda: str(final))
    monkeypatch.setattr(optional_deps, "can_install", lambda: True)
    monkeypatch.setattr(optional_deps.offline, "is_offline", lambda *a, **k: False)
    monkeypatch.setattr(
        optional_deps, "is_available", lambda feat: (final / "transformers").is_dir()
    )
    # Room for a transformers-only upgrade, not for nvidia_asr's whole 2 GB table entry.
    monkeypatch.setattr(optional_deps.shutil, "disk_usage", lambda _p: _usage(2500))
    started: dict = {}

    def _popen(cmd, **_k):
        staging = cmd[cmd.index("--target") + 1]
        started["path"] = staging
        pkg = os.path.join(staging, "transformers")
        os.makedirs(pkg)
        with open(os.path.join(pkg, "__init__.py"), "wb") as f:
            f.write(b"x" * (64 * 1024))
        return SimpleNamespace(stdout=iter(()), returncode=0, wait=lambda timeout=None: 0)

    monkeypatch.setattr(optional_deps.subprocess, "Popen", _popen)
    assert optional_deps.install(
        "nvidia_asr", force=True, packages=["transformers>=5.18,<=5.20.2"],
    ) is True
    assert "path" in started, "pip must run even when the whole feature would not fit"
    assert (final / "transformers").is_dir()
    assert not (final / "torch").exists()


@pytest.mark.parametrize("explicit", [False, True])
def test_importable_stale_optional_package_is_replaced(monkeypatch, tmp_path, explicit):
    final = tmp_path / "pylibs"
    spec = "transformers>=5.18,<=5.20.2"
    monkeypatch.setattr(optional_deps, "extras_dir", lambda: str(final))
    monkeypatch.setattr(optional_deps, "activate", lambda: None)
    monkeypatch.setattr(optional_deps, "can_install", lambda: True)
    monkeypatch.setattr(optional_deps, "is_available", lambda feature: True)
    monkeypatch.setattr(optional_deps.offline, "is_offline", lambda: False)
    monkeypatch.setattr(optional_deps, "packages_for", lambda feature: [spec, "torch"])
    monkeypatch.setattr(optional_deps.importlib.metadata, "distribution", lambda name:
                        SimpleNamespace(version="5.15.0", locate_file=lambda _: final))
    monkeypatch.setattr(optional_deps.shutil, "disk_usage", lambda path: _usage(500))
    starts = []

    def fake_pip(cmd, **kwargs):
        starts.append(cmd[cmd.index("--upgrade") + 1:])
        return _FinishedProc(cmd[cmd.index("--target") + 1])

    monkeypatch.setattr(optional_deps.subprocess, "Popen", fake_pip)
    assert optional_deps.install("nvidia_asr", packages=[spec] if explicit else None)
    assert starts == [[spec]]


# --- C2.51b M6 / M7: installs from two processes; a package in use ----------


def test_install_lock_is_held_across_processes(tmp_path):
    import subprocess as sp
    import sys
    import textwrap

    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    script = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {root!r})
        from core import optional_deps as od
        with od._extras_file_lock({str(tmp_path)!r}, None, 30, None) as ok:
            print("held", ok, flush=True)
            sys.stdin.readline()
    """)
    child = sp.Popen([sys.executable, "-c", script], stdin=sp.PIPE, stdout=sp.PIPE, text=True)
    try:
        assert child.stdout is not None and child.stdin is not None
        assert child.stdout.readline().strip() == "held free"
        cancel = threading.Event()
        threading.Timer(0.4, cancel.set).start()
        lines: list[str] = []
        with optional_deps._extras_file_lock(str(tmp_path), cancel, 30, lines.append) as ok:
            assert ok == ""
        assert any("Another Whisper" in line for line in lines)
        stdin = child.stdin

        def _release() -> None:
            stdin.write("go\n")
            stdin.flush()

        threading.Timer(0.6, _release).start()
        # Waits for the other process, then gets the lock.
        with optional_deps._extras_file_lock(str(tmp_path), None, 30, None) as ok:
            assert ok == "waited"
    finally:
        child.kill() if child.poll() is None else None
        child.wait(HANG_TIMEOUT)


def test_a_package_in_use_asks_to_reopen_the_app(monkeypatch, tmp_path):
    final = tmp_path / "pylibs"
    monkeypatch.setattr(optional_deps, "extras_dir", lambda: str(final))
    monkeypatch.setattr(optional_deps, "is_available", lambda feat: False)
    monkeypatch.setattr(optional_deps, "can_install", lambda: True)
    monkeypatch.setattr(optional_deps.offline, "is_offline", lambda *a, **k: False)
    monkeypatch.setattr(optional_deps, "_FEATURE_SIZE_MB", {"alignment": 1})
    monkeypatch.setattr(optional_deps.subprocess, "Popen",
                        lambda cmd, **_k: _FinishedProc(cmd[cmd.index("--target") + 1]))
    real_replace = os.replace

    def _locked(src, dst):
        if str(dst).endswith("bigpkg"):
            err = PermissionError(13, "The process cannot access the file")
            err.winerror = 32  # type: ignore[attr-defined]
            raise err
        return real_replace(src, dst)

    monkeypatch.setattr(optional_deps.os, "replace", _locked)
    lines: list[str] = []
    assert optional_deps.install("alignment", log_cb=lines.append) is False
    assert any("Close and reopen the app" in line for line in lines)



def test_spec_parsing_is_linear_on_a_long_clause_list():
    """CodeQL py/redos: the pin regex backtracked exponentially (22 spaced clauses took 2.3 s)."""
    import time

    # 24 clauses first: the old regex fails here in seconds instead of hanging on the 5000-clause string
    for clauses in (24, 5000):
        t0 = time.thread_time()
        assert optional_deps._SPEC_RE.match("a" + " >=1" * clauses + "!") is None
        assert time.thread_time() - t0 < 0.5, clauses


@pytest.mark.parametrize("spec, name, clauses", [
    ("transformers>=5.18,<=5.20.2", "transformers", ">=5.18,<=5.20.2"),
    ("torch", "torch", ""),
    ("a >= 1 , < 2", "a", ">= 1 , < 2"),
    ("tokenizers>=0.23.1,<0.24", "tokenizers", ">=0.23.1,<0.24"),
])
def test_spec_parsing_keeps_the_name_and_clauses(spec, name, clauses):
    match = optional_deps._SPEC_RE.match(spec)
    assert match and (match.group(1), match.group(2).strip()) == (name, clauses)


@pytest.mark.parametrize("spec", ["a>=", "bad spec!"])
def test_a_malformed_spec_does_not_match(spec):
    assert optional_deps._SPEC_RE.match(spec) is None


def test_cancel_during_final_offline_lookup_prevents_pip(tmp_path, monkeypatch):
    cancel = threading.Event()
    started = []
    monkeypatch.setattr(optional_deps, "extras_dir", lambda: str(tmp_path / "pylibs"))
    monkeypatch.setattr(optional_deps, "can_install", lambda: True)

    def during_lookup():
        if list(tmp_path.glob("pylibs-stage-*")):
            cancel.set()
        return False

    def intercept(*args, **kwargs):
        started.append(True)
        raise OSError("intercepted pip")

    monkeypatch.setattr(optional_deps.offline, "is_offline", during_lookup)
    monkeypatch.setattr(subprocess, "Popen", intercept)
    assert not optional_deps.install("alignment", packages=["stable-ts"], cancel_event=cancel)
    assert cancel.is_set() and not started
    assert not list(tmp_path.glob("pylibs-stage-*"))


def test_work_offline_while_waiting_for_install_lock_prevents_pip(tmp_path, monkeypatch):
    from contextlib import ExitStack

    dest = tmp_path / "pylibs"
    dest.mkdir()
    monkeypatch.setattr(optional_deps, "extras_dir", lambda: str(dest))
    monkeypatch.setattr(optional_deps, "can_install", lambda: True)
    monkeypatch.setattr(optional_deps.offline, "_override", False)
    started = []

    def record_launch(command, **kwargs):
        started.append(command[1:4])
        raise OSError("test intercepted pip")

    monkeypatch.setattr(subprocess, "Popen", record_launch)
    with ExitStack() as other:
        assert other.enter_context(optional_deps._extras_file_lock(str(dest), None, 2, None, strict=True))

        def on_log(message):
            if "waiting for it" in message:
                optional_deps.offline.set_offline(True)
                other.close()

        result = optional_deps.install("alignment", log_cb=on_log, timeout=5, packages=["stable-ts"])
    assert optional_deps.offline.is_offline()
    assert not list(tmp_path.glob("pylibs-stage-*"))
    assert started == []
    assert result is False


@pytest.mark.parametrize("platform, guide", [
    ("linux", "platform/linux/README.md"), ("darwin", "platform/macos/README.md"), ("win32", "README.md"),
])
def test_a_build_without_pip_names_the_guide_of_its_own_system(platform, guide):
    assert optional_deps._frozen_install_message(platform).endswith(f"(see {guide}).")
    assert optional_deps.FROZEN_INSTALL_MESSAGE == optional_deps._frozen_install_message(sys.platform)


def test_every_optional_feature_pair_resolves_offline():
    from itertools import permutations
    from packaging.requirements import Requirement

    # Released candidates and shared transitive requirements from pip's install log.
    index = {
        "transformers": ["5.27.1", "5.20.2"], "torch": ["2.16.0"],
        "stable-ts": ["2.19.1"], "openai-whisper": ["20250625"],
        "google-cloud-speech": ["2.41.0"], "google-cloud-storage": ["3.18.2"],
        "librosa": ["0.11.0"], "soundfile": ["0.14.0"], "omnivoice": ["0.2.1"],
        "nvidia-cublas-cu12": ["12.8.4.1"],
    }
    requires = {"omnivoice": ["transformers>=5.3.0", "librosa"], "stable-ts": ["openai-whisper"]}
    for first, second in permutations(optional_deps.FEATURES, 2):
        installed = {}
        constraints = []
        for feature in (first, second):
            specs = list(map(Requirement, optional_deps.packages_for(feature)))
            for spec in specs:
                specs.extend(map(Requirement, requires.get(spec.name, [])))
            for name in {spec.name for spec in specs}:
                candidates = [v for v in index[name] if all(
                    v in spec.specifier for spec in specs if spec.name == name)]
                assert candidates, (feature, name)
                installed[name] = candidates[0]
            constraints.extend(specs)
            for spec in constraints:
                assert installed[spec.name] in spec.specifier, (first, second, spec, installed)


@pytest.mark.parametrize("version", ["5.27.1", "5.20.2"])
@pytest.mark.parametrize("feature", ["voice_clone", "nvidia_asr"])
def test_voice_reinstall_repairs_only_stale_transformers(monkeypatch, tmp_path, version, feature):
    deps = optional_deps
    monkeypatch.setattr(deps, "extras_dir", lambda: str(tmp_path))
    monkeypatch.setattr(deps, "activate", lambda: None)
    monkeypatch.setattr(deps.importlib.metadata, "distribution", lambda name:
                        SimpleNamespace(version=version, locate_file=lambda _: tmp_path))
    expected = ["transformers>=5.18,<=5.20.2"] if version == "5.27.1" else []
    assert deps.upgrade_plan(feature) == (expected, [])
