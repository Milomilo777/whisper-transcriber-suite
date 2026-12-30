"""The disposable decoder has no publication interface."""
from types import SimpleNamespace
from unittest.mock import Mock
import threading

import pytest

from core.backends import vulkan_probe as vk, whisper_cpp as wc


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    monkeypatch.setattr(vk, "supported", lambda: True)
    monkeypatch.setattr(vk, "_pending", "Intel test")
    vk.enable()
    monkeypatch.setattr(wc, "_decode_audio", lambda _: [0] * 16000)
    be = wc.WhisperCppBackend(tmp_path / "model")
    be._ready = True
    be._model = SimpleNamespace(transcribe=Mock(return_value=[SimpleNamespace(t0=0, t1=100, text="cpu")]))
    return be


def decode(be, stop=lambda: False, log=None):
    return be.transcribe_to_segments("x.wav", cancelled=stop, log_cb=log, duration=1)[0]


@pytest.mark.parametrize("error", [OSError(), MemoryError(), TimeoutError(), RuntimeError()])
def test_retry_once_then_latch(profile, monkeypatch, error):
    child = Mock(side_effect=error)
    monkeypatch.setattr(vk, "_run", child)
    messages = []
    for _ in range(3):
        assert [r["text"] for r in decode(profile, log=messages.append)] == ["cpu"]
    assert child.call_count == 2 and not vk.enabled()
    assert profile._model.transcribe.call_count == 3
    assert sum(m.startswith("WARN:") for m in messages) == 2


@pytest.mark.parametrize("text", ["می‌روم", "عَرَبي", "一二", "ภาษาไทย", "Việt", "hello"])
def test_only_verified_result(profile, monkeypatch, text):
    run = Mock(return_value=("Intel test", [[0, 100, text]], "fa", 0))
    monkeypatch.setattr(vk, "_run", run)
    assert decode(profile)[0]["text"] == text
    profile._model.transcribe.assert_not_called()
    run.return_value = ("Intel changed", [[0, 100, text]], "fa", 0)
    assert decode(profile)[0]["text"] == "cpu"
    assert vk.enabled()


@pytest.mark.parametrize("bad", [[], [[0, 10]], [[1, 0, "文"]], [[0, 900, "ع"]], [[0, 10, ""]], [[0, float("nan"), "a"]]])
def test_bad_rows(profile, monkeypatch, bad):
    monkeypatch.setattr(vk, "_run", Mock(return_value=("Intel test", bad, "fa", 0)))
    assert decode(profile)[0]["text"] == "cpu"


def test_cancel_no_retry(profile, monkeypatch):
    stop = threading.Event()

    def crash(*args):
        stop.set()
        raise RuntimeError()

    monkeypatch.setattr(vk, "_run", crash)
    assert decode(profile, stop.is_set) == []
    profile._model.transcribe.assert_not_called()
    assert vk.enabled()


def test_no_publication_retry(profile, monkeypatch):
    monkeypatch.setattr(vk, "_run", Mock(return_value=("Intel test", [[0, 100, "a"]], "en", 0)))
    with pytest.raises(OSError):
        profile.transcribe_to_segments("x", cancelled=lambda: False, progress_cb=Mock(side_effect=OSError()))
    profile._model.transcribe.assert_not_called()


def test_default_and_live(profile, monkeypatch):
    child = Mock(side_effect=AssertionError)
    monkeypatch.setattr(vk, "_run", child)
    profile.transcribe_to_segments("live")
    vk.disable()
    assert decode(profile)[0]["text"] == "cpu"
    child.assert_not_called()


@pytest.mark.parametrize("name, accepted", [
    ("AMD Radeon", True), ("Intel HD", True), ("NVIDIA GeForce", True),
    ("llvmpipe (Intel)", False), ("SwiftShader", False), ("", False),
])
def test_requires_real_backend(name, accepted):
    device = f"ggml_vulkan: 0 = {name} | uma: 0\n".encode()
    with pytest.raises(RuntimeError):
        vk._device(device)
    log = device + b"whisper_backend_init_gpu: using Vulkan0 backend\n"
    if accepted:
        assert vk._device(log) == name
    else:
        with pytest.raises(RuntimeError):
            vk._device(log)


def test_bad_hash_cannot_load(profile, monkeypatch, tmp_path):
    from core.backends import vulkan_runner
    vk.archive().write_bytes(b"corrupt")
    monkeypatch.setattr(vulkan_runner.c, "CDLL", Mock(side_effect=AssertionError))
    with pytest.raises(ValueError, match="Unverified"):
        vulkan_runner._library(tmp_path)


@pytest.mark.parametrize("delay,changed", [(1, False), (5, False), (1, True)])
def test_measured_choice(profile, monkeypatch, delay, changed):
    vk.disable()
    monkeypatch.setattr(wc, "is_available", lambda: True)
    monkeypatch.setattr(wc, "_decode_audio", lambda _: [0] * 16000)
    monkeypatch.setattr(vk.downloads, "download_verified", Mock())
    times = iter([0, 3, 3, 8, 8, 9, 9, 9 + delay])
    monkeypatch.setattr(vk, "time", SimpleNamespace(monotonic=lambda: next(times)))

    def run(*args):
        text = "different" if changed and args[-1] else "same"
        return "Intel", [[0, 100, text]], "en", 5.0
    monkeypatch.setattr(vk, "_run", run)
    if changed:
        with pytest.raises(RuntimeError):
            vk.benchmark("", threading.Event(), lambda _: None)
    else:
        assert vk.benchmark("", threading.Event(), lambda _: None) == 5 / delay
    assert not vk.enabled()
    if changed or delay == 5:
        with pytest.raises(RuntimeError):
            vk.enable()
    else:
        vk.enable()
        assert vk.enabled()


def test_other_rounding_is_not_another_text():
    words = "one two three four five six seven eight nine ten".split()
    cpu = [[0, 900, " ".join(words[:5])], [950, 1800, " ".join(words[5:])]]
    assert vk._agrees([[0, 1790, "One two, three four five; six seven eight nine ten."]], cpu)
    assert not vk._agrees([[0, 1790, " ".join(words[:8])]], cpu)
    assert not vk._agrees([[0, 1500, " ".join(words)]], cpu)
    assert not vk._agrees([[0, 1800, " ".join(["one"] * 10)]], cpu)


def test_timeout_reaps_child(profile, monkeypatch):
    import numpy as np
    child = Mock()
    child.poll.return_value = None
    monkeypatch.setattr(vk.subprocess, "Popen", Mock(return_value=child))
    monkeypatch.setattr(vk, "_TIMEOUT", -1)
    with pytest.raises(TimeoutError):
        vk._run(profile._model_path, np.zeros(16000, "f"), "", "", lambda: False)
    child.kill.assert_called_once()


def test_success_survives_preference_disk_full(profile, monkeypatch):
    monkeypatch.setattr(vk, "_run", Mock(return_value=("Intel test", [[0, 100, "done"]], "en", 0)))
    save = vk._save

    def fail_after_launch(device, failures):
        if not failures:
            raise OSError()
        save(device, failures)
    monkeypatch.setattr(vk, "_save", fail_after_launch)
    assert decode(profile)[0]["text"] == "done"
    profile._model.transcribe.assert_not_called()


def test_offline_missing_runtime(profile, monkeypatch):
    from core import offline
    monkeypatch.setattr(wc, "is_available", lambda: True)
    monkeypatch.setattr(vk.downloads, "is_verified", lambda file, *a, **k: file != vk.archive())
    monkeypatch.setattr(offline, "require_online", Mock(side_effect=RuntimeError("offline")))
    monkeypatch.setattr(vk.downloads, "urlopen_https_only", Mock(side_effect=AssertionError))
    with pytest.raises(RuntimeError, match="offline"):
        vk.benchmark("", threading.Event(), lambda _: None)


def test_warm_cpu_beats_cold_gpu(profile, monkeypatch):
    vk.disable()
    monkeypatch.setattr(wc, "is_available", lambda: True)
    monkeypatch.setattr(vk.downloads, "download_verified", Mock())
    times = iter([0, 4, 4, 10, 10, 14, 14, 18])
    monkeypatch.setattr(vk, "time", SimpleNamespace(monotonic=lambda: next(times)))
    monkeypatch.setattr(vk, "_run", Mock(return_value=("Intel", [[0, 100, "same"]], "en", 2.0)))
    assert vk.benchmark("", threading.Event(), lambda _: None) == 0.5
    with pytest.raises(RuntimeError):
        vk.enable()


def test_parent_loss_stops_decoder(monkeypatch):
    from core.backends import vulkan_runner
    from core import _proc
    monkeypatch.setattr(_proc, "parent_alive", Mock(side_effect=[True, False]))
    monkeypatch.setattr(vulkan_runner.os, "_exit", Mock(side_effect=SystemExit))
    with pytest.raises(SystemExit):
        vulkan_runner._watch_parent((123, 1.0))
    assert _proc.parent_alive.call_count == 2


def test_oversize_never_wraps_native_length(profile, monkeypatch):
    class Oversize:
        def __len__(self):
            return 4_320_000_000
    monkeypatch.setattr(wc, "_decode_audio", lambda _: Oversize())
    child = Mock()
    monkeypatch.setattr(vk, "_run", child)
    with pytest.raises(ValueError, match="too long"):
        decode(profile)
    child.assert_not_called()
    profile._model.transcribe.assert_not_called()


def test_disable_during_decode(profile, monkeypatch):
    def run(*args):
        vk.disable()
        return "Intel test", [[0, 100, "done"]], "en", 0
    monkeypatch.setattr(vk, "_run", run)
    assert decode(profile)[0]["text"] == "done"
    assert not vk.enabled()
    assert decode(profile)[0]["text"] == "cpu"


def test_store_and_unsupported_arch(monkeypatch):
    monkeypatch.setattr(vk.sys, "platform", "linux")
    monkeypatch.setattr(vk.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(vk.distribution, "is_store_build", lambda: False)
    assert vk.supported()
    monkeypatch.setattr(vk.distribution, "is_store_build", lambda: True)
    assert not vk.supported()
    monkeypatch.setattr(vk.distribution, "is_store_build", lambda: False)
    monkeypatch.setattr(vk.platform, "machine", lambda: "arm64")
    assert not vk.supported()


def test_preserve_unknown_model(profile, monkeypatch):
    monkeypatch.setattr(wc, "is_available", lambda: True)
    path = wc.model_path_for_load("")
    path.write_bytes(b"owner")
    monkeypatch.setattr(vk.downloads, "download_verified", Mock(side_effect=AssertionError))
    with pytest.raises(RuntimeError, match="verified"):
        vk.benchmark("", threading.Event(), lambda _: None)
    assert path.read_bytes() == b"owner"


def test_no_replay_on_cpu_error(profile, monkeypatch):
    child = Mock(side_effect=MemoryError)
    monkeypatch.setattr(vk, "_run", child)
    profile._model.transcribe.side_effect = OSError("failed")
    with pytest.raises(OSError):
        decode(profile)
    child.assert_called_once()
    profile._model.transcribe.assert_called_once()


def test_restart_does_not_retry_inflight_twice(profile, monkeypatch):
    child = Mock(side_effect=SystemExit)
    monkeypatch.setattr(vk, "_run", child)
    for _ in range(2):
        with pytest.raises(SystemExit):
            decode(profile)
    assert not vk.enabled()
    assert decode(profile)[0]["text"] == "cpu"
    assert child.call_count == 2
