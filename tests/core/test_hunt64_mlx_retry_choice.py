"""Changing the shared settings during startup must not redirect an MLX retry."""

import pytest

from core import config, transcriber, worker
from core.backends import availability, mlx_whisper_be as mlx
from core.task import TranscriptionTask


@pytest.mark.parametrize("lazy", [False, True])
def test_retry_checks_the_mlx_model_actually_loaded(tmp_path, monkeypatch, lazy):
    def settings(slug):
        return {
            "transcribe_backend": "mlx_whisper",
            "whisper_model": slug,
            "model": {"name": f"faster-whisper-{slug}"},
            "hub_folder": str(tmp_path),
        }

    requested, later = settings("base"), settings("base.en")
    for cfg in (requested, later):
        folder = mlx.model_folder(cfg)
        folder.mkdir(parents=True)
        (folder / "config.json").write_bytes(b"{}")
        (folder / "weights.npz").write_bytes(b"weights")
        assert mlx.model_present(cfg)

    monkeypatch.setattr(availability, "KNOWN_ENGINES", availability.KNOWN_ENGINES | {"mlx_whisper"})
    monkeypatch.setattr(mlx, "is_available", lambda: True)
    warmed = []
    monkeypatch.setattr(mlx.MlxWhisperBackend, "_warm_up", staticmethod(warmed.append))
    monkeypatch.setattr(transcriber, "config", requested)
    for field in ("MODEL_READY", "MODEL_ERROR", "_MODEL_FAILURE_CLUE", "_ALT_BACKEND", "_ALT_BACKEND_NAME"):
        monkeypatch.setattr(transcriber, field, getattr(transcriber, field))

    # Another window has saved a different choice since the worker imported transcriber.
    monkeypatch.setattr(config, "load_config", lambda **kwargs: later.copy())
    media = tmp_path / "speech.wav"
    media.touch()
    task = TranscriptionTask(str(media))
    task.clip_start, task.clip_end = 1.0, 3.0
    task.language = "fr"
    task.retry_output_id = "012345abcdef"
    command = {"retry_model": ["mlx_whisper", "faster-whisper-base"]}

    if lazy:
        monkeypatch.setattr(transcriber, "_ALT_BACKEND", None)
        assert transcriber._get_alt_backend("mlx_whisper").is_ready()
    else:
        assert transcriber.load_existing_model(), transcriber.get_model_error()
    try:
        worker._guard_smaller_model_retry(task, command)
    except RuntimeError as exc:
        assert "model changed" in str(exc)
        return
    assert warmed == [str(mlx.model_folder(requested))]
