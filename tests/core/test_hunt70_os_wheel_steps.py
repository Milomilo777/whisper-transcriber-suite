"""Wheel events smaller than one notch add up instead of being lost or counted as a notch."""
from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest

from app.widgets.wheel import WheelSteps

APP = Path(__file__).resolve().parents[2] / "app"


def _event(delta: int = 0, num: Any = "??") -> Any:
    return types.SimpleNamespace(delta=delta, num=num)


def _run(platform: str, deltas: list[int], monkeypatch: pytest.MonkeyPatch) -> list[int]:
    monkeypatch.setattr(sys, "platform", platform)
    steps = WheelSteps()
    return [steps(_event(delta)) for delta in deltas]


@pytest.mark.parametrize("delta", [1, 7, 30, 40, 60])
def test_small_windows_deltas_add_up_to_one_unit_per_notch(delta: int, monkeypatch: pytest.MonkeyPatch) -> None:
    count = 360 // delta * 2
    total = delta * count
    assert sum(_run("win32", [-delta] * count, monkeypatch)) == total // 120
    assert sum(_run("win32", [delta] * count, monkeypatch)) == -(total // 120)


def test_whole_notches_scroll_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run("win32", [120, -120, -240], monkeypatch) == [-1, 1, 2]
    assert _run("darwin", [1, -1, -5], monkeypatch) == [-1, 1, 5]


def test_turning_round_is_not_delayed_by_the_old_part(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run("win32", [-90, 60, 60], monkeypatch) == [0, 0, -1]


def test_x11_buttons_scroll_one_unit_each() -> None:
    steps = WheelSteps()
    assert [steps(_event(num=num)) for num in (4, 5, 8, 9)] == [-1, 1, -1, 1]  # 8, 9: Tk 9


def test_only_the_helper_reads_the_wheel_delta() -> None:
    passed_on = 'given["delta"] = event.delta'  # reading_text.py hands the event to the box behind, unread
    users = [p.name for p in APP.rglob("*.py")
             if p.name != "wheel.py"
             and ".delta" in p.read_text(encoding="utf-8").replace("event.delta as", "").replace(passed_on, "")]
    assert users == []
