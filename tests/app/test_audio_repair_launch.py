"""Audio repair must release the input grab even when no worker starts."""
from unittest.mock import Mock

from app.dialogs import media_audio


def test_launch_failure_closes_audio_repair(monkeypatch, tmp_path):
    master = Mock()
    window = Mock()
    notice = Mock()
    monkeypatch.setattr(media_audio.tk, "Toplevel", Mock(return_value=window))
    monkeypatch.setattr(media_audio.tk, "StringVar", Mock())
    for widget in ("Frame", "Label", "Button"):
        monkeypatch.setattr(media_audio.ttk, widget, Mock())
    monkeypatch.setattr(media_audio, "place_over", Mock())
    monkeypatch.setattr(media_audio, "notify", notice)
    thread = Mock()
    thread.start.side_effect = RuntimeError("no threads")
    monkeypatch.setattr(media_audio, "Thread", Mock(return_value=thread))

    assert media_audio.offer_repaired_audio(master, Mock(), tmp_path) is None
    window.grab_set.assert_called_once()
    window.destroy.assert_called_once()
    notice.assert_called_once_with(master, "Could not make an audio copy.", "warning")
    master.wait_window.assert_not_called()
