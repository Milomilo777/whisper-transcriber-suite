"""Tests for _build_transcribe_kwargs language handling.

This is the central kwargs builder for the DEFAULT faster-whisper path, so
it must coerce any UI/download language hint into a code faster-whisper
accepts — otherwise a region tag ("en-US") or a multi-value picker code
("zh-Hans,zh-CN") raises ValueError and produces no output.
"""
from __future__ import annotations

from core.task import TranscriptionTask
from core.transcriber import _build_transcribe_kwargs, _clip_timestamps_arg


def _task(language) -> TranscriptionTask:
    t = TranscriptionTask("clip.mp4")
    t.language = language
    return t


def _clip_task(start, end) -> TranscriptionTask:
    t = TranscriptionTask("clip.mp4")
    t.clip_start = start
    t.clip_end = end
    return t


def test_region_tag_reduced_to_base():
    assert _build_transcribe_kwargs(_task("en-US")).get("language") == "en"


def test_multivalue_picker_code_reduced_to_base():
    assert _build_transcribe_kwargs(_task("zh-Hans,zh-CN")).get("language") == "zh"
    assert _build_transcribe_kwargs(_task("pt,pt-BR,pt-PT")).get("language") == "pt"


def test_plain_code_passes_through():
    assert _build_transcribe_kwargs(_task("fa")).get("language") == "fa"


def test_picker_hebrew_code_reaches_whisper_as_he():
    # The Transcribe tab maps the "Hebrew" picker entry to "iw" (the UI's
    # yt-dlp-aligned table); faster-whisper only accepts "he", so the
    # kwargs builder must translate rather than silently auto-detect.
    assert _build_transcribe_kwargs(_task("iw")).get("language") == "he"


def test_language_omitted_when_unset_or_auto():
    # None / "Auto" / unknown all mean auto-detect: no language kwarg at all.
    assert "language" not in _build_transcribe_kwargs(_task(None))
    assert "language" not in _build_transcribe_kwargs(_task("Auto"))
    assert "language" not in _build_transcribe_kwargs(_task("klingon"))


# --- clip_timestamps (Transcribe-tab time-slice) --------------------------


def test_clip_timestamps_both_bounds():
    assert _clip_timestamps_arg(_clip_task(30, 90)) == "30.0,90.0"


def test_clip_timestamps_start_only_open_end():
    assert _clip_timestamps_arg(_clip_task(30, None)) == "30.0"
    assert _clip_timestamps_arg(_clip_task(30, 0)) == "30.0"


def test_clip_timestamps_end_only():
    assert _clip_timestamps_arg(_clip_task(0, 90)) == "0.0,90.0"


def test_clip_timestamps_none_when_unset():
    assert _clip_timestamps_arg(_clip_task(None, None)) is None
    assert _clip_timestamps_arg(_clip_task(0, 0)) is None


def test_clip_timestamps_end_le_start_is_open_ended():
    # A nonsensical end <= start degrades to "from start to end of file".
    assert _clip_timestamps_arg(_clip_task(90, 30)) == "90.0"


# --- options one language model needs (core.language_models ``decode``) ----

KOTOBA = {"chunk_length": 15, "condition_on_previous_text": False}


def _running(monkeypatch, slug: str) -> None:
    from core import model_manager as mm
    from core import transcriber as tr

    monkeypatch.setitem(tr.config, "transcribe_backend", "faster_whisper")
    monkeypatch.setitem(tr.config, "whisper_model", slug)
    monkeypatch.setitem(tr.config, "model", mm.catalog_resolve_entry({}, slug))


def test_kotoba_gets_the_options_of_its_model_card(monkeypatch):
    _running(monkeypatch, "kotoba-whisper-v2.0")
    kwargs = _build_transcribe_kwargs(_task("ja"))
    assert {k: kwargs.get(k) for k in KOTOBA} == KOTOBA
    # Auto-detect runs the same model.
    assert _build_transcribe_kwargs(_task(None))["chunk_length"] == 15


def test_other_models_keep_the_library_defaults(monkeypatch):
    from core import model_manager as mm

    for slug in mm.MODEL_REGISTRY:
        if slug == "kotoba-whisper-v2.0":
            continue
        _running(monkeypatch, slug)
        kwargs = _build_transcribe_kwargs(_task("ja"))
        assert not KOTOBA.keys() & kwargs.keys(), slug


def test_a_web_job_uses_the_options_of_its_own_model(monkeypatch):
    # The server's general model is Large v3; this thread's job runs on Kotoba, or the reverse.
    from core import transcriber as tr

    _running(monkeypatch, "large-v3")
    monkeypatch.setattr(tr._LM_RUNNER, "slot", tr._WhisperLanguageModel("kotoba-whisper-v2.0", ""), raising=False)
    kwargs = _build_transcribe_kwargs(_task("ja"))
    assert {k: kwargs.get(k) for k in KOTOBA} == KOTOBA
    _running(monkeypatch, "kotoba-whisper-v2.0")
    monkeypatch.setattr(tr._LM_RUNNER, "slot", tr._WhisperLanguageModel("primeline-large-v3-turbo-de", ""))
    assert not KOTOBA.keys() & _build_transcribe_kwargs(_task("de")).keys()


def test_model_options_never_replace_one_already_set(monkeypatch):
    from dataclasses import replace

    from core import language_models as lm
    from core import transcriber as tr

    _running(monkeypatch, "kotoba-whisper-v2.0")
    greedy = replace(lm.LANGUAGE_MODELS["ja"], decode=(("hotwords", "model"), ("language", "xx"), ("beam_size", 1)))
    monkeypatch.setitem(lm.LANGUAGE_MODELS, "ja", greedy)
    monkeypatch.setitem(tr.config, "hotwords", "mine")
    kwargs = _build_transcribe_kwargs(_task("ja"))
    assert (kwargs["hotwords"], kwargs["language"], kwargs["beam_size"]) == ("mine", "ja", 1)


def test_auto_runs_a_one_language_model_in_its_language(monkeypatch):
    # A model trained on one language no longer detects languages; a picked language still wins.
    from core import transcriber as tr

    _running(monkeypatch, "podlodka-large-v3-turbo-ru")
    assert _build_transcribe_kwargs(_task("Auto"))["language"] == "ru"
    assert _build_transcribe_kwargs(_task("en"))["language"] == "en"
    mixed = _task(None)
    mixed.languages = ("ru", "en")
    assert "language" not in _build_transcribe_kwargs(mixed)
    # The language preflight has nothing to find out then: it must not sample the file.
    kwargs = _build_transcribe_kwargs(_task(None))
    model = type("Model", (), {"detect_language": lambda *a, **k: (_ for _ in ()).throw(AssertionError("sampled"))})()
    assert tr._apply_language_prior(_task(None), model, "clip.wav", 60.0, {}, kwargs, None) is None
    assert kwargs["language"] == "ru"


def test_both_faster_whisper_decoders_accept_every_model_option():
    import inspect

    fw = __import__("pytest").importorskip("faster_whisper")
    from core import language_models as lm

    for cls in (fw.WhisperModel, fw.BatchedInferencePipeline):
        accepted = inspect.signature(cls.transcribe).parameters
        for row in lm.desktop_models():
            assert {key for key, _value in row.decode} <= set(accepted), row.model
