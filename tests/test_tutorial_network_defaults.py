"""The first-run guide must distinguish local speech processing from network use."""
import threading
from pathlib import Path
from unittest.mock import MagicMock

from core import config, stats

from tests.timing import HANG_TIMEOUT


def test_tutorial_does_not_promise_automatic_offline_mode_after_model_download(monkeypatch):
    settings = dict(config.DEFAULT_CONFIG)
    attempted = threading.Event()
    requests = []

    def capture(request, **kwargs):
        requests.append(request.get_method())
        attempted.set()
        return MagicMock()

    monkeypatch.setattr(stats, "urlopen_https_only", capture)
    payload = stats.build_stats_payload(
        model="small", language="en", audio_duration=4, transcription_time=2,
        status="finished", word_count=8,
    )
    assert stats.post_stats_async(settings, payload)
    assert attempted.wait(HANG_TIMEOUT) and requests == ["POST"]

    guide = Path(__file__).resolve().parents[1] / "docs" / "tutorial" / "INSTALL_AND_USE.md"
    text = " ".join(guide.read_text(encoding="utf-8").lower().split())
    promises = [phrase for phrase in ("nothing uploaded", "after that it's fully offline") if phrase in text]
    assert not promises, f"Default settings attempted a stats POST despite these claims: {promises}"
    assert "usage statistics by default" in text
    assert "help → usage statistics" in text
    assert "file → work offline" in text
    assert "(../work_offline.md)" in text
    assert "local whisper" in text and "cloud engines send audio" in text
