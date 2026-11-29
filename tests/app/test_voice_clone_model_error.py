"""The voice-clone worker's ``model_error`` must reach the log.

core.voice_clone_worker emits a STANDALONE ``model_error`` when its voice
runtime cannot initialise (a missing/broken SciPy DLL on Windows) and then
exits. The service dropped the event without logging, so the only visible
symptom was the generic "The voice-clone worker exited unexpectedly." and
the real, diagnosable cause was lost.
"""
from app.services.voice_clone_service import VoiceCloneWorker


def test_a_model_error_event_is_logged_for_the_user():
    seen: list[str] = []
    worker = VoiceCloneWorker("gui.py", log=seen.append)

    worker._handle({"event": "model_error",
                    "message": "Voice runtime initialization failed: no DLL"})

    assert any("Voice runtime initialization failed: no DLL" in line for line in seen), seen


def test_a_model_error_without_a_message_still_logs_something():
    seen: list[str] = []
    worker = VoiceCloneWorker("gui.py", log=seen.append)

    worker._handle({"event": "model_error"})

    assert seen, seen
