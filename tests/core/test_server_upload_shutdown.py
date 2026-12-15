"""An upload completing after shutdown cannot be accepted by a dead queue."""

from core.server.httpd import JobRequestHandler
from tests.core.test_server_result_eviction import _Server, _multipart


def test_stop_before_upload_registration_refuses_job(tmp_path, monkeypatch):
    receive = JobRequestHandler._receive_upload

    def stop_during_receive(self, boundary):
        self._srv.manager.stop()
        return receive(self, boundary)

    monkeypatch.setattr(JobRequestHandler, "_receive_upload", stop_during_receive)
    with _Server(tmp_path) as server:
        status, body = server.request(
            "POST", "/api/jobs", body=_multipart("closing"),
            headers={"Content-Type": "multipart/form-data; boundary=closing"},
        )
        assert server.manager.stopped
        assert status == 503, body
        assert server.manager.list() == []


def test_stop_after_copy_refuses_enqueue(tmp_path, monkeypatch):
    copy = JobRequestHandler._copy_range
    with _Server(tmp_path) as server:
        def stop_after_copy(*args):
            copy(*args)
            server.manager.stop()

        monkeypatch.setattr(JobRequestHandler, "_copy_range", staticmethod(stop_after_copy))
        status, body = server.request(
            "POST", "/v1/audio/transcriptions", body=_multipart("closing"),
            headers={"Content-Type": "multipart/form-data; boundary=closing"},
        )
        assert status == 503, body
        assert server.manager.list() == []
