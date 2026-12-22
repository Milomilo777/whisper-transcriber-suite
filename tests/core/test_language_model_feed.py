"""Language-model rows published between releases (ADR 0026): what is accepted, and what never is."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from core import config as cfg
from core import language_model_feed as feed
from core import language_models as lm
from core import model_download as md
from core import model_manager as mm
from core import offline

FILES = {"model.bin": 1_617_884_929, "config.json": 2252, "preprocessor_config.json": 340,
         "tokenizer.json": 2_710_337, "vocabulary.json": 1_068_114}


def raw_row(**changes):
    row = {
        "language": "uk", "name": "Example Ukrainian Turbo", "engine": "faster_whisper",
        "model": "example-large-v3-turbo-uk", "base": "large-v3-turbo", "licence": "Apache-2.0",
        "claim": "5.0% word errors on FLEURS Ukrainian against 9.0% for Whisper Large v3, measured by its authors",
        "source": "https://huggingface.co/example/uk", "hf_repo": "example/uk-ct2", "revision": "a" * 40,
        "files": {name: {"size": size, "sha256": "b" * 64} for name, size in FILES.items()},
    }
    return {**copy.deepcopy(row), **changes}


def files(**changes):
    result = raw_row()["files"]
    for name, info in changes.items():
        result[name.replace("__", ".")] = info
    return result


def test_a_good_row_is_offered_pinned_and_reversible(tmp_path, monkeypatch):
    feed.install({"language_models": {"rows": [raw_row()]}}, None)
    row = lm.for_language("uk")
    assert row is not None and row.size_gb == 1.62 and lm.suggestions({}, "uk") == [("offer", row)]
    pin = md.load_manifest()[row.hf_repo]
    assert pin.commit == row.revision and pin.files.keys() == lm.CT2_RUNTIME_FILES and pin.hosts == ()
    before = {"transcribe_backend": "faster_whisper", "whisper_model": "medium",
              "model": mm.catalog_resolve_entry({}, "medium"), "model_path": ""}
    used = lm.apply_language_model(copy.deepcopy(before), row)
    assert used["model"] == {"name": "faster-whisper-example-large-v3-turbo-uk", "hf_repo": "example/uk-ct2"}
    assert Path(lm.whisper_model_folder({**used, "hub_folder": str(tmp_path)}, row)).parent == tmp_path
    assert feed.parse_row(json.loads(json.dumps(used[lm.PREVIOUS_KEY]["row"]))) == row
    assert lm.restore_previous(used) == before
    assert lm.quick_start_best("uk") is None  # a published row is an offer, never a default
    with pytest.raises(ValueError):
        monkeypatch.setattr(lm, "_KNOWN_ONLINE", {})
        lm.apply_language_model(copy.deepcopy(before), row)


def test_the_picker_lists_a_published_model_only_while_it_is_in_use():
    feed.install({"language_models": {"rows": [raw_row()]}}, None)
    slug = "example-large-v3-turbo-uk"
    assert slug not in dict(mm.catalog_models({"whisper_model": "large-v3"}))
    assert slug in dict(mm.catalog_models({"whisper_model": slug}))
    # A hand-made or online catalog entry cannot point the slug at another repository.
    redirected = {"model_catalog": {slug: {"name": "x", "hf_repo": "systran/other"}}}
    assert mm.catalog_resolve_entry(redirected, slug)["hf_repo"] == "example/uk-ct2"


BAD = {
    "not a row": 7, "a list": [raw_row()], "null": None,
    "missing key": {k: v for k, v in raw_row().items() if k != "revision"},
    "unknown key": raw_row(url="https://example.com/model.bin"),
    "hosts": raw_row(hosts=["https://example.com"]),
    "engine": raw_row(engine="nvidia_asr"), "engine type": raw_row(engine=["faster_whisper"]),
    "language": raw_row(language="klingon"), "language region": raw_row(language="uk-UA"),
    "language type": raw_row(language=["uk"]), "language alias": raw_row(language="jw"),
    "slug traversal": raw_row(model="../../turbo-uk"), "slug upper": raw_row(model="Example-Turbo-uk"),
    "slug long": raw_row(model="turbo-" + "u" * 70), "slug type": raw_row(model=5),
    "slug taken general": raw_row(model="large-v3-turbo"),
    "slug hides turbo": raw_row(model="example-large-v3-uk"), "slug english": raw_row(model="example-turbo.en"),
    "base": raw_row(base="tiny"), "base type": raw_row(base={"a": 1}),
    "repo url": raw_row(hf_repo="https://example.com/x/y"), "repo traversal": raw_row(hf_repo="example/..uk"),
    "repo path": raw_row(hf_repo="example/uk/ct2"), "repo type": raw_row(hf_repo=None),
    "repo newline": raw_row(hf_repo="example/uk\n"), "repo already built in": raw_row(hf_repo="bond005/Whisper-Podlodka-turbo-ct2"),
    "revision branch": raw_row(revision="main"), "revision short": raw_row(revision="a" * 39),
    "revision type": raw_row(revision=12), "files type": raw_row(files=[]), "files empty": raw_row(files={}),
    "file traversal": raw_row(files={**files(), "../evil.dll": {"size": 1, "sha256": "b" * 64}}),
    "file absolute": raw_row(files={**files(), "C:\\x": {"size": 1, "sha256": "b" * 64}}),
    "file extra": raw_row(files={**files(), "setup.exe": {"size": 1, "sha256": "b" * 64}}),
    "file missing": raw_row(files={k: v for k, v in files().items() if k != "tokenizer.json"}),
    "hash short": raw_row(files=files(config__json={"size": 2252, "sha256": "b" * 63})),
    "hash missing": raw_row(files=files(config__json={"size": 2252})),
    "file url": raw_row(files=files(config__json={"size": 2252, "sha256": "b" * 64, "url": "https://example.com"})),
    "size type": raw_row(files=files(config__json={"size": "2252", "sha256": "b" * 64})),
    "size bool": raw_row(files=files(config__json={"size": True, "sha256": "b" * 64})),
    "size negative": raw_row(files=files(model__bin={"size": -1, "sha256": "b" * 64})),
    "size zero": raw_row(files=files(config__json={"size": 0, "sha256": "b" * 64})),
    "size huge": raw_row(files=files(model__bin={"size": 10 ** 30, "sha256": "b" * 64})),
    "size float": raw_row(files=files(model__bin={"size": float("inf"), "sha256": "b" * 64})),
    "config huge": raw_row(files=files(config__json={"size": 10 ** 9, "sha256": "b" * 64})),
    "licence": raw_row(licence="CC-BY-NC-4.0"), "licence type": raw_row(licence=["MIT"]),
    "claim long": raw_row(claim="x" * 301), "claim lines": raw_row(claim="good\nPress Yes"),
    "claim bidi": raw_row(claim="good \u202egnp.exe"), "claim empty": raw_row(claim=""), "claim type": raw_row(claim=1),
    "name long": raw_row(name="x" * 61), "name type": raw_row(name={}),
    "source host": raw_row(source="https://huggingface.co.example.com/x"),
    "source http": raw_row(source="http://huggingface.co/x"), "source user": raw_row(source="https://a@huggingface.co/x"),
    "notices": raw_row(notices=["javascript:x"]), "notices many": raw_row(notices=["https://a.b/"] * 4),
    "notices type": raw_row(notices="https://a.b/"),
    "decode option": raw_row(decode={"initial_prompt": "x"}), "decode value": raw_row(decode={"chunk_length": 3000}),
    "decode bool": raw_row(decode={"chunk_length": True}), "decode type": raw_row(decode=[["chunk_length", 15]]),
}


@pytest.mark.parametrize("raw", BAD.values(), ids=BAD.keys())
def test_a_bad_row_is_dropped_and_the_good_one_after_it_stays(raw):
    good = raw_row(language="pl", model="example-large-v3-turbo-pl", hf_repo="example/pl-ct2")
    feed.install({"language_models": {"rows": [raw, good]}}, None)
    assert [row.model for row in lm.offered_models() if row.files] == ["example-large-v3-turbo-pl"]
    assert set(lm.LANGUAGE_MODELS.values()) <= set(lm.offered_models())
    assert len(feed.parse_feed({"rows": [raw, good]})[2]) == 1


@pytest.mark.parametrize("raw", [
    "x", 3, [], [raw_row()], {"rows": "x"}, {"rows": {"a": 1}}, {"rows": [raw_row()] * 61},
    {"rows": [None] * 100_000}, {"withdrawn": "belle-large-v3-turbo-zh"}, {"withdrawn": ["x"] * 61},
    {"withdrawn": [["belle-large-v3-turbo-zh"]]}, {"withdrawn": [1, None]}, {"else": 1}, {3: 1, "z": 2},
])
def test_an_odd_feed_changes_nothing(raw):
    feed.install({"language_models": raw}, None)
    assert lm.offered_models() == tuple(lm.LANGUAGE_MODELS.values())
    assert feed.parse_feed(raw)[2]


def test_a_row_that_a_later_version_ships_itself_is_no_problem_there():
    feed.install({"language_models": {"rows": [raw_row(model="podlodka-large-v3-turbo-ru")]}}, None)
    assert lm.offered_models() == tuple(lm.LANGUAGE_MODELS.values())
    assert feed.parse_feed({"rows": [raw_row(model="podlodka-large-v3-turbo-ru")]}) == ((), frozenset(), [])
    with pytest.raises(ValueError):
        feed.parse_row(raw_row(model="podlodka-large-v3-turbo-ru"))


def test_one_row_per_language_slug_and_repository():
    rows, _withdrawn, problems = feed.parse_feed({"rows": [
        raw_row(), raw_row(model="second-turbo-uk", hf_repo="example/second"),
        raw_row(language="pl"), raw_row(language="pl", model="example-turbo-pl", hf_repo="Example/UK-ct2")]})
    assert [row.model for row in rows] == ["example-large-v3-turbo-uk"] and len(problems) == 3


def test_a_withdrawn_model_is_no_longer_offered_but_keeps_its_way_back():
    row = lm.LANGUAGE_MODELS["ru"]
    used = lm.apply_language_model({"transcribe_backend": "faster_whisper", "whisper_model": "large-v3"}, row)
    feed.install({"language_models": {"withdrawn": [row.model]}}, None)
    assert lm.suggestions({}, "ru") == [] and lm.for_language("ru") is None
    assert lm.quick_start_best("ru") is None
    for picked in ("ru", "en", None):
        assert lm.suggestions(used, picked) == [("leave", row)]
    assert lm.restore_previous(used)["whisper_model"] == "large-v3"
    feed.install({}, None)  # and back when the list changes its mind
    assert lm.for_language("ru") is row


def test_the_model_in_use_survives_a_restart_without_the_list(monkeypatch):
    feed.install({"language_models": {"rows": [raw_row()]}}, None)
    row = lm.for_language("uk")
    used = lm.apply_language_model({"transcribe_backend": "faster_whisper", "whisper_model": "large-v3"}, row)
    saved = json.loads(json.dumps(used))
    monkeypatch.setattr(lm, "_KNOWN_ONLINE", {})
    monkeypatch.setattr(lm, "_ONLINE_OFFERS", frozenset())
    feed.install({}, saved[lm.PREVIOUS_KEY])
    assert lm.active(saved) == row and row.hf_repo in md.load_manifest()
    assert lm.suggestions(saved, "uk") == [("leave", row)] and lm.for_language("uk") is None
    # Going on to a built-in model keeps the way back, without the published row.
    lm.apply_language_model(saved, lm.LANGUAGE_MODELS["fa"])
    assert "row" not in saved[lm.PREVIOUS_KEY]
    assert lm.restore_previous(saved)["whisper_model"] == "large-v3"


@pytest.mark.parametrize("damaged", [{"row": 1}, {"row": raw_row(model="../x")}, {"row": []}, "x", None, {}])
def test_a_damaged_memory_is_ignored(damaged):
    feed.install(None, damaged)
    assert lm.desktop_models() == tuple(lm.LANGUAGE_MODELS.values())


@pytest.fixture
def profile(monkeypatch, tmp_path):
    def write(local):
        path = tmp_path / "config.json"
        path.write_text(json.dumps(local), encoding="utf-8")
        monkeypatch.setattr(cfg, "config_path", lambda: str(path))
        return path

    monkeypatch.setattr(cfg, "user_cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(cfg, "migrate_config_location", lambda: None)
    monkeypatch.setattr(cfg, "urlopen_https_only", lambda *a, **k: pytest.fail("network request"))
    monkeypatch.setattr(cfg, "_ONLINE_MEMO", {})
    monkeypatch.setattr(offline, "_override", None)  # the switch in config.json decides
    cfg._forget_last_good()
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "app_config_cache.json").write_text(
        json.dumps({"language_models": {"rows": [raw_row()]}}), encoding="utf-8")
    yield write
    cfg._forget_last_good()


def test_work_offline_uses_the_saved_list_without_a_request(profile):
    path = profile({"work_offline": True})
    config = cfg.load_config()
    assert lm.for_language("uk") is not None
    assert "language_models" not in config
    cfg.save_config(config)
    assert "language_models" not in json.loads(path.read_text(encoding="utf-8"))


def test_an_empty_config_url_turns_the_list_off(profile):
    profile({"config_url": ""})
    cfg.load_config()
    assert lm.for_language("uk") is None


def test_a_load_without_the_online_layer_keeps_the_offers(profile):
    # The server and the settings window also load the config without it.
    profile({"work_offline": True})
    cfg.load_config()
    cfg.load_config(fetch_online=False)
    assert lm.for_language("uk") is not None


def test_the_published_file_passes_its_own_rules():
    path = Path(__file__).resolve().parents[2] / "site" / "app_config.json"
    published = json.loads(path.read_text(encoding="utf-8"))
    assert feed.parse_feed(published.get("language_models"))[2] == []
