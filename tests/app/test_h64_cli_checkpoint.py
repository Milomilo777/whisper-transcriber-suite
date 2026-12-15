"""A failed command can already have a complete, recoverable transcript."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import gui
from app import app as main
from core import _checkpoint as cp, config, history, transcriber
from tests.core.test_transcription_endpoint_bounds import (
    Segment, Word, endpoint_case, install_model,
)


@pytest.mark.parametrize("missed_read", [False, True])
def test_cli_export_failure_is_offered_at_next_app_launch(endpoint_case, tmp_path, monkeypatch, missed_read):
    install_model(monkeypatch, [Segment(0.1, 1.8, words=[Word(0.2, 0.5)])])
    database = history.HistoryDB
    path = tmp_path / "history.db"
    monkeypatch.setattr(history, "HistoryDB", lambda: database(path))
    monkeypatch.setattr(config, "load_config", lambda: dict(transcriber.config))
    monkeypatch.setattr(gui, "print", Mock(), raising=False)
    monkeypatch.setattr("core.hub.model_weights_present", lambda *a: True)
    monkeypatch.setattr("core.media_audio.probe_audio_tracks", lambda source: [])
    monkeypatch.setattr(transcriber, "load_existing_model", lambda cb: True)
    write = Mock(side_effect=MemoryError() if missed_read else OSError("Output drive full"))
    monkeypatch.setattr(transcriber, "_write_task_outputs", write)
    source = str(endpoint_case.audio)
    args = gui._build_argparser().parse_args(["transcribe", source, "--formats", "txt"])
    with monkeypatch.context() as patch:
        if missed_read:
            patch.setattr(cp, "has_resume_checkpoint", lambda *a: False)
        assert gui._cli_transcribe(args) == 4
    write.assert_called_once()
    saved = cp.load_checkpoint(source)
    assert saved and saved["transcription_completed"] and saved["segments"]
    assert cp.has_resume_checkpoint(source, saved["resume_id"])

    db = database(path)
    try:
        row, = db.list_transcriptions()
        assert row["status"] == "error"
        assert row["run_options"]["checkpoint_dispatch"]["owner"] == saved["owner_run_id"]
        monkeypatch.setattr(main.messagebox, "askyesno", lambda *a, **kw: True)
        app = SimpleNamespace(
            history=db, queue=[], log=Mock(), refresh=Mock(),
            _when_worker_ready=lambda ready, **kw: ready(),
        )
        main.App._maybe_offer_crash_resume(app)
        assert [t.resume_from_checkpoint for t in app.queue] == [saved["resume_id"]]
        assert app.queue[0].output_formats == ["txt"]
    finally:
        db.close()
