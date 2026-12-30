"""The dictation worker receives one bounded utterance and never a file."""
import base64
import io
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services.live_service import LiveTranscriber, LiveWorkerError
from core import live_model
from tests.timing import HANG_TIMEOUT


def test_dictation_worker_round_trip(monkeypatch):
    from core import hardware, transcriber, worker

    service = LiveTranscriber("gui.py", dictation=True, expected_main="model")
    pcm = b"\0\x80\xff\x7f" * (16000 * 30)
    messages = []

    def receive(line):
        assert len(line) < worker.DICTATION_COMMAND_LIMIT
        cmd = json.loads(line)
        assert "file_path" not in cmd
        messages.append(cmd)
        result = worker._dictate(cmd)
        service._handle(dict(event="live_result", id=cmd["id"], **result))

    reply = SimpleNamespace(language="fa", language_probability=1)
    text = "\u0633\u0644\u0627\u0645\u200c \U0001f600"
    model = Mock()
    model.transcribe.return_value = ([dict(text=text)], reply)
    monkeypatch.setattr(transcriber, "MODEL_READY", True)
    monkeypatch.setattr(transcriber, "MODEL", model)
    monkeypatch.setattr(transcriber, "config", {"transcribe_backend": "faster_whisper"})
    proc = SimpleNamespace(stdin=SimpleNamespace(write=receive, flush=lambda: None),
                           stdout=None, poll=lambda: None, pid=os.getpid())
    launch = Mock(return_value=proc)
    monkeypatch.setattr(hardware, "transcription_worker_env", lambda: {})
    monkeypatch.setattr("app.services.live_service.subprocess.Popen", launch)
    service.start(wait_ready=False)
    service._reader.join(timeout=HANG_TIMEOUT)
    env = launch.call_args.kwargs["env"]
    assert env[live_model.DICTATION_ENV] == env["HF_HUB_OFFLINE"] == "1"
    assert env[live_model.LIVE_MAIN_ENV] == "model"
    assert service.memory_mb() > 0
    assert service.transcribe_pcm(pcm) == text
    samples = model.transcribe.call_args.args[0]
    assert samples.dtype.name == "float32" and samples.shape == (960000,)
    assert list(samples[:2]) == [-1, 32767 / 32768]
    assert service.transcribe_pcm(pcm[:4]) == text
    assert [m["language"] for m in messages] == [None, None]
    assert not service.locked_language
    service.language = "fa"
    service.transcribe_pcm(pcm[:4])
    assert model.transcribe.call_args.kwargs["language"] == "fa"
    assert len({m["id"] for m in messages}) == 3


@pytest.mark.parametrize("pcm", [b"", b"x", b"\x00" * 1920002], ids=["empty", "unaligned", "long"])
def test_invalid_pcm_rejected_on_both_sides(pcm, monkeypatch):
    from core import transcriber, worker

    decode = Mock()
    monkeypatch.setattr(transcriber, "transcribe_chunk_to_text", decode)
    with pytest.raises(LiveWorkerError, match="audio"):
        LiveTranscriber("gui.py", dictation=True).transcribe_pcm(pcm)
    with pytest.raises(ValueError, match="audio"):
        worker._dictate({"pcm": base64.b64encode(pcm).decode("ascii")})
    decode.assert_not_called()


def test_no_dictation_through_regular_worker():
    with pytest.raises(LiveWorkerError, match="dictation"):
        LiveTranscriber("gui.py").transcribe_pcm(b"00")


def test_blocked_dictation_pipe_is_bounded(monkeypatch):
    proc = Mock()
    proc.poll.return_value = None
    timer = Mock()
    monkeypatch.setattr("app.services.live_service.threading.Timer", timer)
    service = LiveTranscriber("gui.py", dictation=True)
    service._process = proc

    def stuck():
        timer.return_value.start.assert_called_once()
        timer.call_args.args[1]()
        proc.kill.assert_called_once()
        raise BrokenPipeError()

    proc.stdin.flush.side_effect = stuck
    with pytest.raises(LiveWorkerError):
        service.transcribe_pcm(b"00")
    timer.return_value.cancel.assert_called_once()
    assert not service._pending


def test_worker_forces_offline_and_decodes_full_minute(monkeypatch, tmp_path):
    from core import offline, transcriber, worker

    cfg = dict(model_path=str(tmp_path), transcribe_backend="faster_whisper")
    (tmp_path / "tokenizer.json").write_text("{}")
    monkeypatch.setenv(live_model.DICTATION_ENV, "1")
    monkeypatch.delenv(live_model.LIVE_MODEL_ENV, raising=False)
    monkeypatch.setenv(live_model.LIVE_MAIN_ENV, live_model.main_model_identity(cfg))
    monkeypatch.setattr(offline, "_override", False)
    monkeypatch.setattr(transcriber, "config", cfg)
    monkeypatch.setattr(worker, "_worker_config", lambda: cfg)
    monkeypatch.setattr(worker, "setup_logging", Mock())
    monkeypatch.setattr(worker, "_on_pipe_closed", Mock())
    monkeypatch.setattr(worker, "load_existing_model", lambda cb: offline.is_offline())
    emit = Mock()
    monkeypatch.setattr(worker, "emit", emit)
    result = dict(text="test", segments=[], language="en", language_probability=1)
    decode = Mock(side_effect=[result, RuntimeError("private")])
    monkeypatch.setattr(transcriber, "transcribe_chunk_to_text", decode)
    pcm = bytes(1_920_000)
    command = dict(action="transcribe_live", id="one", pcm=base64.b64encode(pcm).decode("ascii"))
    other = dict(command, id="two", pcm="AAA=")
    lines = [command, other, {"action": "shutdown"}]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(json.dumps(x) + "\n" for x in lines)))
    assert worker.main() == 0
    assert decode.call_count == 2
    assert decode.call_args_list[0].args == (pcm,)
    emit.assert_any_call("live_result", id="one", file_path="", **result)
    emit.assert_any_call("live_error", id="two", message="Dictation failed.")


def test_dictation_requires_local_tokenizer_and_selected_model(tmp_path, monkeypatch):
    config = dict(model_path=str(tmp_path), transcribe_backend="faster_whisper")
    monkeypatch.delenv(live_model.LIVE_MODEL_ENV, raising=False)
    monkeypatch.delenv(live_model.LIVE_MAIN_ENV, raising=False)
    monkeypatch.setenv(live_model.DICTATION_ENV, "1")
    (tmp_path / "model.bin").write_bytes(b"weights")
    (tmp_path / "tokenizer.json").write_text("{}")
    with pytest.raises(RuntimeError):
        live_model.prepare_worker_model(config)
    monkeypatch.setenv(live_model.LIVE_MAIN_ENV, live_model.main_model_identity(config))
    live_model.prepare_worker_model(config)
    (tmp_path / "tokenizer.json").unlink()
    with pytest.raises(RuntimeError):
        live_model.prepare_worker_model(config)


def test_dictation_rejects_file_only_backend_before_load_and_decode(monkeypatch):
    from core import transcriber

    cfg = dict(transcribe_backend="nvidia_asr")
    monkeypatch.delenv(live_model.LIVE_MODEL_ENV, raising=False)
    monkeypatch.setenv(live_model.LIVE_MAIN_ENV, live_model.main_model_identity(cfg))
    monkeypatch.setenv(live_model.DICTATION_ENV, "1")
    with pytest.raises(RuntimeError, match="faster-whisper"):
        live_model.prepare_worker_model(cfg)
    monkeypatch.setattr(transcriber, "MODEL_READY", True)
    monkeypatch.setattr(transcriber, "config", cfg)
    with pytest.raises(RuntimeError, match="faster-whisper"):
        transcriber.transcribe_chunk_to_text(b"00")
