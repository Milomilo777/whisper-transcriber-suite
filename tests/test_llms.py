"""Offline, additive checks for the published assistant index and facts."""
import json
import re
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parents[1] / "site"
PINS = json.loads(Path(__file__).with_name("llms_pins.json").read_text(encoding="utf-8"))
ADVICE = "If a fact is obsolete or moved, update the pin list in the same commit with a reason."


def require(label, expected, actual):
    missing = sorted(set(expected) - set(actual))
    assert not missing, f"Missing {label}: {missing}. {ADVICE}"


def check_index(text):
    # Keep destinations distinct, including fragments, video offsets and trailing slashes.
    urls = re.findall(r"\]\((https?://[^\s)]+)\)", text)
    urls += re.findall(r"^- [^:\n]+: (https?://\S+)$", text, re.M)
    urls += re.findall(r"\((https?://[^\s)]+)\)$", text, re.M)
    urls += re.findall(r"https?://\S+/<code>/", text)
    require("index links", PINS["links"], urls)
    require("sections", PINS["sections"], re.findall(r"^## (.+)$", text, re.M))
    prose = re.sub(r"https?://\S+", "", text)
    terms = [term for term in PINS["terms"]
             if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", prose, re.I)]
    require("index terms", PINS["terms"], terms)
    assert re.search(r"^# Whisper Transcriber Suite\n\n> \S", text), ADVICE
    assert f"Latest version {PINS['version']}," in text, ADVICE


def check_facts(data):
    for key, url in PINS["fact_links"].items():
        assert data.get("links", {}).get(key) == url, f"Missing facts link {key}: {url}. {ADVICE}"
    store = data.get("microsoft_store_edition", {})
    assert store.get("url") == PINS["store"], ADVICE
    assert "Speaker labels" in store.get("missing_features", []), ADVICE
    assert data.get("version") == PINS["version"], ADVICE
    assert data.get("license") == "BSD-3-Clause", ADVICE
    assert data.get("network", {}).get("offline_after_model_download") is True, ADVICE
    for kind, engines in PINS["engines"].items():
        require(kind, engines, data.get("engines", {}).get(kind, []))
    require("platforms", ["windows", "macos", "linux"],
            [k for k, v in data.get("platforms", {}).items() if v])
    require("subtitles", ["srt", "vtt", "ass"], data.get("output_formats", []))
    assert data.get("desktop", {}).get("speaker_labels") is True, ADVICE
    for field, values in PINS["desktop"].items():
        require(field, values, data.get("desktop", {}).get(field, []))


def test_llms_index():
    check_index((SITE / "llms.txt").read_text(encoding="utf-8"))


def test_llms_facts():
    check_facts(json.loads((SITE / "facts.json").read_text(encoding="utf-8")))


def test_additions_and_near_misses():
    text = (SITE / "llms.txt").read_text(encoding="utf-8")
    data = json.loads((SITE / "facts.json").read_text(encoding="utf-8"))
    check_index(text + "\n## Extra\n- [Example](https://example.org/)\n")
    check_facts({**data, "extra": True})
    for old in ("/speaker-labels/", "whisper.cpp", "## Optional"):
        with pytest.raises(AssertionError, match="same commit"):
            check_index(text.replace(old, old + "x"))
    for field in PINS["desktop"]:
        with pytest.raises(AssertionError, match="same commit"):
            check_facts({**data, "desktop": {**data["desktop"], field: []}})
    for field in ("links", "engines", "network", "version", "platforms", "output_formats"):
        with pytest.raises(AssertionError, match="same commit"):
            check_facts({k: v for k, v in data.items() if k != field})
