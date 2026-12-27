import json

from tests.core.test_server_security import _RunningServer, _request


def test_oversized_option(tmp_path):
    with _RunningServer(tmp_path) as srv:
        for key in ("clip_end", "clip_start", "vad_min_silence_ms", "vad_threshold"):
            status, body = _request(srv, "POST", "/api/jobs",
                                    json.dumps({"url": "invalid", key: 10**400}),
                                    {"Content-Type": "application/json"})
            assert status == 400 and key in json.loads(body)["error"]
