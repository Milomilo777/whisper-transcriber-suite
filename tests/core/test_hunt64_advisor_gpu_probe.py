"""Consulting a CPU preference from the GUI must not enter native GPU code."""

from core import hardware as hw


def test_auto_with_saved_cuda_never_probes_driver_to_check_cpu_pin(tmp_path, monkeypatch):
    monkeypatch.setattr(hw, "hardware_json_path", lambda: tmp_path / "hardware.json")
    hw.save_hardware_choice(hw.Tier("cuda_float16", "GPU", "cuda", "float16"))
    calls = []

    def in_process_status():
        calls.append("local probe")
        return hw.CudaStatus(False, False, inconclusive=True)

    monkeypatch.setattr(hw, "cuda_status", in_process_status)
    assert not hw.cpu_forced({"device": "auto"})
    assert calls == []
