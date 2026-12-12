"""Losing the command's output stream cannot undo a finished transcription."""

import gui


def test_closed_cli_pipe_keeps_the_completed_history_row(tmp_path, monkeypatch):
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
        if result.exists():
            raise BrokenPipeError("reader closed after decode")

    monkeypatch.setattr(transcriber, "transcribe", decode)
    monkeypatch.setattr(gui, "print", report, raising=False)
    args = gui._build_argparser().parse_args(["transcribe", str(source)])
    try:
        gui._cli_transcribe(args)
    except BrokenPipeError:
        pass  # A reporting failure may still affect the command's exit code.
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
