"""Offline Advanced settings checks. No model, driver or real preference files."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.app.test_hardware_wizard_responsiveness import finish_probe, pump
from tests.core.test_advanced_simplified import make_dialog  # noqa: F401
from tests.timing import HANG_TIMEOUT


@pytest.fixture
def ui(make_dialog, monkeypatch):
    from tkinter import messagebox
    from app.dialogs import advanced
    from core.backends import vulkan_probe

    monkeypatch.setattr(vulkan_probe, "supported", lambda: True)
    monkeypatch.setattr(vulkan_probe, "enabled", lambda: False)
    state = SimpleNamespace(ask=Mock(return_value=True), enable=Mock(), disable=Mock(),
                            save=Mock(), run=Mock(return_value=2.5), make=make_dialog)
    monkeypatch.setattr(messagebox, "askyesno", state.ask)
    monkeypatch.setattr(vulkan_probe, "benchmark", state.run)
    monkeypatch.setattr(vulkan_probe, "enable", state.enable)
    monkeypatch.setattr(vulkan_probe, "disable", state.disable)
    monkeypatch.setattr(advanced, "save_config", state.save)
    return state


def finish(dialog):
    pump(dialog, HANG_TIMEOUT, until=lambda: dialog._graphics_progress is None)
    assert dialog._graphics_progress is None


@pytest.mark.parametrize("default", [True, False])
def test_graphics_uses_worker_folder_and_shows_exact_destination(ui, default, tmp_path):
    from core.backends import whisper_cpp
    hub = "" if default else str(tmp_path / "other models")
    dialog = ui.make(transcribe_backend="whisper_cpp", hub_folder=hub)
    dialog._graphics_btn.invoke()
    finish(dialog)
    assert ui.run.call_args.args[0] == hub
    assert str(whisper_cpp.model_path_for_load(hub).parent) in ui.ask.call_args.args[1]
    assert not dialog._whisper_cpp_btn.winfo_manager()


def test_processor_offer_switches_only_after_consent_and_save(ui, monkeypatch):
    from app.widgets.hardware_wizard import HardwareWizard
    from core import hardware

    monkeypatch.setattr(hardware, "probe_hardware_snapshot", lambda: (
        [hardware.Tier("cpu_int8", "CPU", "cpu", "int8")], hardware.CudaStatus(False, False)))
    dialog = ui.make(transcribe_backend="faster_whisper")
    dialog.app.transcription_service = Mock()
    assert not dialog._graphics_row.winfo_manager()
    dialog._open_hardware_wizard()
    wizard = next(w for w in dialog.winfo_children() if isinstance(w, HardwareWizard))
    finish_probe(dialog, wizard)
    assert wizard.graphics_btn.winfo_manager()
    wizard.graphics_btn.invoke()
    finish(dialog)
    body = ui.ask.call_args.args[1]
    assert "39 MB" in body and "1.1 GB" in body and "MIT" in body
    assert ui.ask.call_args.kwargs["default"] == "no"
    assert ui.run.call_args.args[0] == dialog._hub_folder_display.get()
    assert dialog._selected_backend() == "whisper_cpp"
    assert "2.50" in dialog._graphics_note.cget("text")
    ui.enable.assert_not_called()
    dialog._save_and_close()
    ui.enable.assert_called_once()
    assert ui.save.call_args.args[0]["transcribe_backend"] == "whisper_cpp"


@pytest.mark.parametrize(("backend", "inconclusive"), [("faster_whisper", True), ("google_cloud_stt", False)])
def test_no_offer_for_uncertain_hardware_or_cloud_selection(ui, monkeypatch, backend, inconclusive):
    from app.widgets.hardware_wizard import HardwareWizard
    from core import hardware
    monkeypatch.setattr(hardware, "probe_hardware_snapshot", lambda: (
        [hardware.Tier("cpu_int8", "CPU", "cpu", "int8")],
        hardware.CudaStatus(False, False, inconclusive=inconclusive)))
    dialog = ui.make(transcribe_backend="faster_whisper")
    monkeypatch.setattr(dialog, "_selected_backend", lambda: backend)
    dialog._open_hardware_wizard()
    wizard = next(w for w in dialog.winfo_children() if isinstance(w, HardwareWizard))
    finish_probe(dialog, wizard)
    assert not wizard.graphics_btn.winfo_manager()
    wizard._on_close()


@pytest.mark.parametrize("ratio", [0.6, 1.14, 1.15])
def test_only_measurable_gain_is_enabled(ui, ratio):
    dialog = ui.make(transcribe_backend="whisper_cpp")
    dialog.app.transcription_service = Mock()
    assert dialog._graphics_row.winfo_manager()
    ui.run.return_value = ratio
    dialog._graphics_btn.invoke()
    finish(dialog)
    assert f"{ratio:.2f}" in dialog._graphics_note.cget("text")
    dialog._save_and_close()
    assert ui.enable.call_count == int(ratio >= 1.15)
    assert dialog.app.transcription_service.restart_when_idle.call_count == ui.enable.call_count


def test_reject_and_cancel_even_with_a_late_success(ui):
    from threading import Event
    dialog = ui.make(transcribe_backend="whisper_cpp")
    ui.ask.return_value = False
    dialog._graphics_btn.invoke()
    finish(dialog)
    ui.run.assert_not_called()
    ui.ask.return_value = True
    started = Event()

    def wait_for_cancel(hub, cancel, status):
        started.set()
        cancel.wait(HANG_TIMEOUT)
        return 2.5

    ui.run.side_effect = wait_for_cancel
    dialog._graphics_btn.invoke()
    pump(dialog, HANG_TIMEOUT, until=started.is_set)
    assert started.is_set()
    dialog._graphics_progress.destroy()
    finish(dialog)
    assert ui.run.call_args.args[1].is_set()
    dialog._save_and_close()
    ui.enable.assert_not_called()


def test_disable_is_staged_and_restarts_only_after_save(ui, monkeypatch):
    from core.backends import vulkan_probe
    monkeypatch.setattr(vulkan_probe, "enabled", lambda: True)
    dialog = ui.make(transcribe_backend="whisper_cpp")
    dialog.app.transcription_service = Mock()
    dialog._graphics_btn.invoke()
    ui.run.assert_not_called()
    ui.disable.assert_not_called()
    dialog._save_and_close()
    ui.disable.assert_called_once()
    dialog.app.transcription_service.restart_when_idle.assert_called_once()


def test_graphics_failure_leaves_processor_available(ui):
    dialog = ui.make(transcribe_backend="whisper_cpp")
    ui.run.side_effect = RuntimeError("driver failed")
    dialog._graphics_btn.invoke()
    finish(dialog)
    assert "failed" in dialog._graphics_note.cget("text")
    dialog._save_and_close()
    ui.enable.assert_not_called()
    ui.disable.assert_not_called()


def test_switch_away_after_success_does_not_enable_graphics(ui):
    from core.backends.availability import VALUE_TO_LABEL
    dialog = ui.make(transcribe_backend="whisper_cpp")
    dialog.app.transcription_service = Mock()
    dialog._graphics_btn.invoke()
    finish(dialog)
    dialog._backend_display.set(VALUE_TO_LABEL["faster_whisper"])
    dialog._sync_engine_sections()
    assert not dialog._graphics_row.winfo_manager()
    dialog._save_and_close()
    ui.enable.assert_not_called()


def test_unsupported_build_has_no_offer(ui, monkeypatch):
    from core.backends import vulkan_probe
    monkeypatch.setattr(vulkan_probe, "supported", lambda: False)
    dialog = ui.make(transcribe_backend="whisper_cpp")
    assert not dialog._graphics_row.winfo_manager()
