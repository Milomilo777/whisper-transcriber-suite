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

def test_every_container_run_reaches_the_log_check():
    steps = yaml.safe_load(FLOW.read_text("utf8"))["jobs"]["build"]["steps"]
    logs = {}
    for step in steps:
        if found := re.search(r" (\w+:[\d.]+) bash", step.get("run", "")):
            logs[found.group(1)] = re.search(r"tee evidence/(\w+)\.log", step["run"]).group(1)
    assert logs == {"ubuntu:22.04": "jammy", "ubuntu:24.04": "noble", "ubuntu:26.04": "resolute",
                    "debian:13": "trixie", "fedora:45": "fedora45"}
    check = next(step["run"] for step in steps if "appimage_logs.py" in step.get("run", ""))
    for name in logs.values():
        assert f"evidence/{name}.log " in check and f"evidence/{name}-logs/*.log*" in check


def test_container_asks_for_the_package_names_that_exist():
    # Debian 12 and Mint 21 stopped: the old names were tied to the code name of Ubuntu 22.04.
    script = (BUILD.parent / "check_container.sh").read_text("utf8")
    assert 'apt-cache show "$1t64"' in script and "jammy" not in script
    assert "audio=$(renamed libasound2)\n" in script and "gtk=$(renamed libgtk-3-0)\n" in script
    assert "dnf install" in script


def test_container_measures_a_character():
    # An old libXft draws the text three times too wide; the width of the text pane does not show it.
    script = (BUILD.parent / "check_container.sh").read_text("utf8")
    assert "font measure TkFixedFont 0" in script and "exit [expr {$digit < 1 || $digit >= $line}]" in script
    # The system's Tcl comes after the start of the app, or it hides a Tcl file that the image lacks.
    assert script.index("/bundle/AppRun &") < script.index("\n$add_tk\nwish /tmp/digit.tcl\nGUI\n")


def test_the_containers_check_the_libraries_left_to_the_desktop():
    script = (BUILD.parent / "check_container.sh").read_text("utf8")
    packages = script.split("apt-get install")[1].split("\n# ")[0]
    for name in ('"$audio"', "libx11-6", "libfontconfig1", "libfreetype6", "libexpat1", "libuuid1", "zlib1g", "libstdc++6"):
        assert name in packages.split()
    assert "/host_libraries.txt)" in script or "/host_libraries.txt |" in script
    flow = FLOW.read_text("utf8")
    assert flow.count("platform/linux/host_libraries.txt:/host_libraries.txt:ro") == flow.count("docker run") == 5
    readme = (BUILD.parent / "README.md").read_text("utf8")
    assert "libfontconfig1" in readme and "libasound2t64" in readme


def test_payload_has_models_and_notices():
    script = BUILD.read_text("utf8")
    assert 'tools/fetch_windows_build_deps.py --root "$payload"' in script
    for model in ("segmentation", "embedding"):
        assert f"--select diarization-{model}" in script
    assert 'cp THIRD_PARTY_NOTICES.md "$payload/"' in script


def test_the_image_gets_a_newer_libxft_than_the_build_system_has():
    # Before 2.3.5 an emoji ended the program (BadLength, then a stale error handler of Tk 8.6.12);
    # before 2.3.7 a variable fixed-width font was measured three times too wide.
    script = BUILD.read_text("utf8")
    version = re.search(r"/lib/libXft-([\d.]+)\.tar\.xz", script).group(1)
    assert tuple(map(int, version.split("."))) >= (2, 3, 9)
    freeze = script.index("-m PyInstaller ")
    replaced = script.index('install -m755 -s "$work/xft/out/lib/libXft.so.2" "$payload/libXft.so.2"\n')
    assert freeze < script.index('test -s "$payload/libXft.so.2"\n') < replaced < script.index('cp -a "$payload" "$appdir/usr/bin"')
    assert 'cp "$work/xft/COPYING" "$payload/notices/libXft.txt"\n' in script
    assert f"**libXft {version}**" in (BUILD.parents[2] / "THIRD_PARTY_NOTICES.md").read_text("utf8")


def test_the_image_never_holds_vlc():
    """Built where VLC is installed, the image hid the VLC of the desktop and the viewer showed no picture."""
    names = (BUILD.parent / "host_libraries.txt").read_text("utf8").splitlines()
    assert {"libvlc.so.5", "libvlccore.so.9"} <= set(names)
