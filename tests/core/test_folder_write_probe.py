"""The folder write probe answers at once for a folder whose permissions deny writing."""
import os

import pytest

from app.domain import task_outputs


def test_probe_writes_and_removes_its_file(tmp_path):
    task_outputs.probe_folder_writable(str(tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_permission_denied_fails_once_instead_of_looping(tmp_path, monkeypatch):
    calls = []
    real_open = os.open

    def denied(path, flags, mode=0o600):
        if os.fspath(path).startswith(os.fspath(tmp_path)):
            calls.append(path)
            raise PermissionError(13, "Access is denied", path)
        return real_open(path, flags, mode)

    # Restore os.open before pytest removes tmp_path using directory handles.
    with monkeypatch.context() as probe:
        probe.setattr(task_outputs.os, "open", denied)
        ok, detail = task_outputs.check_output_folder_writable(tmp_path)
    assert ok is False and "denied" in detail
    assert len(calls) == 1


def test_name_collisions_are_retried_but_bounded(tmp_path, monkeypatch):
    calls = []

    def taken(path, flags, mode=0o777):
        calls.append(path)
        raise FileExistsError(17, "File exists", path)

    with monkeypatch.context() as probe:
        probe.setattr(task_outputs.os, "open", taken)
        with pytest.raises(OSError):
            task_outputs.probe_folder_writable(str(tmp_path))
    assert len(calls) == task_outputs._PROBE_ATTEMPTS


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL deny rule")
def test_real_acl_denied_folder_is_reported_quickly(tmp_path):
    import subprocess
    import time

    folder = tmp_path / "denied"
    folder.mkdir()
    user = os.environ.get("USERNAME", "")
    subprocess.run(["icacls", str(folder), "/deny", f"{user}:(W,AD,WD)"], check=True, capture_output=True)
    try:
        start = time.monotonic()
        ok, _detail = task_outputs.check_output_folder_writable(folder)
        assert ok is False
        assert time.monotonic() - start < 5
    finally:
        subprocess.run(["icacls", str(folder), "/remove:d", user], check=True, capture_output=True)
