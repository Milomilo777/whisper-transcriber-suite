"""Errors that core raises in English are translated by the dialog that shows them."""
from __future__ import annotations

import ast
import inspect
import urllib.error
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import i18n
from app.dialogs import presets, problem_report
from core import offline
from core import presets as core_presets
from core import problem_report as pr


@pytest.fixture
def pseudo():
    """Every text that goes through the translation gets marked."""
    before = i18n.current_language()
    i18n.set_language(i18n.PSEUDO_LOCALE)
    yield
    i18n.set_language(before)


def _core_messages() -> set[str]:
    """The literal ValueError texts of core.presets."""
    return {
        node.exc.args[0].value for node in ast.walk(ast.parse(inspect.getsource(core_presets)))
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)
        and isinstance(node.exc.func, ast.Name) and node.exc.func.id == "ValueError" and node.exc.args
        and isinstance(node.exc.args[0], ast.Constant) and isinstance(node.exc.args[0].value, str)
    }


def test_every_preset_error_is_offered_to_the_translators():
    assert _core_messages() == set(presets._CORE_ERRORS)


def test_the_preset_dialog_translates_a_core_error(pseudo, monkeypatch, tmp_path):
    shown: list[str] = []
    monkeypatch.setattr(presets.messagebox, "showerror", lambda _title, text, **_k: shown.append(text))
    dialog: Any = SimpleNamespace(store=core_presets.PresetStore(Path(tmp_path) / "presets.json"))
    with pytest.raises(ValueError) as info:
        core_presets.valid_name("")
    presets.PresetsDialog._error(dialog, info.value)
    assert shown == [i18n.pseudo_translate(str(info.value))] and shown[0] != str(info.value)


def test_the_problem_report_translates_a_failed_send(pseudo, monkeypatch):
    def fail(error: Exception) -> str:
        def urlopen(*_a: Any, **_k: Any) -> Any:
            raise error
        monkeypatch.setattr(pr, "urlopen_https_only", urlopen)
        with pytest.raises(pr.ProblemReportError) as info:
            pr.send({"stats_url": "https://example.invalid/", "telemetry_opt_in": True}, "text")
        return problem_report._failure_text(info.value)

    assert fail(urllib.error.URLError("down")) == i18n.pseudo_translate(problem_report._NO_CONNECTION)
    refused = fail(urllib.error.HTTPError("https://example.invalid/", 503, "no", Message(), None))
    assert "HTTP 503" in refused and "The server refused" not in refused
    offline.set_offline(True)
    text = fail(AssertionError("sent while offline"))
    assert "Switch it off in the File menu" not in text
