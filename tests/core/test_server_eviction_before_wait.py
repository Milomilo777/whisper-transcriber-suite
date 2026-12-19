"""Eviction may occur as early as the return from enqueue_upload."""

import json
import time
from pathlib import Path

from tests.core.test_server_result_eviction import _Server, _multipart

from tests.timing import HANG_TIMEOUT


def test_eviction_before_wait_keeps_openai_reply(tmp_path, monkeypatch):
    evicted = []
    with _Server(tmp_path) as server:
        manager = server.manager
        enqueue = manager.enqueue_upload

        def enqueue_and_yield(jid):
            job = manager.get(jid)
            result = enqueue(jid)
            deadline = time.monotonic() + HANG_TIMEOUT
            while job.status == "queued" or job.status == "running":
                if time.monotonic() > deadline:
                    raise TimeoutError("worker never finished")
                time.sleep(0.01)
            assert job.status == "finished"
            archived = tmp_path / "server_outputs" / jid[:12] / Path(job.outputs[0][1]).name
            assert json.loads(archived.read_bytes())[0]["text"] == "Hello world"
            server.evict(job)
            evicted.append(jid)
            return result

        monkeypatch.setattr(manager, "enqueue_upload", enqueue_and_yield)
        status, body = server.request(
            "POST", "/v1/audio/transcriptions", body=_multipart("early"),
            headers={"Content-Type": "multipart/form-data; boundary=early"},
        )
    assert len(evicted) == 1
    assert status == 200, body
    assert json.loads(body) == {"text": "Hello world"}
