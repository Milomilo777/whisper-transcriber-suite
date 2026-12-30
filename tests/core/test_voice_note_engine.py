"""Voice notes use the ordinary local engine, never cloud or the Live preset."""
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from core import hardware, live_model, offline, reread, voice_note as vn
from core.media_types import MEDIA_EXTENSIONS


@pytest.fixture
def job(monkeypatch):
    from core.backends import mlx_whisper_be as mlx, tinyasr, whisper_cpp

    from core import language_models
    monkeypatch.setattr(language_models, "installed_here", lambda *a: False)
    monkeypatch.setattr(tinyasr, "verified", lambda language: False)
    monkeypatch.setattr(whisper_cpp, "default_model_present", lambda path: False)
    monkeypatch.setattr(mlx, "model_present", lambda cfg: False)
    monkeypatch.setattr(reread, "fits", lambda slug: True)
    monkeypatch.setattr(live_model, "is_downloaded", lambda cfg: True)
    monkeypatch.setattr(hardware, "detect_device_for", lambda cfg: ("cuda", "float16"))
    monkeypatch.setattr(reread, "_run", lambda *args: pytest.fail("unexpected job"))
    return dict(whisper_model="medium", model_path="regular", live_model="tiny",
                device="auto", finish_webhook_url="unused", nvidia_asr_device="cuda:1")


def test_disk_uses_main_model_and_selected_device(job, monkeypatch, tmp_path):
    import av
    import faster_whisper
    import numpy as np

    path = tmp_path / "中文.flac"
    with av.open(str(path), "w") as out:
        audio = out.add_stream("flac", rate=16000)
        audio.layout = "mono"
        frame = av.AudioFrame.from_ndarray(np.zeros((1, 16000), dtype=np.int16), format="s16", layout="mono")
        frame.sample_rate = 16000
        out.mux(audio.encode(frame))
        out.mux(audio.encode(None))
    job["model_path"] = str(tmp_path)
    calls = []
    monkeypatch.setattr(hardware, "prepare_cuda_runtime", lambda: calls.append("cuda"))

    class Decoder:
        def __init__(self, model, **kw):
            assert model == str(tmp_path) and kw["local_files_only"]
            assert (kw["device"], kw["compute_type"]) == ("cuda", "float16")

        def transcribe(self, samples, **kw):
            assert kw["language"] == "fa" and len(samples) == 16000
            return [SimpleNamespace(start=0, end=1, text="سلام")], None

    monkeypatch.setattr(faster_whisper, "WhisperModel", Decoder)
    _simulate_child(monkeypatch)
    assert "سلام" in vn.transcribe(path, job, "fa", Event(), report=calls.append)
    assert calls == ["Faster-Whisper · medium · CUDA", "cuda"]


def _simulate_child(monkeypatch):
    monkeypatch.setattr(offline, "_override", False)
    guarded = []
    monkeypatch.setattr(offline, "install_network_guard", lambda: guarded.append(True))

    def run(request, cancel):
        assert request.pop("voice_note") and request.pop("parent_pid")
        assert "unused" not in str(request)
        rows = vn.recognize(**request)
        assert guarded
        return rows

    monkeypatch.setattr(reread, "_run", run)


@pytest.mark.parametrize("engine,module,cls,model,device", [
    ("whisper_cpp", "whisper_cpp", "WhisperCppBackend", "ggml-large-v3-q5_0.bin", "CPU"),
    ("mlx_whisper", "mlx_whisper_be", "MlxWhisperBackend", "medium", "MLX"),
    ("nvidia_asr", "nvidia_asr", "NvidiaAsrBackend", "chosen", "CUDA:1"),
    ("tinyasr", "tinyasr", "TinyASR", "fa", "CPU"),
    ("kirinki", "kirinki_be", "Kirinki", "ja", "CPU"),
])
def test_alt_local_engine(job, monkeypatch, engine, module, cls, model, device):
    _simulate_child(monkeypatch)
    job.update(transcribe_backend=engine, nvidia_asr_model_id="chosen")
    code = "ja" if engine == "kirinki" else "fa"
    calls = []

    class Local:
        def __init__(self, *args, **kwargs):
            assert model in str((args, kwargs)) and offline.is_offline()
            if engine == "nvidia_asr":
                assert "cuda:1" in str((args, kwargs))

        def load(self):
            return True

        def transcribe_to_segments(self, path, *, language):
            assert language == code and path == "recording.m4a"
            return [dict(start=0, end=1, text="سلام")], None

    monkeypatch.setattr(f"core.backends.{module}.{cls}", Local)
    assert "سلام" in vn.transcribe(Path("recording.m4a"), job, code, Event(), report=calls.append)
    assert model in calls[0] and device in calls[0]
    monkeypatch.setattr(Local, "load", lambda self: False)
    with pytest.raises(ValueError):
        vn.transcribe(Path("recording.m4a"), job, code, Event())


@pytest.mark.parametrize("name", ["cloud_stt", "google_cloud_stt", "scribe", "unknown"])
def test_refuse_remote_or_unknown(job, name, monkeypatch):
    if name != "unknown":
        monkeypatch.setattr(live_model, "is_downloaded", lambda cfg: False)
    job["transcribe_backend"] = name
    with pytest.raises(ValueError):
        vn.transcribe(Path("memo.wav"), job, "fa", Event())


def test_all_containers_are_explicit():
    import av

    for ext in MEDIA_EXTENSIONS:
        assert av.format.ContainerFormat(vn._media_format("clip" + ext.upper())).is_input
    with pytest.raises(ValueError):
        vn._media_format("playlist.m3u8")


def test_cancel_and_missing_weights(job, monkeypatch):
    cancel = Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        vn.transcribe(Path("memo.wav"), job, "fa", cancel)
    monkeypatch.setattr(live_model, "is_downloaded", lambda cfg: False)
    with pytest.raises(ValueError):
        vn.transcribe(Path("memo.wav"), job, "fa", Event())


def test_store_and_missing_language(job, monkeypatch):
    from core import distribution

    job["transcribe_backend"] = "tinyasr"
    with pytest.raises(ValueError):
        vn.transcribe(Path("recording.wav"), job, None, Event())
    _simulate_child(monkeypatch)
    monkeypatch.setattr(distribution, "is_store_build", lambda: True)
    with pytest.raises(ValueError):
        vn.transcribe(Path("recording.wav"), job, "fa", Event())


def test_child_rejects_unknown(job, monkeypatch):
    _simulate_child(monkeypatch)
    with pytest.raises(ValueError):
        vn.recognize("recording.wav", "unused", None, backend="cloud_stt")


def test_memory_floor_and_cancelled_result(job, monkeypatch):
    monkeypatch.setattr(reread, "fits", lambda slug: False)
    with pytest.raises(ValueError):
        vn.transcribe(Path("memo.wav"), job, "fa", Event())

    def cancelled(request, cancel):
        cancel.set()
        return [(0, 1, "interrupted")]

    monkeypatch.setattr(reread, "fits", lambda slug: True)
    monkeypatch.setattr(reread, "_run", cancelled)
    with pytest.raises(InterruptedError):
        vn.transcribe(Path("memo.wav"), job, "fa", Event())


@pytest.mark.parametrize("name", ["cloud_stt", "google_cloud_stt", "scribe"])
def test_cloud_selection_uses_only_installed_local_model(job, name, monkeypatch):
    job["transcribe_backend"] = name
    labels = []

    def run(request, cancel):
        assert request["backend"] == "faster_whisper" and request["model"] == "regular"
        assert request["options"] == {} and "unused" not in str(request)
        return [(0, 1, "می‌روم")]

    monkeypatch.setattr(reread, "_run", run)
    assert "می‌روم" in vn.transcribe(Path("memo.wav"), job, "fa", Event(), report=labels.append)
    assert labels == ["Faster-Whisper · medium · CUDA"]
    assert job["transcribe_backend"] == name


def test_cloud_selection_with_only_hub_weights(job, monkeypatch, tmp_path):
    job.update(transcribe_backend="scribe", hub_folder=str(tmp_path), whisper_model="medium.en")
    tiny = live_model.live_model_config(job, "tiny")["model_path"]
    monkeypatch.setattr(live_model, "is_downloaded", lambda cfg: cfg["model_path"] == tiny)

    def run(request, cancel):
        assert request["model"] == tiny
        return [(0, 1, "می‌روم")]

    monkeypatch.setattr(reread, "_run", run)
    assert "می‌روم" in vn.transcribe(Path("memo.wav"), job, "fa", Event())
    monkeypatch.setattr(live_model, "is_downloaded", lambda cfg: False)
    with pytest.raises(vn.LocalEngineNeeded):
        vn.transcribe(Path("memo.wav"), job, "fa", Event())


def test_cloud_selection_with_apple_weights(job, monkeypatch):
    from core.backends import mlx_whisper_be as mlx

    job["transcribe_backend"] = "scribe"
    monkeypatch.setattr(live_model, "is_downloaded", lambda cfg: False)
    monkeypatch.setattr(mlx, "usable_for", lambda cfg: True)
    monkeypatch.setattr(mlx, "model_present", lambda cfg: cfg["whisper_model"] == "base")
    labels = []

    def run(request, cancel):
        assert request["backend"] == "mlx_whisper" and request["model"] == "base"
        return [(0, 1, "می‌روم")]

    monkeypatch.setattr(reread, "_run", run)
    assert "می‌روم" in vn.transcribe(Path("memo.wav"), job, "fa", Event(), report=labels.append)
    assert labels == ["MLX Whisper · base · MLX"]


@pytest.mark.parametrize("engine", ["tinyasr", "whisper_cpp"])
def test_cloud_selection_with_other_installed_engine(job, monkeypatch, engine):
    from core.backends import tinyasr, whisper_cpp

    job["transcribe_backend"] = "cloud_stt"
    monkeypatch.setattr(live_model, "is_downloaded", lambda cfg: False)
    # Weights alone cannot start TinyASR without its runtime.
    monkeypatch.setattr(tinyasr, "verified", lambda language: language == "fa")
    monkeypatch.setattr(tinyasr, "find_deno", lambda: "deno" if engine == "tinyasr" else "")
    monkeypatch.setattr(whisper_cpp, "default_model_present", lambda path: engine == "whisper_cpp")
    monkeypatch.setattr(whisper_cpp, "processor_blocked", lambda: False)
    monkeypatch.setattr(whisper_cpp, "is_available", lambda: True)

    def run(request, cancel):
        assert request["backend"] == engine
        return [(0, 1, "متن")]

    monkeypatch.setattr(reread, "_run", run)
    assert "متن" in vn.transcribe(Path("memo.wav"), job, "fa", Event())


def test_cloud_selection_with_installed_language_model(job, monkeypatch):
    from core import language_models as lm

    monkeypatch.setattr(live_model, "is_downloaded", lambda cfg: False)
    monkeypatch.setattr(lm, "installed_here", lambda row, cfg: row == lm.LANGUAGE_MODELS["fa"])
    config = vn._installed_local(job, "fa")
    assert config["transcribe_backend"] == "nvidia_asr"
    assert config["nvidia_asr_model_id"] == lm.LANGUAGE_MODELS["fa"].model
