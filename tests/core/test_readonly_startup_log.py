"""Desktop startup must survive an unavailable log even with a writable profile."""
import io
import logging
import stat
import sys

import pytest

from app import crash_report
from core import logging_setup


def test_startup_logging_tolerates_read_only_app_log(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    monkeypatch.setattr(logging_setup, "_configured", False)
    monkeypatch.setattr(logging_setup, "_quiet_third_parties", lambda: None)
    folder = tmp_path / "logs"
    folder.mkdir()
    log = folder / "app.log"
    log.write_bytes(b"previous run")
    root = logging.getLogger()
    # Start from a root logger without handlers: a file handler left by an earlier test would
    # otherwise be reported as the active log (as on CI shard 1).
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    log.chmod(stat.S_IREAD)
    try:
        try:
            with log.open("ab"):
                pass
        except PermissionError:
            pass
        else:
            pytest.skip("This account can still append to a read-only log")

        assert logging_setup.setup_logging("INFO") is None
        assert log.read_bytes() == b"previous run"
        assert "app.log" not in crash_report.crash_message(ValueError, ValueError("startup"))
    finally:
        log.chmod(stat.S_IREAD | stat.S_IWRITE)
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()


@pytest.mark.parametrize("has_console", [True, False])
def test_missing_log_directory_can_recover_without_duplicate_handlers(tmp_path, monkeypatch, has_console):
    folder = tmp_path / "logs"
    folder.touch()
    monkeypatch.setattr(logging_setup, "user_log_dir", lambda: folder)
    monkeypatch.setattr(logging_setup, "_configured", False)
    monkeypatch.setattr(logging_setup, "_quiet_third_parties", lambda: None)
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    stream = io.StringIO() if has_console else None
    monkeypatch.setattr(sys, "stderr", stream)
    try:
        assert logging_setup.setup_logging() is None
        assert logging_setup.setup_logging() is None
        assert logging_setup.open_log_folder() is None
        assert len(root.handlers) == 1
        root.warning("https://example.invalid/log?private=1")
        if stream is None:
            assert isinstance(root.handlers[0], logging.NullHandler)
        else:
            assert stream.getvalue().count("example.invalid/log?<redacted>") == 1
            assert "private=1" not in stream.getvalue()
            assert "?private" not in stream.getvalue()
        assert crash_report.crash_message(ValueError, ValueError("startup")) == "ValueError: startup"

        folder.unlink()
        assert logging_setup.setup_logging() == folder / "app.log"
        root.handlers[-1].close()  # A failed rollover left an inactive handler.
        assert logging_setup.setup_logging() == folder / "app.log"
        assert len(root.handlers) == 2
        assert str(folder) in crash_report.crash_message(ValueError, ValueError("startup"))
        root.warning("written once")
        assert (folder / "app.log").read_text(encoding="utf-8").count("written once") == 1
    finally:
        for handler in root.handlers:
            handler.close()


def test_unconfirmed_log_is_not_advertised(monkeypatch):
    def unavailable():
        raise OSError("log unavailable")

    monkeypatch.setattr(logging_setup, "active_log_file", unavailable)
    assert crash_report.crash_message(ValueError, ValueError("startup")) == "ValueError: startup"
