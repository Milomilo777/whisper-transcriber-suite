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
