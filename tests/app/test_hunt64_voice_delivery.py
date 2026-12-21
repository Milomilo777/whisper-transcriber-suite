"""A burst of queued log messages must not strand a finished voice job."""
from queue import Queue
from unittest.mock import Mock

from app.app import App
from app.widgets import voice_clone_tab as tab
from core import _threads, synthetic_audio, tts_kokoro, voice_clone
from tests.core.test_tts_job import _write_wav


def test_full_ui_queue_does_not_strand_a_finished_wav(tmp_path, monkeypatch):
    app = Mock(vc_plan=None, vc_busy=False, vc_last_output=None, vc_recorder=None,
               vc_confirm_open=False, vc_mode_radios=[], vc_design_widgets=[], _closing=False)
    app._main_thread_calls = Queue(maxsize=2000)
    app.post_to_main = lambda callback: App.post_to_main(app, callback)
    app.vc_engine_value_var.get.return_value = "kokoro"
    app.vc_voice_var.get.return_value = tts_kokoro.VOICES[0].label
    app.vc_speed_var.get.return_value = 1.0
    monkeypatch.setattr(_threads, "safe_thread", lambda fn, **kwargs: fn())
    monkeypatch.setattr(voice_clone, "session_work_dir", lambda: str(tmp_path))
    monkeypatch.setattr(tts_kokoro, "is_downloaded", lambda: True)

    def generate(text, voice, path, **kwargs):
        pending = app._main_thread_calls
        for _ in range(pending.maxsize - pending.qsize()):
            App.log_threadsafe(app, "Background activity")
        _write_wav(path, 1)
        synthetic_audio.tag_wav(path)
        return tts_kokoro.KokoroResult(path, 1.0, 0.5)

    monkeypatch.setattr(tts_kokoro, "generate", generate)
    tab._generate_preset(app, "Finished speech.")
    output = tmp_path / "output.wav"
    assert output.is_file()
    while not app._main_thread_calls.empty():
        App._drain_main_calls(app)
    assert not app.vc_busy
    assert app.vc_last_output == str(output)
    assert not vars(app).get("_pending_voice_completion")
    app.vc_save_btn.configure.assert_called_with(state="normal")
