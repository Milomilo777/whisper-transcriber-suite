"""A live speech stream from a phone runs up to two hours without asking the system to
stay awake. Jobs, Live and the other computer's queue all do ask."""
import sys
import types
from pathlib import Path

from core.server import speech


def test_the_computer_is_kept_awake_while_it_receives_speech(monkeypatch, tmp_path):
    awake = []

    import contextlib

    class Awake(contextlib.ContextDecorator):
        def __enter__(self):
            awake.append(True)
            return self

        def __exit__(self, *_exc):
            awake.pop()
            return False

    import core.keep_awake
    monkeypatch.setattr(core.keep_awake, "keep_awake", Awake)
    monkeypatch.setattr(speech, "keep_awake", Awake, raising=False)
    config = types.ModuleType("core.config")
    config.load_config = lambda **_k: {"vad_enabled": False}
    monkeypatch.setitem(sys.modules, "core.config", config)
    monkeypatch.setattr(speech.live_draft, "installed_model", lambda *_a, **_k: str(tmp_path))
    monkeypatch.setattr(speech.live_draft, "draft_config", lambda *_a: None)
    monkeypatch.setattr(speech, "preferred", lambda *_a: None)

    seen = []
    monkeypatch.setattr(speech.Stream, "worker",
                        lambda self, choice, backup: (seen.append(bool(awake)), self.end()))
    stream = speech.Stream(Path(tmp_path) / "speech" / "one", keep=False)
    speech.launch(stream)

    assert stream.state == "done", stream.reason
    assert seen == [True], "the stream ran without keep_awake(), so an idle computer goes to sleep"
