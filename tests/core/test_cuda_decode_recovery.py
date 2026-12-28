"""CUDA retries preserve decoded text and stay downgraded for the session."""
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from core import transcriber as tr
from core.task import TranscriptionTask


OOM = "CUDA failed with error out of memory"


def segment(start, end, text):
    return SimpleNamespace(start=start, end=end, text=text, words=[])


class Engine:
    def __init__(self, scripts, device="cuda", compute="float16"):
        self.scripts = list(scripts)
        self.calls = []
        self.model = SimpleNamespace(device=device, compute_type=compute)

    def transcribe(self, audio, **kwargs):
        self.calls.append((audio, dict(kwargs)))
        script = self.scripts.pop(0)
        if isinstance(script, BaseException):
            raise script

        def generate():
            for item in script:
                if isinstance(item, BaseException):
                    raise item
                yield item

        return generate(), SimpleNamespace(language="en", language_probability=0.9, duration=20)


@pytest.fixture
def decode(monkeypatch, tmp_path, rescue_vad_import):
    from core import _checkpoint as cp
    from core import hardware

    monkeypatch.setattr(hardware, "cuda_free_memory_mb", lambda index=0: None, raising=False)
    # The card of the computer that runs the tests must not matter.
    monkeypatch.setattr("ctranslate2.get_supported_compute_types", lambda device: set())
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path)
    cfg = {**tr.config, "transcribe_backend": "faster_whisper", "model_path": "fake-model",
           "model_size": "small", "batch_size": 16, "word_timestamps": False,
           "demucs_enabled": False, "denoise_enabled": False, "loop_guard_repeats": 0}
    monkeypatch.setattr(tr, "config", cfg)
    monkeypatch.setattr(tr, "MODEL_READY", True)
    monkeypatch.setattr(tr, "MODEL_ERROR", None)
    for name, value in (("device", "cuda"), ("compute_type", "float16"),
                        ("_EFFECTIVE_DEVICE", "cuda"), ("_EFFECTIVE_COMPUTE_TYPE", "float16"),
                        ("_REQUESTED_DEVICE", "cuda"), ("_DEVICE_DOWNGRADED", False)):
        monkeypatch.setattr(tr, name, value)
    monkeypatch.setattr(tr, "_CUDA_BATCH_SIZE", 0, raising=False)
    monkeypatch.setattr(tr, "PIPELINE", None)
    monkeypatch.setattr(tr, "_runtime_overrides_scope", lambda task: nullcontext(cfg))
    monkeypatch.setattr(tr, "get_duration", lambda path: 20.0)
    monkeypatch.setattr(tr, "require_audio_stream", lambda path: None)
    monkeypatch.setattr(tr, "_apply_language_prior", lambda *a, **k: None)
    monkeypatch.setattr(tr, "_rescue_collapsed", lambda task, data, *a, **k: data)
    monkeypatch.setattr(tr, "_run_post_pipeline", lambda *a, **k: 0)
    written = []

    def write(base, data, *args, **kwargs):
        written.append([dict(s) for s in data])
        return []

    monkeypatch.setattr(tr, "_write_outputs", write)
    slices = []

    def slice_audio(src, start, directory, **kwargs):
        path = tmp_path / f"slice-{len(slices)}.wav"
        path.write_bytes(b"audio")
        slices.append((src, start, path))
        return str(path)

    monkeypatch.setattr(tr, "_slice_audio_from", slice_audio)
    audio = tmp_path / "input.wav"
    audio.write_bytes(b"audio")
    return str(audio), written, slices


def test_eager_retry_rechecks_the_input_after_cooling(tmp_path):
    from core.backends.faster_whisper_be import WhisperDecode

    source = tmp_path / "input.wav"
    source.write_bytes(b"original")
    engine = Engine([RuntimeError(OOM), [segment(0, 2, "replacement")]])

    def before_step():
        if engine.calls:
            source.write_bytes(b"replacement")

    control = SimpleNamespace(before_step=before_step, pace=lambda segments: segments)
    runner = WhisperDecode(lambda options: engine, lambda: True, lambda *a: None, None,
                           temperature=lambda model: control)
    with pytest.raises(OSError, match="source file changed"):
        runner.transcribe(str(source))
    assert len(engine.calls) == 1


def test_eager_retry_resets_the_draft(decode, monkeypatch):
    audio, _, _ = decode
    monkeypatch.setitem(tr.config, "vad_enabled", True)
    engine = Engine([RuntimeError(OOM), [segment(0, 2, "retry")]])
    monkeypatch.setattr(tr, "MODEL", engine)
    monkeypatch.setattr(tr, "PIPELINE", engine)
    task = TranscriptionTask(audio)
    batches = []
    task.cue_cb = lambda first, items: batches.append((first, items))
    tr.transcribe(task)
    assert batches == [(0, []), (0, [(0., 2., "retry")])]


def test_batched_retry_keeps_checkpoint_when_the_source_is_replaced(decode, monkeypatch):
    from pathlib import Path
    from core import _checkpoint as cp

    audio, written, slices = decode
    monkeypatch.setitem(tr.config, "vad_enabled", True)
    engine = Engine([[segment(0, 5, "first"), RuntimeError(OOM)], [segment(0, 2, "replacement")]])
    monkeypatch.setattr(tr, "MODEL", engine)
    monkeypatch.setattr(tr, "PIPELINE", engine)
    slice_audio = tr._slice_audio_from

    def replace(*args, **kwargs):
        Path(audio).write_bytes(b"another recording")
        return slice_audio(*args, **kwargs)

    monkeypatch.setattr(tr, "_slice_audio_from", replace)
    with pytest.raises(OSError, match="source file changed"):
        tr.transcribe(TranscriptionTask(audio))
    assert [s["text"] for s in cp.load_checkpoint(audio)["segments"]] == ["first"]
    assert not written and len(engine.calls) == 1
    assert slices and all(not path.exists() for _, _, path in slices)


def test_batched_oom_retries_only_tail_and_remembers_batch(decode, monkeypatch):
    audio, written, slices = decode
    engine = Engine([
        [segment(0, 5, "first"), RuntimeError(OOM)],
        [segment(0, 4, "tail")],
        [segment(0, 3, "next file")],
    ])
    monkeypatch.setattr(tr, "MODEL", engine)
    monkeypatch.setattr(tr, "PIPELINE", engine)
    logs = []
    tr.transcribe(TranscriptionTask(audio), log_cb=logs.append)
    tr.transcribe(TranscriptionTask(audio), log_cb=logs.append)
    assert [c[1]["batch_size"] for c in engine.calls] == [16, 8, 8]
    assert [(s["start"], s["end"], s["text"]) for s in written[0]] == [
        (0, 5, "first"), (5, 9, "tail")]
    assert slices[0][:2] == (audio, 5)
    assert all(not path.exists() for _, _, path in slices)
    assert len([line for line in logs if "CUDA" in line]) == 1


def test_unbatched_oom_quantizes_then_uses_cpu_without_losing_text(decode, monkeypatch):
    audio, written, slices = decode
    gpu = Engine([[segment(0, 5, "first"), RuntimeError(OOM)]])
    quantized = Engine([[segment(0, 3, "second"), RuntimeError(OOM)]], compute="int8_float16")
    cpu = Engine([[segment(0, 2, "third")], [segment(0, 1, "next")]], "cpu", "int8")
    loads = []

    def load(path, *, device, compute_type):
        loads.append((device, compute_type))
        return quantized if device == "cuda" else cpu

    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "WhisperModel", load)
    monkeypatch.setattr(tr, "_wrap_for_batched", lambda model: None)
    tr.transcribe(TranscriptionTask(audio))
    tr.transcribe(TranscriptionTask(audio))
    assert loads == [("cuda", "int8_float16"), ("cpu", "int8")]
    assert [(s["start"], s["end"], s["text"]) for s in written[0]] == [
        (0, 5, "first"), (5, 8, "second"), (8, 10, "third")]
    assert [start for _, start, _ in slices] == [5, 8]
    assert tr.get_effective_device().device == "cpu"
    assert tr.get_effective_device().downgraded


@pytest.mark.parametrize("backend", [False, True])
@pytest.mark.parametrize("effective, supported, asked", [
    ("int8_float32", {"float32", "int8", "int8_float32"}, []),  # GTX 10: already quantized
    ("float32", {"float32", "int8", "int8_float32"}, ["int8"]),
    ("float32", {"float32"}, ["int8_float16"]),  # the list of a broken driver
    ("float16", set(), ["int8_float16"]),  # the list cannot be read; the load itself says no
])
def test_recovery_asks_only_for_a_precision_the_card_has(
        decode, monkeypatch, backend, effective, supported, asked):
    import ctranslate2

    audio, written, _slices = decode
    monkeypatch.setattr(ctranslate2, "get_supported_compute_types", lambda device: supported, raising=False)
    gpu = Engine([[segment(0, 5, "first"), RuntimeError(OOM)]], compute=effective)
    cpu = Engine([[segment(0, 2, "second")]], "cpu", "int8")
    loads = []

    def load(path, *, device, compute_type):
        loads.append((device, compute_type))
        if device == "cuda":
            raise ValueError("Requested compute type, but the target device does not support it")
        return cpu

    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "compute_type", effective)
    monkeypatch.setattr(tr, "WhisperModel", load)
    monkeypatch.setattr(tr, "_wrap_for_batched", lambda model: None)
    if backend:
        from core.backends import faster_whisper_be as be
        adapter = be.FasterWhisperBackend()
        adapter._model = gpu
        adapter._device, adapter._compute_type, adapter._ready = "cuda", effective, True
        monkeypatch.setattr(be, "WhisperModel", load)
        monkeypatch.setattr(adapter, "_wrap_for_batched", lambda: None)
        data, _ = adapter.transcribe_to_segments(audio, vad_parameters={})
    else:
        tr.transcribe(TranscriptionTask(audio))
        data = written[0]
    assert loads == [("cuda", compute) for compute in asked] + [("cpu", "int8")]
    assert [s["text"] for s in data] == ["first", "second"]


@pytest.mark.usefixtures("tail_only_decoder")
def test_resumed_tail_recovers_without_repeating_checkpoint(decode, monkeypatch):
    from core import _checkpoint as cp

    audio, written, slices = decode
    task = TranscriptionTask(audio)
    tr._note_run_identity(task)
    tr._write_periodic_checkpoint(task, [{"start": 0, "end": 7, "text": "saved"}], 7, "en", 0.9, None)
    engine = Engine([[segment(0, 3, "new"), RuntimeError(OOM)], [segment(0, 2, "tail")]])
    monkeypatch.setattr(tr, "MODEL", engine)
    monkeypatch.setattr(tr, "PIPELINE", engine)
    batches = []
    task.cue_cb = lambda first, items: batches.append((first, items))
    assert tr.resume_transcription(task)
    assert batches == [(0, [(0., 7., "saved")]), (1, [(7., 10., "new")]),
                       (2, []), (2, [(10., 12., "tail")])]
    assert [c[1]["batch_size"] for c in engine.calls] == [16, 8]
    assert [(s["start"], s["end"], s["text"]) for s in written[0]] == [
        (0, 7, "saved"), (7, 10, "new"), (10, 12, "tail")]
    assert [start for _, start, _ in slices] == [7, 3]
    assert cp.load_checkpoint(audio) is None


def test_cpu_error_is_not_retried_and_partial_is_saved(decode, monkeypatch):
    from core import _checkpoint as cp

    audio, _, _ = decode
    engine = Engine([[segment(0, 5, "saved"), RuntimeError(OOM)]], "cpu", "int8")
    monkeypatch.setattr(tr, "MODEL", engine)
    monkeypatch.setattr(tr, "device", "cpu")
    monkeypatch.setattr(tr, "_EFFECTIVE_DEVICE", "cpu")
    with pytest.raises(RuntimeError, match=OOM):
        tr.transcribe(TranscriptionTask(audio))
    assert len(engine.calls) == 1
    assert cp.load_checkpoint(audio)["segments"][0]["text"] == "saved"


def test_live_chunk_recovers_lazy_decode(decode, monkeypatch):
    audio, _, slices = decode
    gpu = Engine([[segment(0, 2, "first"), RuntimeError(OOM)]], compute="int8_float16")
    cpu = Engine([[segment(0, 1, "tail")]], "cpu", "int8")
    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "compute_type", "int8_float16")
    monkeypatch.setattr(tr, "WhisperModel", lambda *a, **k: cpu)
    result = tr.transcribe_chunk_to_text(audio)
    assert result["text"] == "first tail"
    assert result["segments"][-1]["end"] == 3
    assert slices[0][1] == 2


def test_faster_whisper_backend_recovers_segment_iteration(decode, monkeypatch):
    from core.backends.faster_whisper_be import FasterWhisperBackend

    audio, _, _ = decode
    engine = Engine([[segment(0, 2, "first"), RuntimeError(OOM)], [segment(0, 1, "tail")]])
    backend = FasterWhisperBackend()
    backend._model = backend._pipeline = engine
    backend._ready = True
    backend._device = "cuda"
    segments, _ = backend.transcribe_to_segments(audio)
    assert [s["text"] for s in segments] == ["first", "tail"]
    assert segments[-1]["start"] == 2
    assert [c[1]["batch_size"] for c in engine.calls] == [16, 8]


@pytest.mark.parametrize("error,reason", [
    (OOM, "CUDA ran out of memory while transcribing"),
    ("CUDA failed with error unspecified launch failure", "CUDA failed while transcribing"),
])
def test_a_decode_failure_that_moves_the_model_to_the_cpu_says_why(decode, monkeypatch, error, reason):
    """Headless callers get a ``warning`` for a fall to the CPU after ``ready``: it needs a reason."""
    audio, _, _ = decode
    gpu = Engine([[segment(0, 5, "first"), RuntimeError(error)]], compute="int8")
    cpu = Engine([[segment(0, 3, "second")]], "cpu", "int8")
    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "compute_type", "int8")  # already quantized: the only way out is the CPU
    monkeypatch.setattr(tr, "WhisperModel", lambda *a, **k: cpu)
    monkeypatch.setattr(tr, "_wrap_for_batched", lambda model: None)
    tr.transcribe(TranscriptionTask(audio))
    effective = tr.get_effective_device()
    assert (effective.device, effective.downgraded, effective.requested_device) == ("cpu", True, "cuda")
    assert effective.fallback_reason == reason
    warning = tr.gpu_fallback_warning(effective)
    assert warning is not None and warning["reason"] == reason and reason in warning["message"]


def test_a_batch_reduction_alone_is_not_a_cpu_fallback(decode, monkeypatch):
    audio, _, _ = decode
    engine = Engine([[segment(0, 5, "first"), RuntimeError(OOM)], [segment(0, 4, "tail")]])
    monkeypatch.setattr(tr, "MODEL", engine)
    monkeypatch.setattr(tr, "PIPELINE", engine)
    tr.transcribe(TranscriptionTask(audio))
    assert tr.gpu_fallback_warning(tr.get_effective_device()) is None


def test_the_backend_says_why_when_a_decode_failure_moves_it_to_the_cpu(decode, monkeypatch):
    from core.backends.faster_whisper_be import FasterWhisperBackend

    audio, _, _ = decode
    gpu = Engine([[segment(0, 2, "first"), RuntimeError("CUDA failed with error unspecified launch failure")]],
                 compute="int8")
    cpu = Engine([[segment(0, 1, "tail")]], "cpu", "int8")
    backend = FasterWhisperBackend()
    backend._model = backend._pipeline = gpu
    backend._ready = True
    backend._device, backend._compute_type, backend._requested_device = "cuda", "int8", "cuda"
    monkeypatch.setattr("core.backends.faster_whisper_be.WhisperModel", lambda *a, **k: cpu)
    backend.transcribe_to_segments(audio)
    assert backend.downgraded and backend.device == "cpu"
    assert backend.fallback_reason == "CUDA failed while transcribing"


def test_checkpoint_is_saved_before_reloading_weights(decode, monkeypatch):
    from core import _checkpoint as cp

    audio, _, _ = decode
    gpu = Engine([[segment(0, 5, "durable"), RuntimeError(OOM)]], compute="int8_float16")
    cpu = Engine([[segment(0, 1, "tail")]], "cpu", "int8")
    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "compute_type", "int8_float16")

    task = TranscriptionTask(audio)
    retry_points = []

    def load(*args, **kwargs):
        assert cp.load_checkpoint(audio)["segments"][0]["text"] == "durable"
        retry_points.append(task.cancel_save)
        return cpu

    monkeypatch.setattr(tr, "WhisperModel", load)
    tr.transcribe(task)
    assert retry_points == [None]


@pytest.mark.parametrize("rnnt", [False, True])
def test_transformers_retries_same_piece_and_keeps_previous_windows(monkeypatch, rnnt):
    import numpy as np
    from core.backends import nvidia_asr as na

    backend = na.NvidiaAsrBackend()
    backend._ready = True
    backend._device = "cuda:0"
    backend._supports_word_ts = False
    calls = []

    def infer(audio, **kwargs):
        raw = audio["raw"] if isinstance(audio, dict) else audio
        calls.append((backend._device, len(raw)))
        if len(calls) in (2, 3):
            raise RuntimeError("CUDA out of memory.")
        return "piece" if rnnt else {"text": "piece"}

    if rnnt:
        backend._runner = infer
    else:
        backend._pipe = infer
    monkeypatch.setattr(na, "_decode_window", lambda *a: np.ones(4 * na.TARGET_SR))
    monkeypatch.setattr(na, "plan_chunks", lambda *a: [(0, 4), (4, 8), (8, 12)])
    monkeypatch.setattr(na, "speech_pieces", lambda audio: [(0, len(audio))])
    cpu_loads = []
    monkeypatch.setattr(na, "_import_torch_and_transformers", lambda: (SimpleNamespace(float32="f32"), None))

    def cpu_pipe(*a, **k):
        cpu_loads.append(True)
        return infer

    monkeypatch.setattr(na, "_build_pipeline", cpu_pipe)
    monkeypatch.setattr(na, "_build_rnnt", cpu_pipe)
    logs = []
    segments, _ = backend.transcribe_to_segments("fake.wav", duration=12, log_cb=logs.append)
    assert segments[0]["start"] == 0 and segments[-1]["end"] == 12
    assert len([s for s in segments if s["start"] == 0]) == 1
    assert backend.device == "cpu"
    assert len(cpu_loads) == 1
    assert calls[:3] == [("cuda:0", 4 * na.TARGET_SR), ("cuda:0", 4 * na.TARGET_SR),
                         ("cuda:0", 2 * na.TARGET_SR)]
    assert len([s for s in logs if "CUDA" in s]) == 2


def test_clipped_decode_recovers_on_source_timeline(decode, monkeypatch):
    audio, written, slices = decode
    monkeypatch.setattr(tr, "get_duration", lambda path: 200.0)
    monkeypatch.setattr(tr, "compute_type", "int8_float16")
    gpu = Engine([[segment(0, 5, "clip start"), RuntimeError(OOM)]])
    cpu = Engine([[segment(0, 2, "clip tail")]], "cpu", "int8")
    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "WhisperModel", lambda *a, **k: cpu)
    task = TranscriptionTask(audio)
    task.clip_start, task.clip_end = 100, 120
    tr.transcribe(task)
    assert [(s["start"], s["end"]) for s in written[0]] == [(100, 105), (105, 107)]
    assert [start for _, start, _ in slices] == [100, 5]
    assert all(not path.exists() for _, _, path in slices)


def test_gpu_model_is_released_before_cpu_model_is_allocated(decode, monkeypatch):
    import weakref

    audio, _, _ = decode
    monkeypatch.setattr(tr, "compute_type", "int8_float16")
    monkeypatch.setattr(tr, "MODEL", Engine([[segment(0, 1, "kept"), RuntimeError(OOM)]]))
    previous = weakref.ref(tr.MODEL)
    cpu = Engine([[segment(0, 1, "tail")]], "cpu", "int8")

    def load(*a, **k):
        assert previous() is None
        return cpu

    monkeypatch.setattr(tr, "WhisperModel", load)
    tr.transcribe(TranscriptionTask(audio))


def test_collapsed_window_retry_keeps_completed_checkpoint(decode, monkeypatch):
    import numpy as np
    from core import _checkpoint as cp, collapse_rescue as cr
    from core.backends import nvidia_asr as na

    # Exercise the real rescue wiring, which normally receives arrays rather
    # than source paths and must preserve the original completed transcript.
    audio, _, _ = decode
    monkeypatch.setattr(tr, "_rescue_collapsed", RESCUE_COLLAPSED)
    monkeypatch.setattr(tr, "compute_type", "int8_float16")
    monkeypatch.setattr(tr, "MODEL", Engine([[segment(0, 1, "rescued first"), RuntimeError(OOM)]]))
    cpu = Engine([[segment(0, 1, "rescued tail")]], "cpu", "int8")
    task = TranscriptionTask(audio)
    tr._note_run_identity(task)
    data = [{"start": 0, "end": 3, "text": "original"}]

    def load(*a, **k):
        saved = cp.load_checkpoint(audio)
        assert saved["transcription_completed"] and saved["segments"] == data
        return cpu

    monkeypatch.setattr(tr, "WhisperModel", load)
    monkeypatch.setattr(na, "_decode_window", lambda *a: np.ones(5 * 16000))
    monkeypatch.setattr(cr, "find_suspect_spans", lambda *a: [(5, 10)])

    def rescue(data, duration, speech, transcribe, **kwargs):
        return data + transcribe(5, 10), SimpleNamespace(lines=lambda: [], rescued=[], kept=[])

    monkeypatch.setattr(cr, "rescue", rescue)
    result = tr._rescue_collapsed(task, data, audio, {}, False, "en", 20, None)
    assert [s["text"] for s in result] == ["original", "rescued first", "rescued tail"]
    assert result[-1]["start"] == 6
    assert len(cpu.calls[0][0]) == 4 * 16000


RESCUE_COLLAPSED = tr._rescue_collapsed


def test_backend_unload_allows_requested_device_after_cpu_fallback(monkeypatch, tmp_path):
    from core import hardware
    from core.backends import faster_whisper_be as fw

    backend = fw.FasterWhisperBackend()
    backend._device, backend._compute_type = "cpu", "int8"
    backend._requested_device, backend._downgraded = "cuda", True
    backend._decode_batch_size = 1
    monkeypatch.setattr(fw, "load_config", lambda **k: {"model_path": str(tmp_path)})
    monkeypatch.setattr(fw, "_detect_device", lambda cfg: SimpleNamespace(
        device="cuda", compute_type="float16", fallback_reason=None))
    monkeypatch.setattr(hardware, "prepare_cuda_runtime", lambda: None)
    monkeypatch.setattr(hardware, "warm_up_cuda_model", lambda model: None)
    calls = []

    def load(path, *, device, compute_type):
        calls.append((device, compute_type))
        return Engine([], device, compute_type)

    monkeypatch.setattr(fw, "WhisperModel", load)
    backend.unload()
    assert backend.load_existing()
    assert calls == [("cuda", "float16")]
    assert backend.requested_device == "cuda" and not backend.downgraded
    assert backend._decode_batch_size == 0


@pytest.mark.parametrize("exc", [SystemExit(1), KeyboardInterrupt()])
def test_decoder_baseexception_keeps_latest_checkpoint(decode, monkeypatch, exc):
    from core import _checkpoint as cp

    audio, _, _ = decode
    monkeypatch.setattr(tr, "MODEL", Engine([[segment(0, 2, "latest text"), exc]]))
    with pytest.raises(type(exc)):
        tr.transcribe(TranscriptionTask(audio))
    assert cp.load_checkpoint(audio)["segments"][0]["text"] == "latest text"



@pytest.mark.parametrize("backend", [False, True])
def test_lazy_oom_ladder_then_device_fallback_preserves_every_tail(decode, monkeypatch, backend):
    audio, written, slices = decode
    gpu = Engine([[segment(0, 1, str(i)), RuntimeError(OOM)] for i in range(5)])
    quantized = Engine([[segment(0, 1, "quantized"), RuntimeError(OOM)]], compute="int8_float16")
    cpu = Engine([[segment(0, 1, "cpu")]], "cpu", "int8")
    loads = []

    def load(path, *, device, compute_type):
        loads.append((device, compute_type))
        return quantized if device == "cuda" else cpu

    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "PIPELINE", gpu)
    monkeypatch.setattr(tr, "WhisperModel", load)
    monkeypatch.setattr(tr, "_wrap_for_batched", lambda model: model if model is quantized else None)
    if backend:
        from core.backends import faster_whisper_be as be
        adapter = be.FasterWhisperBackend()
        adapter._model = adapter._pipeline = gpu
        adapter._device, adapter._compute_type, adapter._ready = "cuda", "float16", True
        monkeypatch.setattr(be, "WhisperModel", load)
        monkeypatch.setattr(adapter, "_wrap_for_batched", lambda: adapter._model if adapter._device == "cuda" else None)
        data, _ = adapter.transcribe_to_segments(audio, vad_parameters={})
    else:
        tr.transcribe(TranscriptionTask(audio))
        data = written[0]
    assert [call[1]["batch_size"] for call in gpu.calls] == [16, 8, 4, 2, 1]
    assert loads == [("cuda", "int8_float16"), ("cpu", "int8")]
    assert [(s["start"], s["end"], s["text"]) for s in data] == [
        (i, i + 1, text) for i, text in enumerate(["0", "1", "2", "3", "4", "quantized", "cpu"])]
    assert [start for _, start, _ in slices] == [1, 2, 3, 4, 5, 6]
    assert all(not path.exists() for _, _, path in slices)


ORDINAL = "parallel_for failed: cudaErrorInvalidDevice: invalid device ordinal"


@pytest.mark.parametrize("eager", [True, False])
def test_post_oom_ordinal_retries_reduced_tail_once(decode, monkeypatch, caplog, eager):
    from core.backends import faster_whisper_be as be

    audio, written, _ = decode
    first = "می\u200cروم"
    second = "بعدی"
    error = RuntimeError(ORDINAL + r" at C:\Users\Private Name\آزمون.wav")
    gpu = Engine([[segment(0, 5, first), RuntimeError(OOM + " /home/private/file.wav")],
                  error if eager else [error], [segment(0, 3, second)]])
    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "PIPELINE", gpu)
    monkeypatch.setattr(tr, "WhisperModel", lambda *a, **k: pytest.fail("unexpected reload"))
    waits = []
    # Only the engine's own clock: other threads poll their processes with time.sleep.
    monkeypatch.setattr(be, "time", SimpleNamespace(sleep=waits.append))
    tr.transcribe(TranscriptionTask(audio))
    assert [(s["start"], s["end"], s["text"]) for s in written[0]] == [(0, 5, first), (5, 8, second)]
    assert [k["batch_size"] for _, k in gpu.calls] == [16, 8, 8]
    assert tr.device == "cuda" and len(waits) == 1 and 0 < waits[0] <= 2
    assert ORDINAL in caplog.text and OOM in caplog.text
    assert "private" not in caplog.text.lower() and "آزمون" not in caplog.text


@pytest.mark.parametrize("errors,attempts", [
    ([ORDINAL], 1), ([OOM, ORDINAL, ORDINAL], 3),
    ([OOM, "CUDA driver version is insufficient"], 2),
    ([OOM, "progress", ORDINAL], 2),
])
def test_post_oom_real_driver_failure_stays_on_cpu(decode, monkeypatch, errors, attempts):
    from core import hardware as hw

    audio, written, _ = decode
    scripts = [[RuntimeError(e)] for e in errors if e != "progress"]
    if "progress" in errors:
        scripts[-1].insert(0, segment(0, 1, "新"))
    gpu = Engine(scripts)
    cpu = Engine([[segment(0, 2, "尾")], [segment(0, 2, "下")]], "cpu", "int8")
    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "PIPELINE", gpu)
    monkeypatch.setattr(tr, "WhisperModel", lambda *a, **k: cpu)
    monkeypatch.setitem(tr.config, "device", "cuda")
    tr.transcribe(TranscriptionTask(audio))
    monkeypatch.setattr(hw, "cuda_free_memory_mb", lambda *a: pytest.fail("driver was broken"))
    tr.transcribe(TranscriptionTask(audio))
    assert len(gpu.calls) == attempts and len(cpu.calls) == 2
    assert written[0][-1]["text"] == "尾" and written[1][0]["text"] == "下"


@pytest.mark.parametrize("choice,free,selected,expected", [
    ("auto", 3584, "cuda", "cuda"), ("cuda", 8192, "cuda", "cuda"),
    ("cpu", 8192, "cpu", "cpu"), ("auto", 8192, "cpu", "cpu"),
    ("cuda", 3583, "cuda", "cpu"), ("cuda", None, "cuda", "cpu"),
])
def test_after_oom_rechecks_card_only_at_file_boundary(decode, monkeypatch, choice, free, selected, expected):
    from core import hardware as hw

    audio, written, _ = decode
    gpu = Engine([[segment(0, 5, "one"), RuntimeError(OOM)]], compute="int8")
    cpu = Engine([[segment(0, 2, "two")], [segment(0, 1, "cpu")]], "cpu", "int8")
    restored = Engine([[segment(0, 1, "cuda")]])
    loads, warmed = [], []

    def load(path, *, device, compute_type):
        loads.append((path, device, compute_type))
        return cpu if device == "cpu" else restored

    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "compute_type", "int8")
    monkeypatch.setattr(tr, "WhisperModel", load)
    monkeypatch.setattr(tr, "_wrap_for_batched", lambda m: m if m is restored else None)
    monkeypatch.setattr(hw, "warm_up_cuda_model", warmed.append)
    monkeypatch.setattr(hw, "prepare_cuda_runtime", lambda: True)
    monkeypatch.setitem(tr.config, "model", {"name": "faster-whisper-large-v3-turbo"})
    monkeypatch.setitem(tr.config, "device", choice)
    monkeypatch.setattr(tr, "detect_device", lambda: (selected, "float16"))
    tr.transcribe(TranscriptionTask(audio))
    assert tr.device == "cpu" and [s["text"] for s in written[0]] == ["one", "two"]
    monkeypatch.setattr(tr, "_CUDA_BATCH_SIZE", 1)
    monkeypatch.setattr(hw, "cuda_free_memory_mb", lambda index=0: free)
    tr.transcribe(TranscriptionTask(audio))
    assert written[1][0]["text"] == tr.get_effective_device().device == expected
    assert loads == [("fake-model", "cpu", "int8")] + (
        [("fake-model", "cuda", "float16")] if expected == "cuda" else [])
    if expected == "cuda":
        assert warmed == [restored] and tr.PIPELINE is restored
        assert not tr._CUDA_BATCH_SIZE and not tr.get_effective_device().downgraded
        assert not tr.get_effective_device().fallback_reason


@pytest.mark.parametrize("detail", [
    r"C:\Users\Private Name\file.wav: " + OOM,
    "/home/Private Name/صوت\u200cمن.wav: " + OOM,
    OOM + " at Private Voice.wav",
    OOM + " at Private Voice",
    OOM + "\r\nPrivate Name",
])
def test_cuda_retry_race_reuses_cpu_and_keeps_diagnostic(decode, monkeypatch, caplog, detail):
    from core import hardware as hw

    cpu = Engine([], "cpu", "int8")
    requests = []

    def load(path, *, device, compute_type):
        requests.append((device, compute_type))
        if compute_type == "float16":
            raise ValueError("Requested compute type not supported")
        raise RuntimeError(detail)

    monkeypatch.setattr(tr, "WhisperModel", load)
    monkeypatch.setattr(hw, "prepare_cuda_runtime", lambda: True)
    messages = []
    result = tr._load_whisper_model_self_healing("fake", "cuda", "float16", messages.append, cpu_model=cpu)
    assert result is cpu and requests == [("cuda", "float16"), ("cuda", "int8")]
    reason = tr.get_effective_device().fallback_reason
    assert OOM in reason and "cuBLAS" not in reason
    assert OOM in caplog.text and "Private" not in caplog.text + reason + str(messages)


@pytest.mark.parametrize("failure", [RuntimeError, ValueError])
@pytest.mark.parametrize("suffix", ["", " for compute type int8"])
def test_driver_breaks_during_quantized_reload(decode, monkeypatch, caplog, failure, suffix):
    from core import hardware as hw

    audio, _, _ = decode
    gpu = Engine([RuntimeError(OOM)])
    cpu = Engine([[segment(0, 1, "ok")]], "cpu", "int8")
    error = "CUDA driver version is insufficient for CUDA runtime version"

    def load(path, *, device, compute_type):
        if device == "cuda":
            raise failure(error + suffix + " /home/Private/file")
        return cpu

    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "WhisperModel", load)
    tr.transcribe(TranscriptionTask(audio))
    assert error in caplog.text and "Private" not in caplog.text
    monkeypatch.setattr(hw, "cuda_free_memory_mb", lambda: pytest.fail("broken driver"))
    tr._ensure_default_backend_loaded()


@pytest.mark.parametrize("message,expected", [
    ("cudaErrorInvalidDevice", [True]),
    (ORDINAL + " after out of memory", [True, True]),
])
def test_post_oom_language_probe_consumes_retry(monkeypatch, message, expected):
    from core.backends import faster_whisper_be as be

    errors = iter([OOM, message, ""])

    def detect():
        if error := next(errors):
            raise RuntimeError(error)
        return "en"

    recovered = []
    monkeypatch.setattr(be.time, "sleep", lambda seconds: None)
    decoder = be.WhisperDecode(lambda options: SimpleNamespace(detect_language=detect), lambda: True,
                               lambda opts, oom: recovered.append(oom), None)
    assert decoder.detect_language() == "en"
    assert recovered == expected


@pytest.mark.parametrize("model,free,expected", [
    ("large-v3", 7679, False), ("large-v3", 7680, True),
    ("small", 1023, False), ("small", 1024, True),
])
def test_memory_recovered_budget(model, free, expected, monkeypatch):
    from core import hardware as hw

    monkeypatch.setattr(hw, "cuda_free_memory_mb", lambda: free)
    assert hw.cuda_memory_recovered(model) is expected


@pytest.mark.parametrize("first", ["detect", "empty"])
def test_post_oom_retry_does_not_cross_calls(first, monkeypatch):
    from core.backends import faster_whisper_be as be

    errors = iter([OOM, "", ORDINAL, ""])

    def detect():
        if error := next(errors):
            raise RuntimeError(error)
        return "en"

    engine = SimpleNamespace(detect_language=detect, transcribe=lambda a: (iter(()), detect()))
    recovered = []
    monkeypatch.setattr(be.time, "sleep", lambda seconds: None)
    decoder = be.WhisperDecode(lambda opts: engine, lambda: True, lambda opts, oom: recovered.append(oom), None)
    if first == "detect":
        decoder.detect_language()
    else:
        assert list(decoder.transcribe([])[0]) == []
    assert decoder.detect_language() == "en"
    assert recovered == [True, False]


def test_forced_cpu_never_probes_after_oom(decode, monkeypatch):
    from core import hardware as hw

    monkeypatch.setattr(tr, "MODEL", Engine([], "cpu"))
    monkeypatch.setattr(tr, "device", "cpu")
    monkeypatch.setattr(tr, "_DEVICE_DOWNGRADED", True)
    monkeypatch.setattr(tr, "_DEVICE_FALLBACK_REASON", OOM)
    monkeypatch.setitem(tr.config, "device", "cpu")
    monkeypatch.setattr(hw, "cuda_free_memory_mb", lambda: pytest.fail("CPU choice touched CUDA"))
    tr._ensure_default_backend_loaded()


@pytest.mark.parametrize("second", [OOM, "CUDNN_STATUS_ALLOC_FAILED /home/private", "CUDA driver version is insufficient"])
def test_cuda_warmup_race_third_file_only_after_memory(decode, monkeypatch, second):
    from core import hardware as hw

    monkeypatch.setattr(tr, "_FAILED_CUDA_RETURNS", [])

    cpu = Engine([], "cpu", "int8")
    gpu = Engine([])
    warmed = []

    def warm(model):
        warmed.append(model)
        if len(warmed) == 1:
            raise RuntimeError(second)

    monkeypatch.setattr(tr, "MODEL", cpu)
    monkeypatch.setattr(tr, "device", "cpu")
    monkeypatch.setattr(tr, "_DEVICE_DOWNGRADED", True)
    monkeypatch.setattr(tr, "_DEVICE_FALLBACK_REASON", OOM)
    monkeypatch.setitem(tr.config, "device", "cuda")
    monkeypatch.setattr(tr, "WhisperModel", lambda *a, **kw: gpu)
    monkeypatch.setattr(tr, "_wrap_for_batched", lambda model: model if model is gpu else None)
    monkeypatch.setattr(hw, "cuda_free_memory_mb", lambda: 8192)
    monkeypatch.setattr(hw, "warm_up_cuda_model", warm)
    monkeypatch.setattr(hw, "prepare_cuda_runtime", lambda: True)
    tr._ensure_default_backend_loaded()
    assert tr.MODEL is cpu and tr.PIPELINE is None
    tr._ensure_default_backend_loaded()
    if second != "CUDA driver version is insufficient":
        assert warmed == [gpu, gpu] and tr.MODEL is tr.PIPELINE is gpu
    else:
        assert warmed == [gpu] and tr.MODEL is cpu


@pytest.mark.parametrize("message", ["CUDA error: cudaErrorInvalidDeviceFunction", "CUDA driver version is insufficient"])
def test_post_oom_no_retry_for_other_device_errors(message, monkeypatch):
    from core.backends import faster_whisper_be as be

    engine = Engine([RuntimeError(OOM), RuntimeError(message), []])
    recovered = []
    monkeypatch.setattr(be.time, "sleep", lambda seconds: None)
    decoder = be.WhisperDecode(lambda opts: engine, lambda: True, lambda opts, oom: recovered.append(oom), None)
    assert list(decoder.transcribe([])[0]) == []
    assert recovered == [True, False]


@pytest.mark.parametrize("raw,expected", [
    (" CUDA failed with error unspecified launch failure ", "CUDA failed with error unspecified launch failure"),
    ("CUDA " + "a" * 600, "CUDA " + "a" * 495),
    ("CUBLAS_STATUS_ALLOC_FAILED /home/private", "CUBLAS_STATUS_ALLOC_FAILED"),
    (r"Private.wav: Library libcublas.so.12 is not found or cannot be loaded",
     "Library libcublas.so.12 is not found or cannot be loaded"),
    ("CUDA unknown /home/private", "unknown"),
    ("CUDA out of memory AT Private Voice", "CUDA out of memory"),
    ("cuda out of memory /home/private", "cuda out of memory"),
])
def test_cuda_diagnostic(raw, expected):
    from core.hardware import cuda_error_text

    assert cuda_error_text(raw) == expected


def test_first_cuda_load_without_cached_cpu_builds_it(decode, monkeypatch):
    from core import hardware as hw

    cpu = Engine([], "cpu", "int8")
    calls = []

    def load(path, *, device, compute_type):
        calls.append((device, compute_type))
        if device == "cuda":
            raise RuntimeError(OOM)
        return cpu

    monkeypatch.setattr(tr, "WhisperModel", load)
    monkeypatch.setattr(hw, "prepare_cuda_runtime", lambda: True)
    assert tr._load_whisper_model_self_healing("fake", "cuda", "float16") is cpu
    assert calls == [("cuda", "float16"), ("cpu", "int8")]


@pytest.mark.parametrize("failure", [OOM, "Requested compute type not supported"])
def test_quantized_load_failed_after_memory_keeps_retry(decode, monkeypatch, failure):
    from core import hardware as hw

    audio, _, _ = decode
    gpu = Engine([RuntimeError(OOM)])
    cpu = Engine([[segment(0, 1, "ok")]], "cpu", "int8")

    def load(path, *, device, compute_type):
        if device == "cuda":
            raise RuntimeError(failure)
        return cpu

    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "WhisperModel", load)
    tr.transcribe(TranscriptionTask(audio))
    assert hw.classify_cuda_load_failure(tr.get_effective_device().fallback_reason) == "out_of_memory"


def test_a_card_that_stays_too_small_is_not_tried_for_every_file(decode, monkeypatch):
    from core import hardware as hw

    free, loads = [2000], []

    def warm(model):
        loads.append(free[0])
        if free[0] < 6000:
            raise RuntimeError(OOM)

    monkeypatch.setattr(tr, "_FAILED_CUDA_RETURNS", [])
    monkeypatch.setattr(tr, "MODEL", Engine([], "cpu", "int8"))
    monkeypatch.setattr(tr, "device", "cpu")
    monkeypatch.setattr(tr, "_DEVICE_DOWNGRADED", True)
    monkeypatch.setattr(tr, "_DEVICE_FALLBACK_REASON", OOM)
    monkeypatch.setitem(tr.config, "device", "cuda")
    monkeypatch.setitem(tr.config, "model_name", "small")
    monkeypatch.setattr(tr, "WhisperModel", lambda *a, **kw: Engine([]))
    monkeypatch.setattr(tr, "_wrap_for_batched", lambda model: None)
    monkeypatch.setattr(hw, "cuda_free_memory_mb", lambda: free[0])
    monkeypatch.setattr(hw, "cuda_memory_recovered", lambda model: True)
    monkeypatch.setattr(hw, "warm_up_cuda_model", warm)
    monkeypatch.setattr(hw, "prepare_cuda_runtime", lambda: True)
    for _file in range(5):
        tr._ensure_default_backend_loaded()
    assert loads == [2000, 2000]
    free[0] = 8000
    tr._ensure_default_backend_loaded()
    assert loads[-1] == 8000 and not tr._DEVICE_DOWNGRADED


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("persistent", [False, True])
def test_bad_decode_retry(decode, monkeypatch, live, persistent):
    audio, written, slices = decode
    bad = segment(2, 10, "!" * 224)
    bad.tokens, bad.no_speech_prob = [0] * 224, float("nan")
    gpu = Engine([[segment(0, 2, "first"), bad]])
    tail = segment(0, 8, "می‌روم")
    cpu = Engine([[bad if persistent else tail]], "cpu", "int8")
    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "WhisperModel", lambda *a, **k: cpu)
    logs = []
    if live:
        rows = tr.transcribe_chunk_to_text(audio)["segments"]
    else:
        tr.transcribe(TranscriptionTask(audio), log_cb=logs.append)
        rows = written[-1]
        assert any("as suspect" in line for line in logs) == persistent
    assert [s[1] for s in slices] == [2] and len(cpu.calls) == 1
    assert [r["text"] for r in rows] == ["first", bad.text if persistent else tail.text]
    assert bool(rows[-1].get("suspect")) == persistent


@pytest.mark.parametrize("text,tokens,score", [
    ("!!!", [0]*3, float("nan")), ("!"*224, [0]*223+[1], float("nan")),
    ("!"*224, [0]*224, .01), ("你好"*112, [0]*224, float("nan")),
    ("!"*224, None, float("nan")),
])
def test_bad_decode_controls(decode, monkeypatch, text, tokens, score):
    item = segment(0, 2, text)
    item.tokens, item.no_speech_prob = tokens, score
    monkeypatch.setattr(tr, "MODEL", Engine([[item]]))
    monkeypatch.setattr(tr, "WhisperModel", lambda *a, **k: pytest.fail("unexpected retry"))
    assert tr.transcribe_chunk_to_text(decode[0])["text"] == text


def test_bad_decode_adapter(decode):
    from core.backends.faster_whisper_be import FasterWhisperBackend

    item = segment(0, 2, "!" * 224)
    item.tokens, item.avg_logprob = [0] * 224, float("-inf")
    backend = FasterWhisperBackend()
    backend._model = Engine([[item]], "cpu", "int8")
    backend._ready = True
    backend._device = "cpu"
    logs = []
    rows, _ = backend.transcribe_to_segments(decode[0], log_cb=logs.append)
    assert rows[0]["suspect"] and any("as suspect" in line for line in logs)


def test_invalid_language_retry(decode, monkeypatch):
    gpu = Engine([[RuntimeError("CUDA failed")]])
    original = gpu.transcribe

    def detect(*a, **k):
        segments, info = original(*a, **k)
        info.language_probability = float("nan")
        return segments, info

    gpu.transcribe = detect
    cpu = Engine([[segment(0, 1, "你好")]], "cpu", "int8")
    monkeypatch.setattr(tr, "MODEL", gpu)
    monkeypatch.setattr(tr, "WhisperModel", lambda *a, **k: cpu)
    task = TranscriptionTask(decode[0])
    rescue = []
    monkeypatch.setattr(tr, "_rescue_collapsed", lambda task, data, path, opts, words, lang, *a, **k:
                        rescue.append(lang) or data)
    tr.transcribe(task)
    assert rescue == [""]
    assert not cpu.calls[0][1].get("language")
    assert task.language_probability == 0


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("confidence", [0., 1.1, float("nan"), .3, .7])
def test_invalid_language_resume(decode, monkeypatch, confidence):
    task = TranscriptionTask(decode[0])
    tr._note_run_identity(task)
    tr._write_periodic_checkpoint(task, [{"start": 0, "end": 7, "text": "saved"}], 7, "fa", confidence, None)
    engine = Engine([[segment(0, 3, "می‌روم")]])
    monkeypatch.setattr(tr, "MODEL", engine)
    assert tr.resume_transcription(task)
    assert engine.calls[0][1].get("language") == ("fa" if confidence in (.3, .7) else None)


@pytest.mark.parametrize("asked,position", [(False, 10.), (True, 6.)])
def test_private_alignment_does_not_rewind_an_oom_retry(decode, monkeypatch, asked, position):
    audio, written, slices = decode
    monkeypatch.setitem(tr.config, "word_timestamps", asked)
    first = segment(1., 6., "first")
    first.words = [SimpleNamespace(word="first", start=1., end=6.)]
    first._decode_window_start, first._decode_window_end = 0., 10.
    engine = Engine([[first, RuntimeError(OOM)], [segment(0., 3., "tail")]])
    monkeypatch.setattr(tr, "MODEL", engine)
    monkeypatch.setattr(tr, "PIPELINE", engine)
    task = TranscriptionTask(audio)
    task.output_formats = ["srt", "json"]
    tr.transcribe(task)
    assert slices[0][1] == written[0][0]["end"] == written[0][1]["start"] == position
