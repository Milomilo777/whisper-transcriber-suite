"""Pure-logic tests for the Network log text builder (app.widgets.offline_status)."""
from __future__ import annotations

import time

import pytest

from app.i18n import translate
from app.widgets import offline_status as osm
from core import offline


def _empty_activity() -> offline.Activity:
    return offline.Activity(
        since=time.time(),
        counts={offline.REFUSED: 0, offline.SKIPPED: 0, offline.LOCAL: 0, offline.TEST: 0},
        events=(),
    )


def test_default_settings_show_model_download_and_stats_not_cloud():
    text = osm.log_text(
        _empty_activity(),
        None,
        config={"transcribe_backend": "faster_whisper", "telemetry_opt_in": True},
        offline_on=False,
    )
    assert "Work offline is off." in text
    assert "File > Work offline" in text
    assert "One-time model download:" in text
    assert "Optional anonymous usage statistics:" in text
    assert "Optional cloud engine" not in text
    for line in osm.LIMITS:
        assert translate(line) in text


@pytest.mark.parametrize(
    "config",
    [
        {"transcribe_backend": "faster_whisper", "telemetry_opt_in": False},
        {"transcribe_backend": "faster_whisper", "telemetry_opt_in": "invalid"},
        {"transcribe_backend": "faster_whisper", "telemetry_opt_in": True, "stats_url": ""},
    ],
)
def test_usage_statistics_line_hidden_when_stats_are_off(config):
    text = osm.log_text(_empty_activity(), None, config=config, offline_on=False)
    assert "One-time model download:" in text
    assert "Optional anonymous usage statistics:" not in text
    assert "Optional cloud engine" not in text
    for line in osm.LIMITS:
        assert translate(line) in text


@pytest.mark.parametrize(
    ("backend", "label"),
    [
        ("cloud_stt", "Google Gemini API"),
        ("google_cloud_stt", "Google Cloud Speech-to-Text"),
    ],
)
def test_cloud_engine_line_shown_and_local_model_download_hidden(backend, label):
    text = osm.log_text(
        _empty_activity(),
        None,
        config={"transcribe_backend": backend, "telemetry_opt_in": False},
        offline_on=False,
    )
    assert "One-time model download:" not in text
    assert "Optional anonymous usage statistics:" not in text
    assert f"Optional cloud engine ({label}):" in text
    for line in osm.LIMITS:
        assert translate(line) in text


@pytest.mark.parametrize("backend", ["", "faster_whisper", "whisper_cpp", "mlx_whisper", "nvidia_asr"])
def test_local_engines_show_model_download_and_hide_cloud_engine(backend):
    text = osm.log_text(
        _empty_activity(),
        None,
        config={"transcribe_backend": backend, "telemetry_opt_in": False},
        offline_on=True,
    )
    assert "Work offline is off." not in text
    assert "blocked while it is on" in text
    assert "One-time model download:" in text
    assert "Optional cloud engine" not in text
    for line in osm.LIMITS:
        assert translate(line) in text


@pytest.mark.parametrize("offline_on", [False, True])
@pytest.mark.parametrize("telemetry_opt_in", [False, True])
@pytest.mark.parametrize("backend", ["faster_whisper", "cloud_stt", "google_cloud_stt"])
def test_limits_always_present_and_no_overclaims(offline_on, telemetry_opt_in, backend):
    check = offline.ConnectionCheck(time.time(), True, processes=1)
    text = osm.log_text(
        _empty_activity(),
        check,
        config={"transcribe_backend": backend, "telemetry_opt_in": telemetry_opt_in},
        offline_on=offline_on,
    )
    for line in osm.LIMITS:
        assert translate(line) in text
    lowered = text.lower()
    assert "zero connections" not in lowered
    assert "guaranteed" not in lowered


def test_empty_config_and_none_check_render_safely():
    text = osm.log_text(_empty_activity(), None, config={})
    assert "Open connections to other computers: not checked yet" in text
    assert "One-time model download:" in text
    assert "Optional anonymous usage statistics:" in text
    for line in osm.LIMITS:
        assert translate(line) in text
