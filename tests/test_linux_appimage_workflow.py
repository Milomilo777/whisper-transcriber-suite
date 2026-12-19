"""Release boundaries for the manual Linux build."""
from pathlib import Path
import re

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / ".github/workflows/linux-appimage.yml"
BUILD = ROOT / "platform/linux/build_appimage.sh"


def check_policy(flow, script):
    data = yaml.safe_load(flow)
    assert data.get("on", data.get(True)) == {"workflow_dispatch": None}
    assert data["permissions"] == {"contents": "read"}
    assert flow.count("permissions:") == 1
    for job in data["jobs"].values():
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"actions/(checkout|setup-python|upload-artifact)@[a-f0-9]{40}", step["uses"])
    assert not re.search(r"gh\s+release|/releases(?:/assets|\s|$)|git\s+(?:tag|push)|contents:\s*write",
                         flow + "\n" + script, re.M)
    assert "sha256sum --check" in script and "--require-hashes" in script
    fetches = re.findall(r"^fetch (.*)$", script.replace(chr(92) + "\n", " "), re.M)
    assert len(fetches) >= 5
    assert all(re.fullmatch(r"\S+\s+[a-f0-9]{64}\s+\S+", cmd) for cmd in fetches)
    lock = (BUILD.parent / "appimage-requirements.txt").read_text("utf8")
    assert "pyinstaller==" in lock
    for line in lock.splitlines():
        if line and not line.startswith("#"):
            assert re.fullmatch(r"[\w.-]+==\S+ --hash=sha256:[0-9a-f]{64}", line)
    assert "appimage_smoke.py" in flow and "upload-artifact@" in flow


def test_build_policy():
    check_policy(FLOW.read_text("utf8"), BUILD.read_text("utf8"))


@pytest.mark.parametrize("old,new", [
    ("contents: read", "contents: write"),
    ("workflow_dispatch:", "push:"),
    ("actions/checkout@", "actions/checkout@main #"),
    ("--require-hashes", "--no-deps"),
    ("fetch https:", "fetch bad https:"),
    ("sha256sum", "echo"),
    ("set -", "gh release upload v1 file\nset -"),
])
def test_policy_rejects_mutation(old, new):
    with pytest.raises(AssertionError):
        check_policy(FLOW.read_text("utf8").replace(old, new),
                     BUILD.read_text("utf8").replace(old, new))

@pytest.mark.parametrize("version,accepted", [("2.35", True), ("2.36", False), ("", False)])
def test_glibc_ceiling(tmp_path, monkeypatch, version, accepted, capsys):
    import runpy
    import subprocess

    audit = runpy.run_path(str(ROOT / "platform/linux/glibc_floor.py"))["audit"]
    library = tmp_path / "می‌روم 中文.so.1"
    library.write_bytes(b"\x7fELF")
    (tmp_path / "notes").write_text("not an ELF")
    info = "Name: GLIBC_9.0\nVersion needs section\nName: GLIBC_" + version
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: info)
    if accepted:
        audit(tmp_path)
    else:
        with pytest.raises(SystemExit):
            audit(tmp_path)
    table = capsys.readouterr().out
    assert library.name in table and "notes" not in table

def test_payload_has_models_and_notices():
    script = BUILD.read_text("utf8")
    assert 'tools/fetch_windows_build_deps.py --root "$payload"' in script
    for model in ("segmentation", "embedding"):
        assert f"--select diarization-{model}" in script
    assert 'cp THIRD_PARTY_NOTICES.md "$payload/"' in script
