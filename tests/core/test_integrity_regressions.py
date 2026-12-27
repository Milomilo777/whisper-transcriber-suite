import io
import json
from unittest.mock import Mock

import pytest


def test_stream_choice():
    from core.local_llm_server import ChatStream, LocalLLMError

    def read(choice):
        frames = [{"choices": [choice]}, {"choices": [], "usage": {}},
                  {"choices": [{"finish_reason": "stop"}]}]
        conn = Mock()
        response = conn.getresponse.return_value
        response.status = 200
        response.readline = io.BytesIO(b"".join(
            b"data: " + json.dumps(frame).encode() + b"\n" for frame in frames)).readline
        return "".join(ChatStream(conn, Mock(), str))

    assert read({"delta": {"content": "نمی‌روم"}}) == "نمی‌روم"
    with pytest.raises(LocalLLMError):
        read({"content": "not "})


@pytest.mark.parametrize("reason", ["error", "max_tokens"])
def test_failed_translation(reason):
    from core.llm import RemoteLLMRunner, RemoteLLMConfig

    runner = RemoteLLMRunner(RemoteLLMConfig("http://localhost", "local"))
    runner._chat_once = Mock(return_value=("中文", None))
    assert runner._chat([], require_complete=True) == "中文"
    runner._chat_once.return_value = ("partial", reason)
    with pytest.raises(ValueError):
        runner._chat([], require_complete=True)
