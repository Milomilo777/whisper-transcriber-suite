"""Quarantining a bad read must leave a newer hardware preference alone."""

from core import hardware as hw


def test_hardware_quarantine_keeps_concurrent_choice(tmp_path, monkeypatch):
    path = tmp_path / "hardware.json"
    monkeypatch.setattr(hw, "hardware_json_path", lambda: path)
    path.write_text("{", encoding="utf-8")
    saved = []

    def other_window(*args, **kwargs):
        if not saved:
            saved.append(hw.save_hardware_choice(hw.Tier("cpu_int8", "CPU", "cpu", "int8")))

    monkeypatch.setattr(hw.logger, "exception", other_window)
    current = hw.load_hardware_choice()
    assert saved == [path]
    assert current["device"] == "cpu"
    assert not path.with_suffix(".json.corrupt").exists()
    assert hw.device_choice_from_hardware_file() == ("cpu", "int8")
