"""English in the first picker must not hide French in the second picker."""

from unittest.mock import Mock

import pytest

from app.app import App
from app.dialogs import english_only_model as dialog
from core import model_manager


@pytest.mark.parametrize("first, second", [("French", "English"), ("English", "French")])
def test_both_orders_offer_multilingual_model_before_add(tmp_path, monkeypatch, first, second):
    source = tmp_path / "interview.wav"
    source.touch()
    ask = Mock(return_value=dialog.CHOICE_CANCEL)
    monkeypatch.setattr(dialog, "ask_english_only", ask)
    monkeypatch.setattr(model_manager, "model_downloaded", lambda *args: False)
    app = App.__new__(App)
    app.app_config = {"transcribe_backend": "faster_whisper", "whisper_model": "tiny.en"}
    app.fv = Mock()
    app.fv.get.return_value = str(source)
    app.log = Mock()
    app.transcribe_lang_var = Mock()
    app.transcribe_lang_var.get.return_value = first
    app.transcribe_lang2_var = Mock()
    app.transcribe_lang2_var.get.return_value = second
    app.mixed_lang_var = Mock()
    app.mixed_lang_var.get.return_value = True
    app.transcribe_start_time_var = app.transcribe_end_time_var = Mock()
    app.transcribe_start_time_var.get.return_value = ""
    # Destination preflight now checks the captured pair before scheduling I/O.
    app._run_input_check = Mock()
    pair, reason = app._selected_language_pair()
    assert not reason and pair and set(pair) == {"en", "fr"}

    app.add()

    ask.assert_called_once()
    app._run_input_check.assert_not_called()
