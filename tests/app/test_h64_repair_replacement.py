"""A different file restored at a repair path is not temporary data of the old job."""

from types import SimpleNamespace
from unittest.mock import Mock

from app.app import App
from app.dialogs import media_audio as dialog
from core import _checkpoint as cp
from core.task import TranscriptionTask


def test_remove_keeps_a_replacement_at_the_repair_name(tmp_path, monkeypatch):
    source = tmp_path / "lecture.mkv"
    source.touch()
    repair = tmp_path / "repaired-audio-123-abcd1234.wav"
    repair.write_bytes(b"old repair")
    monkeypatch.setattr(cp, "partials_dir", lambda: tmp_path)
    copy = dialog.RepairedAudio(repair, 1, 2)
    monkeypatch.setattr(dialog, "offer_repaired_audio", lambda *args: copy)
    failed = TranscriptionTask(str(source))
    failed.status = "error"
    failed.can_repair_audio = True
    app = SimpleNamespace(
        queue=[failed], workers=[], refresh=Mock(), _closing=False,
        _selected_tasks=lambda: [failed], _active_dup_in_queue=lambda path: False,
    )
    App._repair_selected_task(app)
    retry = app.queue[-1]
    assert retry.repair_name == repair.name
    retry.status = "finished"
    restored = tmp_path / "from-backup.wav"
    restored.write_bytes(b"different recording restored while the app is open")
    restored.replace(repair)

    App.remove_task(app, retry)

    assert repair.exists() and repair.read_bytes().startswith(b"different recording")


def test_replacement_while_repair_dialog_is_open_is_neither_used_nor_discarded(tmp_path, monkeypatch):
    path = tmp_path / "repaired-audio-123-abcd1234.wav"
    path.write_bytes(b"original")
    copy = dialog.RepairedAudio(path, 1, 2)
    path.write_bytes(b"restored recording")
    dialog._discard_copy(copy)
    assert path.read_bytes() == b"restored recording"
    failed = TranscriptionTask(str(tmp_path / "lecture.mkv"))
    failed.status, failed.can_repair_audio = "error", True
    monkeypatch.setattr(cp, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(dialog, "offer_repaired_audio", lambda *args: copy)
    app = SimpleNamespace(queue=[failed], _selected_tasks=lambda: [failed],
                          _active_dup_in_queue=lambda path: False, refresh=Mock())
    App._repair_selected_task(app)
    assert app.queue == [failed]
