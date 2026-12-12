"""A full log volume must not prevent an Explorer-launched command starting."""

import errno
import sys
from unittest.mock import Mock

import gui
from core import config


def test_pythonw_log_header_write_fails_after_open(tmp_path, monkeypatch):
    log = Mock()
    log.write.side_effect = OSError(errno.ENOSPC, "Profile volume full")
    monkeypatch.setattr(gui, "open", Mock(return_value=log), raising=False)
    monkeypatch.setattr(config, "user_log_dir", lambda: tmp_path)
    with monkeypatch.context() as streams:
        streams.setattr(sys, "stdout", None)
        streams.setattr(sys, "stderr", None)
        assert gui._log_missing_stdio("transcribe") is None
        assert sys.stdout is sys.stderr is None
        # The next status line also has to work if the log cannot be used.
        print("[cli] loading model...", flush=True)
        print("[cli] diagnostic", file=sys.stderr, flush=True)
    log.write.assert_called()
    log.close.assert_called_once()
