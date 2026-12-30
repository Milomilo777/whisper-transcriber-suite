"""Hermetic tests for low-memory estimation, pre-load warnings, and smaller-model retry."""
from __future__ import annotations

import io
import json
import sys
from types import SimpleNamespace

import pytest

import core._checkpoint as cp
import core.hardware as hw
from app.services.transcription_service import (
    TranscriptionService,
    is_memory_failure,
    plan_smaller_model_retry,
    prepare_smaller_model_retry_task,
    transcribe_command,
)
from core._errors import OUT_OF_MEMORY_NOTE
from core.task import TranscriptionTask, apply_run_options, task_run_options
from core import transcriber, worker
from tests.core.test_transcription_endpoint_bounds import Segment, endpoint_case  # noqa: F401


# ---------------------------------------------------------------- estimator


@pytest.mark.parametrize(
    "model",
    [
        "tiny",
        "tiny.en",
        "base",
        "base.en",
        "small",
        "small.en",
        "medium",
        "medium.en",
        "large-v1",
        "large-v2",
        "large-v3",
        "large-v3-turbo",
        "deepdml-large-v3-turbo",
        "distil-small.en",
        "distil-medium.en",
        "distil-large-v2",
        "distil-large-v3",
        "distil-large-v3.5",
        "faster-whisper-large-v3",
        "Systran/faster-whisper-small",
        "faster-distil-whisper-medium.en",
    ],
)
def test_estimate_model_ram_mb_known_models_cpu_vs_cuda(model: str) -> None:
    cpu_mb = hw.estimate_model_ram_mb(model, "cpu")
    cuda_mb = hw.estimate_model_ram_mb(model, "cuda")
    cuda0_mb = hw.estimate_model_ram_mb(model, "cuda:0")

    assert cpu_mb is not None and cpu_mb > 0
    assert cuda_mb is not None and cuda_mb > 0
    assert cuda_mb < cpu_mb
    assert cuda0_mb == cuda_mb


def test_estimate_model_ram_mb_scales_with_model_size() -> None:
    tiny = hw.estimate_model_ram_mb("tiny", "cpu")
    base = hw.estimate_model_ram_mb("base", "cpu")
    small = hw.estimate_model_ram_mb("small", "cpu")
    medium = hw.estimate_model_ram_mb("medium", "cpu")
    large = hw.estimate_model_ram_mb("large-v3", "cpu")
    assert tiny is not None and base is not None and small is not None
    assert medium is not None and large is not None
    assert tiny < base < small < medium < large

    turbo = hw.estimate_model_ram_mb("large-v3-turbo", "cpu")
    assert turbo is not None
    assert turbo < large


def test_estimate_model_ram_mb_unknown_returns_none() -> None:
    assert hw.estimate_model_ram_mb("", "cpu") is None
    assert hw.estimate_model_ram_mb("   ", "cpu") is None
    assert hw.estimate_model_ram_mb("my-custom-local-model", "cpu") is None
    assert hw.estimate_model_ram_mb("my-custom-local-model", "cuda") is None


# ---------------------------------------------------------------- warning decision


def test_low_memory_warning_none_when_enough_ram() -> None:
    assert hw.low_memory_warning("large-v3", available_mb=8192, device="cpu") is None
    assert hw.low_memory_warning("small", available_mb=2048, device="cpu") is None
    assert hw.low_memory_warning("large-v3", available_mb=4096, device="cuda") is None


def test_low_memory_warning_suggests_smaller_model_that_fits() -> None:
    warn = hw.low_memory_warning("large-v3", available_mb=1800, device="cpu")
    assert warn is not None
    assert warn.model == "large-v3"
    assert warn.device == "cpu"
    assert warn.suggested_model == "small"
    suggested_mb = hw.estimate_model_ram_mb(warn.suggested_model, "cpu")
    assert suggested_mb is not None and suggested_mb <= 1800

    warn_en = hw.low_memory_warning("medium.en", available_mb=1500, device="cpu")
    assert warn_en is not None
    assert warn_en.suggested_model == "small.en"

    warn_translate = hw.low_memory_warning(
        "large-v3", available_mb=3000, device="cpu", translate=True,
    )
    assert warn_translate is not None
    assert "turbo" not in warn_translate.suggested_model
    assert warn_translate.suggested_model == "medium"


def test_low_memory_warning_none_when_memory_unknown_or_cloud_or_smallest() -> None:
    assert hw.low_memory_warning("large-v3", available_mb=None, device="cpu") is None
    assert hw.low_memory_warning("large-v3", available_mb=0, device="cpu") is None
    assert hw.low_memory_warning("large-v3", available_mb=-100, device="cpu") is None
    assert hw.low_memory_warning("large-v3", available_mb=False, device="cpu") is None
    assert hw.low_memory_warning("large-v3", available_mb=500, backend="cloud_stt") is None
    assert hw.low_memory_warning("tiny", available_mb=200, device="cpu") is None


def test_low_memory_warning_once_per_batch() -> None:
    shown = []
    app = SimpleNamespace(show_low_memory_warning=lambda *args: shown.append(args))
    service = TranscriptionService(app)
    event = {"model": "large-v3", "smaller": "small"}

    service._show_low_memory_warning({"stale": True}, event)
    assert shown == []
    service._show_low_memory_warning({}, event)
    service._show_low_memory_warning({}, event)
    assert shown == [("large-v3", "small")]

    service._low_memory_warned_batch = False
    app._closing = True
    service._show_low_memory_warning({}, event)
    assert len(shown) == 1


def test_worker_reports_memory_before_model_load(monkeypatch) -> None:
    monkeypatch.setattr(hw, "available_ram_mb", lambda: 1500)
    monkeypatch.setattr(transcriber, "device", "cpu")
    monkeypatch.setattr(transcriber, "config", {
        "model": {"name": "faster-whisper-large-v3"},
        "whisper_model": "tiny",  # stale picker value
        "device": "cpu",
    })
    events = []
    monkeypatch.setattr(worker, "emit", lambda name, **data: events.append((name, data)))
    worker._report_low_memory()
    assert events == [("low_memory", {"model": "faster-whisper-large-v3", "smaller": "small"})]


@pytest.mark.parametrize("hours, available, loaded, device, suggested", [
    (0.1, 3000, False, "cpu", None),                 # Turbo + a short clip
    (3.0, 3000, False, "cpu", "small"),              # the same computer, 3 hours
    (2.0, 1200, True, "cpu", None),                  # 830 MB of audio next to the loaded model
    (3.0, 1200, True, "cpu", "small"),
    (3.0, 2000, True, "cuda", "base"),               # the batched pipeline needs twice as much
])
def test_low_memory_warning_counts_the_length_of_the_recording(
    hours, available, loaded, device, suggested,
) -> None:
    warning = hw.low_memory_warning(
        "large-v3-turbo", available_mb=available, device=device,
        audio_seconds=hours * 3600, model_loaded=loaded,
    )
    assert (warning and warning.suggested_model) == suggested


@pytest.mark.parametrize("command, warned", [
    ({}, True), ({"clip_start": 3600.0, "clip_end": 3660.0}, False), ({"clip_start": 3600.0}, True),
])
def test_worker_checks_memory_again_when_the_length_is_known(
    endpoint_case, monkeypatch, capsys, command, warned,  # noqa: F811
) -> None:
    decoding: list[int] = []

    class Model:
        def transcribe(self, audio, **kwargs):
            decoding.append(len(capsys.readouterr().out.split('"low_memory"')) - 1)
            return iter([Segment(0.5, 1.0, "words")]), SimpleNamespace(
                language="en", language_probability=0.9, duration=2.488, duration_after_vad=2.0)

    # Enough for Small itself, not for three hours of audio next to it.
    free = iter([2000])
    monkeypatch.setattr(hw, "available_ram_mb", lambda: next(free, 1000))
    monkeypatch.setattr(transcriber, "get_duration", lambda path: 3 * 3600.0)
    monkeypatch.setattr(transcriber.media_audio, "track_and_duration", lambda path: (None, 0.0))
    monkeypatch.setattr(transcriber, "MODEL", Model())
    transcriber.config.update(model={"name": "faster-whisper-small"}, device="cpu")
    monkeypatch.setattr(worker, "load_existing_model", lambda cb: True)
    monkeypatch.setattr(worker, "_worker_config", lambda: transcriber.config)
    monkeypatch.setattr(worker, "_SESSION_TOKEN", "token")
    lines = [{"action": "transcribe", "file_path": str(endpoint_case.audio), **command},
             {"action": "shutdown"}]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(
        json.dumps({**line, "_token": "token"}) + "\n" for line in lines)))
    worker.main()
    assert decoding == [int(warned)]


def test_a_failing_memory_check_does_not_stop_the_job() -> None:
    task = TranscriptionTask("clip.mp4")

    def broken(seconds):
        raise OSError("no memory figures")

    task.audio_length_cb = broken
    transcriber._report_audio_length(task, 60.0)


def test_plan_smaller_model_retry_only_for_memory_failures() -> None:
    task = TranscriptionTask("clip.mp4")
    task.status = "error"
    task.failed_backend = "faster_whisper"
    task.failed_model = "faster-whisper-large-v3"
    task.failure_clue = {"observed_code": "av_invalid_data"}
    assert not is_memory_failure(task)
    assert plan_smaller_model_retry(task, {}) is None

    task.failure_clue = {"observed_code": "ct2_cpu_oom"}
    assert is_memory_failure(task)
    plan = plan_smaller_model_retry(task, {})
    assert plan is not None
    assert plan.smaller_model == "large-v3-turbo"

    task.whisper_task = "translate"
    plan = plan_smaller_model_retry(task, {})
    assert plan is not None and plan.smaller_model == "medium"

    task.failure_clue = None
    task.error_reason = OUT_OF_MEMORY_NOTE
    assert is_memory_failure(task)
    assert plan_smaller_model_retry(task, {}) is not None
    task.failed_model = "tiny"
    assert plan_smaller_model_retry(task, {}) is None


@pytest.mark.parametrize("backend", ["faster_whisper", "mlx_whisper"])
def test_retry_prefers_largest_installed_smaller_model(tmp_path, backend, monkeypatch):
    from core.backends import availability
    from core.hub import model_folder_for
    from core.model_manager import catalog_resolve_entry

    hub = tmp_path / "مدل‌ها 中文"
    config = {"hub_folder": str(hub), "transcribe_backend": backend}
    monkeypatch.setattr(availability, "KNOWN_ENGINES", availability.KNOWN_ENGINES | {"mlx_whisper"})
    task = TranscriptionTask("clip.mp4")
    task.status, task.error_reason = "error", OUT_OF_MEMORY_NOTE
    task.failed_backend, task.failed_model = backend, "large-v3-turbo"
    for slug in ("large-v3", "medium", "tiny", "base", "small"):
        entry = catalog_resolve_entry(config, slug)
        if backend == "mlx_whisper":
            folder, weights = hub / "mlx-whisper" / slug, "weights.safetensors"
        else:
            folder, weights = model_folder_for(hub, entry["name"]), "model.bin"
        folder.mkdir(parents=True)
        (folder / "config.json").write_text("{}", encoding="utf-8")
        (folder / weights).write_bytes(b"" if slug == "medium" else b"weights")
        plan = plan_smaller_model_retry(task, config)
        expected = "medium" if slug in ("large-v3", "medium") else slug
        assert plan.smaller_model == expected
        assert plan.model_name == catalog_resolve_entry(config, expected)["name"]
    task.failed_model = "small"
    assert plan_smaller_model_retry(task, config).smaller_model == "base"


def test_prepare_smaller_model_retry_keeps_partial_and_quarantines_checkpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path / "appdata")

    media = tmp_path / "My Folder" / "گفتگو 会議 2026.mp4"
    media.parent.mkdir(parents=True)
    media.write_bytes(b"fake-media-bytes")

    partial_srt = media.with_suffix(".partial.srt")
    partial_srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nSaved partial text\n\n", encoding="utf-8")

    checkpoint_id = "a" * 32
    chk_path = cp.write_checkpoint(
        str(media),
        backend="faster_whisper",
        model_name="faster-whisper-large-v3",
        language="en",
        language_probability=0.95,
        cfg_fingerprint="fp-1",
        last_end_time=12.5,
        segments=[{"start": 0.0, "end": 12.5, "text": "Saved checkpoint segment"}],
        checkpoint_time=1000.0,
        resume_id=checkpoint_id,
    )
    assert chk_path.exists()

    failed = TranscriptionTask(str(media))
    failed.status = "error"
    failed.failed_model = "large-v3-turbo"
    failed.failed_backend = "faster_whisper"
    failed.language = "en"
    failed.audio_track = 1
    failed.failure_clue = {"exception_family": "MemoryError"}
    failed.resume_checkpoint_id = checkpoint_id
    failed.output_paths = [str(partial_srt)]

    failed.task_settings = {"output_filename_template": "literal.{ext}"}
    failed.output_formats = ["srt", "json"]
    plan = plan_smaller_model_retry(failed, {})
    assert plan is not None and plan.smaller_model == "medium"

    new_task = prepare_smaller_model_retry_task(failed, plan)
    assert new_task is not failed
    assert new_task.file_path == str(media)
    assert new_task.status == "waiting"
    assert new_task.resume is False
    assert new_task.resume_from_checkpoint == ""
    assert new_task.language == "en"
    assert new_task.audio_track == 1
    assert new_task.output_formats == ["srt", "json"]
    assert new_task.task_settings == failed.task_settings
    assert new_task.task_settings is not failed.task_settings
    restored = TranscriptionTask(str(media))
    apply_run_options(restored, task_run_options(new_task))
    assert restored.retry_output_id == new_task.retry_output_id
    assert new_task.retry_output_id in transcriber._task_output_base(new_task)

    command = transcribe_command(new_task)
    monkeypatch.setattr(transcriber, "_current_backend_and_model", lambda: ("faster_whisper", "wrong"))
    with pytest.raises(RuntimeError, match="smaller model changed"):
        worker._guard_smaller_model_retry(new_task, command)

    monkeypatch.setattr(transcriber, "_current_backend_and_model", lambda: (plan.backend, plan.model_name))
    for wrong_id in ("", "b" * 32):
        with pytest.raises(cp.CheckpointNotKeptError, match="different or unknown run"):
            worker._guard_smaller_model_retry(new_task, {**command, "retry_checkpoint_id": wrong_id})
        assert chk_path.exists()

    new_task.clip_start, new_task.clip_end = 5.0, 120.0
    worker._guard_smaller_model_retry(new_task, command)
    assert chk_path.exists()
    new_task.clip_start = new_task.clip_end = None
    worker._guard_smaller_model_retry(new_task, command)

    # Partial output file stays untouched.
    assert partial_srt.read_text(encoding="utf-8").endswith("Saved partial text\n\n")

    # Old checkpoint was quarantined (active .json slot cleared, kept file + readable sidecar exist).
    assert not chk_path.exists()
    kept, = chk_path.parent.glob("*.json.unverified-*")
    assert kept.is_file()
    sidecars = list(chk_path.parent.glob("*.txt"))
    assert sidecars
    assert "Saved checkpoint segment" in sidecars[0].read_text(encoding="utf-8")

@pytest.mark.parametrize(("device", "translate", "expected"), [
    ("cpu", False, "large-v3-turbo"),
    ("cuda", True, "medium"),
])
def test_warning_remains_visible_when_no_smaller_model_fits(device, translate, expected) -> None:
    warning = hw.low_memory_warning("large-v3", available_mb=300, device=device, translate=translate)
    assert warning is not None
    assert warning.suggested_model == expected


def test_retry_requires_the_failed_worker_to_use_whisper() -> None:
    task = TranscriptionTask("clip.mp4")
    task.status = "error"
    task.failed_backend = "whisper_cpp"
    task.failed_model = "large-v3"
    task.failure_clue = {"exception_family": "MemoryError"}
    assert plan_smaller_model_retry(task, {"transcribe_backend": "faster_whisper"}) is None


def test_smaller_retry_failure_keeps_the_first_partial(monkeypatch, tmp_path) -> None:
    import core.transcriber as tr

    media = tmp_path / "گفتگو 会議.mp4"
    original = media.with_suffix(".partial.srt")
    original.write_bytes(b"previous text")
    retry = TranscriptionTask(str(media))
    retry.retry_output_id = "012345abcdef"
    monkeypatch.setattr(tr, "_enforce_audio_end", lambda *args, **kwargs: None)

    tr._save_partial_subtitles(retry, [{"start": 0.0, "end": 1.0, "text": "retry text"}], None)

    assert original.read_bytes() == b"previous text"
    assert "retry text" in media.with_suffix(".retry-012345abcdef.partial.srt").read_text(encoding="utf-8")


def test_retry_final_exports_use_a_distinct_stem_even_with_custom_template(monkeypatch, tmp_path) -> None:
    media = tmp_path / "گفتگو 会議.mp4"
    original = media.with_suffix(".srt")
    original.write_bytes(b"previous text")
    retry = TranscriptionTask(str(media))
    retry.retry_output_id = "012345abcdef"
    monkeypatch.setattr(transcriber, "config", {"output_filename_template": "{base}.partial.{ext}"})
    out = transcriber._write_task_outputs(
        retry, transcriber._task_output_base(retry),
        [{"start": 0.0, "end": 1.0, "text": "retry text"}], str(media), ["srt", "smtv_docx"], lang="en",
    )
    assert original.read_bytes() == b"previous text"
    assert len(out) == 2 and all("retry-012345abcdef" in name for name in out)


def test_native_memory_exit_can_keep_only_its_own_checkpoint(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path / "appdata")
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"media")
    failed = TranscriptionTask(str(media))
    failed.status = "error"
    failed.failed_backend = "faster_whisper"
    failed.failed_model = "large-v3"
    failed.failure_clue = {"observed_code": "worker_os_memory_exhausted"}
    checkpoint_data = dict(
        backend="faster_whisper", model_name=failed.failed_model, language="en",
        language_probability=1.0, cfg_fingerprint="fp", last_end_time=1.0,
        segments=[{"start": 0.0, "end": 1.0, "text": "saved"}], checkpoint_time=1.0,
        resume_id="a" * 32,
    )
    path = cp.write_checkpoint(str(media), **checkpoint_data, owner_run_id=failed.run_id)

    plan = plan_smaller_model_retry(failed, {})
    assert plan is not None
    monkeypatch.setattr(transcriber, "_current_backend_and_model", lambda: (plan.backend, plan.model_name))
    retry = prepare_smaller_model_retry_task(failed, plan)
    command = transcribe_command(retry)
    assert not command["retry_checkpoint_id"]
    with pytest.raises(cp.CheckpointNotKeptError):
        worker._guard_smaller_model_retry(retry, {**command, "retry_checkpoint_owner": "f" * 16})
    assert path.is_file()
    worker._guard_smaller_model_retry(retry, command)
    assert not path.exists()

    # A different process can start after quarantine. The retry must not
    # replace or remove the other process's checkpoint.
    cp.write_checkpoint(str(media), **checkpoint_data, owner_run_id="f" * 16)
    before = path.read_bytes()
    with pytest.raises(OSError, match="Another run created"):
        cp.write_checkpoint(str(media), **checkpoint_data, owner_run_id=retry.run_id, protect_foreign=True)
    transcriber._clear_finished_checkpoint(retry)
    assert path.read_bytes() == before

    # A resumed worker may exit before its first checkpoint write. The
    # original receipt still identifies the active cursor for this attempt.
    failed.resume_from_checkpoint = checkpoint_data["resume_id"]
    retry_of_resume = prepare_smaller_model_retry_task(failed, plan)
    worker._guard_smaller_model_retry(retry_of_resume, transcribe_command(retry_of_resume))
    assert not path.exists()


def test_retry_output_recovery_ignores_results_at_the_original_stem(tmp_path) -> None:
    media = tmp_path / "clip.mp4"
    media.with_suffix(".srt").write_bytes(b"old output")
    task = TranscriptionTask(str(media))
    task.retry_output_id = "012345abcdef"
    task.output_formats = ["srt"]
    task.task_settings = {"output_filename_template": "literal.{ext}"}
    svc = TranscriptionService(SimpleNamespace(app_config={}))
    assert not svc._are_outputs_complete(task)
    recovered = media.with_suffix(".retry-012345abcdef.srt")
    recovered.write_bytes(b"new output")
    assert svc._are_outputs_complete(task)
    assert task.output_paths == [str(recovered)]


def test_all_builtin_catalog_models_have_a_ram_estimate() -> None:
    from core.model_manager import catalog_models, catalog_resolve_entry

    for slug, _label in catalog_models({}):
        entry = catalog_resolve_entry({}, slug)
        assert entry is not None
        for variant in (slug, entry["name"], entry["hf_repo"]):
            assert hw.estimate_model_ram_mb(variant) is not None, variant
