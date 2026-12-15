"""Check public bug-report instructions against a normal, local app log."""

import logging
import re
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from core import logging_setup


@pytest.mark.parametrize("document", ["docs/INSTALL.md", ".github/ISSUE_TEMPLATE/bug_report.yml"])
def test_log_sharing_steps_warn_about_private_file_names(tmp_path, document):
    media = tmp_path / "Confidential interview.wav"
    media.touch()
    log = tmp_path / logging_setup.LOG_FILENAME
    logger = logging.Logger(logging_setup.UI_LOGGER_NAME, logging.INFO)
    with closing(logging.FileHandler(log, encoding="utf-8")) as handler:
        handler.setFormatter(logging_setup.RedactingFormatter(logging_setup.LOG_FORMAT))
        logger.addHandler(handler)
        host = SimpleNamespace(_ui_logger=logger, fv=Mock(), nb=Mock(), t1=object())
        host.log = App.log.__get__(host)
        App.open_paths(host, [str(media)])
    text = log.read_text(encoding="utf-8")
    instructions = (Path(__file__).resolve().parents[1] / document).read_text(encoding="utf-8")
    if document.endswith(".md"):
        instructions = instructions.split("### The app crashes", 1)[1].split("\n##", 1)[0]
    if media.name in text and "app.log" in instructions:
        assert re.search(r"redact|anonymi[sz]e|remove .*?(?:names|private|personal|sensitive)",
                         instructions, re.IGNORECASE), (document, text)
