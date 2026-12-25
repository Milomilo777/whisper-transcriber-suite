"""A run that wanted the graphics card and ended on the processor is said at the job itself."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from core import transcriber as tr
from core.transcriber import EffectiveDevice
from tests.core.test_gui_cli_one_shot_flags import cli  # noqa: F401 - the fixture

FELL_BACK = EffectiveDevice("cpu", "int8", "cuda", True, "Library cublas64_12.dll is not found")
ON_GPU = EffectiveDevice("cuda", "float16", "cuda", False)


def _run(cli: dict[str, Any], monkeypatch, capsys, devices: list[EffectiveDevice], etas: list[Any]) -> list[str]:  # noqa: F811
    state = {"device": devices[0]}
    monkeypatch.setattr(tr, "get_effective_device", lambda *_a: state["device"])

    def transcribe(task, progress_cb, _log_cb, language_cb=None):
        for percent, (device, eta) in enumerate(zip(devices, etas)):
            state["device"], task.live_eta_s = device, eta
            progress_cb(percent)

    monkeypatch.setattr(tr, "transcribe", transcribe)
    assert cli["run"]() == 0
    return [line for line in capsys.readouterr().err.splitlines() if "CPU" in line]


def test_the_command_line_warns_once_and_names_the_time_once(cli, monkeypatch, capsys):  # noqa: F811
    lines = _run(cli, monkeypatch, capsys, [FELL_BACK] * 4, [None, None, 11_798.0, 11_700.0])
    assert len(lines) == 2
    assert lines[0].startswith("[cli] WARNING: The GPU could not be used") and "cublas64_12.dll" in lines[0]
    assert lines[1] == "[cli] on the CPU: about 3 h 17 min left"


def test_the_command_line_names_a_short_time_in_plain_english(cli, monkeypatch, capsys):  # noqa: F811
    lines = _run(cli, monkeypatch, capsys, [FELL_BACK] * 3, [-1.0, 0.0, 20.0])
    assert lines[1:] == ["[cli] on the CPU: under 1 min left"]


def test_the_command_line_warns_when_the_card_fails_during_the_file(cli, monkeypatch, capsys):  # noqa: F811
    lines = _run(cli, monkeypatch, capsys, [ON_GPU, ON_GPU, FELL_BACK], [60.0, 50.0, 4000.0])
    assert [line.split(":")[0] for line in lines] == ["[cli] WARNING", "[cli] on the CPU"]


@pytest.mark.parametrize("device", [ON_GPU, EffectiveDevice("cpu", "int8", "cpu", False)])
def test_the_command_line_says_nothing_when_nothing_went_wrong(cli, monkeypatch, capsys, device):  # noqa: F811
    assert _run(cli, monkeypatch, capsys, [device] * 2, [None, 9000.0]) == []


@pytest.mark.parametrize("worker, said", [
    ({"downgraded": True, "device": "cpu", "requested_device": "cuda"}, True),
    ({"downgraded": True, "device": "cpu", "requested_device": ""}, True),
    ({"downgraded": False, "device": "cpu", "requested_device": "cpu"}, False),
    ({"downgraded": True, "device": "cuda", "requested_device": "cuda"}, False),  # another compute type
    ({}, False),
])
def test_the_window_asks_the_worker_of_this_job(worker, said):
    from app.widgets.tabs import runs_without_wanted_gpu

    job, other = SimpleNamespace(), SimpleNamespace()
    assert runs_without_wanted_gpu(job, [{"task": other}, {"task": job, **worker}]) is said
    assert runs_without_wanted_gpu(other, [{"task": job, **worker}]) is False
    assert runs_without_wanted_gpu(None, [{"task": None, **worker}]) is False
