"""The intersection of an out-of-bounds clip and the video is empty."""
from unittest.mock import Mock

from app.services import download_service as ds
from tests.core.test_download_timecode_submission import _enqueue_app, _submit


def test_range_entirely_after_end_cannot_queue_a_full_download(tmp_path, monkeypatch):
    app, _ = _enqueue_app("2:00", "3:00")
    app.download_folder_var.set(str(tmp_path))
    app._download_duration = 90.0
    monkeypatch.setattr(ds, "save_config", Mock())
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    warning = Mock()
    monkeypatch.setattr("tkinter.messagebox.showwarning", warning)

    _submit(app)

    assert app.download_queue == []
    warning.assert_called_once()
