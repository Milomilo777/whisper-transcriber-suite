"""A duplicate Aqua mouse press during a caption drag cannot open the file picker."""
from types import SimpleNamespace
from unittest.mock import Mock

from app.widgets import tabs
from tests.app.test_transcribe_running_line import app


def test_caption_drag_does_not_browse(app, monkeypatch):
    app.update_idletasks()
    zone = app.transcribe_drop_zone
    monkeypatch.setattr(tabs.sys, "platform", "darwin")
    app.browse = Mock()
    app._live_captions = SimpleNamespace(_drag=("se", 1, 1, (0, 0, 400, 200)))
    zone.event_generate("<Button-1>", x=0, y=0)
    app.browse.assert_not_called()
    app._live_captions._drag = None
    zone.event_generate("<Button-1>", x=0, y=0)
    app.browse.assert_called_once_with()
