"""The cold and warm Apple silicon checks must both produce a transcript."""

import sys
from types import SimpleNamespace

import pytest

from core import config, model_manager
from core.backends import availability, mlx_whisper_be as mlx


def _check(tmp_path, monkeypatch, *, empty_first=False, empty_second=False, last_end=3):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    from tools import apple_silicon_engine_check as check

    words = ["quick", "brown", "fox"]
    segment = {
        "text": " ".join(words), "start": 0, "end": 3,
        "words": [{"word": word, "start": i, "end": i + 1} for i, word in enumerate(words)],
    }
    segment["words"][-1]["end"] = last_end
    replies = iter([[] if empty_first else [segment], [] if empty_second else [segment]])
    present = iter([False, True])
    engine = SimpleNamespace(
        load=lambda: True, unload=lambda: None,
        transcribe_to_segments=lambda *a, **kw: (next(replies), SimpleNamespace(language="en")),
    )
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    monkeypatch.setattr(check, "sys", SimpleNamespace(modules={}))
    monkeypatch.setattr(check, "_wav_seconds", lambda path: 4.0)
    monkeypatch.setattr(config, "load_config", lambda **kw: {})
    monkeypatch.setattr(mlx, "is_apple_silicon", lambda: True)
    monkeypatch.setattr(mlx, "package_importable", lambda: True)
    monkeypatch.setattr(mlx, "resolve_engine_choice", lambda cfg: cfg.update(transcribe_backend="mlx_whisper"))
    monkeypatch.setattr(availability, "default_engine", lambda cfg: "mlx_whisper")
    monkeypatch.setattr(mlx, "model_present", lambda cfg: next(present))
    monkeypatch.setattr(model_manager, "ensure_model", lambda cfg: str(tmp_path))
    monkeypatch.setattr(mlx, "MlxWhisperBackend", lambda **kw: engine)
    return check.check_mlx("fixture.wav", "tiny", tuple(words), tmp_path)


def _require_rejection(tmp_path, monkeypatch, **options):
    with pytest.raises(SystemExit) as error:
        _check(tmp_path, monkeypatch, **options)
    assert error.value.code == 1


def test_empty_first_transcript_fails_even_when_second_succeeds(tmp_path, monkeypatch):
    _require_rejection(tmp_path, monkeypatch, empty_first=True)


def test_empty_second_transcript_also_fails(tmp_path, monkeypatch):
    _require_rejection(tmp_path, monkeypatch, empty_second=True)


def test_both_valid_runs_report_timings(tmp_path, monkeypatch):
    result = _check(tmp_path, monkeypatch)
    assert result["words"] == 3 and result["text"] == "quick brown fox"
    assert result["cold_s"] >= 0 and result["warm_s"] >= 0


@pytest.mark.parametrize("end", [4.01, 600, float("inf")])
def test_word_ending_beyond_clip_fails_check(tmp_path, monkeypatch, end):
    _require_rejection(tmp_path, monkeypatch, last_end=end)
