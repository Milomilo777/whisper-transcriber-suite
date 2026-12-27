"""Real loopback waits, including traffic that keeps resetting read timeouts."""
import http.server
import json
import threading

import pytest

from core import chapters, llm, local_llm_server as server
from .test_local_requests_skip_proxy import servers  # noqa: F401


@pytest.mark.parametrize("titles", [False, True])
@pytest.mark.parametrize("stage", ["headers", "body", "error", "stream", "tokens"])
def test_cancel_live_request(stage, titles, tmp_path, monkeypatch):
    waiting, cancel, release = (threading.Event() for _ in range(3))

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            tokens = self.path == "/tokenize"
            slow = tokens == (stage == "tokens") and not release.is_set()
            try:
                if slow and stage == "headers":
                    waiting.set()
                    release.wait(5)
                self.send_response(400 if slow and stage == "error" else 200)
                self.end_headers()
                if slow:
                    waiting.set()
                    while not release.wait(.05):
                        self.wfile.write(b": wait\n\n" if stage == "stream" else b" ")
                choice = {"message": {"content": "ok"}, "finish_reason": "stop"}
                if tokens:
                    self.wfile.write(b'{"tokens":[1]}')
                elif stage in ("tokens", "stream"):
                    self.wfile.write(b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n')
                else:
                    self.wfile.write(json.dumps({"choices": [choice]}).encode())
            except OSError:
                pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        threading.Thread(target=httpd.serve_forever, args=(.05,), daemon=True).start()
        if stage in ("tokens", "stream"):
            options = server.ServerOptions(tmp_path / "unused", 1)
            local = server.LocalLLMServer(options)
            local._port = httpd.server_port
            monkeypatch.setattr(local, "ensure_running", lambda: None)
            monkeypatch.setattr(local, "_ensure_running_locked", lambda *a: None)
            monkeypatch.setattr(local, "stop", lambda *a, **kw: None)
            runner = llm.LocalServerRunner(options, local)
        else:
            runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig(f"http://127.0.0.1:{httpd.server_port}", "test"))
        rows = [{"text": "می‌روم", "start": 0., "end": 30.}]
        results = []

        def work():
            if titles:
                results.append(chapters.build_chapters(rows, runner=runner, cancelled=cancel.is_set))
            else:
                results.append(llm.translate_segments(runner, rows, cancel_event=cancel))

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        try:
            assert waiting.wait(3)
            cancel.set()
            worker.join(1.8)
            assert results == ([[]] if titles else [[""]])
            release.set()
            assert runner.batch_cancelled is None
            assert llm.translate_segments(runner, rows) == ["ok"]
        finally:
            release.set()
            worker.join(3)
            httpd.shutdown()


def test_cancel_discards_reply_that_races_socket_close(monkeypatch):
    cancel = threading.Event()
    runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig("http://localhost", "test"))

    def reply(*args):
        cancel.set()
        return b'{"choices":[{"message":{"content":"late"},"finish_reason":"stop"}]}'

    monkeypatch.setattr(runner, "_post_once", reply)
    assert llm.translate_segments(runner, [{"text": "Hello"}], cancel_event=cancel) == [""]


def test_cancellable_loopback_keeps_transcript_off_proxy(servers):
    port, seen = servers
    runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig(f"http://127.0.0.1:{port}", "test"))
    assert llm.translate_segments(runner, [{"text": "你好"}], cancel_event=threading.Event()) == ["local"]
    assert seen == ["local"]
