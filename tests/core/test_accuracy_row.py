"""The Transcribe tab's Accuracy row (App._refresh_accuracy_row / _on_accuracy_selected).

Hermetic, the tests/core/test_model_selector.py way: bare App objects with stand-in widgets,
no Tk root, no network, no model download. The pure level table is tests/core/test_accuracy.py.
"""
from __future__ import annotations

import sys
import types

import pytest

from core.model_manager import MODEL_REGISTRY, catalog_models

CUSTOM = "Custom (current setting)"
DOWNLOAD = "Needs a one-time download"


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


class _Choice:
    """app.widgets.accuracy_choice.AccuracyChoice without a window."""

    def __init__(self) -> None:
        self.options: tuple[tuple[str, str], ...] = ()

    def show(self, options) -> None:
        self.options = tuple(options)

    @property
    def labels(self) -> list[str]:
        return [label for label, _caption in self.options]


class _Packed:
    def __init__(self, shown: bool = True) -> None:
        self.shown = shown

    def winfo_manager(self) -> str:
        return "pack" if self.shown else ""

    def pack(self, **_kw) -> None:
        self.shown = True

    def pack_forget(self) -> None:
        self.shown = False


class _Service:
    def __init__(self) -> None:
        self.stops = 0

    def stop_all(self) -> None:
        self.stops += 1

    def active_workers(self):
        return []


LABELS = {"Fast": "fast", "Balanced": "balanced", "Best": "best"}


def _bare_app(App, monkeypatch, *, whisper_model: str, language: str = "Auto", ram_gb: float = 0.0,
              backend: str = "faster_whisper", gpu: bool | None = True, cores: int = 4):
    a = App.__new__(App)
    a.app_config = {"transcribe_backend": backend, "whisper_model": whisper_model}
    a.logs = []
    a.log = a.logs.append
    a.transcription_service = _Service()
    a.transcribe_lang_var = _Var(language)
    labeled = catalog_models(a.app_config)
    a._transcribe_model_label_to_slug = {lbl: slug for slug, lbl in labeled}
    a.transcribe_model_var = _Var(dict(labeled)[whisper_model])
    a.model_status_var = _Var("")
    a._transcribe_accuracy_label_to_level = dict(LABELS)
    a._accuracy_ram_gb = ram_gb
    a._accuracy_cores = cores
    a._closing = False
    monkeypatch.setattr("core.hardware.large_model_gpu", lambda status, config: gpu)
    a._accuracy_choice = None
    a.transcribe_accuracy_var = _Var("")
    a.transcribe_accuracy_choice = _Choice()
    a.transcribe_engine_note = _Packed(shown=False)
    a.transcribe_engine_note_var = _Var("")
    a.transcribe_accuracy_note_var = _Var("")
    a.transcribe_accuracy_pick = _Packed()
    a.transcribe_accuracy_check_link = _Packed()
    monkeypatch.setattr("app.app.save_config", lambda _cfg: None)
    return a


# ------------------------------------------------------------- what it shows

@pytest.mark.parametrize("slug,language,expected", [
    ("large-v3-turbo", "Auto", "Balanced"),
    ("large-v3", "Auto", "Best"),
    ("small", "Auto", "Fast"),
])
def test_shows_the_level_of_the_saved_model(App, monkeypatch, slug, language, expected):
    a = _bare_app(App, monkeypatch, whisper_model=slug, language=language)
    App._refresh_accuracy_row(a)
    assert a.transcribe_accuracy_var.get() == expected
    assert a._accuracy_choice == LABELS[expected]
    assert a.transcribe_accuracy_choice.labels == list(LABELS)
    assert a.transcribe_accuracy_pick.shown and a.transcribe_accuracy_check_link.shown


def test_one_model_is_not_offered_under_two_names(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3-turbo", language="Arabic")
    App._refresh_accuracy_row(a)  # Best is Turbo there too
    assert a.transcribe_accuracy_choice.labels == ["Fast", "Best"]
    assert a.transcribe_accuracy_var.get() == "Best"
    a.transcribe_lang_var.set("Auto")
    App._refresh_accuracy_row(a, language_changed=True)
    assert a.transcribe_accuracy_choice.labels == list(LABELS)
    assert a.transcribe_accuracy_var.get() == "Balanced"
    assert a.app_config["whisper_model"] == "large-v3-turbo"


@pytest.mark.parametrize("slug", ["medium", "small.en", "ivrit-large-v3-turbo-he", "tiny"])
def test_a_model_of_no_level_shows_as_a_fourth_choice_by_its_name(App, monkeypatch, slug):
    from app.dialogs.quick_start import short_model_name

    a = _bare_app(App, monkeypatch, whisper_model=slug)
    App._refresh_accuracy_row(a)
    name = short_model_name(a.app_config, slug)
    assert a.transcribe_accuracy_var.get() == name
    assert a._accuracy_choice is None
    assert a.transcribe_accuracy_choice.labels == [*LABELS, name]
    assert a.transcribe_accuracy_choice.options[-1][1].startswith(CUSTOM)


def test_the_custom_entry_fits_in_every_language(App, monkeypatch):
    """Four choices side by side, the last a model picked in Advanced settings, in the smallest
    window: a wider row pushed the last choice out of it."""
    import tkinter as tk
    from pathlib import Path
    from tkinter import ttk

    from app import i18n
    from app.dpi import px, remember_scale
    from app.widgets.accuracy_choice import SLOTS, AccuracyChoice

    codes = sorted(p.stem for p in (Path(i18n.__file__).parent / "locales").glob("*.json"))
    assert len(codes) > 40
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    too_wide = {}
    try:
        root.withdraw()
        remember_scale(root)
        for code in ("en", *codes):
            i18n.set_language(code)
            a = _bare_app(App, monkeypatch, whisper_model="ivrit-large-v3-turbo-he")
            a._transcribe_accuracy_label_to_level = {i18n._(label): level for label, level in LABELS.items()}
            choice = a.transcribe_accuracy_choice = AccuracyChoice(root, tk.StringVar(root), lambda: None)
            App._refresh_accuracy_row(a)
            assert len(choice.options) == SLOTS
            choice.update_idletasks()
            # 960 px is the smallest window: less the page's edges and scroll bar, and the help sign.
            needed = ttk.Label(root, text=i18n._("Accuracy:")).winfo_reqwidth() + choice.winfo_reqwidth()
            if needed > px(960 - 30 - 16 - 8 - 24):
                too_wide[code] = needed
    finally:
        i18n.set_language("en")
        root.destroy()
    assert too_wide == {}


def test_each_level_says_what_it_means_and_what_it_downloads(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3")
    monkeypatch.setattr("core.model_manager.model_downloaded", lambda _cfg, slug: slug == "small")
    monkeypatch.setattr("core.model_manager.selected_model_downloaded", lambda _cfg: False)
    App._refresh_accuracy_row(a)
    captions = dict(a.transcribe_accuracy_choice.options)
    assert captions["Fast"] == "Fastest · Already downloaded."
    assert captions["Balanced"] == f"{DOWNLOAD} (about 1.6 GB)."
    assert captions["Best"] == f"Most accurate · {DOWNLOAD} (about 3 GB)."


def test_a_model_folder_of_your_own_counts_as_downloaded(App, monkeypatch):
    """The saved model may lie outside the cache: its level asks the check that knows that."""
    a = _bare_app(App, monkeypatch, whisper_model="large-v3")
    monkeypatch.setattr("core.model_manager.model_downloaded", lambda _cfg, _slug: False)
    monkeypatch.setattr("core.model_manager.selected_model_downloaded", lambda _cfg: True)
    App._refresh_accuracy_row(a)
    assert dict(a.transcribe_accuracy_choice.options)["Best"] == "Most accurate · Already downloaded."


def test_the_note_names_the_model_and_its_download(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3-turbo")
    App._refresh_accuracy_row(a)
    assert a.transcribe_accuracy_note_var.get() == "Large v3 Turbo model: about 1.6 GB download on first use"


def test_the_note_says_when_the_model_is_already_there(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3")
    monkeypatch.setattr("core.model_manager.model_downloaded", lambda _cfg, _slug: True)
    App._refresh_accuracy_row(a)
    assert a.transcribe_accuracy_note_var.get() == "Large v3 model: already downloaded"


def test_another_engine_names_itself_instead_of_a_level(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3-turbo", backend="whisper_cpp")
    a._accuracy_choice = "balanced"
    App._refresh_accuracy_row(a)
    note = a.transcribe_engine_note_var.get()
    assert a.transcribe_engine_note.shown
    assert note.startswith("Engine: ") and note.endswith(" (change in Advanced settings)")
    assert "whisper.cpp" in note
    assert not a.transcribe_accuracy_pick.shown and not a.transcribe_accuracy_check_link.shown
    assert a._accuracy_choice is None


def test_a_bare_app_without_the_row_is_left_alone(App):
    a = App.__new__(App)
    a.app_config = {}
    App._refresh_accuracy_row(a)  # no widgets: nothing to do, nothing raised


# ------------------------------------------------------------- picking a level

def test_picking_a_level_switches_the_model_like_the_model_picker(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3")
    App._refresh_accuracy_row(a)
    a.transcribe_accuracy_var.set("Balanced")
    App._on_accuracy_selected(a)
    assert a.app_config["whisper_model"] == "large-v3-turbo"
    assert a.app_config["model"]["name"] == MODEL_REGISTRY["large-v3-turbo"]["name"]
    assert a.app_config["model_path"] == ""
    assert a.transcription_service.stops == 1
    assert a.transcribe_accuracy_var.get() == "Balanced"
    assert a.transcribe_model_var.get() == dict(catalog_models({}))["large-v3-turbo"]


def test_picking_the_level_already_in_use_changes_nothing(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3-turbo")
    App._refresh_accuracy_row(a)
    a.transcribe_accuracy_var.set("Balanced")
    App._on_accuracy_selected(a)
    assert a.app_config["whisper_model"] == "large-v3-turbo"
    assert a.transcription_service.stops == 0


def test_picking_best_for_arabic_takes_turbo(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="small", language="Arabic")
    App._refresh_accuracy_row(a)
    a.transcribe_accuracy_var.set("Best")
    App._on_accuracy_selected(a)
    assert a.app_config["whisper_model"] == "large-v3-turbo"
    assert a.transcribe_accuracy_var.get() == "Best"


def test_a_small_computer_keeps_the_level_a_person_picked(App, monkeypatch):
    # 4 GB: every level is Small, so the pick changes no model but the choice keeps the word.
    a = _bare_app(App, monkeypatch, whisper_model="small", ram_gb=4.0)
    App._refresh_accuracy_row(a)
    assert a.transcribe_accuracy_var.get() == "Fast"
    a.transcribe_accuracy_var.set("Best")
    App._on_accuracy_selected(a)
    assert a.app_config["whisper_model"] == "small"
    assert a.transcribe_accuracy_var.get() == "Best"


def test_a_declined_switch_puts_the_row_back(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3")
    monkeypatch.setattr(App, "_confirm_backend_switch", lambda self, **_kw: False)
    App._refresh_accuracy_row(a)
    a.transcribe_accuracy_var.set("Fast")
    App._on_accuracy_selected(a)
    assert a.app_config["whisper_model"] == "large-v3"
    assert a.transcribe_accuracy_var.get() == "Best"
    assert a.transcription_service.stops == 0


@pytest.mark.parametrize("previously_picked", [False, True])
def test_declined_accuracy_level_is_not_used_for_the_next_language(
    App, monkeypatch, previously_picked,
):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3-turbo", language="Arabic")
    App._refresh_accuracy_row(a)
    if previously_picked:
        a.transcribe_accuracy_var.set("Best")  # same Turbo model in Arabic
        App._on_accuracy_selected(a)
    a.transcribe_lang_var.set("Auto")
    App._refresh_accuracy_row(a)  # model stays Turbo until a language change applies a pick
    with monkeypatch.context() as active:
        active.setattr(App, "_confirm_backend_switch", lambda self, **_kw: False)
        a.transcribe_accuracy_var.set("Fast")
        App._on_accuracy_selected(a)
    a.transcribe_lang_var.set("Persian")
    App._refresh_accuracy_row(a, language_changed=True)
    assert a.app_config["whisper_model"] == (
        "large-v3" if previously_picked else "large-v3-turbo"
    )


def test_re_picking_custom_changes_nothing(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="medium")
    App._refresh_accuracy_row(a)
    shown = a.transcribe_accuracy_var.get()
    App._on_accuracy_selected(a)
    assert a.app_config["whisper_model"] == "medium"
    assert a.transcribe_accuracy_var.get() == shown


# ------------------------------------------------------- no usable GPU

def test_best_without_a_gpu_takes_turbo_and_its_size(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="small", ram_gb=7.8, gpu=False)
    App._refresh_accuracy_row(a)
    a.transcribe_accuracy_var.set("Best")
    App._on_accuracy_selected(a)
    assert a.app_config["whisper_model"] == "large-v3-turbo"
    assert a.transcribe_accuracy_var.get() == "Best"
    assert "1.6 GB" in a.transcribe_accuracy_note_var.get()


def test_a_saved_large_v3_without_a_gpu_is_kept(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3", ram_gb=7.8, gpu=False)
    for language in ("Auto", "Arabic", "Turkish"):
        a.transcribe_lang_var.set(language)
        App._refresh_accuracy_row(a, language_changed=True)
        assert a.app_config["whisper_model"] == "large-v3"
        assert a.transcribe_accuracy_var.get() == "Large v3"  # a model of no level goes by its name


def test_best_with_translation_on_can_translate(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="small", ram_gb=7.8, gpu=False)
    a.app_config["translate_to_english"] = True
    App._refresh_accuracy_row(a)
    a.transcribe_accuracy_var.set("Best")
    App._on_accuracy_selected(a)
    assert a.app_config["whisper_model"] == "large-v3"
    assert a.transcribe_accuracy_var.get() == "Best"


@pytest.mark.parametrize("memory_mb,expected", [(8151, "large-v3"), (4096, "large-v3-turbo")])
def test_best_waits_for_the_first_look_at_the_gpu(App, monkeypatch, memory_mb, expected):
    from core import hardware as hw

    a = _bare_app(App, monkeypatch, whisper_model="small", gpu=None)
    pending = []
    monkeypatch.setattr(App, "_run_input_check", lambda self, work, done: pending.append((work, done)))
    App._refresh_accuracy_row(a)
    a.transcribe_accuracy_var.set("Best")
    App._on_accuracy_selected(a)
    App._refresh_accuracy_row(a)  # e.g. another setting changed meanwhile
    assert a.app_config["whisper_model"] == "small" and a.transcribe_accuracy_var.get() == "Best"
    assert a.transcribe_accuracy_note_var.get() == "Checking this computer…"
    (work, done), = pending
    assert work is hw.isolated_cuda_status
    done(hw.CudaStatus(True, True, memory_mb=memory_mb))
    assert a.app_config["whisper_model"] == expected
    assert a.transcribe_accuracy_var.get() == "Best"
    a.transcribe_accuracy_var.set("Fast")
    App._on_accuracy_selected(a)
    a.transcribe_accuracy_var.set("Best")
    App._on_accuracy_selected(a)
    assert len(pending) == 1 and a.app_config["whisper_model"] == expected


@pytest.mark.parametrize("fits,best", [(False, "large-v3-turbo"), (True, "large-v3")])
def test_best_of_quick_start_is_best_after_a_restart(App, monkeypatch, tmp_path, fits, best):
    from app.dialogs import quick_start as qs

    a = _bare_app(App, monkeypatch, whisper_model="small", gpu=None)
    qs.apply_choice(a.app_config, qs.QuickStartChoice("en", "best", str(tmp_path), gpu=fits))
    assert a.app_config["whisper_model"] == best
    App._refresh_accuracy_row(a)  # a new session: nobody has looked at the GPU yet
    assert a.transcribe_accuracy_var.get() == "Best"
    pending = []
    monkeypatch.setattr(App, "_run_input_check", lambda self, work, done: pending.append(done))
    App._on_accuracy_selected(a)
    assert len(pending) == 1  # a click still looks: the card may have changed


def test_the_answer_about_the_gpu_is_saved(App, monkeypatch):
    from core import hardware as hw

    a = _bare_app(App, monkeypatch, whisper_model="small", gpu=None)
    monkeypatch.setattr(App, "_run_input_check", lambda self, work, done: done(answer))
    for answer, saved in ((hw.CudaStatus(False, False, inconclusive=True), None),
                          (hw.CudaStatus(True, True, memory_mb=4096), False)):
        a._accuracy_gpu = None
        App._check_gpu_for_accuracy(a)
        assert a.app_config.get("large_model_gpu") is saved


def test_check_this_computer_corrects_an_older_answer(App, monkeypatch):
    from core import hardware as hw

    a = _bare_app(App, monkeypatch, whisper_model="large-v3", gpu=None)
    a.app_config["large_model_gpu"] = False  # e.g. quick start ran before the driver was updated
    App._remember_gpu(a, hw.CudaStatus(True, True, memory_mb=12288))
    a._accuracy_gpu = None  # a restart
    App._refresh_accuracy_row(a)
    assert a.transcribe_accuracy_var.get() == "Best"


def test_an_answer_the_settings_give_is_not_saved(App, monkeypatch, tmp_path):
    from app.dialogs import quick_start as qs
    from core import hardware as hw

    a = _bare_app(App, monkeypatch, whisper_model="small", gpu=False)  # e.g. pinned to the processor
    App._remember_gpu(a, hw.CudaStatus(True, True, memory_mb=12288))
    qs.apply_choice(a.app_config, qs.QuickStartChoice("en", "best", str(tmp_path), gpu=False))
    assert "large_model_gpu" not in a.app_config


# ------------------------------------------------------- a language change

def test_a_language_change_resolves_the_level_again(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3-turbo")
    App._refresh_accuracy_row(a)
    assert a.transcribe_accuracy_var.get() == "Balanced"
    a.transcribe_lang_var.set("Arabic")  # Turbo there too, shown as Best
    App._refresh_accuracy_row(a, language_changed=True)
    assert a.app_config["whisper_model"] == "large-v3-turbo"
    assert a.transcribe_accuracy_var.get() == "Best"
    assert a.transcription_service.stops == 0
    a.transcribe_accuracy_var.set("Fast")
    App._on_accuracy_selected(a)
    a.transcribe_lang_var.set("Auto")  # a level that does change: Fast stays Small
    App._refresh_accuracy_row(a, language_changed=True)
    assert a.app_config["whisper_model"] == "small"
    assert a.transcribe_accuracy_var.get() == "Fast"


def test_a_language_change_resolves_a_picked_best_to_that_languages_model(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3")
    App._refresh_accuracy_row(a)
    a.transcribe_accuracy_var.set("Best")
    App._on_accuracy_selected(a)  # picked in this session, not only shown
    a.transcribe_lang_var.set("Arabic")  # Best measured there is Turbo
    App._refresh_accuracy_row(a, language_changed=True)
    assert a.app_config["whisper_model"] == "large-v3-turbo"
    assert a.transcribe_accuracy_var.get() == "Best"
    assert a.transcription_service.stops == 1


def test_a_level_that_was_only_shown_does_not_follow_the_language(App, monkeypatch):
    # An existing user on Large v3 never touched Accuracy: picking Arabic must not
    # download another model behind their back.
    a = _bare_app(App, monkeypatch, whisper_model="large-v3")
    App._refresh_accuracy_row(a)
    assert a.transcribe_accuracy_var.get() == "Best"
    a.transcribe_lang_var.set("Arabic")
    App._refresh_accuracy_row(a, language_changed=True)
    assert a.app_config["whisper_model"] == "large-v3"
    assert a.transcription_service.stops == 0


def test_a_language_change_never_stops_a_running_job(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3")
    App._refresh_accuracy_row(a)
    a.transcribe_accuracy_var.set("Best")
    App._on_accuracy_selected(a)
    monkeypatch.setattr(a.transcription_service, "active_workers", lambda: [{"task": object()}])
    monkeypatch.setattr(App, "_confirm_backend_switch",
                        lambda self, **_kw: pytest.fail("must not ask to stop the job"))
    a.transcribe_lang_var.set("Arabic")
    App._refresh_accuracy_row(a, language_changed=True)
    assert a.app_config["whisper_model"] == "large-v3"
    assert a.transcription_service.stops == 0
    # Once the job is gone, the next language change applies the picked level.
    monkeypatch.setattr(a.transcription_service, "active_workers", lambda: [])
    monkeypatch.undo()
    a = _bare_app(App, monkeypatch, whisper_model="large-v3")
    App._refresh_accuracy_row(a)
    a.transcribe_accuracy_var.set("Best")
    App._on_accuracy_selected(a)
    a.transcribe_lang_var.set("Arabic")
    App._refresh_accuracy_row(a, language_changed=True)
    assert a.app_config["whisper_model"] == "large-v3-turbo"


def test_a_model_picked_in_advanced_settings_ends_the_picked_level(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3")
    App._refresh_accuracy_row(a)
    a.transcribe_accuracy_var.set("Best")
    App._on_accuracy_selected(a)
    a.app_config["whisper_model"] = "medium"  # what Advanced settings would save
    App._refresh_accuracy_row(a)
    assert a.transcribe_accuracy_var.get() == "Medium"
    a.transcribe_lang_var.set("Arabic")
    App._refresh_accuracy_row(a, language_changed=True)
    assert a.app_config["whisper_model"] == "medium"


def test_a_language_change_never_touches_a_custom_model(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="ivrit-large-v3-turbo-he", language="Hebrew")
    App._refresh_accuracy_row(a)
    assert a.transcribe_accuracy_var.get() == "ivrit.ai Large v3 Turbo"
    a.transcribe_lang_var.set("Arabic")
    App._refresh_accuracy_row(a, language_changed=True)
    assert a.app_config["whisper_model"] == "ivrit-large-v3-turbo-he"
    assert a.transcription_service.stops == 0


def test_a_language_change_that_keeps_the_model_leaves_the_worker_alone(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3")
    App._refresh_accuracy_row(a)
    assert a.transcribe_accuracy_var.get() == "Best"
    a.transcribe_lang_var.set("Persian")  # Best measured there is Large v3 too
    App._refresh_accuracy_row(a, language_changed=True)
    assert a.app_config["whisper_model"] == "large-v3"
    assert a.transcribe_accuracy_var.get() == "Best"
    assert a.transcription_service.stops == 0


def test_the_language_picker_saves_then_resolves(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3-turbo")
    calls: list[str] = []
    monkeypatch.setattr(App, "_save_transcribe_prefs", lambda self: calls.append("save"))
    monkeypatch.setattr(App, "_refresh_accuracy_row",
                        lambda self, *, language_changed=False: calls.append(f"row:{language_changed}"))
    App._on_transcribe_language_changed(a)
    assert calls == ["save", "row:True"]


def test_a_language_model_is_not_introduced_under_the_engine_name(App, monkeypatch):
    a = _bare_app(App, monkeypatch, whisper_model="large-v3-turbo", backend="nvidia_asr")
    App._refresh_accuracy_row(a)
    assert a.transcribe_engine_note.shown
    a.app_config["nvidia_asr_model_id"] = "mehdi-hf/nemotron-asr-streaming-farsi"
    App._refresh_accuracy_row(a)
    assert not a.transcribe_engine_note.shown


def test_the_short_name_of_a_language_model_leaves_the_size_out():
    from app.dialogs.quick_start import short_model_name

    assert short_model_name({}, "podlodka-large-v3-turbo-ru") == "Podlodka Whisper Turbo Russian"
    assert short_model_name({}, "small") == "Small"
