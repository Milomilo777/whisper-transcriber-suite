"""A successful transcript must not hide a broken desktop or worker."""
from pathlib import Path

import pytest

from tools.linux_gui.appimage_logs import check_logs


def make_logs(root):
    logs = root / "app-logs"
    logs.mkdir()
    for name in ("app.log", "worker-123.log"):
        (logs / name).write_text("INFO می‌روم 中文 NoErrors\n", encoding="utf8")
    (root / "gui.log").write_text("WARNING no menu\n")
    (root / "cli.log").write_text("done\n")
    return logs


@pytest.mark.parametrize("name,marker", [
    ("app-logs/app.log", "Traceback (most recent call last):"),
    ("app-logs/worker-123.log", "ERROR core.worker"),
    ("app-logs/worker-42.log.1", "[ERROR] 中文"),
    ("app-logs/app.log.1", "Traceback"),
    ("gui.log", "ERROR می‌روم"),
    ("cli.log", "Traceback"),
])
def test_log_failure(tmp_path, name, marker):
    make_logs(tmp_path)
    check_logs(tmp_path)
    (tmp_path / name).write_bytes(b"\xff\n" + marker.encode())
    with pytest.raises(RuntimeError, match=":2"):
        check_logs(tmp_path)


@pytest.mark.parametrize("name", ["app.log", "worker-123.log"])
def test_missing_evidence(tmp_path, name):
    logs = make_logs(tmp_path)
    (logs / name).unlink()
    with pytest.raises(RuntimeError, match="missing"):
        check_logs(tmp_path)


def test_workflow_enforces_logs_and_playback():
    flow = (Path(__file__).resolve().parents[1] / ".github/workflows/linux-appimage.yml").read_text("utf8")
    assert "evidence/smoke.log evidence/jammy.log" in flow
    assert "evidence/jammy-logs/*.log*" in flow and "evidence/noble-logs/*.log*" in flow
    assert " vlc " in flow and "pactl info" in flow
    assert flow.index("appimage_smoke.py") < flow.index("appimage_logs.py") < flow.index("name: linux-x86_64")


@pytest.mark.parametrize("name", ["noble.log", "smoke.log", "jammy-app.log"])
def test_container_startup_errors(tmp_path, name):
    make_logs(tmp_path)
    container = tmp_path / name
    container.write_text("INFO OK\n")
    check_logs(tmp_path, container)
    container.write_text("Traceback (most recent call last):\n")
    with pytest.raises(RuntimeError, match=f"{name}:1"):
        check_logs(tmp_path, container)
