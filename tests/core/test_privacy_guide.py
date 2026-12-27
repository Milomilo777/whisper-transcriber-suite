"""Check the cleanup guide against the desktop actions without opening Tk."""
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_cleanup_links():
    docs = ROOT / "docs"
    offline = (docs / "WORK_OFFLINE.md").read_text("utf-8")
    config = (docs / "CONFIG.md").read_text("utf-8")
    for anchor in ("where-copies-can-remain", "before-sharing-an-interview"):
        assert f"](WORK_OFFLINE.md#{anchor})" in config
        assert f"](#{anchor})" in offline
        assert "## " + anchor.replace("-", " ") + "\n" in offline.lower()
    assert "](CONFIG.md#network-use)" in offline and "## Network use\n" in config
    for name in ("history.db", "search.db", "transcript-recovery", "live-transcripts",
                 "translation-drafts", "ai-results", "translation-recovery", "partials", "viewer-drafts", "live-journal", "server_jobs",
                 "server_outputs", "app.log", "recent_files_dismissed"):
        assert name in offline


@pytest.mark.parametrize("name", ["sample", "گفت‌وگو"])
def test_recent_clear_survivors(tmp_path, monkeypatch, name):
    from app import app
    from core.history import HistoryDB

    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    source = tmp_path / (name + ".wav")
    source.write_bytes((ROOT / "tests/fixtures/sample.wav").read_bytes())
    output = tmp_path / "redirected" / (name + ".srt")
    output.parent.mkdir()
    output.write_bytes((ROOT / "tests/integrations/fixtures/sample_unicode.srt").read_bytes())
    files = {p: p.read_bytes() for p in (source, output)}
    task = SimpleNamespace(file_path=str(source), status="finished")
    db = HistoryDB(tmp_path / "history.db")
    task.history_id = db.insert_transcription(str(source))
    task.output_paths = [str(output)]
    assert db.finish_transcription(task.history_id, task.status, task.output_paths)
    window = SimpleNamespace(queue=[task], history=db, refresh=lambda: None,
                             app_config=dict(telemetry_opt_in=False, update_check_enabled=False))
    saved = {}
    monkeypatch.setattr(app, "save_config", saved.update)
    app.App.remove_task(window, task)
    assert not window.queue
    app.App._clear_recent(window)
    assert saved["recent_files_dismissed"] == [str(source)]
    db.close()
    db = HistoryDB(tmp_path / "history.db")
    try:
        assert db.list_transcriptions()[0]["file_path"] == str(source)
        assert all(p.read_bytes() == content for p, content in files.items())
        source.unlink()
        window.history = db
        app.App._clear_recent(window)
        assert len(db.list_transcriptions()) == 1 and output.exists()
    finally:
        db.close()
