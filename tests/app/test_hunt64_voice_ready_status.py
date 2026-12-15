"""A request that received model_ready should not still show model_loading."""
import json
from types import SimpleNamespace

from app.services import voice_clone_service as service
from app.widgets import voice_clone_tab as tab
from tests.app.test_voice_clone_tab import (
    LONG, _build, _engine, _tick, _write_wav, fakes, no_dialogs, root,
)


def test_ready_restores_piece_status_before_busy_generation(
        root, fakes, tmp_path, monkeypatch):
    # The fixture replaces the worker constructor. Use the original client
    # bound at collection time with both sides of its pipes simulated.
    app = _build(root, fakes)
    _engine(app, tab._ENGINE_OMNI, LONG, mode=tab._MODE_CLONE)
    clip = tmp_path / "reference.wav"
    _write_wav(str(clip), 5)
    app.vc_samples = [str(clip)]
    _tick(app)
    statuses = []
    client = RealWorker("gui.py")

    def send(line):
        request = json.loads(line)
        client._handle({"event": "model_loading"})
        loading = app.vc_status_var.get()
        client._handle({"event": "model_ready"})
        statuses.append((loading, app.vc_status_var.get()))
        # End at the first request without running the engine.
        client._handle({"event": "error", "id": request["id"], "message": "End of probe"})

    client._process = SimpleNamespace(poll=lambda: None,
                                      stdin=SimpleNamespace(write=send, flush=lambda: None))
    app.vc_worker = client
    app.vc_generate_btn.invoke()
    app.vc_confirm_start_btn.invoke()
    (loading, ready), = statuses
    assert ready != loading
    assert "piece 1 of" in ready


RealWorker = service.VoiceCloneWorker
