"""Hermetic tests for low-memory estimation, pre-load warnings, and smaller-model retry."""
from __future__ import annotations

import os
import threading
from types import SimpleNamespace

import pytest

import core._checkpoint as cp
import core.hardware as hw
from app.services.transcription_service import (
    TranscriptionService,
    is_memory_failure,
    plan_smaller_model_retry,
    prepare_smaller_model_retry_task,
    retry_output_template,
)
from core._errors import OUT_OF_MEMORY_NOTE
from core.task import TranscriptionTask
from core.transcriber import _render_filename_template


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


def test_low_memory_warning_once_per_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    assert hw.low_memory_warning(
        "large-v3", available_mb=1000, device="cpu", already_warned=True,
    ) is None

    shown: list[hw.LowMemoryWarning] = []
    done = threading.Event()

    def _show(warning: hw.LowMemoryWarning) -> None:
        shown.append(warning)
        done.set()

    app: object = SimpleNamespace(
        app_config={"whisper_model": "large-v3", "device": "cpu", "transcribe_backend": "faster_whisper"},
        _closing=False,
        show_low_memory_warning=_show,
        post_to_main=lambda fn: fn(),
        log=lambda _msg: None,
    )
    monkeypatch.setattr(hw, "available_ram_mb", lambda: 1500)

    svc = TranscriptionService(app)
    svc.maybe_warn_low_memory()
    svc.maybe_warn_low_memory()
    svc.maybe_warn_low_memory()
    assert done.wait(timeout=5.0)
    assert len(shown) == 1
    assert shown[0].suggested_model == "small"

    # After the batch drains/resets, a new batch may warn again.
    done.clear()
    svc.reset_low_memory_warning()
    svc.maybe_warn_low_memory()
    assert done.wait(timeout=5.0)
    assert len(shown) == 2


# ---------------------------------------------------------------- retry plan


def test_plan_smaller_model_retry_only_for_memory_failures() -> None:
    cfg = {"whisper_model": "large-v3", "transcribe_backend": "faster_whisper"}

    other_err = TranscriptionTask("clip.mp4")
    other_err.status = "error"
    other_err.failure_clue = {"observed_code": "av_invalid_data"}
    assert not is_memory_failure(other_err)
    assert plan_smaller_model_retry(other_err, cfg) is None

    oom = TranscriptionTask("clip.mp4")
    oom.status = "error"
    oom.failed_model = "faster-whisper-large-v3"
    oom.failure_clue = {"observed_code": "ct2_cpu_oom"}
    oom.resume_checkpoint_id = "chk-123"
    assert is_memory_failure(oom)

    plan = plan_smaller_model_retry(oom, cfg, device="cpu", available_mb=1800)
    assert plan is not None
    assert plan.smaller_model == "small"
    assert plan.output_filename_template == "{base}.small.{ext}"
    assert plan.resume_checkpoint_id == "chk-123"

    note_only = TranscriptionTask("clip.mp4")
    note_only.status = "error"
    note_only.error_reason = OUT_OF_MEMORY_NOTE
    assert is_memory_failure(note_only)
    assert plan_smaller_model_retry(note_only, cfg) is not None

    already_tiny = TranscriptionTask("clip.mp4")
    already_tiny.status = "error"
    already_tiny.failed_model = "tiny"
    already_tiny.error_reason = OUT_OF_MEMORY_NOTE
    assert plan_smaller_model_retry(already_tiny, {"whisper_model": "tiny"}) is None


def test_retry_output_template_handles_custom_and_unicode_paths(tmp_path) -> None:
    tpl = retry_output_template("{base}.{ext}", "small")
    assert tpl == "{base}.small.{ext}"
    assert retry_output_template("{base}_{lang}.{ext}", "large-v3-turbo") == "{base}.large-v3-turbo_{lang}.{ext}"
    assert retry_output_template("{base}.{ext}", "../evil/small") == "{base}.evil-small.{ext}"

    # Verify rendering on a path with spaces, RTL (Persian), and CJK characters.
    media = tmp_path / "My Videos" / "گفتگو 会議 2026.mp4"
    base = os.path.splitext(str(media))[0]
    rendered = _render_filename_template(tpl, base=base, ext="srt")
    assert rendered == f"{base}.small.srt"
    assert rendered != f"{base}.partial.srt"
    assert rendered != f"{base}.srt"


def test_prepare_smaller_model_retry_keeps_partial_and_quarantines_checkpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path / "appdata")

    media = tmp_path / "My Folder" / "interview 2026.mp4"
    media.parent.mkdir(parents=True)
    media.write_bytes(b"fake-media-bytes")

    partial_srt = tmp_path / "My Folder" / "interview 2026.partial.srt"
    partial_srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nSaved partial text\n\n", encoding="utf-8")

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
        resume_id="run-oom-1",
    )
    assert chk_path.exists()

    failed = TranscriptionTask(str(media))
    failed.status = "error"
    failed.failed_model = "large-v3"
    failed.language = "en"
    failed.clip_start = 5.0
    failed.clip_end = 120.0
    failed.audio_track = 1
    failed.failure_clue = {"exception_family": "MemoryError"}
    failed.resume_checkpoint_id = "run-oom-1"
    failed.output_paths = [str(partial_srt)]

    cfg = {
        "whisper_model": "large-v3",
        "transcribe_backend": "faster_whisper",
        "output_filename_template": "{base}.{ext}",
    }
    plan = plan_smaller_model_retry(failed, cfg, device="cpu", available_mb=1500)
    assert plan is not None
    assert plan.smaller_model == "small"

    new_task, kept = prepare_smaller_model_retry_task(failed, plan, cfg)

    # New task is distinct, starts fresh (not resuming the old model's checkpoint),
    # keeps user options, and carries its own output filename template.
    assert new_task is not failed
    assert new_task.file_path == str(media)
    assert new_task.status == "waiting"
    assert new_task.resume is False
    assert new_task.resume_from_checkpoint == ""
    assert new_task.language == "en"
    assert new_task.clip_start == 5.0
    assert new_task.clip_end == 120.0
    assert new_task.audio_track == 1
    assert new_task.task_settings is not None
    assert new_task.task_settings["output_filename_template"] == "{base}.small.{ext}"

    # Partial output file stays untouched.
    assert partial_srt.read_text(encoding="utf-8").endswith("Saved partial text\n\n")

    # Old checkpoint was quarantined (active .json slot cleared, kept file + readable sidecar exist).
    assert not chk_path.exists()
    assert kept is not None and kept.exists()
    assert ".unverified-" in kept.name
    sidecars = list(kept.parent.glob("*.txt"))
    assert sidecars
    assert "Saved checkpoint segment" in sidecars[0].read_text(encoding="utf-8")
