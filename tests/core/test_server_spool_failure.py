"""An unavailable temp drive should yield a useful HTTP error on both routes."""

import errno
import json
import tempfile

import pytest

from core.server.httpd import JobRequestHandler
from tests.core.test_server_result_eviction import _Server, _multipart


@pytest.mark.parametrize("route", ["/api/jobs", "/v1/audio/transcriptions"])
@pytest.mark.parametrize(("reason", "expected"), [(errno.ENOSPC, 507), (errno.EACCES, 500)])
def test_spool_creation_failure_replies_to_upload(tmp_path, monkeypatch, route, reason, expected):
    real_mkstemp = tempfile.mkstemp
    drain = JobRequestHandler._drain_for_reject
    drained = []

    def observe_drain(handler):
        drain(handler)
        drained.append(handler.path)

    def full_disk(*args, **kwargs):
        if kwargs.get("prefix") == "upload-":
            raise OSError(reason, "the temp folder cannot be used")
        return real_mkstemp(*args, **kwargs)

    with _Server(tmp_path) as server:
        monkeypatch.setattr(tempfile, "mkstemp", full_disk)
        monkeypatch.setattr(JobRequestHandler, "_drain_for_reject", observe_drain)
        status, body = server.request(
            "POST", route, body=_multipart("spool"),
            headers={"Content-Type": "multipart/form-data; boundary=spool"},
        )
        assert server.manager.list() == []
    assert status == expected
    assert drained == [route]
    error = json.loads(body)["error"]
    assert (error["message"] if route.startswith("/v1/") else error)
