"""A wizard save can land after the broken settings file has been closed."""

from core import hardware


def test_recovery_leaves_replacement_hardware_choice_in_place(tmp_path, monkeypatch):
    path = tmp_path / "hardware.json"
    monkeypatch.setattr(hardware, "hardware_json_path", lambda: path)
    path.write_text("{", encoding="utf-8")
    cpu = hardware.Tier("cpu_int8", "CPU", "cpu", "int8")

    def save_while_reporting_error(*args, **kwargs):
        hardware.save_hardware_choice(cpu)

    monkeypatch.setattr(hardware.logger, "exception", save_while_reporting_error)
    hardware.load_hardware_choice()

    assert path.exists()
    assert hardware.device_choice_from_hardware_file() == ("cpu", "int8")
