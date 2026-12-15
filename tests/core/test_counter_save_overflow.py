"""A counter update should never write a profile the reader calls corrupt."""

from pathlib import Path

from core import config


def test_recording_minutes_keeps_a_profile_with_an_overflowing_number(tmp_path, monkeypatch):
    from core import transcriber

    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"initial_prompt":"original terms","vad_threshold":1e400}', encoding="utf-8")
    loaded = config.load_config(fetch_online=False)
    assert loaded["initial_prompt"] == "original terms"
    assert loaded["vad_threshold"] == config.DEFAULT_CONFIG["vad_threshold"]
    monkeypatch.setattr(transcriber, "config", loaded)

    transcriber._accumulate_cloud_minutes(60.0, lambda line: None)

    reopened = config.load_config(fetch_online=False)
    assert reopened["initial_prompt"] == "original terms"
    assert reopened["cloud_stt_minutes_used"] == 1.0
    assert reopened["vad_threshold"] == config.DEFAULT_CONFIG["vad_threshold"]
    assert not path.with_suffix(".json.corrupt").exists()
