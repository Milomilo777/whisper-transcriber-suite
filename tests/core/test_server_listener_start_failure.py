"""A failed HTTP thread launch must unwind the already started worker."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import server


def test_listener_thread_start_failure_releases_server_and_worker(monkeypatch):
    handle = server.ServerHandle(load_model=False)
    worker = Mock()
    listener = Mock(server_address=("127.0.0.1", 8765))
    thread = Mock()
    thread.start.side_effect = RuntimeError("can't start new thread")
    thread.is_alive.return_value = False
    monkeypatch.setattr(server, "JobManager", Mock(return_value=worker))
    monkeypatch.setattr(server, "JobHTTPServer", Mock(return_value=listener))
    monkeypatch.setattr(server, "threading", SimpleNamespace(Thread=Mock(return_value=thread)))

    with pytest.raises(RuntimeError, match="start new thread"):
        handle.start(auto_port=False)
    worker.start.assert_called_once()
    worker.stop.assert_called_once()
    listener.server_close.assert_called_once()
    assert not handle.is_running()
    assert handle._manager is handle._server is handle._thread is None
