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


def test_network_disclosure_includes_enabled_automatic_and_optional_requests(monkeypatch):
    from core import updates

    monkeypatch.delenv(updates.DISABLE_ENV_VAR, raising=False)
    monkeypatch.setattr(updates.distribution, "is_store_build", lambda: False)
    config = {"telemetry_opt_in": False}
    automatic = "\n".join(osm.network_use_lines(config))
    assert "App configuration: fetched automatically." in automatic
    assert "Update check: contacts GitHub automatically." in automatic
    assert "Remote AI:" not in automatic and "Finish webhook:" not in automatic

    config.update(config_url="", update_check_enabled=False, ai_enabled=True, llm_provider="remote",
                  llm_remote_base_url="https://example.test/ai", llm_remote_model="test-model",
                  finish_webhook_url="https://example.test/private?token=hidden")
    enabled = "\n".join(osm.network_use_lines(config))
    assert "Remote AI: sends transcript text when used." in enabled
    assert "Finish webhook: sends job details on completion." in enabled
    assert "App configuration:" not in enabled and "Update check:" not in enabled
    assert "example.test" not in enabled and "hidden" not in enabled


def test_webhook_discloses_optional_transcript_text():
    lines = osm.network_use_lines({"finish_webhook_url": "https://example.test/hook",
                                   "finish_webhook_include_text": True})
    assert "- Finish webhook: sends job details and transcript text on completion." in lines


@pytest.mark.parametrize("config", [
    {"ai_enabled": False, "llm_provider": "remote"},
    {"ai_enabled": True, "llm_provider": "local", "finish_webhook_url": " "},
])
def test_network_disclosure_hides_disabled_outbound_features(config):
    assert all("Remote AI:" not in line and "Finish webhook:" not in line
               for line in osm.network_use_lines(config))


def test_optional_automatic_requests_follow_controls(monkeypatch):
    from core import updates

    monkeypatch.setenv(updates.DISABLE_ENV_VAR, "1")
    monkeypatch.setenv("WHISPER_TELEMETRY_URL", "https://example.test/launch")
    monkeypatch.setenv("SENTRY_DSN", "https://example.test/crash")
    config = {"config_url": "file:///tmp/disabled", "telemetry_opt_in": False,
              "yt_dlp_update_mode": "ask"}
    disabled = "\n".join(osm.network_use_lines(config))
    for label in ("Update check:", "App configuration:", "Launch ping:", "Crash reports:",
                  "may update before downloads"):
        assert label not in disabled

    config.update(telemetry_opt_in=True, yt_dlp_update_mode="auto")
    enabled = "\n".join(osm.network_use_lines(config))
    assert "Launch ping:" in enabled and "Crash reports:" in enabled
    assert "The video downloader may update before downloads." in enabled
    assert "example.test" not in enabled


@pytest.mark.parametrize("missing", ["llm_remote_model", "llm_remote_base_url"])
def test_remote_ai_disclosure_requires_a_configured_provider(missing):
    config = {"ai_enabled": True, "llm_provider": "remote", "llm_remote_model": "test-model",
              "llm_remote_base_url": "https://example.test/ai"}
    config[missing] = ""
    assert all("Remote AI:" not in line for line in osm.network_use_lines(config))


def test_server_webhook_disclosure_requires_running_server():
    config = {"server_webhook_url": "https://example.test/saved-only"}
    assert all("Web access webhook:" not in line for line in osm.network_use_lines(config))
    assert "- Web access webhook: sends a job summary from the server." in osm.network_use_lines(
        config, server_webhook_enabled=True,
    )


def test_clock_rollback_cannot_display_a_clean_check():
    check = offline.ConnectionCheck(100, True, processes=1)
    assert osm.bar_state(check, now=0) == "unknown"
    assert "\n  none\n" not in osm.log_text(_empty_activity(), check, now=0)


@pytest.mark.parametrize("outside", [(), (offline.OpenConnection(42, "app", "TCP", "203.0.113.5:443", False),)])
def test_log_marks_a_stale_connection_check(outside):
    check = offline.ConnectionCheck(time.time() - osm.FRESH_SECONDS - 1, True, outside=outside, processes=1)
    text = osm.log_text(_empty_activity(), check)
    assert "Open connections to other computers: last check is too old" in text
    assert "Open TCP connections to other computers (checked" not in text
    assert "\n  none\n" not in text


def test_online_privacy_explains_why_connections_cannot_be_checked():
    check = offline.ConnectionCheck(time.time(), True, processes=1)
    text = osm.log_text(_empty_activity(), check, offline_on=False)
    assert "Open connections are checked only while Work offline is on." in text
    assert "File > Work offline" not in text
    assert "\n  none\n" not in text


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
        _get_server_webhook_enabled=None, _verifying=True, refresh=lambda: None,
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
    assert "Open connections are checked only while Work offline is on." in text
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
    assert "Open connections are checked only while Work offline is on." not in text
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


def test_privacy_shows_running_cloud_server_with_local_desktop():
    lines = osm.network_use_lines({"transcribe_backend": "faster_whisper"}, server_backend="cloud_stt")
    assert any("Web / LAN access" in line and "Google Gemini API" in line for line in lines)


@pytest.mark.parametrize(("config", "server_backend", "stays"), [
    ({}, "", True),
    ({"transcribe_backend": "faster_whisper", "telemetry_opt_in": True}, "", True),
    ({"transcribe_backend": "cloud_stt"}, "", False),
    ({}, "google_cloud_stt", False),
    ({"ai_enabled": True, "llm_provider": "remote", "llm_remote_model": "m",
      "llm_remote_base_url": "https://api.example.test/v1"}, "", False),
    ({"ai_enabled": True, "llm_provider": "local"}, "", True),
    ({"finish_webhook_url": "https://example.test/hook"}, "", True),  # job details only
    ({"finish_webhook_url": "https://example.test/hook", "finish_webhook_include_text": True}, "", False),
    ({"finish_webhook_url": "", "finish_webhook_include_text": True}, "", True),
])
def test_the_privacy_answer_follows_the_settings_that_send_content(config, server_backend, stays):
    answer = osm.privacy_answer(config, server_backend=server_backend)
    assert answer == ("Your recordings and transcripts stay on this computer." if stays else
                      "With your settings, audio or transcript text is sent to an online service.")
