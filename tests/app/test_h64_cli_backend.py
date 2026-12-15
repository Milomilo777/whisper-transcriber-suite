"""A saved independent engine can silently ignore an explicit CLI model."""

from core import history, transcriber
from core.history import HistoryDB
from tests.core.test_gui_cli_model import cli  # noqa: F401


def test_explicit_cli_model_is_not_misattributed_to_whisper_cpp(cli, tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    monkeypatch.setattr(history, "HistoryDB", lambda: HistoryDB(path))
    cli["cfg"]["transcribe_backend"] = "whisper_cpp"
    used = []

    def decode(task, *args, **kwargs):
        used.append(transcriber.config.get("transcribe_backend") or "faster_whisper")
        result = tmp_path / "clip.srt"
        result.write_text("output", encoding="utf-8")
        task.output_paths = [str(result)]

    monkeypatch.setattr(transcriber, "transcribe", decode)
    code = cli["run"]("--model", "tiny")
    if code:
        # Refusing an incompatible request before decoding is also safe.
        assert code == 2 and not cli["saved"] and not cli["calls"]
        assert not used
        return

    db = HistoryDB(path)
    try:
        row, = db.list_transcriptions()
        assert row["status"] == "finished"
        assert (used, row["model"]) == (["faster_whisper"], "faster-whisper-tiny")
    finally:
        db.close()
