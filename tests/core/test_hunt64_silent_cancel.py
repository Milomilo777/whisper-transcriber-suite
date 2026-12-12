"""A silent decode is not proof that its selected empty exports were saved."""

import errno

from core import convert, transcriber as tr
from tests.core.test_transcription_endpoint_bounds import endpoint_case, install_model  # noqa: F401
from tests.core.test_worker_error_outputs import _run


def test_failed_silent_export_after_cancel_does_not_announce_a_result(
    endpoint_case, monkeypatch, capsys,
):
    install_model(monkeypatch, [])
    monkeypatch.setattr(tr.media_audio, "probe_audio_tracks", lambda path: [])
    attempted = []

    def run_silence(task, *args, **kwargs):
        task.file_path = str(endpoint_case.audio)
        task.output_formats = ["srt", "json"]

        def failed_export(target, payload):
            attempted.append(target)
            task.cancelled = True
            raise OSError(errno.ENOSPC, "no space for exports")

        monkeypatch.setattr(convert, "_stage_output", failed_export)
        tr.transcribe(task, *args, **kwargs)

    events = _run(monkeypatch, capsys, run_silence)
    assert any(path.endswith(".srt") for path in attempted)
    assert any(path.endswith(".output-recovery.json") for path in attempted)
    terminal, = [e for e in events if e["event"] in ("done", "error")]
    assert not terminal.get("outputs")
    assert terminal["event"] == "error" or (
        terminal["cancelled"] and not terminal["no_speech"]
    )
