"""The speaker commands of the transcript viewer's context menu."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import viewer_speakers


@pytest.mark.parametrize("store, count", [(False, 2), (True, 1)])
def test_store_edition_hides_the_speaker_models_it_cannot_install(monkeypatch, store, count):
    monkeypatch.setattr(viewer_speakers.distribution, "is_store_build", lambda: store)
    viewer = SimpleNamespace(media_path="talk.wav", _dirty=False, segments=[{"text": "Hello"}])
    menu = Mock()
    viewer_speakers.add_commands(viewer, menu)
    labels = [call.kwargs["label"] for call in menu.add_command.call_args_list]
    assert len(labels) == count
    assert (viewer_speakers._("Identify speakers\u2026") in labels) is not store
    assert viewer_speakers._("Label by microphone channel\u2026") in labels
