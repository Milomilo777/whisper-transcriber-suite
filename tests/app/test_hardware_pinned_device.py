"""Do not interrupt a job to switch to a tier the engine will ignore."""

from types import SimpleNamespace
from unittest.mock import Mock

from app.widgets.hardware_wizard import HardwareWizard
from core import hardware


def test_explicit_cpu_masks_wizard_gpu_choice(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, "hardware_json_path", lambda: tmp_path / "hardware.json")
    service = Mock()
    service.active_workers.return_value = [{"task": object()}]
    app = SimpleNamespace(
        app_config={"device": "cpu", "transcribe_backend": "faster_whisper"},
        transcription_service=service, log=Mock(), _confirm_backend_switch=Mock(return_value=True),
    )
    dialog = SimpleNamespace(
        app=app, _tiers=[hardware.Tier("cuda_float16", "GPU", "cuda", "float16")],
        _selected_idx=0, _user_picked=True, _cuda_status=None, _on_close=Mock(),
    )
    dialog._restart_idle_engine = HardwareWizard._restart_idle_engine.__get__(dialog)

    HardwareWizard._save_and_close(dialog)
    if app.app_config.get("device") == "cpu":
        assert hardware.resolve_device_for(app.app_config).device == "cpu"
        service.stop_all.assert_not_called()


def test_only_restart_for_changed_precision():
    service = Mock()
    service.active_workers.return_value = [{"device": "cpu", "compute_type": "int8"}]
    app = SimpleNamespace(transcription_service=service, log=Mock(), _confirm_backend_switch=Mock(return_value=True))
    dialog = SimpleNamespace(app=app, _selected_idx=0, _tiers=[hardware.Tier("cpu_int8", "CPU", "cpu", "int8")])
    HardwareWizard._restart_idle_engine(dialog)
    app._confirm_backend_switch.assert_not_called()
    service.active_workers.return_value.append({"device": "cpu", "compute_type": "float32"})
    HardwareWizard._restart_idle_engine(dialog)
    service.stop_all.assert_called_once()
