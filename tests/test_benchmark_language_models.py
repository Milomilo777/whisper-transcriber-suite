"""Offline checks for the language-model evaluation. No recordings or model needed."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import language_models as lm, model_download as md
from tools import benchmark_language_models as bench


def test_no_evaluation_or_download_without_explicit_consent(monkeypatch):
    monkeypatch.setattr(bench, "run", lambda *a: pytest.fail("started without consent"))
    with pytest.raises(SystemExit) as exc:
        bench.main([])
    assert exc.value.code == 2


def test_run_isolates_profile_and_pairs_identical_clips(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "original"))
    checks = []
    monkeypatch.setattr(bench.offline, "require_online", lambda what: checks.append(os.environ["WTS_PROFILE_DIR"]))
    monkeypatch.setattr(bench, "version", lambda package: "fixture")
    monkeypatch.setattr(bench, "prepare_model", lambda cache, entry, pin: tmp_path)
    wav = tmp_path / "clip.wav"
    wav.write_bytes(b"fixture")
    clips = [("1", wav, "hello")]
    picks = []

    def pick(lang, count, cache, *, folder, base_url):
        assert os.environ["WTS_PROFILE_DIR"] == str(tmp_path / "original")
        picks.append((lang, count, folder, base_url))
        return clips

    class Backend:
        device, compute_type = "cpu", "int8_float32"

        def unload(self):
            pass

    measured = []

    def measure(backend, language, sample, anchors, out):
        assert sample is clips
        assert Path(os.environ["WTS_PROFILE_DIR"]).parent == out.parent.parent
        measured.append(out.name)
        return dict(wer=0.1, cer=0.1, rtf=1, silence=False, timing=[])

    monkeypatch.setattr(bench.bm, "fetch_utterances", pick)
    monkeypatch.setattr(bench, "montage", lambda sample, out: [(0.0, 1.0)])
    monkeypatch.setattr(bench.bm, "load_backend", lambda *a, **k: (Backend(), 1))
    monkeypatch.setattr(bench, "measure", measure)
    bench.run(tmp_path, ["da"])
    assert checks == [str(tmp_path / "original")]
    assert os.environ["WTS_PROFILE_DIR"] == str(tmp_path / "original")
    assert picks == [("da", 60, "da_dk", bench.DATA)]
    assert measured == [bench.LARGE, bench.TURBO, lm.CANDIDATES[0].model]
    screen = next(tmp_path.glob("run-*/da/screen.json"))
    assert json.loads(screen.read_text(encoding="utf-8"))["manual_review_required"]


def test_paired_models_include_both_whispers_and_the_original_thai_model():
    pins = md.load_manifest(Path(md.__file__).with_name("model_manifest.json"))
    for candidate in lm.CANDIDATES:
        choices = bench.models(candidate)
        expected = ["large-v3", "large-v3-turbo"]
        if candidate.language == "th":
            expected.append("thonburian-large-v3-th")
        assert list(choices) == expected + [candidate.model]
        assert len({pins[e["hf_repo"]].commit for e in choices.values()}) == len(choices)
        assert choices[candidate.model]["hf_repo"] == candidate.hf_repo


def test_same_size_wrong_cached_weights_are_refused(tmp_path):
    pin = md.ManifestEntry("0" * 40, {"model.bin": md.FileInfo(3, hashlib.sha256(b"one").hexdigest())})
    (tmp_path / "model.bin").write_bytes(b"two")
    with pytest.raises(ValueError, match="model.bin"):
        bench.verify_files(tmp_path, pin)
    assert (tmp_path / "model.bin").read_bytes() == b"two"


def test_incomplete_pins_stop_before_network_or_tokenizer_fallback(tmp_path, monkeypatch):
    pin = md.ManifestEntry("0" * 40, {"model.bin": md.FileInfo(3, "0" * 64)})
    monkeypatch.setattr(md.ModelDownloader, "download", lambda *a: pytest.fail("incomplete pin"))
    with pytest.raises(ValueError, match="runtime files"):
        bench.prepare_model(tmp_path, bench.models(lm.CANDIDATES[0])[bench.LARGE], pin)


def test_corpus_scores_count_deletions_and_preserve_diacritics():
    pairs = [("A\u030a b c!", "\u00e5 B c"), ("\u0161", "")]
    assert bench.rate(pairs, "wer", "lt") == pytest.approx(0.25)
    assert bench.rate([("\u0161", "s")], "wer", "lt") == 1
    assert bench.rate([("\u0e01 \u0e52", "\u0e012")], "cer", "th") == 0
    with pytest.raises(ValueError):
        bench.rate([("...", "x")], "wer", "da")


def test_written_cue_timing_counts_late_and_missing_speech():
    anchors = [(1.0, 4.0), (6.0, 10.0), (12.0, 18.0)]
    cues = [(1.5, 2.0, "a"), (2.0, 3.5, "b"), (6.6, 10.0, "c")]
    result = bench.timing(anchors, cues, 20.0)
    assert result["on_time"] == pytest.approx(1 / 3)
    assert result["missing"] == 1
    assert result["offsets"][-1] is None
    assert bench.timing(anchors, [], 20.0)["on_time"] == 0
    assert bench.timing(anchors, [(1, 19, "x"), (18, 23, "y")], 20.0)["invalid"]


def test_timing_rejects_an_internal_gap_or_an_invented_cue_in_a_pause():
    assert bench.timing([(2, 12)], [(2, 2.1, "x"), (11.9, 12, "z")], 14)["invalid"]
    assert bench.timing([(2, 12)], [(2, 12, "x"), (13, 13.9, "y")], 14)["invalid"]


def test_measure_uses_one_fixed_recipe_and_retains_the_actual_subtitles(tmp_path, monkeypatch):
    calls = []

    class Backend:
        def transcribe_to_segments(self, path, **kwargs):
            calls.append((Path(path).name, kwargs))
            if Path(path).name == "silence.wav":
                return [], None
            return [{"start": 1, "end": 2, "text": "One"}], None

    monkeypatch.setattr(bench.bm, "audio_seconds", lambda p: 3.0)
    monkeypatch.setattr(bench.bm, "_seed_decoder", lambda: None)
    clock = iter(range(100))
    monkeypatch.setattr(bench, "time", SimpleNamespace(perf_counter=lambda: next(clock)))
    clips = [("1", tmp_path / "1.wav", "one"), ("2", tmp_path / "2.wav", "two")]
    score = bench.measure(Backend(), "da", clips, [(1.0, 2.0)], tmp_path)
    assert score["wer"] == 0.5 and score["rtf"] == pytest.approx(1 / 3)
    assert score["warm_s"] == [2, 2, 2]
    assert all(k["language"] == "da" and k["vad_parameters"] == bench.VAD for _, k in calls)
    assert [k["want_words"] for path, k in calls if path == "timing.wav"] == [True, False]
    assert score["timing"][0]["invalid"]  # the backend omitted requested word times
    assert score["timing"][1]["on_time"] == 1 and not score["timing"][1]["invalid"]
    assert "00:00:01,000 --> 00:00:02,000" in (tmp_path / "words.srt").read_text(encoding="utf-8")
    log = (tmp_path / "clips.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["id"] for line in log] == ["1", "2"]


def test_screen_uses_the_better_baseline_and_cannot_pass_on_speed_alone():
    row = next(r for r in lm.CANDIDATES if r.language == "th")
    base = dict(wer=0.2, cer=0.2, rtf=1.5, silence=False,
                timing=[dict(on_time=0.9, missing=0, invalid=False)] * 2)
    scores = {slug: dict(base) for slug in bench.models(row)}
    trial = scores[row.model]
    trial.update(cer=0.15, rtf=1.0)
    assert not bench.failures(row, scores)
    scores["large-v3-turbo"]["cer"] = 0.16
    assert "stock" in bench.failures(row, scores)
    scores["thonburian-large-v3-th"].update(cer=0.14, rtf=1.49)
    trial.update(silence=True, timing=[dict(on_time=0.99, missing=1, invalid=False)] * 2)
    assert {"Thai accuracy", "Thai speed", "silence", "timing"} <= set(bench.failures(row, scores))


@pytest.mark.parametrize("language", ["da", "sk", "lt"])
def test_no_wer_gain_cannot_pass_with_a_character_gain(language):
    row = next(r for r in lm.CANDIDATES if r.language == language)
    scores = {slug: dict(wer=0.1, cer=0.2, rtf=1, silence=False,
                         timing=[dict(on_time=1, missing=0, invalid=False)] * 2)
              for slug in bench.models(row)}
    scores[row.model]["cer"] = 0.05
    assert "stock" in bench.failures(row, scores)
    scores[row.model]["wer"] = 0.07
    assert not bench.failures(row, scores)
