"""The worker reports in English. Each Scribe reason must reach the person translated."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

import app.i18n as i18n
from app.offline_text import shown_error

SOURCE = Path(__file__).resolve().parents[2] / "core" / "backends" / "scribe.py"
VALUES = {"code": 503, "path": "C:/می‌روم/scribe-1.txt"}


def reasons() -> list[str]:
    calls = [node for node in ast.walk(ast.parse(SOURCE.read_text(encoding="utf-8")))
             if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_"]
    return sorted({ast.literal_eval(call.args[0]) for call in calls})


@pytest.mark.parametrize("reason", reasons())
@pytest.mark.parametrize("prefix", ["", "scribe load failed: "])
def test_every_reason_is_translated(monkeypatch, reason, prefix):
    catalog = i18n._Catalog("de", {reason: "می‌روم " + reason}, 2, lambda n: 0, "ltr")
    monkeypatch.setattr(i18n, "_STATE", catalog)
    english = prefix + reason.format(**VALUES)
    assert shown_error(RuntimeError(english)) == "می‌روم " + reason.format(**VALUES)


def test_other_text_is_untouched(monkeypatch):
    assert len(reasons()) == 15
    assert shown_error("Scribe failed (HTTP 503)") == "Scribe failed (HTTP 503)"
