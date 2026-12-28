"""Losing the command's output stream cannot undo a finished transcription."""

import gui
import pytest


@pytest.mark.parametrize("closed_at_start", [False, True])
def test_closed_cli_pipe_keeps_the_completed_history_row(tmp_path, monkeypatch, closed_at_start):
    from core import config, history, transcriber

    source = tmp_path / "lecture.wav"
    source.touch()
    result = tmp_path / "lecture (1).txt"
    path = tmp_path / "history.db"
    database = history.HistoryDB
    db = database(path)
    monkeypatch.setattr(history, "HistoryDB", lambda: db)
    monkeypatch.setattr(config, "load_config", lambda: {"output_formats": ["txt"]})
    monkeypatch.setattr(transcriber, "config", {})
    monkeypatch.setattr(transcriber, "load_existing_model", lambda callback: True)

    def decode(task, progress, log, **kwargs):
        result.write_text("Finished lecture", encoding="utf-8")
        task.output_paths = [str(result)]
        progress(100)
        log("Saved")

    def report(*args, **kwargs):
        if closed_at_start:
            raise ValueError("output stream closed")
        if result.exists():
            raise BrokenPipeError("reader closed after decode")

    monkeypatch.setattr(transcriber, "transcribe", decode)
    monkeypatch.setattr(gui, "print", report, raising=False)
    args = gui._build_argparser().parse_args(["transcribe", str(source)])
    try:
        assert gui._cli_transcribe(args) == 0
    finally:
        db.close()

    reopened = database(path)
    try:
        reopened.mark_interrupted()
        row, = reopened.list_transcriptions()
        assert result.read_text(encoding="utf-8") == "Finished lecture"
        assert (row["status"], row["output_paths"]) == ("finished", [str(result)])
    finally:
        reopened.close()


@pytest.mark.parametrize("folder, beside", [(".", True), ("recovered", False)])
def test_cli_says_next_to_only_when_it_is_true(tmp_path, monkeypatch, capsys, folder, beside):
    from core import config, history, transcriber

    source = tmp_path / "talk.wav"
    source.touch()
    result = tmp_path / folder / "talk.txt"
    result.parent.mkdir(exist_ok=True)
    db = history.HistoryDB(tmp_path / "history.db")
    monkeypatch.setattr(history, "HistoryDB", lambda: db)
    monkeypatch.setattr(config, "load_config", lambda: {"output_formats": ["txt"]})
    monkeypatch.setattr(transcriber, "config", {})
    monkeypatch.setattr(transcriber, "load_existing_model", lambda callback: True)

    def decode(task, progress, log, **kwargs):
        result.write_text("Finished", encoding="utf-8")
        task.output_paths = [str(result)]

    monkeypatch.setattr(transcriber, "transcribe", decode)
    try:
        assert gui._cli_transcribe(gui._build_argparser().parse_args(["transcribe", str(source)])) == 0
    finally:
        db.close()
    said = capsys.readouterr().out
    assert "wrote 1 output(s)" in said and str(result) in said
    assert (f"next to {source}" in said) is beside
