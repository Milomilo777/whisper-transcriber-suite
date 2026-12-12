"""Interleave release download clients without using the network."""

import hashlib
import io

import pytest

from tools import fetch_windows_build_deps as fetch


def test_opener_failure_does_not_remove_other_completed_transfer(tmp_path):
    target = tmp_path / "source.tar.xz"
    data = b"complete source"
    dep = {"name": "source", "url": "https://example.invalid/source",
           "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    def unavailable(url, timeout):
        raise TimeoutError("no connection")

    class FirstResponse(io.BytesIO):
        def __exit__(self, *args):
            # The output context closes before the response context.
            super().__exit__(*args)
            with pytest.raises(fetch.FetchError, match="no connection"):
                fetch.download(dep, target, opener=unavailable, retries=1)

    fetch.download(dep, target, opener=lambda *_: FirstResponse(data), retries=1)
    assert target.read_bytes() == data
    assert list(tmp_path.iterdir()) == [target]
