"""An unrelated root handler is not evidence that app.log is open."""

import io
import logging
import sys

from app import crash_report
from core import logging_setup


def test_early_startup_failure_reaches_promised_file_with_console_logging(tmp_path, monkeypatch):
    root = logging.getLogger()
    console = logging.StreamHandler(io.StringIO())
    monkeypatch.setattr(root, "handlers", [console])
    monkeypatch.setattr(root, "level", logging.WARNING)
    monkeypatch.setattr(logging_setup, "_configured", False)
    monkeypatch.setattr(logging_setup, "user_log_dir", lambda: tmp_path)
    monkeypatch.setattr(logging_setup, "_quiet_third_parties", lambda: None)
    monkeypatch.setattr(crash_report, "_log_folder", lambda: str(tmp_path))
    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    shown = []
    crash_report.install_excepthook(notify=shown.append)

    try:
        try:
            raise RuntimeError("startup failed before logging setup")
        except RuntimeError:
            sys.excepthook(*sys.exc_info())
        assert len(shown) == 1 and "app.log" in shown[0]
        log = tmp_path / "app.log"
        assert log.is_file() and "startup failed before logging setup" in log.read_text(
            encoding="utf-8"
        )
    finally:
        for handler in list(root.handlers):
            if handler is not console:
                root.removeHandler(handler)
                handler.close()
