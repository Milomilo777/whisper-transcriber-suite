"""A request for this computer never goes through a proxy (the transcript would leave it)."""
from __future__ import annotations

import http.server
import json
import threading
import urllib.request

import pytest

from core import finish_hooks, llm, offline

_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")


def _serve(tag, code, seen):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(tag)
            body = json.dumps({"choices": [{"message": {"content": tag}, "finish_reason": "stop"}]}).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def servers(monkeypatch):
    seen: list[str] = []
    local, proxy = _serve("local", 200, seen), _serve("proxy", 403, seen)
    for name in _PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy.server_port}")
    # urllib keeps the proxies it saw at its first request.
    monkeypatch.setattr(urllib.request, "_opener", None)
    yield local.server_port, seen
    for server in (local, proxy):
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_local_ai_server_is_reached_directly(servers, host):
    port, seen = servers
    runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig(
        base_url=f"http://{host}:{port}/v1", model="llama3", timeout=10))
    assert runner.ask("the transcript", "what?") == "local"
    assert seen == ["local"]


def test_remote_ai_server_still_uses_the_proxy(servers):
    _port, seen = servers
    runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig(
        base_url="http://ai.example.invalid/v1", model="llama3", timeout=10))
    with pytest.raises(llm.RemoteLLMError):
        runner.ask("the transcript", "what?")
    assert seen == ["proxy"]


@pytest.mark.parametrize("url", [
    "https://127.0.0.2:8443/hook", "https://app.localhost/hook", "http://[::1]:80/hook"])
def test_local_webhook_opener_has_no_proxy(monkeypatch, url):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.invalid:3128")
    used = []

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

        def read(self, _size):
            return b""

    def fake_open(self, request, timeout=None):
        used.append([h.proxies for h in self.handlers if isinstance(h, urllib.request.ProxyHandler)])
        return Reply()

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fake_open)
    assert offline.url_stays_local(url)
    finish_hooks._default_opener(urllib.request.Request(url, data=b"{}"), 5)
    assert used in ([[]], [[{}]])  # an empty ProxyHandler registers no method, so urllib drops it
