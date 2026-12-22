"""Changes made for the next file while an earlier file check is pending."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.dialogs import english_only_model


@pytest.fixture
def picker(monkeypatch):
    app = App.__new__(App)
    app._closing = False
    app.app_config = {"whisper_model": "tiny", "output_formats": ["txt"]}
    app.queue = []
    app.pb = {}
    app.t2 = object()
    app.nb = SimpleNamespace(select=lambda tab=None: None)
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


@pytest.mark.parametrize("replaced", [True, False])
def test_local_add_keeps_the_selection_through_model_setup(picker, tmp_path, monkeypatch, replaced):
    from core.task import source_unchanged

    app, _, drain = picker
    source = tmp_path / "meeting.wav"
    source.write_bytes(b"selected")
    app.fv = SimpleNamespace(get=lambda: str(source))
    warning = Mock()
    monkeypatch.setattr("app.app.show_error", warning)

    def prepare():
        if replaced:
            source.write_bytes(b"different recording")
        return True

    app._ensure_transcribe_ready = prepare
    app.add()
    drain()
    if replaced:
        warning.assert_called_once()
        assert not app.queue
    else:
        task, = app.queue
        assert task.source_identity and source_unchanged(task)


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


def test_model_change_during_folder_check_cannot_bypass_language_warning(picker, tmp_path, monkeypatch):
    app, fields, drain = picker
    source = tmp_path / "talk.wav"
    source.touch()
    app.fv = SimpleNamespace(get=lambda: str(source))
    monkeypatch.setattr("core.model_manager.model_downloaded", lambda *a: True)
    monkeypatch.setattr(english_only_model, "ask_english_only", lambda *a: english_only_model.CHOICE_CANCEL)
    app.add()
    # The new model fits the next file, but cannot handle the pending Persian file.
    fields["language"] = "English"
    app.transcribe_model_var = SimpleNamespace(get=lambda: "Tiny EN")
    app._transcribe_model_label_to_slug = {"Tiny EN": "tiny.en"}
    app.transcription_service = SimpleNamespace(active_workers=lambda: [], stop_all=lambda: None)
    monkeypatch.setattr("app.app.save_config", lambda cfg: None)
    app._refresh_model_status = app._sync_translate_option = lambda: None
    app._refresh_language_model_hint = app._refresh_accuracy_row = lambda: None
    app._on_model_selected()
    assert app.app_config["whisper_model"] == "tiny.en"
    drain()

    assert [(t.file_path, t.language) for t in app.queue] == []


def test_batch_rechecks_the_captured_language_after_collection(picker, tmp_path, monkeypatch):
    app, fields, drain = picker
    source = tmp_path / "talk.wav"
    source.touch()
    ask = Mock(return_value=english_only_model.CHOICE_CANCEL)
    monkeypatch.setattr("core.model_manager.model_downloaded", lambda *a: True)
    monkeypatch.setattr(english_only_model, "ask_english_only", ask)
    app._bulk_enqueue([str(source)])
    fields["language"] = "English"
    app.app_config["whisper_model"] = "tiny.en"
    drain()
    ask.assert_called_once()
    assert not app.queue


@pytest.mark.parametrize("batch", [False, True])
def test_model_change_during_audio_selection_requires_resubmission(picker, tmp_path, monkeypatch, batch):
    app, fields, drain = picker
    source = tmp_path / "talk.wav"
    source.touch()

    def choose(parent, task):
        app.app_config["whisper_model"] = "tiny.en"
        return True

    monkeypatch.setattr("app.dialogs.media_audio.choose_queued_audio", choose)
    if batch:
        app._bulk_enqueue([str(source)])
    else:
        app.fv = SimpleNamespace(get=lambda: str(source))
        app.add()
    drain()
    assert not app.queue


def test_second_track_picker_cannot_dispatch_a_partly_checked_batch(picker, tmp_path, monkeypatch):
    app, fields, drain = picker
    paths = [tmp_path / "one.wav", tmp_path / "two.wav"]
    for path in paths:
        path.touch()

    def choose(parent, task):
        if task.file_path == str(paths[1]):
            assert not app.queue
            app.app_config["whisper_model"] = "tiny.en"
        return True

    monkeypatch.setattr("app.dialogs.media_audio.choose_queued_audio", choose)
    app._bulk_enqueue([str(path) for path in paths])
    drain()
    assert not app.queue
