"""Out-of-memory generation failures say so, in the worker's error events.

OmniVoice voice generation on a CPU peaks near 5 GiB; a close call raises a
bare ``MemoryError`` whose own text is empty or a raw allocation line, and
the tab shows the error event's message as-is. The worker must turn that
into a specific low-memory message instead of a generic failure.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from core import voice_clone_worker

_RUN = Path(__file__).resolve().parents[2]


def _run_worker(script_body: str, requests: list[dict], tmp_path) -> list[dict]:
    script = script_body + r'''
raise SystemExit(voice_clone_worker.main())
'''
    stdin = "".join(json.dumps(r) + "\n" for r in requests) + '{"action":"shutdown"}\n'
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=_RUN, env=dict(os.environ, WTS_PROFILE_DIR=str(tmp_path / "profile")),
        input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]


_STUB = r'''
import sys, types
from core import voice_clone_worker
voice_clone_worker.setup_logging = lambda *a, **kw: None
fake = types.ModuleType("core.voice_clone")
'''


def test_load_model_memory_error_says_not_enough_memory(tmp_path):
    script = _STUB + r'''
def load_model(device):
    raise MemoryError()
fake.load_model = load_model
sys.modules["core.voice_clone"] = fake
'''
    events = _run_worker(
        script,
        [{"action": "generate", "id": "r1", "text": "A test.", "output_path": "o.wav"}],
        tmp_path,
    )
    errors = [e for e in events if e["event"] == "error" and e.get("id") == "r1"]
    assert len(errors) == 1, events
    message = errors[0]["message"]
    assert message, events
    assert "memory" in message.lower(), message
    assert "MemoryError" in message, message


def test_generate_memory_error_says_not_enough_memory(tmp_path):
    script = _STUB + r'''
def load_model(device):
    return object()
def generate(*_a, **_kw):
    raise MemoryError("Unable to allocate 5.2 GiB for an array with shape (257, 100000) and data type float32")
fake.load_model = load_model
fake.generate = generate
sys.modules["core.voice_clone"] = fake
'''
    events = _run_worker(
        script,
        [{"action": "generate", "id": "r1", "text": "A test.", "output_path": "o.wav"}],
        tmp_path,
    )
    errors = [e for e in events if e["event"] == "error" and e.get("id") == "r1"]
    assert len(errors) == 1, events
    message = errors[0]["message"]
    assert message, events
    assert "memory" in message.lower(), message


def test_error_message_maps_out_of_memory_runtime_errors():
    note = voice_clone_worker.OUT_OF_MEMORY_NOTE.lower()
    for exc in (MemoryError(),
                MemoryError("Unable to allocate 2.1 GiB for an array"),
                RuntimeError("DefaultCPUAllocator: not enough memory: you tried to allocate 5200000000 bytes."),
                RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB.")):
        message = voice_clone_worker._error_message(exc)
        assert message.lower().startswith(note), message
        assert type(exc).__name__ in message, message


def test_error_message_keeps_other_errors_readable():
    assert voice_clone_worker._error_message(
        RuntimeError("OmniVoice produced no audio for this text.")
    ) == "OmniVoice produced no audio for this text."
    assert voice_clone_worker._error_message(
        ValueError("No text to speak.")
    ) == "No text to speak."


def test_error_message_survives_a_broken_exception():
    class BadStr:
        def __str__(self):
            raise RuntimeError("no str")

    assert voice_clone_worker._error_message(BadStr()) == "BadStr"
