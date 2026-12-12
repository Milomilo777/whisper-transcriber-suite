"""An unavailable temp drive should yield a useful HTTP error on both routes."""

import errno
import json
import tempfile

import pytest

from tests.core.test_server_result_eviction import _Server, _multipart


@pytest.mark.parametrize("route", ["/api/jobs", "/v1/audio/transcriptions"])
def test_spool_creation_failure_replies_to_upload(tmp_path, monkeypatch, route):
    real_mkstemp = tempfile.mkstemp

    def full_disk(*args, **kwargs):
        if kwargs.get("prefix") == "upload-":
            raise OSError(errno.ENOSPC, "no space left on device")
        return real_mkstemp(*args, **kwargs)

    with _Server(tmp_path) as server:
        monkeypatch.setattr(tempfile, "mkstemp", full_disk)
        status, body = server.request(
            "POST", route, body=_multipart("spool"),
            headers={"Content-Type": "multipart/form-data; boundary=spool"},
        )
        assert server.manager.list() == []
    assert 400 <= status < 600
    error = json.loads(body)["error"]
    assert (error["message"] if route.startswith("/v1/") else error)
