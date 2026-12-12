"""Changes made for the next file while an earlier file check is pending."""
from types import SimpleNamespace

import pytest

from app.app import App


@pytest.fixture
def picker(monkeypatch):
    app = App.__new__(App)
    app._closing = False
    app.app_config = {"whisper_model": "tiny", "output_formats": ["txt"]}
    app.queue = []
    app.pb = {}
    app.t2 = object()
    app.nb = SimpleNamespace(select=lambda tab: None)
    app.log = lambda message: None
    app.refresh = lambda: None
    app._engine_uses_whisper_model = lambda: True
    app._ensure_transcribe_ready = lambda: True
    monkeypatch.setattr("app.dialogs.media_audio.choose_queued_audio", lambda parent, task: True)
    monkeypatch.setattr("core.task_settings._no_ui_from_disk", lambda: {})
    fields = {"start": "10", "end": "20", "language": "Persian"}
    app.transcribe_start_time_var = SimpleNamespace(get=lambda: fields["start"])
    app.transcribe_end_time_var = SimpleNamespace(get=lambda: fields["end"])
    app.transcribe_lang_var = SimpleNamespace(get=lambda: fields["language"])

    # Run the real filesystem probes, holding their callbacks as a busy UI would.
    callbacks = []
    app._run_input_check = lambda work, done: callbacks.append((done, work()))

    def drain():
        while callbacks:
            done, result = callbacks.pop(0)
            done(result)

    return app, fields, drain


def test_confirmed_batch_keeps_its_clip_and_language(picker, tmp_path, monkeypatch):
    app, fields, drain = picker
    paths = [tmp_path / "one.wav", tmp_path / "two.wav"]
    for path in paths:
        path.touch()
    monkeypatch.setattr("app.app.filedialog.askopenfilenames", lambda **kw: tuple(map(str, paths)))
    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *a, **kw: True)
    app.browse()
    fields.update(start="", end="", language="English")
    drain()

    assert [(t.clip_start, t.clip_end, t.language) for t in app.queue] == [(10, 20, "fa")] * 2


@pytest.mark.parametrize("mixed", [True, False])
def test_drop_keeps_language_pair_translation_and_formats(picker, tmp_path, mixed):
    app, fields, drain = picker
    paths = [tmp_path / "one.wav", tmp_path / "two.wav"]
    for path in paths:
        path.touch()
    app._translate_unsupported_reason = lambda: ""
    app.app_config["translate_to_english"] = not mixed
    app.mixed_lang_var = SimpleNamespace(get=lambda: mixed)
    app.transcribe_lang2_var = SimpleNamespace(get=lambda: "English")
    app._bulk_enqueue([str(path) for path in paths])
    fields.update(start="", end="", language="French")
    app.app_config["output_formats"][:] = ["srt"]
    app.app_config["translate_to_english"] = mixed
    drain()
    assert len(app.queue) == 2
    for task in app.queue:
        assert task.output_formats == ["txt"]
        assert task.whisper_task == ("transcribe" if mixed else "translate")
        assert task.languages == (("fa", "en") if mixed else None)
        assert (task.clip_start, task.clip_end) == (10, 20)
