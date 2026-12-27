import json

from tests.core.test_server_security import _RunningServer, _multipart, _request


def test_clip_warning(tmp_path):
    with _RunningServer(tmp_path) as srv:
        for end in ("2", "4", "خطا", "6", ""):
            fields = "".join(f'--BOUND\r\nContent-Disposition: form-data; name="clip_{k}"\r\n\r\n{v}\r\n'
                             for k, v in [("start", "4"), ("end", end)])
            status, raw = _request(srv, "POST", "/api/jobs",
                                   fields.encode() + _multipart("test.wav", b"abc"),
                                   {"Content-Type": "multipart/form-data; boundary=BOUND"})
            assert status == 202
            reply = json.loads(raw)
            warnings = reply.get("warnings", [])
            assert warnings == srv.manager.get(reply["job_id"]).public_warnings()
            if end in ("6", ""):
                assert not warnings
            else:
                assert "clip_end" in warnings[0] and "ignored" in warnings[0]


def test_link_warning(tmp_path, monkeypatch):
    from core.server import jobs

    monkeypatch.setattr(jobs, "is_safe_url", lambda *a, **kw: True)
    monkeypatch.setattr(jobs.JobManager, "start", lambda self: None)
    with _RunningServer(tmp_path) as srv:
        for end in (2, 6):
            status, raw = _request(srv, "POST", "/api/jobs",
                                   json.dumps({"url": "https://example.org", "clip_start": 4, "clip_end": end}),
                                   {"Content-Type": "application/json"})
            assert status == 202
            reply = json.loads(raw)
            assert bool(reply.get("warnings")) == (end == 2)
            assert srv.manager.get(reply["job_id"]).public_warnings() == reply.get("warnings", [])
