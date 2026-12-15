"""Check the network claims in the README without making requests."""

import json
import re
from pathlib import Path
from unittest.mock import Mock

import pytest

from core import config, finish_hooks, offline

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("language, phrases", [
    ("de", ("ganzen Datei", "Anfang des Ausschnitts", "optionale Webhook", "ausdrücklich aktivieren")),
    ("fr", ("fichier entier", "début de l’extrait", "webhook facultatif", "activez explicitement")),
    ("fa", ("کل فایل", "ابتدای همان بخش", "وب‌هوک اختیاری", "گزینهٔ ارسال متن")),
])
def test_linked_guides_explain_clip_restart_and_optional_text_delivery(language, phrases):
    guide = (ROOT / "docs" / "i18n" / f"README.{language}.md").read_text(encoding="utf-8")
    for phrase in phrases:
        assert phrase in " ".join(guide.split())


@pytest.mark.parametrize("heading", [
    "## What leaves your computer",
    "### Does it upload my audio or video anywhere?",
])
def test_privacy_advice_covers_the_optional_desktop_webhook(tmp_path, monkeypatch, heading):
    output = tmp_path / "talk.txt"
    output.write_text("Test transcript.", encoding="utf-8")
    job = finish_hooks.FinishedJob("1", "talk", "talk.wav", "finished", output_paths=[str(output)])
    cfg = {**config.DEFAULT_CONFIG, "transcribe_backend": "faster_whisper", "ai_enabled": False,
           "finish_webhook_url": "https://example.invalid/finished"}
    capture = Mock()
    monkeypatch.setattr(finish_hooks, "_default_opener", capture)
    monkeypatch.setattr(offline, "is_offline", lambda: False)
    finish_hooks.deliver(cfg, job)
    assert "transcript" not in json.loads(capture.call_args.args[0].data)
    cfg["finish_webhook_include_text"] = True
    finish_hooks.deliver(cfg, job)
    body = json.loads(capture.call_args.args[0].data)
    assert body["transcript"] == "Test transcript."
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split(heading, 1)[1].split("\n##", 1)[0]
    text = " ".join(section.lower().replace("**", "").split())
    claims = [s for s in text.split(".") if "transcript text" in s]
    exclusive = [s for s in claims if re.search(r"transcript text (?:is sent )?only if", s)
                 and "webhook" not in s]
    assert not exclusive, (heading, exclusive, body["transcript"])
    assert any("webhook" in s and ("desktop" in s or "finish" in s)
               and ("optional" in s or "if you" in s) for s in claims), (heading, claims)
