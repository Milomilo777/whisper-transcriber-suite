"""Give the cancelled worker its last write while the other window is running."""
import json
import threading
import wave
from types import SimpleNamespace

import pytest

from app.services.voice_clone_service import VoiceCloneWorker, VoiceCloneWorkerError
from core import synthetic_audio, tts_job
from tests.core.test_tts_job import _write_wav
from tests.timing import HANG_TIMEOUT


def test_cancelled_worker_cannot_publish_over_next_windows_piece(tmp_path):
    text = "First. " + "a" * 495 + "."
    voice = {"mode": "clone", "language": "", "references": ["same clip"]}

    def open_job():
        return tts_job.open_job("omnivoice", text, voice, 1.0, root=tmp_path)

    worker = VoiceCloneWorker("gui.py")
    release, exited = threading.Event(), threading.Event()
    outputs = []

    def write(line):
        command = json.loads(line)
        if command["action"] == "generate":
            outputs.append(command["output_path"])
            stopper.start()

    def wait(timeout):
        release.wait(timeout=HANG_TIMEOUT)
        exited.set()
        return 0

    pipe = SimpleNamespace(closed=False, write=write, flush=lambda: None)
    worker._process = SimpleNamespace(stdin=pipe, wait=wait, poll=lambda: 0 if exited.is_set() else None)

    def speak_a(piece, path, progress):
        worker.generate(piece, ["sample.wav"], path, consent_accepted=True)
        pytest.fail("The cancelled request should not return a result")

    def speak_b(piece, path, progress):
        assert path not in outputs
        _write_wav(path, 1, value=2)
        synthetic_audio.tag_wav(path)
        if not exited.is_set() and not release.is_set():
            # A finishes between B's WAV publication and its completion event.
            late = tmp_path / "late.wav"
            _write_wav(str(late), 1, value=1)
            synthetic_audio.tag_wav(late)
            late.replace(outputs[0])
            release.set()
        return 0.1

    stopper = threading.Thread(target=worker.stop, daemon=True)
    try:
        with pytest.raises(VoiceCloneWorkerError):
            tts_job.run(open_job(), speak_a)
        assert len(outputs) == 1
        try:
            result = tts_job.run(open_job(), speak_b)
        except tts_job.JobBusy:
            return  # Retaining ownership until the old writer exits is safe.
        with wave.open(result.output_path, "rb") as audio:
            assert audio.readframes(1) == b"\x02\x00"
    finally:
        release.set()
        if stopper.ident is not None:
            stopper.join(timeout=HANG_TIMEOUT)
