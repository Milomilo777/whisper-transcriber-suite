"""The Transcribe tab's "a model trained for <language>" line and its button (ADR 0015).

Hermetic: bare App objects with stand-in widgets, no Tk root.
"""
from __future__ import annotations

import sys
import types

import pytest

from core import language_models as lm


@pytest.fixture
def App():
    if "faster_whisper" not in sys.modules:
        fw = types.ModuleType("faster_whisper")
        fw.WhisperModel = object  # type: ignore[attr-defined]
        sys.modules["faster_whisper"] = fw
    from app.app import App as _App
    return _App


class _Var:
    def __init__(self, value: str = "") -> None:
        self._value = value

    def get(self) -> str:
        return self._value

    def set(self, value: str) -> None:
        self._value = value


class _Row:
    def __init__(self) -> None:
        self.shown = False

    def winfo_manager(self) -> str:
        return "pack" if self.shown else ""

    def pack(self, **_kw) -> None:
        self.shown = True

    def pack_forget(self) -> None:
        self.shown = False


class _Button:
    def __init__(self) -> None:
        self.text = ""

    def configure(self, **kw) -> None:
        self.text = kw.get("text", self.text)


class _Service:
    def __init__(self) -> None:
        self.stops = 0

    def stop_all(self) -> None:
        self.stops += 1

    def active_workers(self):
        return []


def _bare_app(App, language: str = "Auto", **cfg):
    a = App.__new__(App)
    a.app_config = {"transcribe_backend": "faster_whisper", "whisper_model": "large-v3", **cfg}
    a.logs = []
    a.log = a.logs.append
    a.transcribe_lang_var = _Var(language)
    a.language_model_row = _Row()
    a.language_model_hint_var = _Var("")
    a.language_model_button = _Button()
    a.language_model_anchor = object()
    a.transcription_service = _Service()
    a.refreshed = []
    a._refresh_engine_selector = lambda: a.refreshed.append("engine")
    a._refresh_model_selector = lambda: a.refreshed.append("model")
    return a


def test_hidden_for_auto_and_languages_without_a_model(App):
    for language in ("Auto", "Basque", "Welsh"):
        a = _bare_app(App, language)
        a._refresh_language_model_hint()
        assert a.language_model_row.shown is False, language


def test_offers_the_persian_model(App):
    a = _bare_app(App, "Persian")
    a._refresh_language_model_hint()
    assert a.language_model_row.shown is True
    assert "Nemotron ASR Persian" in a.language_model_hint_var.get()
    assert "2.5 GB" in a.language_model_hint_var.get()
    assert a.language_model_button.text == "Use it"


def test_no_offer_while_the_paired_computer_transcribes(App):
    """Its row follows one that is hidden then, and the local model is not the one in use."""
    a = _bare_app(App, "Persian")
    a._refresh_language_model_hint()
    a._lan_selected = True
    a._refresh_language_model_hint()
    assert a.language_model_row.shown is False
    a._lan_selected = False
    a._refresh_language_model_hint()
    assert a.language_model_row.shown is True


def test_use_it_switches_after_a_yes(App, monkeypatch):
    import app.app as app_mod

    asked = []
    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda title, text, **k: asked.append(text) or True)
    saved = []
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: saved.append(dict(cfg)))
    a = _bare_app(App, "Persian")
    a._refresh_language_model_hint()
    a._on_language_model_button()
    assert "no word-level timestamps" in asked[0] and "about 2.5 GB" in asked[0]
    assert a.app_config["transcribe_backend"] == "nvidia_asr"
    assert a.app_config["nvidia_asr_model_id"] == "mehdi-hf/nemotron-asr-streaming-farsi"
    assert saved and a.transcription_service.stops == 1
    assert a.refreshed == ["engine", "model"]
    assert a.language_model_row.shown is True  # the model is in use: the line is the way back
    assert a.language_model_button.text == "Back to Whisper"


def test_no_switch_on_no(App, monkeypatch):
    import app.app as app_mod

    asked = []
    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda *a, **k: asked.append(a) and False)
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: pytest.fail("saved after a No"))
    a = _bare_app(App, "Chinese (Simplified)")  # the picker's code is "zh-Hans,zh-CN"
    a._refresh_language_model_hint()
    assert a.language_model_row.shown is True
    assert "Belle" in a.language_model_hint_var.get() and "Chinese" in a.language_model_hint_var.get()
    a._on_language_model_button()
    assert len(asked) == 1
    assert a.app_config["whisper_model"] == "large-v3"
    assert a.transcription_service.stops == 0


def test_switch_back_when_the_language_changes(App, monkeypatch):
    import app.app as app_mod

    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda *a, **k: pytest.fail("Switch back needs no question"))
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: None)
    a = _bare_app(App, "English")
    lm.apply_language_model(a.app_config, lm.LANGUAGE_MODELS["fa"])
    a._refresh_language_model_hint()
    assert a.language_model_row.shown is True
    assert "writes Persian only" in a.language_model_hint_var.get()
    assert a.language_model_button.text == "Back to Whisper"
    a._on_language_model_button()
    assert a.app_config["transcribe_backend"] == "faster_whisper"
    assert lm.active(a.app_config) is None


def test_every_language_model_dialog_says_it_writes_one_language(App, monkeypatch):
    import app.app as app_mod

    asked = []
    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda title, text, **k: asked.append(text) and False)
    a = _bare_app(App, "Japanese")
    a._refresh_language_model_hint()
    a._on_language_model_button()
    assert "writes Japanese only" in asked[0]
    assert "no word-level timestamps" not in asked[0]  # a Whisper model keeps them


@pytest.mark.parametrize("language,model", [("Persian", None), ("English", "fa")])
def test_running_job_refusal_changes_nothing(App, monkeypatch, language, model):
    import app.app as app_mod

    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda *a, **k: True)
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: pytest.fail("saved although the switch was refused"))
    a = _bare_app(App, language)
    if model:
        lm.apply_language_model(a.app_config, lm.LANGUAGE_MODELS[model])
    before = dict(a.app_config)
    a._confirm_backend_switch = lambda **k: False
    a._refresh_language_model_hint()
    a._on_language_model_button()
    assert a.app_config == before and a.transcription_service.stops == 0


def test_click_uses_the_config_as_it_is_now(App, monkeypatch):
    # the line was drawn for Persian, then Advanced settings switched to the Persian model already
    import app.app as app_mod

    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda *a, **k: pytest.fail("nothing left to ask"))
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: pytest.fail("a stale click changed the setup"))
    a = _bare_app(App, "Persian")
    a._refresh_language_model_hint()
    lm.apply_language_model(a.app_config, lm.LANGUAGE_MODELS["fa"])
    a._on_language_model_button()
    assert lm.active(a.app_config) is lm.LANGUAGE_MODELS["fa"]
    assert a.language_model_button.text == "Back to Whisper"


@pytest.mark.parametrize("language,code", [("Russian", "ru"), ("Danish", "da"), ("Telugu", "te"), ("Norwegian", "no")])
def test_offer_needs_yes_leaves_the_evidence_out_and_gives_one_click_back(App, monkeypatch, language, code):
    import app.app as app_mod
    from core import model_manager as mm

    row = lm.LANGUAGE_MODELS[code]
    monkeypatch.setattr(mm, "ensure_model", lambda *a, **k: pytest.fail("offer started a download"))
    questions = []
    answers = iter((False, True))

    def answer(title, text, **kw):
        questions.append(text)
        return next(answers)

    monkeypatch.setattr(app_mod.messagebox, "askyesno", answer)
    saved = []
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: saved.append(dict(cfg)))
    a = _bare_app(App, language, whisper_model="medium")
    a._refresh_language_model_hint()
    assert a.language_model_row.shown and a.language_model_button.text == "Use it"
    assert a.language_model_hint_var.get() == (
        f"A better model for {language} is available: {row.name} (about {row.size_gb:.1f} GB).")
    a._on_language_model_button()
    assert not saved and not a.transcription_service.stops and a.app_config["whisper_model"] == "medium"
    for expected in (f"Use {row.name} for {language}?", f"about {row.size_gb:.1f} GB", "on first use",
                     f"writes {language} only", "Back to Whisper"):
        assert expected in questions[0]
    for expert in ("http", "huggingface", row.claim, row.licence, "outside this app"):
        assert expert not in questions[0]
    a._on_language_model_button()
    assert saved[-1]["whisper_model"] == row.model
    assert a.language_model_row.shown and a.language_model_button.text == "Back to Whisper"
    a._on_language_model_button()
    assert saved[-1]["whisper_model"] == "medium" and len(questions) == 2
    assert a.transcription_service.stops == 2
    a.transcribe_lang_var.set("Auto")
    a._refresh_language_model_hint()
    assert not a.language_model_row.shown


def test_the_question_names_terms_of_its_own(App, monkeypatch):
    import dataclasses

    import app.app as app_mod

    row = dataclasses.replace(lm.LANGUAGE_MODELS["ru"], notices=("https://example.org/terms",))
    monkeypatch.setitem(lm.LANGUAGE_MODELS, "ru", row)
    questions = []
    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda title, text, **k: questions.append(text) and False)
    a = _bare_app(App, "Russian")
    a._refresh_language_model_hint()
    a._on_language_model_button()
    assert f"{row.licence}\nhttps://example.org/terms" in questions[0]


def test_the_question_is_a_question_in_every_language(App, monkeypatch):
    """Only the first paragraph of the translated message is used: each must be the whole question."""
    import app.app as app_mod
    from app import i18n

    questions = []
    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda title, text, **k: questions.append(text) and False)
    try:
        for code in i18n.LANGUAGES_BY_CODE:
            i18n.set_language(code)
            a = _bare_app(App, "Russian")
            a._selected_transcribe_language = lambda: "ru"
            a._refresh_language_model_hint()
            a._on_language_model_button()
            first, size = i18n.plain(questions.pop()).split("\n\n")[:2]
            assert "Podlodka Whisper Turbo Russian" in first and any(m in first for m in "?\u061f\uff1f;"), code
            assert "\n" not in first and "huggingface" not in size and "{" not in size, code
    finally:
        i18n.set_language("en")


def test_the_way_back_names_the_engine_it_returns_to(App, monkeypatch):
    import app.app as app_mod

    questions = []
    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda title, text, **k: questions.append(text) or True)
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: None)
    a = _bare_app(App, "Russian", transcribe_backend="nvidia_asr", nvidia_asr_model_id="nvidia/parakeet-tdt-0.6b-v3")
    a._refresh_language_model_hint()
    a._on_language_model_button()
    assert a.language_model_button.text == "Switch back" and "pick Switch back" in questions[0]
    a._on_language_model_button()
    assert a.app_config["transcribe_backend"] == "nvidia_asr"


def _finished(language="ru", probability=0.97, **extra):
    return types.SimpleNamespace(detected_language=language, language_probability=probability, **extra)


def test_a_finished_file_offers_the_model_of_its_language(App):
    a = _bare_app(App, "Auto")
    a._refresh_language_model_hint()
    assert not a.language_model_row.shown
    for unsure in (_finished(probability=0.3), _finished(""), _finished(probability=None), _finished(no_speech=True),
                   _finished(languages=("ru", "en")), _finished("en"), _finished("fr")):
        a.note_finished_language(unsure)
        assert not a.language_model_row.shown
    a.note_finished_language(_finished())
    assert a.language_model_row.shown and "Russian" in a.language_model_hint_var.get()
    # A picked language decides over the last file; Auto shows the offer again.
    a.transcribe_lang_var.set("English")
    a._refresh_language_model_hint()
    assert a.language_model_row.shown and "Kirinki · Feanor Labs" in a.language_model_hint_var.get()
    a.transcribe_lang_var.set("Auto")
    a._refresh_language_model_hint()
    assert a.language_model_row.shown
    a.note_finished_language(_finished("en"))
    assert not a.language_model_row.shown


def test_the_offer_after_a_finished_file_can_be_used(App, monkeypatch):
    import app.app as app_mod

    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda *a, **k: True)
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: None)
    a = _bare_app(App, "Auto")
    a.note_finished_language(_finished())
    a._on_language_model_button()
    assert lm.active(a.app_config) is lm.LANGUAGE_MODELS["ru"]
    a._on_language_model_button()
    assert lm.active(a.app_config) is None and a.app_config["whisper_model"] == "large-v3"


def test_dismiss_stands_beside_its_offer_from_right_to_left(App, monkeypatch):
    from app import rtl_layout

    class Button(_Row):
        master = object()

        def pack(self, **kw) -> None:
            self.shown, self.kw = True, kw

    monkeypatch.setattr(rtl_layout, "mirrored", lambda master: master is Button.master)
    a = _bare_app(App, "Russian")
    a.language_model_dismiss_buttons = [button := Button()]
    a._refresh_language_model_hint()
    assert button.kw == {"side": "right", "padx": (0, 6)}


def test_dismiss_is_remembered_and_never_hides_the_way_back(App, monkeypatch):
    import app.app as app_mod

    saved = []
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: saved.append(dict(cfg)))
    a = _bare_app(App, "Russian")
    a.language_model_dismiss_buttons = [_Row()]
    a._refresh_language_model_hint()
    assert a.language_model_dismiss_buttons[0].shown
    a._dismiss_language_model()
    assert saved[-1][lm.DISMISSED_KEY] == ["podlodka-large-v3-turbo-ru"] and not a.language_model_row.shown
    a.note_finished_language(_finished())
    assert not a.language_model_row.shown
    a.transcribe_lang_var.set("Finnish")  # another language still has its offer
    a._refresh_language_model_hint()
    assert a.language_model_row.shown
    lm.apply_language_model(a.app_config, lm.LANGUAGE_MODELS["fi"])
    a._refresh_language_model_hint()
    assert a.language_model_row.shown and not a.language_model_dismiss_buttons[0].shown
    a._dismiss_language_model()  # nothing to dismiss
    assert len(saved) == 1


def test_stale_second_button_cannot_switch_or_revert_a_different_choice(App, monkeypatch):
    import app.app as app_mod
    from core.language_model_feed import parse_row
    from tests.core.test_language_model_feed import raw_row

    row = parse_row(raw_row(language="th"))
    lm.set_online((row,), frozenset())
    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda *a, **k: pytest.fail("stale question"))
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: pytest.fail("stale switch"))
    a = _bare_app(App, "Thai")
    a.language_model_alternative = (_Row(), _Var(), _Button())
    a._refresh_language_model_hint()
    assert a.language_model_alternative[2].text == "Use it"
    a.app_config["whisper_model"] = row.model
    a._on_language_model_button(1)
    assert a.app_config["whisper_model"] == row.model
    assert a.language_model_alternative[2].text == "Back to Whisper"
    a.transcribe_lang_var.set("English")
    a._on_language_model_button(1)
    assert not a.language_model_alternative[0].shown


@pytest.mark.parametrize("leaving", [False, True])
def test_unsaved_language_switch_keeps_the_setup_and_worker(App, monkeypatch, leaving):
    import app.app as app_mod

    row = lm.LANGUAGE_MODELS["da"]
    a = _bare_app(App, "Danish", whisper_model="medium")
    if leaving:
        lm.apply_language_model(a.app_config, row)
    original = dict(a.app_config)

    def fail_save(cfg):
        assert a.app_config == original
        assert cfg["whisper_model"] != original["whisper_model"]
        raise OSError("settings busy")

    errors = []
    monkeypatch.setattr(app_mod, "save_config", fail_save)
    monkeypatch.setattr(app_mod, "show_error", lambda parent, title, message: errors.append(message))
    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda *a, **k: True)
    a._refresh_language_model_hint()
    a._on_language_model_button()
    assert a.app_config == original and a.transcription_service.stops == 0
    assert errors == ["settings busy"] and not a.refreshed


@pytest.mark.parametrize(("model_there", "engine_there", "size"), [
    (False, True, "about 2.5 GB"), (False, False, "about 3.7 GB"), (True, True, None)])
def test_the_model_in_use_says_what_it_still_downloads(App, monkeypatch, model_there, engine_there, size):
    monkeypatch.setattr("core.language_model_fetch.transformer_snapshot",
                        lambda _repo, _root: "folder" if model_there else None)
    monkeypatch.setattr("core.backends.nvidia_asr._deps_available", lambda: engine_there)
    a = _bare_app(App, "Persian")
    lm.apply_language_model(a.app_config, lm.LANGUAGE_MODELS["fa"])
    a._refresh_language_model_hint()
    text = a.language_model_hint_var.get()
    assert "writes Persian only" in text
    assert (f"Needs a one-time download ({size})." in text) if size else "download" not in text


def test_the_language_after_a_launch_fits_the_saved_engine():
    from app.domain.languages import SUBTITLE_LANGUAGES

    assert lm.startup_language({}) == lm.startup_language({"transcribe_backend": "faster_whisper"}) == "Auto"
    assert lm.startup_language({"transcribe_backend": "nvidia_asr"}) == "Auto"
    names = dict(SUBTITLE_LANGUAGES)
    assert names[lm.startup_language({"transcribe_backend": "tinyasr"})] == "fa"
    for code in lm.TINY_LANGUAGES:
        name = lm.startup_language({"transcribe_backend": "tinyasr", "tinyasr_language": code})
        assert lm.tiny_language(names[name]) == code
    assert names[lm.startup_language({"transcribe_backend": "tinyasr", "tinyasr_language": "xx"})] == "fa"


def test_offer_tinyasr_after_explicit_persian(App, monkeypatch):
    import app.app as app_mod
    from app.dialogs import advanced

    saved, pending = [], []
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: saved.append(dict(cfg)))
    monkeypatch.setattr(advanced, "tinyasr_files", lambda app, language, callback: pending.append(callback))
    a = _bare_app(App, "Persian")
    row, hint, button = _Row(), _Var(), _Button()
    a.language_model_alternative = row, hint, button
    a._refresh_language_model_hint()
    assert row.shown and "TinyASR" in hint.get() and "GPL-3.0-or-later" in hint.get()
    assert "Dmytro Karaush" in hint.get() and lm.TINY_MODELS["fa"].source in hint.get()
    assert "39 MB" in hint.get() and button.text == "Use it"
    assert "Nemotron" in a.language_model_hint_var.get()
    a._on_language_model_button(1)
    assert not saved
    a.transcribe_lang_var.set("English")
    a._refresh_language_model_hint()
    pending.pop()()
    assert not saved and not row.shown
    a.transcribe_lang_var.set("Persian")
    a._refresh_language_model_hint()
    a._on_language_model_button(1)
    pending.pop()()
    assert saved[-1]["transcribe_backend"] == "tinyasr"
    assert "nvidia_asr_model_id" not in saved[-1]
    assert lm.active(a.app_config) is lm.TINY_MODELS["fa"]
    assert button.text == "Back to Whisper"
    a._on_language_model_button(1)
    assert saved[-1]["transcribe_backend"] == "faster_whisper"
    assert saved[-1]["whisper_model"] == "large-v3"


def _tiny_offers(a) -> list[str]:
    a._refresh_language_model_hint()
    return [row.language for kind, row in a._language_model_actions if kind == "offer" and row.engine == "tinyasr"]


def test_tinyasr_requires_an_explicit_language(App):
    a = _bare_app(App, "Auto")
    a._finished_language = "fa"
    assert _tiny_offers(a) == []
    for choice, offered in (("Arabic", ["ar"]), ("Basque", []), ("Chinese (Traditional)", []),
                            ("Afrikaans", ["af"]), ("Persian", ["fa"])):
        a.transcribe_lang_var.set(choice)
        assert _tiny_offers(a) == offered, choice


def test_tinyasr_is_suggested_only_where_it_makes_no_more_mistakes(App, monkeypatch):
    a = _bare_app(App, "Greek")
    for errors, whisper, offered in ((9.9, 10.0, ["el"]), (10.0, 10.0, ["el"]), (10.1, 10.0, []), (10.0, None, ["el"])):
        monkeypatch.setitem(lm.TINY_LANGUAGES, "el", lm.TinyLanguage("el", errors, whisper))
        assert _tiny_offers(a) == offered


def test_tinyasr_in_use_offers_its_other_languages(App, monkeypatch):
    import app.app as app_mod
    from app.dialogs import advanced

    pending = []
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: None)
    monkeypatch.setattr(advanced, "tinyasr_files", lambda app, language, callback: pending.append((language, callback)))
    a = _bare_app(App, "Hindi")
    lm.apply_language_model(a.app_config, lm.TINY_MODELS["fa"])
    a._refresh_language_model_hint()
    assert a._language_model_actions == [("offer", lm.TINY_MODELS["hi"]), ("leave", lm.TINY_MODELS["fa"])]
    a._on_language_model_button(0)
    language, ready = pending.pop()
    assert language == "hi"
    ready()
    assert a.app_config["tinyasr_language"] == "hi"
    assert lm.active(a.app_config) is lm.TINY_MODELS["hi"]
    assert a._language_model_actions == [("offer", lm.LANGUAGE_MODELS["hi"]), ("leave", lm.TINY_MODELS["hi"])]
    lm.restore_previous(a.app_config)
    assert a.app_config["transcribe_backend"] == "faster_whisper"


def test_tinyasr_in_use_offers_no_language_where_it_is_weaker_or_was_dismissed():
    cfg = lm.apply_language_model({"transcribe_backend": "faster_whisper"}, lm.TINY_MODELS["fa"])
    assert not lm.tiny_suggested("de") and lm.tiny_suggested("hi")
    leave = ("leave", lm.TINY_MODELS["fa"])
    assert lm.suggestions(cfg, "de") == [("offer", lm.LANGUAGE_MODELS["de"]), leave]
    cfg[lm.DISMISSED_KEY] = [lm.TINY_MODELS["hi"].model]
    assert lm.suggestions(cfg, "hi") == [("offer", lm.LANGUAGE_MODELS["hi"]), leave]


def test_tinyasr_names_the_picked_language_once_its_model_is_here(App, monkeypatch, tmp_path):
    from core.backends import tinyasr

    monkeypatch.setattr(tinyasr, "folder", lambda: tmp_path)
    a = _bare_app(App, "Persian")
    lm.apply_language_model(a.app_config, lm.TINY_MODELS["de"])
    assert _tiny_offers(a) == ["fa"]
    (tmp_path / "fa.tzf.gz").write_bytes(b"")
    assert _tiny_offers(a) == []
    assert ("leave", lm.TINY_MODELS["fa"]) in a._language_model_actions
    assert ("leave", lm.TINY_MODELS["de"]) not in a._language_model_actions


@pytest.mark.parametrize(("engine", "picked", "changed", "expected"), [
    ("tinyasr", "Auto", False, "German"),
    ("tinyasr", "Persian", False, "Persian"),
    ("tinyasr", "Persian", True, "German"),
    ("faster_whisper", "Auto", True, "Auto"),
    ("faster_whisper", "Persian", True, "Persian"),
])
def test_tinyasr_never_stays_on_auto(App, engine, picked, changed, expected):
    a = _bare_app(App, picked, transcribe_backend=engine, tinyasr_language="de")
    a._pick_tinyasr_language(changed=changed)
    assert a.transcribe_lang_var.get() == expected


def test_a_tinyasr_language_saved_in_advanced_settings_is_picked(App, monkeypatch):
    import app.app as app_mod

    a = _bare_app(App, "Auto")
    a._closing = False
    order = []
    for name in ("_refresh_engine_selector", "_refresh_model_selector", "_sync_telemetry_menu",
                 "_sync_offline_menu", "_apply_update_setting"):
        monkeypatch.setattr(a, name, lambda: order.append(a.transcribe_lang_var.get()), raising=False)
    monkeypatch.setattr(app_mod, "AdvancedDialog", lambda _app: None)
    monkeypatch.setattr(a, "wait_window",
                        lambda _dlg: a.app_config.update(transcribe_backend="tinyasr", tinyasr_language="de"), raising=False)
    a.open_advanced_dialog()
    assert order == ["German"] * 5


def test_tinyasr_offer_states_both_rates(monkeypatch):
    from app.dialogs.advanced import tinyasr_labels, tinyasr_offer, tinyasr_source

    monkeypatch.setitem(lm.TINY_LANGUAGES, "el", lm.TinyLanguage("el", 9.6, 14.2))
    assert tinyasr_offer().endswith(":")  # the rates follow on the first line of the source
    assert tinyasr_source("el").startswith("TinyASR 10% · Whisper Turbo 14%\nTinyASR · Telegram · Dmytro Karaush")
    monkeypatch.setitem(lm.TINY_LANGUAGES, "ky", lm.TinyLanguage("kk-ky", 9.6, None))
    assert tinyasr_source("ky").startswith("TinyASR 10% · Whisper Turbo –\n")
    assert "39 MB" in tinyasr_source("fa") and "34 MB" in tinyasr_source("ar")
    assert set(tinyasr_labels()) == set(lm.TINY_LANGUAGES)


def test_tinyasr_download_keeps_diagnostics_out_of_the_hint(monkeypatch):
    from types import SimpleNamespace
    from app import i18n
    from app.dialogs import advanced
    from core.backends import tinyasr

    lines = []
    app = SimpleNamespace(log=lines.append, log_threadsafe=lines.append)
    monkeypatch.setattr(advanced, "_start_model_job", lambda fn, name: fn())

    def fail(language):
        raise OSError("download diagnostic")

    monkeypatch.setattr(tinyasr, "install", fail)
    advanced.tinyasr_files(app, "fa", lambda: None)
    assert i18n.translate("Could not download the model") in getattr(lines[-1], "person", lines[-1])
    assert "download diagnostic" in str(lines[-1])

    def busy(language):
        raise RuntimeError(tinyasr._BUSY)

    monkeypatch.setattr(tinyasr, "remove", busy)
    advanced.tinyasr_files(app, "fa", lambda: None, remove=True)
    assert lines[-1].person == i18n.translate(tinyasr._BUSY)


def test_kirinki_switch_waits_for_the_same_offer(App, monkeypatch):
    import app.app as app_mod
    from app.dialogs import advanced

    saved, pending = [], []
    monkeypatch.setattr(app_mod, "save_config", lambda cfg: saved.append(dict(cfg)))
    monkeypatch.setattr(advanced, "tinyasr_files",
                        lambda app, language, callback, kirinki: pending.append((language, kirinki, callback)))
    a = _bare_app(App, "English", tinyasr_language="fa")
    a._refresh_language_model_hint()
    text = a.language_model_hint_var.get()
    assert text.startswith("Error rate in clearly read speech:")
    assert all(word in text for word in ("Kirinki · Feanor Labs", "133 MB", "4.9%", "Apache-2.0"))
    a._on_language_model_button()
    lang, kirinki, finish = pending.pop()
    assert lang == "en" and kirinki and not saved
    a.transcribe_lang_var.set("French")
    a._refresh_language_model_hint()
    finish()
    assert not saved
    a._on_language_model_button()
    pending.pop()[2]()
    assert saved[-1]["transcribe_backend"] == "kirinki" and saved[-1]["kirinki_language"] == "fr"
    assert saved[-1]["tinyasr_language"] == "fa"
    assert a.language_model_button.text == "Back to Whisper"
    a._on_language_model_button()
    assert saved[-1]["transcribe_backend"] == "faster_whisper"
