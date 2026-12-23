import urllib.error
import urllib.request

import pytest

from core.llm import RemoteLLMRunner, RemoteLLMConfig, RemoteLLMError


def test_remote_llm_runner_httperror_leak(monkeypatch):
    runner = RemoteLLMRunner(RemoteLLMConfig("http://mock.com", "test"))
    
    close_called = False
    class MockHTTPError(urllib.error.HTTPError):
        def __init__(self):
            super().__init__("http://mock.com", 400, "Bad Request", {}, None)
        def read(self):
            return b"error body"
        def close(self):
            nonlocal close_called
            close_called = True
            
    def mock_urlopen(*args, **kwargs):
        raise MockHTTPError()
        
    monkeypatch.setattr(urllib.request, "urlopen", mock_urlopen)
    
    with pytest.raises(RemoteLLMError):
        runner._post_once("http://mock.com", urllib.request.Request("http://mock.com"))
        
    assert close_called, "HTTPError close() was not called"
