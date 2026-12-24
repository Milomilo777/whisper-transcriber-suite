"""A first install cut by a crash or power loss must not block every later install."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from core import optional_deps as deps


def test_a_killed_first_install_can_be_repeated(monkeypatch, tmp_path):
    dest = tmp_path / "pylibs"
    monkeypatch.setattr(deps, "extras_dir", lambda: str(dest))
    monkeypatch.setattr(deps, "can_install", lambda: True)
    monkeypatch.setattr(deps.offline, "is_offline", lambda: False)
    monkeypatch.setattr(deps, "_has_room", lambda *args: True)
    monkeypatch.setattr(deps, "is_available", lambda feature: (dest / "one").is_dir() and (dest / "two").is_dir())

    def pip(cmd, **kwargs):
        stage = Path(cmd[cmd.index("--target") + 1])
        for name in ("one", "two"):
            (stage / name).mkdir()
            (stage / name / "__init__.py").write_text("# new", encoding="utf-8")
        return SimpleNamespace(stdout=iter(()), returncode=0, wait=lambda timeout=None: 0)

    monkeypatch.setattr(deps.subprocess, "Popen", pip)
    # What a process killed after the first package was published leaves behind.
    (dest / "one").mkdir(parents=True)
    (dest / "one" / "__init__.py").write_text("# half an install", encoding="utf-8")
    deps._write_rollback_record(str(dest), {"one": False, "two": False}, 2**31 - 2)

    logs: list[str] = []
    assert deps.install("alignment", log_cb=logs.append), logs
    assert (dest / "one" / "__init__.py").read_text(encoding="utf-8") == "# new"
    assert not list(dest.glob(".*rollback*"))


def test_a_killed_upgrade_still_keeps_both_copies(monkeypatch, tmp_path):
    dest = tmp_path / "pylibs"
    dead = 2**31 - 2
    for folder, text in ((dest / "one", "# new"), (dest / f".one.bak-{dead}", "# original"),
                         (dest / "two", "# new only")):
        folder.mkdir(parents=True)
        (folder / "__init__.py").write_text(text, encoding="utf-8")
    deps._write_rollback_record(str(dest), {"one": True, "two": False}, dead)

    complete, restored = deps._recover_install(str(dest), None)

    assert (complete, restored) == (False, 0)
    assert (dest / "two").is_dir()
    assert (dest / f".one.bak-{dead}" / "__init__.py").read_text(encoding="utf-8") == "# original"
