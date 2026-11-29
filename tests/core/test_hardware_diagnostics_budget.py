"""The diagnostics child needs a probe budget that fits its own bounded probes."""
from core import hardware as hw


def test_diagnostics_probe_gets_a_budget_that_fits_the_report(monkeypatch):
    from core import hardware_probe as probe

    seen: dict[str, float] = {}

    def fake_query(operation, *, timeout=probe.PROBE_TIMEOUT_S, request=None, current=None):
        seen["timeout"] = timeout
        return {"report": "== report =="}

    monkeypatch.setattr(probe, "query", fake_query)
    assert hw.isolated_diagnostics_report() == "== report =="
    # The report runs the 10 s driver probe and the 15 s library load twice
    # each (its own sections plus the verdict), so the shared 25 s budget is
    # smaller than the report's own bounded worst case: a machine slow enough
    # to need diagnostics lost the whole report instead of getting it late.
    worst = 2 * (hw._CUDA_DRIVER_PROBE_TIMEOUT_S + hw._CUDA_DLL_PROBE_TIMEOUT_S)
    assert seen["timeout"] >= worst


def test_snapshot_probes_get_the_wizards_own_budget(monkeypatch):
    """The child must not die while the Hardware wizard is still waiting.

    The wizard waits 60 s before rejecting a probe result; a probe child
    killed by its own smaller budget answers with the inconclusive CPU
    fallback instead of the real answer the UI promised to wait for.
    """
    from dataclasses import asdict

    from core import hardware_probe as probe
    from app.widgets.hardware_wizard import HardwareWizard

    seen: dict[str, float] = {}
    status = hw.CudaStatus(False, False)

    def fake_query(operation, *, timeout=probe.PROBE_TIMEOUT_S, request=None, current=None):
        seen["timeout"] = timeout
        result: dict[str, object] = {"cuda": asdict(status)}
        if operation == "snapshot":
            result["tiers"] = [asdict(hw.Tier("cpu_int8", "CPU int8", "cpu", "int8"))]
        return result

    monkeypatch.setattr(probe, "query", fake_query)
    hw.probe_hardware_snapshot()
    assert seen["timeout"] >= HardwareWizard.PROBE_TIMEOUT_S

    hw.isolated_cuda_status()
    assert seen["timeout"] >= HardwareWizard.PROBE_TIMEOUT_S
