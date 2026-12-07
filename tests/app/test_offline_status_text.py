"""Pure-logic tests for the Network log text builder (app.widgets.offline_status)."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app.i18n import translate
from app.widgets import offline_status as osm
from core import config as app_config, offline


_STATS_URL = "https://example.test/runs"


def _empty_activity() -> offline.Activity:
    return offline.Activity(
        since=time.time(),
        counts={offline.REFUSED: 0, offline.SKIPPED: 0, offline.LOCAL: 0, offline.TEST: 0},
        events=(),
    )


def test_unconfigured_log_does_not_invent_network_settings():
    text = osm.log_text(_empty_activity(), None)
    assert text.startswith("Work offline: Network log")
    assert "model download:" not in text.lower()


def test_stats_disclosure_follows_effective_endpoint():
    config = app_config.LoadedConfig(
        {"stats_url": "", "telemetry_opt_in": True}, {}, "online", 0,
    )
    assert any("usage statistics:" in line for line in osm.network_use_lines(config))


@pytest.mark.parametrize("url", ["file:///tmp/stats", "https://[broken", "https:/no-host"])
def test_stats_disclosure_requires_a_web_endpoint(url):
    config = {"stats_url": url, "telemetry_opt_in": True}
    assert all("usage statistics:" not in line for line in osm.network_use_lines(config))


@pytest.mark.parametrize(("offline_on", "verifying"), [(False, False), (True, True)])
def test_verify_callback_rechecks_availability_before_starting_worker(monkeypatch, offline_on, verifying):
    offline.set_offline(offline_on)

    def unexpected_thread(**_kwargs):
        pytest.fail("The log started an unavailable verification")

    monkeypatch.setattr(osm.threading, "Thread", unexpected_thread)
    win = SimpleNamespace(_verifying=verifying, verify_button=SimpleNamespace(configure=lambda **_kw: None))
    osm.NetworkLogWindow.verify(win)
    assert win._verifying is verifying


def test_old_probe_result_is_hidden_after_offline_mode_restarts(monkeypatch):
    act = _empty_activity()
    monkeypatch.setattr(offline, "activity", lambda: act)
    offline.set_offline(True)
    win = SimpleNamespace(
        _get_config=lambda: {}, _get_check=lambda: None, _probes=[], _probes_when=None,
        _verifying=True, refresh=lambda: None,
    )
    probes = [offline.ProbeResult("Reserved TCP probe", True, "refused")]
    osm.NetworkLogWindow._show_probes(win, probes, act.since)
    assert "Reserved TCP probe" in osm.NetworkLogWindow.content(win)

    offline.set_offline(False)
    assert "Reserved TCP probe" not in osm.NetworkLogWindow.content(win)
    act = offline.Activity(act.since + 1, act.counts, act.events)
    offline.set_offline(True)
    assert "Reserved TCP probe" not in osm.NetworkLogWindow.content(win)


def test_default_settings_show_model_download_and_stats_not_cloud():
    text = osm.log_text(
        _empty_activity(),
        None,
        config={"transcribe_backend": "faster_whisper", "stats_url": _STATS_URL},
        offline_on=False,
    )
    assert "Work offline is off." in text
    assert "File > Work offline" in text
    assert "One-time model download:" in text
    assert "Optional usage statistics:" in text and "an install ID" in text
    assert "Optional cloud engine" not in text
    for line in osm.LIMITS:
        assert translate(line) in text


@pytest.mark.parametrize(
    "config",
    [
        {"telemetry_opt_in": False, "stats_url": _STATS_URL},
        {"telemetry_opt_in": "off", "stats_url": _STATS_URL},
        {"telemetry_opt_in": "invalid", "stats_url": _STATS_URL},
        {"telemetry_opt_in": True, "stats_url": ""},
    ],
)
def test_usage_statistics_line_hidden_when_stats_are_off(config):
    text = osm.log_text(_empty_activity(), None, config=config, offline_on=False)
    assert "One-time model download:" in text
    assert "Optional usage statistics:" not in text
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
    assert "Optional usage statistics:" not in text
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
    assert "What may use the network" in text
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
        config={"transcribe_backend": backend, "telemetry_opt_in": telemetry_opt_in, "stats_url": _STATS_URL},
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
    assert "Optional usage statistics:" not in text
    for line in osm.LIMITS:
        assert translate(line) in text
