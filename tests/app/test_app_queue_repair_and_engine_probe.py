"""Queue repair actions and the engine probe stale-race guard, at the App level.

The service tests cover the worker side and the viewer tests cover the
comparison flow; the App-level glue below had no direct coverage.
"""
from __future__ import annotations

import threading
import time
import types
from types import SimpleNamespace

from app import app as app_module
from core import _checkpoint
from core.media_audio import repair_identity
from core.task import TranscriptionTask


def _fake_app_for_repair(queue: list, workers: list | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        queue=queue, workers=workers or [], app_config={},
        _selected_tasks=lambda: [],
        _active_dup_in_queue=lambda path: False,
        refresh=lambda: None,
    )


class TestRepairSelectedTask:
    def test_queues_retry_with_inherited_options(self, tmp_path, monkeypatch):
        from app.dialogs import media_audio

        partials = tmp_path / "partials"
        partials.mkdir()
        repaired = partials / "repaired-audio-123-abcd1234.wav"
        repaired.write_bytes(b"audio")
        monkeypatch.setattr(_checkpoint, "partials_dir", lambda: partials)

        failed = TranscriptionTask(str(tmp_path / "clip.mkv"))
        failed.status = "error"
        failed.can_repair_audio = True
        failed.audio_track = 2
        failed.language = "de"
        failed.whisper_task = "transcribe"
        failed.clip_start = 5.0
        failed.clip_end = 9.0
        failed.task_settings = {"word_timestamps": True}

        offered = []
        monkeypatch.setattr(
            media_audio, "offer_repaired_audio",
            lambda app, task, folder: offered.append((task, folder)) or
            types.SimpleNamespace(path=repaired),
        )
        app = _fake_app_for_repair([failed])
        app._selected_tasks = lambda: [failed]
        app_module.App._repair_selected_task(app)

        assert offered
        retry, = [t for t in app.queue if t is not failed]
        assert retry.file_path == failed.file_path
        assert retry.audio_track == 2
        assert retry.clip_start == 5.0 and retry.clip_end == 9.0
        assert retry.language == "de"
        assert retry.whisper_task == "transcribe"
        assert retry.repair_name == repaired.name
        assert retry.repair_identity == repair_identity(repaired)
        assert retry.task_settings == {"word_timestamps": True}
        assert retry.status == "waiting"

    def test_dup_after_offer_deletes_the_copy(self, tmp_path, monkeypatch):
        from app.dialogs import media_audio

        partials = tmp_path / "partials"
        partials.mkdir()
        repaired = partials / "repaired-audio-123-abcd1234.wav"
        repaired.write_bytes(b"audio")
        monkeypatch.setattr(_checkpoint, "partials_dir", lambda: partials)

        failed = TranscriptionTask(str(tmp_path / "clip.mkv"))
        failed.status = "error"
        failed.can_repair_audio = True

        monkeypatch.setattr(
            media_audio, "offer_repaired_audio",
            lambda app, task, folder: types.SimpleNamespace(path=repaired),
        )
        app = _fake_app_for_repair([failed])
        app._selected_tasks = lambda: [failed]
        # No duplicate before the offer; one appears while the modal is open.
        calls = {"n": 0}

        def dup(path: str) -> bool:
            calls["n"] += 1
            return calls["n"] > 1  # first call (pre-offer guard) False, later True

        app._active_dup_in_queue = dup
        app_module.App._repair_selected_task(app)

        assert app.queue == [failed]
        assert not repaired.exists()

    def test_no_offer_for_a_non_error_selection(self, tmp_path, monkeypatch):
        from app.dialogs import media_audio

        ran = []
        monkeypatch.setattr(media_audio, "offer_repaired_audio",
                            lambda *a: ran.append(a))
        task = TranscriptionTask(str(tmp_path / "clip.mkv"))
        task.status = "finished"
        app = _fake_app_for_repair([task])
        app._selected_tasks = lambda: [task]
        app_module.App._repair_selected_task(app)
        assert not ran and app.queue == [task]


class TestDismissRepairedAudio:
    def test_remove_task_deletes_when_no_holder_left(self, tmp_path, monkeypatch):
        partials = tmp_path / "partials"
        partials.mkdir()
        repaired = partials / "repaired-audio-123-abcd1234.wav"
        repaired.write_bytes(b"audio")
        monkeypatch.setattr(_checkpoint, "partials_dir", lambda: partials)

        done = TranscriptionTask(str(tmp_path / "clip.mkv"))
        done.status = "finished"
        done.repair_name = repaired.name
        done.repair_identity = repair_identity(repaired)
        app = _fake_app_for_repair([done])
        app_module.App.remove_task(app, done)
        assert app.queue == []
        assert not repaired.exists()

    def test_remove_task_keeps_copy_while_a_queue_holder_exists(self, tmp_path, monkeypatch):
        partials = tmp_path / "partials"
        partials.mkdir()
        repaired = partials / "repaired-audio-123-abcd1234.wav"
        repaired.write_bytes(b"audio")
        monkeypatch.setattr(_checkpoint, "partials_dir", lambda: partials)

        done = TranscriptionTask(str(tmp_path / "clip.mkv"))
        done.status = "finished"
        done.repair_name = repaired.name
        done.repair_identity = repair_identity(repaired)
        rerun = TranscriptionTask(str(tmp_path / "clip.mkv"))
        rerun.repair_name = repaired.name
        app = _fake_app_for_repair([done, rerun])
        app_module.App.remove_task(app, done)
        assert repaired.exists()

    def test_dismiss_keeps_copy_while_a_worker_holds_it(self, tmp_path, monkeypatch):
        partials = tmp_path / "partials"
        partials.mkdir()
        repaired = partials / "repaired-audio-123-abcd1234.wav"
        repaired.write_bytes(b"audio")
        monkeypatch.setattr(_checkpoint, "partials_dir", lambda: partials)

        running = TranscriptionTask(str(tmp_path / "clip.mkv"))
        running.status = "running"
        running.repair_name = repaired.name
        running.repair_identity = repair_identity(repaired)
        app = _fake_app_for_repair([], workers=[{"task": running}])
        app_module.App._dismiss_repaired_audio(app, running)
        assert repaired.exists()


class TestEngineProbeSupersede:
    def test_superseded_probe_never_delivers(self, monkeypatch):
        from core.backends import availability as eng

        delivered = []
        gate = threading.Event()

        def fake_isolated(value, cfg, *, current=None):
            assert current is not None
            first = current()
            gate.set()
            deadline = time.monotonic() + 5
            while current() is first and time.monotonic() < deadline:
                time.sleep(0.01)
            return eng.EngineStatus(value, True, "")

        monkeypatch.setattr(eng, "isolated_engine_status", fake_isolated)
        # Simulate the Tk main-thread drain: run the posted callable at once.
        app = SimpleNamespace(
            app_config={},
            post_to_main=lambda fn: fn(),
        )
        first_results: list = []
        second_results: list = []
        app_module.App.probe_engine_status(
            app, "faster_whisper", lambda st: first_results.append(st))
        first_ticket = app._engine_probe_ticket
        assert gate.wait(5)
        app_module.App.probe_engine_status(
            app, "faster_whisper", lambda st: second_results.append(st))
        assert app._engine_probe_ticket is not first_ticket
        deadline = time.monotonic() + 10
        while not second_results and time.monotonic() < deadline:
            time.sleep(0.02)
        assert first_results == [], "a superseded probe delivered its result"
        assert second_results and second_results[0].ready is True
