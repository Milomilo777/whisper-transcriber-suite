"""Language-specialised models (ADR 0015): the table, the suggestion and the switch back."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from core import language_models as lm
from core import model_manager as mm
from core.backends import nvidia_asr


def test_every_row_points_at_something_the_app_can_load():
    for code, row in lm.LANGUAGE_MODELS.items():
        assert row.language == code
        assert row.source.startswith(("https://huggingface.co/", "https://arxiv.org/abs/"))
        assert row.size_gb > 0 and row.licence and row.claim
        if row.engine == lm.ENGINE_WHISPER:
            entry = mm.MODEL_REGISTRY[row.model]
            assert entry["language"] == code
            assert entry["approx_size_gb"] == pytest.approx(row.size_gb)
        else:
            assert row.engine == lm.ENGINE_TRANSFORMERS
            assert "/" in row.model


def test_every_one_language_registry_model_has_a_row():
    tagged = {slug for slug, e in mm.MODEL_REGISTRY.items() if e.get("language")}
    assert tagged == {r.model for r in lm.desktop_models() if r.engine == lm.ENGINE_WHISPER}


def test_persian_row_runs_through_its_recipe():
    row = lm.LANGUAGE_MODELS["fa"]
    recipe = nvidia_asr.recipe_for(row.model)
    assert recipe is not None and recipe["kind"] == "rnnt" and recipe["writes"] == "fa"
    assert nvidia_asr.recipe_for(row.model.upper()) is recipe  # repo ids are case-insensitive


@pytest.mark.parametrize("language", ["", None, "auto", "en", "xx", "pt,pt-BR,pt-PT"])
def test_no_row_for_auto_or_other_languages(language):
    assert lm.for_language(language) is None


@pytest.mark.parametrize("code,row", [("zh-Hans,zh-CN", "zh"), ("zh-Hant,zh-TW", "zh"), ("FA", "fa"),
                                      ("de-AT", "de"), ("ja_JP", "ja")])
def test_picker_codes_find_their_row(code, row):
    assert lm.for_language(code) is lm.LANGUAGE_MODELS[row]


def test_every_row_language_is_in_the_picker():
    from app.domain.languages import SUBTITLE_LANGUAGES

    picker = {lm.normalize(c) for _n, c in SUBTITLE_LANGUAGES}
    assert set(lm.LANGUAGE_MODELS) <= picker


def _whisper_cfg(slug="large-v3"):
    return {"transcribe_backend": "faster_whisper", "whisper_model": slug,
            "model": mm.catalog_resolve_entry({}, slug), "model_path": ""}


def test_offer_when_the_language_has_a_model_not_in_use():
    assert lm.suggestion(_whisper_cfg(), "fa") == ("offer", lm.LANGUAGE_MODELS["fa"])
    assert lm.suggestion(_whisper_cfg(), "zh") == ("offer", lm.LANGUAGE_MODELS["zh"])
    assert lm.suggestion(_whisper_cfg(), "en") == ("offer", lm.KIRINKI_MODELS["en"])
    assert lm.suggestion(_whisper_cfg(), "eu") is None
    assert lm.suggestion(_whisper_cfg(), None) is None


def test_the_model_in_use_always_shows_its_way_back():
    # An unhappy user of the right language must find the way back to Whisper too.
    for row in lm.LANGUAGE_MODELS.values():
        cfg = lm.apply_language_model(_whisper_cfg(), row)
        for picked in (row.language, "en", None):
            assert ("leave", row) in lm.suggestions(cfg, picked)
        assert lm.suggestions(cfg, row.language) == [("leave", row)]


@pytest.mark.parametrize("language", ["en", None])
def test_leave_when_a_one_language_model_meets_another_language(language):
    cfg = lm.apply_language_model(_whisper_cfg(), lm.LANGUAGE_MODELS["fa"])
    assert lm.suggestion(cfg, language) == ("leave", lm.LANGUAGE_MODELS["fa"])


def test_another_languages_model_is_offered_directly():
    # Persian model active, Chinese picked: offer the Chinese model, not "switch back" first
    cfg = lm.apply_language_model(_whisper_cfg(), lm.LANGUAGE_MODELS["fa"])
    assert lm.suggestions(cfg, "zh") == [("offer", lm.LANGUAGE_MODELS["zh"]), ("leave", lm.LANGUAGE_MODELS["fa"])]


def test_a_dismissed_offer_stays_away_but_never_the_way_back():
    cfg = {**_whisper_cfg(), lm.DISMISSED_KEY: ["podlodka-large-v3-turbo-ru"]}
    row = lm.LANGUAGE_MODELS["ru"]
    assert lm.suggestions(cfg, "ru") == []
    lm.apply_language_model(cfg, row)
    assert lm.suggestions(cfg, "ru") == [("leave", row)]
    for damaged in ("podlodka-large-v3-turbo-ru", None, {"x": 1}, 3):
        assert lm.suggestions({**_whisper_cfg(), lm.DISMISSED_KEY: damaged}, "ru") == [("offer", row)]


@pytest.mark.parametrize("engine,whisper", [("faster_whisper", True), ("mlx_whisper", True), ("whisper_cpp", True),
                                            ("nvidia_asr", False), ("google_cloud_stt", False)])
def test_the_way_back_knows_whether_it_leads_to_whisper(engine, whisper):
    cfg = {"transcribe_backend": engine, "whisper_model": "large-v3", "nvidia_asr_model_id": "nvidia/parakeet-tdt-0.6b-v3"}
    assert lm.previous_is_whisper(cfg) is whisper  # asked before the switch
    lm.apply_language_model(cfg, lm.LANGUAGE_MODELS["ru"])
    assert lm.previous_is_whisper(cfg) is whisper  # and while the model is in use
    del cfg[lm.PREVIOUS_KEY]
    assert lm.previous_is_whisper(cfg) is True


def test_restore_brings_back_a_model_folder_the_user_picked():
    cfg = {**_whisper_cfg("large-v3"), "model_path": "D:/models/my-finetune"}
    before = copy.deepcopy(cfg)
    lm.apply_language_model(cfg, lm.LANGUAGE_MODELS["de"])
    assert cfg["model_path"] == ""
    lm.restore_previous(cfg)
    assert cfg == before


def test_restore_from_a_remembered_transformers_language_model_goes_to_whisper():
    cfg = {"transcribe_backend": "faster_whisper", "whisper_model": "belle-large-v3-turbo-zh",
           lm.PREVIOUS_KEY: {"transcribe_backend": "nvidia_asr",
                             "nvidia_asr_model_id": "mehdi-hf/nemotron-asr-streaming-farsi"}}
    lm.restore_previous(cfg)
    assert cfg["transcribe_backend"] == "faster_whisper"
    assert cfg["whisper_model"] == mm.DEFAULT_MODEL_SLUG
    assert "nvidia_asr_model_id" not in cfg and lm.active(cfg) is None


def test_restore_to_parakeet_keeps_the_users_engine():
    cfg = {"transcribe_backend": "nvidia_asr", "nvidia_asr_model_id": "nvidia/parakeet-tdt-0.6b-v3",
           "whisper_model": "large-v3"}
    lm.apply_language_model(cfg, lm.LANGUAGE_MODELS["fa"])
    lm.restore_previous(cfg)
    assert cfg["transcribe_backend"] == "nvidia_asr"
    assert cfg["nvidia_asr_model_id"] == "nvidia/parakeet-tdt-0.6b-v3"


def test_apply_and_restore_round_trip_for_a_whisper_row():
    cfg = _whisper_cfg("large-v3-turbo")
    before = copy.deepcopy(cfg)
    lm.apply_language_model(cfg, lm.LANGUAGE_MODELS["ja"])
    assert cfg["whisper_model"] == "kotoba-whisper-v2.0"
    assert cfg["model"]["hf_repo"] == "kotoba-tech/kotoba-whisper-v2.0-faster"
    assert lm.active(cfg) is lm.LANGUAGE_MODELS["ja"]
    lm.restore_previous(cfg)
    assert cfg == before


def test_apply_and_restore_round_trip_for_the_transformers_row():
    cfg = {**_whisper_cfg(), "nvidia_asr_model_id": "nvidia/parakeet-tdt-0.6b-v3"}
    before = copy.deepcopy(cfg)
    lm.apply_language_model(cfg, lm.LANGUAGE_MODELS["fa"])
    assert cfg["transcribe_backend"] == "nvidia_asr"
    assert cfg["nvidia_asr_model_id"] == "mehdi-hf/nemotron-asr-streaming-farsi"
    lm.restore_previous(cfg)
    assert cfg == before


def test_switching_between_rows_keeps_the_first_general_setup():
    cfg = _whisper_cfg("medium")
    lm.apply_language_model(cfg, lm.LANGUAGE_MODELS["fa"])
    lm.apply_language_model(cfg, lm.LANGUAGE_MODELS["zh"])
    assert lm.active(cfg) is lm.LANGUAGE_MODELS["zh"]
    lm.restore_previous(cfg)
    assert cfg["transcribe_backend"] == "faster_whisper" and cfg["whisper_model"] == "medium"
    assert "nvidia_asr_model_id" not in cfg  # never left pointing at the Persian model


def test_restore_without_memory_goes_to_whisper_default():
    cfg = {"transcribe_backend": "nvidia_asr", "nvidia_asr_model_id": "mehdi-hf/nemotron-asr-streaming-farsi"}
    lm.restore_previous(cfg)
    assert cfg["transcribe_backend"] == "faster_whisper"
    assert cfg["whisper_model"] == mm.DEFAULT_MODEL_SLUG
    assert lm.active(cfg) is None


def test_restore_never_returns_to_a_language_model():
    # memory written by hand (or by an older build) that names a language model
    cfg = {"transcribe_backend": "faster_whisper", "whisper_model": "large-v3",
           lm.PREVIOUS_KEY: {"transcribe_backend": "faster_whisper", "whisper_model": "belle-large-v3-turbo-zh"}}
    lm.restore_previous(cfg)
    assert cfg["whisper_model"] == mm.DEFAULT_MODEL_SLUG and lm.active(cfg) is None


@pytest.mark.parametrize("first,second", [("fa", "zh"), ("zh", "fa"), ("ja", "de")])
def test_switching_rows_leaves_no_key_of_the_first_row(first, second):
    cfg = {**_whisper_cfg("medium"), "nvidia_asr_model_id": "nvidia/parakeet-tdt-0.6b-v3"}
    before = copy.deepcopy(cfg)
    lm.apply_language_model(cfg, lm.LANGUAGE_MODELS[first])
    lm.apply_language_model(cfg, lm.LANGUAGE_MODELS[second])
    assert lm.active(cfg) is lm.LANGUAGE_MODELS[second]
    if lm.LANGUAGE_MODELS[second].engine == lm.ENGINE_WHISPER:
        assert cfg["nvidia_asr_model_id"] == "nvidia/parakeet-tdt-0.6b-v3"  # not the Persian model
    else:
        assert cfg["whisper_model"] == "medium"  # not the Chinese/Japanese one
    lm.restore_previous(cfg)
    assert cfg == before


def test_restore_keeps_a_model_folder_without_a_model_entry():
    cfg = {"transcribe_backend": "faster_whisper", "whisper_model": "large-v3", "model": None,
           "model_path": "D:/models/my-finetune"}
    lm.apply_language_model(cfg, lm.LANGUAGE_MODELS["th"])
    lm.restore_previous(cfg)
    assert cfg["model_path"] == "D:/models/my-finetune" and cfg["whisper_model"] == "large-v3"


def _shipped_pins(monkeypatch):
    from core import model_download as md

    monkeypatch.setattr(md, "MANIFEST_PATH", Path(md.__file__).with_name("model_manifest.json"))
    return md.load_manifest()


def test_candidates_are_pinned_for_the_evaluation_but_offered_nowhere(monkeypatch):
    from core import model_download as md

    offered = _shipped_pins(monkeypatch)
    pins = md.load_manifest(md.MANIFEST_PATH)
    assert [r.language for r in lm.CANDIDATES] == ["lt", "th"]
    for row in lm.CANDIDATES:
        assert pins[row.hf_repo].files.keys() == lm.CT2_RUNTIME_FILES
        assert pins[row.hf_repo].commit == row.revision and row.hf_repo not in offered
        assert mm.catalog_resolve_entry({}, row.model) is None
        assert lm.by_model(row.model) is None and lm.active(_whisper_cfg(row.model)) is None
        assert lm.for_language(row.language) != row
        with pytest.raises(ValueError):
            lm.apply_language_model(_whisper_cfg(), row)
    assert lm.suggestions({}, "th") == [("offer", lm.LANGUAGE_MODELS["th"]), ("offer", lm.TINY_MODELS["th"])]


def test_the_languages_added_with_published_evidence():
    added = {row.language for row in lm.LANGUAGE_MODELS.values() if row.hf_repo}
    assert added == set("ru hi tr ko bn ta te mr kn fi no da sk".split())


@pytest.mark.parametrize("row", [r for r in lm.LANGUAGE_MODELS.values() if r.hf_repo], ids=lambda r: r.language)
def test_a_pinned_row_downloads_only_its_pinned_files(row, monkeypatch, tmp_path):
    from core import hardware, model_download as md, translate_task

    pin = _shipped_pins(monkeypatch)[row.hf_repo]
    assert pin.commit == row.revision and pin.files.keys() == lm.CT2_RUNTIME_FILES and not pin.hosts
    assert row.size_gb == round(sum(f.size for f in pin.files.values()) / 1e9, 2)
    assert "measured by" in row.claim  # says whose numbers they are
    assert "accura" not in row.claim.lower() and "accura" not in row.name.lower()
    # The memory rules know its size, by slug and by folder name.
    folder = mm.MODEL_REGISTRY[row.model]["name"]
    assert hardware.estimate_model_ram_mb(row.model) == hardware.estimate_model_ram_mb(folder) \
        == hardware.estimate_model_ram_mb(row.base) is not None

    cfg = {**_whisper_cfg("small"), "model_path": str(tmp_path),
           "model_catalog": {row.model: {"name": "different", "hf_repo": "other/repo"}}}
    before = copy.deepcopy(cfg)
    tiny = [("offer", lm.TINY_MODELS[row.language])] if lm.tiny_suggested(row.language) else []  # second, never first
    if row.language == "ko":
        tiny = [("offer", lm.KIRINKI_MODELS["ko"])]
    assert lm.suggestions(cfg, row.language.upper()) == [("offer", row), *tiny]
    lm.apply_language_model(cfg, row)
    assert lm.by_model(row.model.upper()) == lm.active(cfg) == row
    assert cfg["model"] == {"name": folder, "hf_repo": row.hf_repo} and not cfg["model_path"]
    assert ("turbo" in translate_task.unsupported_reason(cfg)) == (row.base == "large-v3-turbo")
    assert lm.restore_previous(cfg) == before
    # No unpinned fallback even if the packaged manifest goes missing.
    monkeypatch.setattr(md, "load_manifest", lambda: {})
    with pytest.raises(mm.HuggingFaceDownloadError, match="manifest"):
        mm._download_via_huggingface(row.model, tmp_path, hf_repo=row.hf_repo)


@pytest.mark.parametrize("language,ram_gb,instead_of,engine,used", [
    ("ru", 0.0, "large-v3-turbo", "faster_whisper", True),
    ("ru", 16.0, "large-v3-turbo", "faster_whisper", True),
    ("ru", 4.0, "small", "faster_whisper", False),       # heavier than what this computer would get
    ("fi", 16.0, "large-v3", "faster_whisper", True),
    ("fi", 6.0, "large-v3-turbo", "faster_whisper", False),
    ("no", 16.0, "large-v3", "faster_whisper", True),
    ("no", 16.0, "large-v3", "mlx_whisper", False),      # the graphics chip would stand idle
    ("sk", 16.0, "large-v3", "faster_whisper", False),   # nothing published about its subtitle times
    ("te", 16.0, "large-v3", "faster_whisper", False),
])
def test_quick_start_uses_a_row_only_when_it_is_not_heavier(language, ram_gb, instead_of, engine, used):
    row = lm.quick_start_best(language, ram_gb, instead_of=instead_of, engine=engine)
    assert row == (lm.LANGUAGE_MODELS[language] if used else None)


def test_thai_choices_preserve_the_first_model_and_restore_guard():
    from core import language_model_feed as feed
    from tests.core.test_language_model_feed import raw_row

    old = lm.LANGUAGE_MODELS["th"]
    new = feed.parse_row(raw_row(language="th", model="typhoon-turbo-th", base="large-v3-turbo"))
    lm.set_online((new,), frozenset())
    cfg = _whisper_cfg("medium")
    before = copy.deepcopy(cfg)
    assert lm.suggestions(cfg, "th-TH") == [("offer", old), ("offer", new)]
    lm.apply_language_model(cfg, old)
    assert lm.suggestions(cfg, "th") == [("leave", old), ("offer", new)]
    lm.apply_language_model(cfg, new)
    assert lm.suggestions(cfg, "th") == [("offer", old), ("leave", new)]
    # Another language: the way back keeps one of the two lines the tab has.
    assert lm.suggestions(cfg, "zh") == [("offer", lm.LANGUAGE_MODELS["zh"]), ("leave", new)]
    assert lm.for_language("th") == old
    assert lm.suggestion(cfg, None) == ("leave", new)
    assert lm.restore_previous(cfg) == before
    for row in (old, new):
        cfg[lm.PREVIOUS_KEY] = _whisper_cfg(row.model)
        lm.restore_previous(cfg)
        assert cfg["whisper_model"] == mm.DEFAULT_MODEL_SLUG


@pytest.mark.parametrize("install, ready, old, offer", [
    (False, False, False, False), (False, True, True, False),
    (False, True, False, True), (True, False, False, True)])
def test_build_offer(monkeypatch, install, ready, old, offer):
    from core import optional_deps

    monkeypatch.setattr(optional_deps, "can_install", lambda: install)
    monkeypatch.setattr(nvidia_asr, "_deps_available", lambda: ready)
    monkeypatch.setattr(optional_deps, "outdated", lambda engine: old)
    row = lm.LANGUAGE_MODELS["fa"]
    assert (("offer", row) in lm.suggestions({}, "fa-IR")) == offer
    assert lm.suggestions({}, "zh")
    cfg = {}
    lm.apply_language_model(cfg, row)
    assert ("leave", row) in lm.suggestions(cfg, "fa")
