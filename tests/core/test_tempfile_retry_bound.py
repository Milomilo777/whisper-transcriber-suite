"""tempfile must fail fast in a folder whose ACL denies writing (Windows).

CPython retries mkstemp/mkdtemp on PermissionError while os.access(dir, W_OK)
is true, up to TMP_MAX = 2**31 - 1 times on Windows; ``core`` bounds TMP_MAX.
"""
import os
import subprocess
import tempfile
import time

import pytest

import core  # noqa: F401 - importing core applies the bound


class _Runaway(Exception):
    pass


@pytest.mark.skipif(os.name != "nt", reason="the bound is set on Windows only")
def test_core_bounds_tempfile_retries():
    assert tempfile.TMP_MAX <= 100


@pytest.mark.skipif(os.name != "nt", reason="the PermissionError retry exists only on Windows")
@pytest.mark.parametrize("make", [
    lambda d: tempfile.mkstemp(dir=d),
    lambda d: tempfile.mkdtemp(dir=d),
])
def test_permission_denied_stops_after_the_bound(tmp_path, monkeypatch, make):
    calls = []

    def guard(real):
        def denied(path, *args, **kwargs):
            if not os.fspath(path).startswith(os.fspath(tmp_path)):
                return real(path, *args, **kwargs)
            calls.append(path)
            if len(calls) > 1000:
                raise _Runaway  # the unbounded loop: fail the test instead of spinning
            raise PermissionError(13, "Access is denied", path)
        return denied

    monkeypatch.setattr(os, "open", guard(os.open))  # tempfile._os is os
    monkeypatch.setattr(os, "mkdir", guard(os.mkdir))
    # 3.11-3.13 raise FileExistsError after the last name, 3.14+ re-raise the PermissionError.
    with pytest.raises((FileExistsError, PermissionError)):
        make(str(tmp_path))
    assert len(calls) == tempfile.TMP_MAX


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL deny rule")
def test_real_acl_denied_folder_fails_quickly(tmp_path):
    folder = tmp_path / "denied"
    folder.mkdir()
    user = os.environ.get("USERNAME", "")
    subprocess.run(["icacls", str(folder), "/deny", f"{user}:(W,AD,WD)"], check=True, capture_output=True)
    try:
        start = time.monotonic()
        with pytest.raises(OSError):
            tempfile.mkstemp(dir=str(folder))
        assert time.monotonic() - start < 5
    finally:
        subprocess.run(["icacls", str(folder), "/remove:d", user], check=True, capture_output=True)
