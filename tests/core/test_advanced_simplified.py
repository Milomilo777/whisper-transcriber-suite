"""Tests for the simplified Advanced settings dialog (2026-09-12).

Two halves:

* SimpleNamespace fakes (no Tk), like test_advanced_model_change.py: the
  settings whose controls were removed from the dialog -- GPU batch size,
  the output filename template, the Download Videos tab's own "Transcribe
  after download" checkbox, and the never-wired voiceprint toggle -- must
  survive a Save untouched, and "Restore transcription defaults" must still
  reset batch size even though it no longer has a control.
* A real (withdrawn) Tk root for the contextual sections: only the setup
  section of the engine picked in the dialog is shown, and only the AI
  Layer rows of the picked LLM provider.
"""
from __future__ import annotations

import types
from typing import Any

import pytest

from app.theme import tokens


class _V:
    """Minimal stand-in for a Tk *Var: .get()/.set() against one slot."""

    def __init__(self, value: Any) -> None:
        self._value = value

    def get(self) -> Any:
        return self._value

    def set(self, value: Any) -> None:
        self._value = value


def _fake_dialog(app: Any, **overrides: Any) -> types.SimpleNamespace:
    """What _save_and_close and _restore_transcription_defaults read."""
    fields: dict[str, Any] = dict(
        app=app,
        _vad_enabled=_V(True),
        _gpu_temperature_enabled=_V(True),
        _gpu_temperature_c=_V("83"),
        _vad_min_silence=_V(500),
        _vad_threshold=_V(0.5),
        _vad_speech_pad=_V(400),
        _format_vars={"srt": _V(True)},
        _reset_hidden_tuning=False,
        _initial_prompt=_V(""),
        _hotwords=_V(""), _unusable_corrections=lambda: False, _edited_corrections=lambda: None,
        _sb_vars={},
        _cookies_browser=_V("(off)"),
        _cookies_browser_initial="(off)",
        _backend_display=_V("Faster-Whisper — offline, default"),
        _cloud_api_key=_V(""),
        _cloud_model=_V("gemini-3.5-flash"),
        _gcloud_credentials=_V(""),
        _gcloud_batch_mode=_V(False),
        _gcloud_bucket=_V(""),
        _gcloud_diarization=_V(False),
        _nvidia_model_id=_V(""),
        _alignment_enabled=_V(False),
        _hallucination_detect=_V(True),
        _demucs_enabled=_V(False),
        _denoise_enabled=_V(False),
        _denoise_level=_V("auto"),
        _ai_enabled=_V(False),
        _llm_provider_display=_V("Local — offline, downloaded model"),
        _llm_remote_base_url=_V("https://api.openai.com/v1"),
        _llm_remote_api_key=_V(""),
        _llm_remote_model=_V(""),
        _auto_chapters_enabled=_V(True),
        _model_display=_V("Large-v3"),
        _model_label_to_slug={"Large-v3": "large-v3"},
        _telemetry_opt_in=_V(False),
        _work_offline=_V(False),
        _prevent_idle_sleep=_V(True),
        _update_check_enabled=_V(True),
        _yt_dlp_update_mode=_V("ask"),
        _caption_choice_var=_V("ask"),
        _minimise_to_tray=_V(False),
        _tts_no_text_limit=_V(False),
        _subtitle_edit_path=_V(""), _obsidian_vault_dir=_V(""), _finish_webhook_url=_V(""),
        _finish_webhook_secret=_V(""), _finish_webhook_include_text=_V(False),
        _watched_folder=_V(""),
        _watched_folder_enabled=_V(False),
        _sync_vad_controls_state=lambda: None,
        _sync_denoise_level_state=lambda: None,
        _teardown_mousewheel=lambda: None,
        _model_downloaded=lambda _slug: False,
        _theme=_V("light"), _theme_at_open="light",
        destroy=lambda: None,
    )
    fields.update(overrides)
    return types.SimpleNamespace(**fields)


def _fake_app(cfg: dict) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        app_config=cfg,
        transcription_service=types.SimpleNamespace(stop_all=lambda: None),
        log=lambda _m: None,
    )


def test_save_gpu_temperature_choice_and_clamp(monkeypatch):
    from app.dialogs import advanced as adv
    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg()
    dialog = _fake_dialog(_fake_app(cfg), _gpu_temperature_enabled=_V(False),
                          _gpu_temperature_c=_V("200"))
    adv.AdvancedDialog._save_and_close(dialog)
    assert cfg["gpu_temperature_limit_enabled"] is False
    assert cfg["gpu_temperature_limit_c"] == 90


def _base_cfg() -> dict:
    return {
        "whisper_model": "large-v3",
        "transcribe_backend": "faster_whisper",
        "batch_size": 4,
        "output_filename_template": "{base}.{lang}.{ext}",
        "auto_transcribe_after_download": True,
        "voiceprint_enabled": False,
    }


def test_save_leaves_settings_without_a_control_untouched(monkeypatch) -> None:
    from app.dialogs import advanced as adv

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg()

    adv.AdvancedDialog._save_and_close(_fake_dialog(_fake_app(cfg)))  # type: ignore[arg-type]

    assert cfg["batch_size"] == 4
    assert cfg["output_filename_template"] == "{base}.{lang}.{ext}"
    assert cfg["auto_transcribe_after_download"] is True
    assert cfg["voiceprint_enabled"] is False


def test_save_maps_a_marked_unavailable_engine_label_back_to_its_value(
    monkeypatch,
) -> None:
    """The engine combobox labels carry a "⚠ unavailable" marker while that
    engine is blocked; Save must still write the real backend value."""
    from app.dialogs import advanced as adv
    from core.backends.availability import UNAVAILABLE_MARK, VALUE_TO_LABEL

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg()
    dlg = _fake_dialog(
        _fake_app(cfg),
        _backend_display=_V(VALUE_TO_LABEL["cloud_stt"] + UNAVAILABLE_MARK),
    )

    adv.AdvancedDialog._save_and_close(dlg)  # type: ignore[arg-type]

    assert cfg["transcribe_backend"] == "cloud_stt"


def test_restore_defaults_then_save_resets_hidden_batch_size(monkeypatch) -> None:
    from app.dialogs import advanced as adv
    from core.config import DEFAULT_CONFIG

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg()
    dlg = _fake_dialog(_fake_app(cfg), _alignment_enabled=_V(True))

    adv.AdvancedDialog._restore_transcription_defaults(dlg)  # type: ignore[arg-type]
    assert dlg._reset_hidden_tuning is True
    assert cfg["batch_size"] == 4, "nothing may be written before Save"

    adv.AdvancedDialog._save_and_close(dlg)  # type: ignore[arg-type]
    assert cfg["batch_size"] == DEFAULT_CONFIG["batch_size"]
    assert cfg["alignment"] == "none"
    # A naming choice, not a tuning knob: restore-defaults leaves it alone.
    assert cfg["output_filename_template"] == "{base}.{lang}.{ext}"


@pytest.mark.parametrize(("checked", "stored"), [(True, "stable_ts"), (False, "none")])
def test_word_timing_checkbox_maps_to_alignment_value(monkeypatch, checked, stored) -> None:
    from app.dialogs import advanced as adv

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg()

    adv.AdvancedDialog._save_and_close(
        _fake_dialog(_fake_app(cfg), _alignment_enabled=_V(checked))  # type: ignore[arg-type]
    )

    assert cfg["alignment"] == stored


# --------------------------------------------------------------- real Tk


@pytest.fixture
def make_dialog(monkeypatch, tmp_path):
    """Build real AdvancedDialogs on one withdrawn Tk root."""
    tk = pytest.importorskip("tkinter")
    from app.dialogs import advanced as adv
    from core.config import DEFAULT_CONFIG

    try:
        root = tk.Tk()
    except tk.TclError as e:  # no display available
        pytest.skip(f"Tk unavailable: {e}")
    root.withdraw()
    # Modality isn't under test, and a grab on a window whose parent is
    # withdrawn can fail on some window managers.
    monkeypatch.setattr(adv.AdvancedDialog, "grab_set", lambda self, *a, **k: None)
    made: list[Any] = []

    def _make(**cfg_overrides: Any) -> Any:
        cfg = dict(DEFAULT_CONFIG)
        cfg["hub_folder"] = str(tmp_path / "models")
        cfg.update(cfg_overrides)
        root.app_config = cfg  # type: ignore[attr-defined]
        root.log = lambda _m: None  # type: ignore[attr-defined]
        dlg = adv.AdvancedDialog(root)  # type: ignore[arg-type]
        made.append(dlg)
        return dlg

    try:
        yield _make
    finally:
        for dlg in made:
            try:
                dlg.destroy()
            except tk.TclError:
                pass
        try:
            root.destroy()
        except tk.TclError:
            pass


def _shown_setup(dlg: Any) -> set[str]:
    return {
        value for value, frame in dlg._engine_setup_frames.items()
        if frame.winfo_manager() == "pack"
    }


def test_gpu_temperature_controls_are_visible_and_initialized(make_dialog):
    from tkinter import ttk
    dlg = make_dialog(gpu_temperature_limit_enabled=False, gpu_temperature_limit_c=75)
    assert dlg._gpu_temperature_enabled.get() is False
    assert dlg._gpu_temperature_c.get() == "75"
    children = dlg._engine_combo.master.winfo_children()  # the section's "More options"
    assert any(isinstance(w, ttk.Checkbutton) and w.cget("text") == "Limit GPU temperature"
               and w.winfo_manager() == "grid" for w in children)
    assert any(isinstance(w, ttk.Spinbox) for frame in children for w in frame.winfo_children())


def _nav_texts(dlg: Any) -> list[str]:
    return [
        str(w.cget("text")) for w in dlg._nav_links
        if w.winfo_class() == "TLabel" and str(w.cget("cursor")) == "hand2"
    ]


def test_default_engine_shows_no_engine_setup(make_dialog) -> None:
    dlg = make_dialog(transcribe_backend="faster_whisper")

    assert _shown_setup(dlg) == set()
    assert dlg._whisper_cpp_btn.winfo_manager() == ""
    nav = _nav_texts(dlg)
    assert nav[:3] == ["App behaviour", "Output formats", "Model & engine"]
    assert not {"Gemini setup", "Google Cloud setup", "Parakeet setup"} & set(nav)


@pytest.mark.parametrize(
    ("engine", "nav_label"),
    [
        ("cloud_stt", "Gemini setup"),
        ("google_cloud_stt", "Google Cloud setup"),
        ("nvidia_asr", "Parakeet setup"),
    ],
)
def test_picked_engine_shows_only_its_setup_right_below_model_and_engine(
    make_dialog, engine, nav_label,
) -> None:
    from app.dialogs.advanced import _BACKEND_VALUE_TO_LABEL

    dlg = make_dialog(transcribe_backend=engine)

    assert _shown_setup(dlg) == {engine}
    slaves = dlg._scroll_body.pack_slaves()
    assert slaves.index(dlg._engine_setup_frames[engine]) == (
        slaves.index(dlg._engine_section) + 1
    )
    assert _nav_texts(dlg)[2:4] == ["Model & engine", nav_label]

    # Picking another engine in the dialog's own combobox hides it again.
    dlg._backend_display.set(_BACKEND_VALUE_TO_LABEL["faster_whisper"])
    dlg._sync_engine_sections()
    assert _shown_setup(dlg) == set()
    assert nav_label not in _nav_texts(dlg)


def test_whisper_cpp_button_only_for_whisper_cpp(make_dialog) -> None:
    dlg = make_dialog(transcribe_backend="whisper_cpp")

    assert dlg._whisper_cpp_btn.winfo_manager() == "grid"
    assert _shown_setup(dlg) == set()


def test_model_picker_greys_out_for_non_faster_whisper_engines(make_dialog) -> None:
    """The Whisper-model catalog only drives Faster-Whisper; under any other
    engine the picker is disabled and explains why on hover."""
    from app.dialogs.advanced import _BACKEND_VALUE_TO_LABEL

    dlg = make_dialog(transcribe_backend="faster_whisper")
    assert str(dlg._model_combo.cget("state")) == "readonly"

    dlg._backend_display.set(_BACKEND_VALUE_TO_LABEL["cloud_stt"])
    dlg._sync_engine_sections()

    assert str(dlg._model_combo.cget("state")) == "disabled"
    assert "uses its own model" in dlg._model_picker_disabled_reason()


def test_engine_warning_row_shows_blocking_reason(make_dialog) -> None:
    """A blocked engine's reason renders under the Engine picker (no API key
    configured for Gemini here); switching to a ready engine hides the row."""
    from app.dialogs.advanced import _BACKEND_VALUE_TO_LABEL

    dlg = make_dialog(transcribe_backend="cloud_stt")

    assert dlg._engine_warning.winfo_manager() == "grid"
    assert "API key" in dlg._engine_warning_var.get()

    dlg._backend_display.set(_BACKEND_VALUE_TO_LABEL["faster_whisper"])
    dlg._sync_engine_sections()

    assert dlg._engine_warning.winfo_manager() == ""
    assert dlg._engine_warning_var.get() == ""


def test_engine_warning_reflects_live_unsaved_credential_edit(make_dialog) -> None:
    """Typing a credential into the dialog updates the warning row and the
    combobox marker immediately, without Save.

    Regression test: the warning row and combobox marker used to read the
    last-SAVED app config, not this dialog's own live (not-yet-saved)
    field, so a key the user just typed -- and that the adjacent "Test key"
    button would already report as working -- still showed "unavailable"
    until Save.
    """
    from app.dialogs.advanced import _BACKEND_VALUE_TO_LABEL

    dlg = make_dialog(transcribe_backend="cloud_stt")

    assert dlg._engine_warning.winfo_manager() == "grid"
    assert "API key" in dlg._engine_warning_var.get()
    assert dlg._backend_display.get() != _BACKEND_VALUE_TO_LABEL["cloud_stt"]

    dlg._cloud_api_key.set("fake-test-key-not-saved-yet")

    assert dlg._engine_warning.winfo_manager() == ""
    assert dlg._engine_warning_var.get() == ""
    assert dlg._backend_display.get() == _BACKEND_VALUE_TO_LABEL["cloud_stt"]
    # Only this dialog's live field changed -- the saved config is
    # untouched until Save, exactly as before.
    assert dlg.app.app_config.get("cloud_stt_api_key", "") == ""


def test_llm_provider_rows_follow_the_picked_provider(make_dialog) -> None:
    from app.dialogs.advanced import _LLM_PROVIDER_VALUE_TO_LABEL

    dlg = make_dialog(llm_provider="local")
    assert all(w.winfo_manager() == "grid" for w in dlg._llm_local_widgets)
    assert all(w.winfo_manager() == "" for w in dlg._llm_remote_widgets)

    dlg._llm_provider_display.set(_LLM_PROVIDER_VALUE_TO_LABEL["remote"])
    dlg._sync_llm_provider_rows()
    assert all(w.winfo_manager() == "" for w in dlg._llm_local_widgets)
    assert all(w.winfo_manager() == "grid" for w in dlg._llm_remote_widgets)


def test_remote_provider_opens_with_its_fields_visible(make_dialog) -> None:
    dlg = make_dialog(llm_provider="remote")

    assert all(w.winfo_manager() == "grid" for w in dlg._llm_remote_widgets)
    assert all(w.winfo_manager() == "" for w in dlg._llm_local_widgets)


def _all_texts(widget: Any) -> list[str]:
    texts: list[str] = []
    stack = [widget]
    while stack:
        w = stack.pop()
        try:
            texts.append(str(w.cget("text")))
        except Exception:  # noqa: BLE001 — widgets without a text option
            pass
        stack.extend(w.winfo_children())
    return texts


def test_removed_settings_are_gone(make_dialog) -> None:
    dlg = make_dialog(transcribe_backend="faster_whisper")

    joined = "\n".join(_all_texts(dlg))
    for gone in (
        "Batch size",
        "Output filename template",
        "voice fingerprint",
        "Transcribe after download",
    ):
        assert gone not in joined, gone


@pytest.mark.parametrize(
    ("engine", "expected_calls"), [("faster_whisper", 0), ("google_cloud_stt", 1)],
)
def test_gcloud_autotest_only_runs_when_google_cloud_is_picked(
    make_dialog, monkeypatch, engine, expected_calls,
) -> None:
    """The on-open connection test can pip-install the google-cloud
    libraries; it must not fire for someone who picked another engine."""
    from app.dialogs import advanced as adv
    from core.backends import availability

    monkeypatch.setattr(availability, "has_gcloud_key", lambda _cfg: True)

    def _fake_test(self) -> None:  # never runs: only its scheduling is checked
        raise AssertionError("the connection test must not run in this test")

    monkeypatch.setattr(adv.AdvancedDialog, "_test_gcloud_connection", _fake_test)

    # Record the dialog's own after(...) request for the test instead of
    # pumping the event loop until it fires: dlg.update() never returns on
    # macOS Tk here (Cocoa event loop), which hung the whole suite. The
    # decision is taken synchronously in __init__, so recording is enough.
    scheduled: list[int] = []
    real_after = adv.AdvancedDialog.after

    def _after(self, ms, func=None, *args):  # type: ignore[no-untyped-def]
        if getattr(func, "__func__", None) is _fake_test:
            scheduled.append(ms)
            return "recorded"
        return real_after(self, ms, func, *args)

    monkeypatch.setattr(adv.AdvancedDialog, "after", _after)

    make_dialog(transcribe_backend=engine)

    assert len(scheduled) == expected_calls


# ---- owner request 2026-09-24: cloud setups collapsed + faint, VAD sliders tucked away


@pytest.mark.parametrize("engine", ["cloud_stt", "google_cloud_stt"])
def test_cloud_setup_starts_collapsed_even_when_its_engine_is_picked(make_dialog, engine) -> None:
    dlg = make_dialog(transcribe_backend=engine)
    outer = dlg._engine_setup_frames[engine]
    assert outer.winfo_manager() == "pack"          # the one-line header is there
    assert outer.is_open() is False                 # ...but the fields are hidden
    assert str(outer.header.cget("foreground")) == tokens.themed(tokens.TEXT_MUTED)  # quiet, but not disabled
    outer.toggle()
    assert outer.is_open() is True


def test_jumping_to_a_cloud_setup_opens_it(make_dialog) -> None:
    dlg = make_dialog(transcribe_backend="google_cloud_stt")
    link = next(
        w for w in dlg._nav_links
        if w.winfo_class() == "TLabel" and w.cget("text") == "Google Cloud setup"
    )
    assert str(link.cget("foreground")) == tokens.themed(tokens.TEXT_MUTED)  # readable, but not blue
    link.event_generate("<Button-1>")
    assert dlg._engine_setup_frames["google_cloud_stt"].is_open() is True


def test_vad_sliders_are_behind_more_options(make_dialog) -> None:
    from app.widgets.disclosure import Disclosure

    dlg = make_dialog(transcribe_backend="faster_whisper")
    group = dlg._vad_control_rows[0][0].master.master
    assert isinstance(group, Disclosure)
    assert not group.is_open


def test_cloud_engines_are_listed_last():
    from core.backends.availability import ENGINE_CHOICES

    values = [v for _l, v in ENGINE_CHOICES]
    assert values[-2:] == ["cloud_stt", "google_cloud_stt"]


def test_save_keeps_a_cookie_pick_made_in_the_download_tab(monkeypatch) -> None:
    """The Download tab saves its cookies picker at once. Saving Advanced
    afterwards (its picker untouched) must not write its stale copy back."""
    from app.dialogs import advanced as adv

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg()
    cfg["cookies_from_browser"] = "firefox"  # picked in the Download tab
    adv.AdvancedDialog._save_and_close(_fake_dialog(_fake_app(cfg)))  # type: ignore[arg-type]
    assert cfg["cookies_from_browser"] == "firefox"

    # A change made in the dialog itself is saved.
    dlg = _fake_dialog(_fake_app(cfg), _cookies_browser=_V("edge"))
    adv.AdvancedDialog._save_and_close(dlg)  # type: ignore[arg-type]
    assert cfg["cookies_from_browser"] == "edge"


def test_sleep_switch_defaults_on_and_respects_saved_choice(make_dialog):
    assert make_dialog()._prevent_idle_sleep.get() is True
    assert make_dialog(prevent_idle_sleep=False)._prevent_idle_sleep.get() is False


def test_sleep_switch_reflects_a_save_in_another_window(make_dialog, tmp_path, monkeypatch):
    from app.dialogs import advanced
    from core import config

    monkeypatch.setattr(config, "user_config_dir", lambda: tmp_path)
    (tmp_path / "config.json").write_text('{"prevent_idle_sleep": false}', encoding="utf-8")
    root = make_dialog().app
    root.app_config = config.LoadedConfig(root.app_config, baseline=dict(root.app_config))
    dialog = advanced.AdvancedDialog(root)
    try:
        assert dialog._prevent_idle_sleep.get() is False
        assert dialog._switches_at_open["prevent_idle_sleep"] is False
    finally:
        dialog.destroy()


@pytest.mark.parametrize("before, selected, expected", [
    (True, False, False), (False, True, True), (True, True, False),
])
def test_sleep_switch_only_writes_a_changed_choice(monkeypatch, before, selected, expected):
    from app.dialogs import advanced as adv

    monkeypatch.setattr(adv, "save_config", lambda cfg: None)
    cfg = _base_cfg()
    cfg["prevent_idle_sleep"] = before if before != selected else False
    dlg = _fake_dialog(_fake_app(cfg), _prevent_idle_sleep=_V(selected),
                       _switches_at_open={"prevent_idle_sleep": before})
    adv.AdvancedDialog._save_and_close(dlg)
    assert cfg["prevent_idle_sleep"] is expected


@pytest.mark.parametrize("notify", [True, False])
def test_save_writes_the_update_choice(monkeypatch, notify) -> None:
    from app.dialogs import advanced as adv

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg()
    cfg["update_check_enabled"] = not notify
    adv.AdvancedDialog._save_and_close(
        _fake_dialog(_fake_app(cfg), _update_check_enabled=_V(notify))  # type: ignore[arg-type]
    )
    assert cfg["update_check_enabled"] is notify


@pytest.mark.parametrize("enabled", [True, False])
def test_updates_choice_shows_the_saved_setting(make_dialog, enabled) -> None:
    from tkinter import ttk

    dlg = make_dialog(update_check_enabled=enabled)
    radios = {
        str(w.cget("text")): w for w in _all_widgets(dlg) if isinstance(w, ttk.Radiobutton)
    }
    notify = next(w for t, w in radios.items() if t.startswith("Tell me when a new version"))
    off = next(w for t, w in radios.items() if t == "Don't check for updates")
    assert dlg._update_check_enabled.get() is enabled
    assert notify.instate(["selected"]) is enabled
    assert off.instate(["selected"]) is (not enabled)
    off.invoke()
    assert dlg._update_check_enabled.get() is False
    notify.invoke()
    assert dlg._update_check_enabled.get() is True


@pytest.mark.parametrize("mode", ["ask", "auto", "never"])
def test_save_writes_the_yt_dlp_update_choice(monkeypatch, mode) -> None:
    from app.dialogs import advanced as adv

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg()
    adv.AdvancedDialog._save_and_close(
        _fake_dialog(_fake_app(cfg), _yt_dlp_update_mode=_V(mode))  # type: ignore[arg-type]
    )
    assert cfg["yt_dlp_update_mode"] == mode


@pytest.mark.parametrize("mode", ["ask", "auto", "never", "bogus"])
def test_yt_dlp_update_choice_shows_the_saved_setting(make_dialog, mode) -> None:
    from tkinter import ttk

    dlg = make_dialog(yt_dlp_update_mode=mode)
    radios = {
        str(w.cget("text")): w for w in _all_widgets(dlg) if isinstance(w, ttk.Radiobutton)
    }
    ask = next(w for t, w in radios.items() if t.startswith("Ask me when a failed download"))
    auto = next(w for t, w in radios.items() if t.startswith("Keep it up to date automatically"))
    never = next(w for t, w in radios.items() if t == "Never update it")
    shown = mode if mode != "bogus" else "ask"
    assert dlg._yt_dlp_update_mode.get() == shown
    assert ask.instate(["selected"]) is (shown == "ask")
    assert auto.instate(["selected"]) is (shown == "auto")
    assert never.instate(["selected"]) is (shown == "never")
    never.invoke()
    assert dlg._yt_dlp_update_mode.get() == "never"
    auto.invoke()
    assert dlg._yt_dlp_update_mode.get() == "auto"


def _all_widgets(widget: Any):
    for child in widget.winfo_children():
        yield child
        yield from _all_widgets(child)


@pytest.mark.parametrize("choice", ["ask", "captions", "transcribe"])
def test_save_writes_the_subtitle_choice(monkeypatch, choice) -> None:
    from app.dialogs import advanced as adv

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg()
    adv.AdvancedDialog._save_and_close(
        _fake_dialog(_fake_app(cfg), _caption_choice_var=_V(choice))  # type: ignore[arg-type]
    )
    assert cfg["download_caption_choice"] == choice


def test_save_writes_the_text_to_voice_limit_switch(monkeypatch) -> None:
    from app.dialogs import advanced as adv
    from core import tts_plan

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg()
    adv.AdvancedDialog._save_and_close(  # type: ignore[arg-type]
        _fake_dialog(_fake_app(cfg), _tts_no_text_limit=_V(True)))
    assert cfg[tts_plan.NO_LIMIT_KEY] is True
    adv.AdvancedDialog._save_and_close(_fake_dialog(_fake_app(cfg)))  # type: ignore[arg-type]
    assert cfg[tts_plan.NO_LIMIT_KEY] is False


def test_save_keeps_a_switch_changed_elsewhere_while_open(monkeypatch) -> None:
    """S09-7: File > Work offline toggled while Advanced is open survives its Save."""
    from app.dialogs import advanced as adv

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg() | {"work_offline": False, "telemetry_opt_in": True, "update_check_enabled": True}
    dlg = _fake_dialog(
        _fake_app(cfg),
        _work_offline=_V(False), _telemetry_opt_in=_V(False), _update_check_enabled=_V(True),
        _switches_at_open={"work_offline": False, "telemetry_opt_in": True, "update_check_enabled": True},
    )
    cfg["work_offline"] = True  # the File menu, while the dialog is open
    adv.AdvancedDialog._save_and_close(dlg)  # type: ignore[arg-type]
    assert cfg["work_offline"] is True  # not reverted by the stale checkbox
    assert cfg["telemetry_opt_in"] is False  # changed in the dialog: written


def test_advanced_opt_out_revokes_identity_only_after_settings_save(monkeypatch) -> None:
    import tkinter.messagebox as mb

    from app.dialogs import advanced as adv
    from core import stats

    identity = "7a2fc829-a15b-4f5d-992e-43f6d59ce798"
    original = _base_cfg() | {"telemetry_opt_in": True, "install_id": identity}
    cfg = dict(original)
    events = []

    def save(candidate):
        events.append(("save", candidate["telemetry_opt_in"], candidate["install_id"]))
        if sum(event[0] == "save" for event in events) == 1:
            raise OSError("disk full")

    def forget(candidate, **kwargs):
        revoked = kwargs.get("revoked_install_id", candidate["install_id"])
        events.append(("revoke", revoked))

    monkeypatch.setattr(adv, "save_config", save)
    monkeypatch.setattr(adv, "forget_install_id", forget)
    monkeypatch.setattr(stats, "forget_install_id", forget)
    monkeypatch.setattr(mb, "showerror", lambda *a, **k: None)
    dlg = _fake_dialog(_fake_app(cfg), _telemetry_opt_in=_V(False))
    adv.AdvancedDialog._save_and_close(dlg)
    assert cfg == original
    assert events == [("save", False, "")]
    adv.AdvancedDialog._save_and_close(dlg)
    assert events == [("save", False, ""), ("save", False, ""), ("revoke", identity)]
    assert cfg["install_id"] == ""


def test_a_failed_save_keeps_the_dialog_open_and_says_so(monkeypatch) -> None:
    """S09-9: a save error is shown and the dialog is not closed as if saved."""
    import tkinter.messagebox as mb

    from app.dialogs import advanced as adv

    def boom(_cfg):  # noqa: ANN001
        raise OSError("disk full")

    monkeypatch.setattr(adv, "save_config", boom)
    shown: list[tuple] = []
    monkeypatch.setattr(mb, "showerror", lambda *a, **k: shown.append(a))
    closed: list[bool] = []
    dlg = _fake_dialog(_fake_app(_base_cfg()), destroy=lambda: closed.append(True))
    adv.AdvancedDialog._save_and_close(dlg)  # type: ignore[arg-type]
    assert shown and "disk full" in shown[0][1]
    assert closed == []


def test_a_retry_after_a_failed_save_still_applies_the_changes(tmp_path, monkeypatch) -> None:
    """A failed save restores the values in memory, so the retry sees the change."""
    import tkinter.messagebox as mb

    from app.dialogs import advanced as adv

    calls = {"save": 0, "stop": 0, "restart": 0}

    def save(_cfg):  # noqa: ANN001
        calls["save"] += 1
        if calls["save"] == 1:
            raise OSError("locked")

    monkeypatch.setattr(adv, "save_config", save)
    monkeypatch.setattr(mb, "showerror", lambda *a, **k: None)
    cfg = _base_cfg() | {"watched_folder": "", "watched_folder_enabled": False}
    app = _fake_app(cfg)
    app.transcription_service = types.SimpleNamespace(
        stop_all=lambda: calls.__setitem__("stop", calls["stop"] + 1))
    app._confirm_backend_switch = lambda _d: True
    app._restart_watched_folder = lambda: calls.__setitem__("restart", calls["restart"] + 1)
    dlg = _fake_dialog(app, _backend_display=_V(adv.ENGINE_CHOICES[1][0]),
                       _watched_folder=_V(str(tmp_path)), _watched_folder_enabled=_V(True))
    adv.AdvancedDialog._save_and_close(dlg)  # type: ignore[arg-type]
    assert cfg["transcribe_backend"] == "faster_whisper"  # unsaved change undone
    assert cfg["watched_folder"] == ""
    adv.AdvancedDialog._save_and_close(dlg)  # type: ignore[arg-type]
    assert calls == {"save": 2, "stop": 1, "restart": 1}
    assert cfg["transcribe_backend"] != "faster_whisper"


# ------------------------------------------------- minimise-to-tray option


def test_tray_unavailable_reason_on_macos_and_without_libs(monkeypatch) -> None:
    from app.widgets import tray

    monkeypatch.setattr(tray.sys, "platform", "darwin")
    assert "macOS" in tray.unavailable_reason()
    monkeypatch.setattr(tray.sys, "platform", "win32")
    monkeypatch.setattr(tray, "is_available", lambda: False)
    monkeypatch.setattr(tray, "availability_reason", lambda: "Pillow Python package not installed")
    assert tray.unavailable_reason() == "Pillow Python package not installed"
    monkeypatch.setattr(tray, "is_available", lambda: True)
    assert tray.unavailable_reason() == ""


def _tray_check(dlg: Any) -> Any:
    from tkinter import ttk

    return next(
        w for w in _all_widgets(dlg)
        if isinstance(w, ttk.Checkbutton)
        and str(w.cget("text")).startswith("Minimise to system tray")
    )


def _label_texts(dlg: Any) -> list[str]:
    from tkinter import ttk

    return [str(w.cget("text")) for w in _all_widgets(dlg) if isinstance(w, ttk.Label)]


def test_tray_option_is_disabled_with_a_reason_when_the_tray_cannot_work(
    make_dialog, monkeypatch,
) -> None:
    from app.widgets import tray

    monkeypatch.setattr(tray, "unavailable_reason", lambda: "Not available on macOS.")
    dlg = make_dialog()
    assert _tray_check(dlg).instate(["disabled"])
    assert "Not available on macOS." in _label_texts(dlg)


def test_tray_option_is_disabled_on_a_desktop_that_shows_no_icons(make_dialog, monkeypatch) -> None:
    from app.widgets import tray

    monkeypatch.setattr(tray, "unavailable_reason", lambda: "")
    monkeypatch.setattr(tray, "desktop_reason", lambda _app: "This desktop shows no tray icons.")
    dlg = make_dialog()
    assert _tray_check(dlg).instate(["disabled"])
    assert "This desktop shows no tray icons." in _label_texts(dlg)


def test_tray_option_stays_usable_when_the_tray_works(make_dialog, monkeypatch) -> None:
    from app.widgets import tray

    monkeypatch.setattr(tray, "unavailable_reason", lambda: "")
    dlg = make_dialog()
    assert not _tray_check(dlg).instate(["disabled"])


def test_save_keeps_the_stored_tray_choice_when_the_option_is_disabled(monkeypatch) -> None:
    from app.dialogs import advanced as adv

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg()
    cfg["minimise_to_tray"] = True  # e.g. a config.json copied from Windows
    dlg = _fake_dialog(_fake_app(cfg), _tray_supported=False)
    adv.AdvancedDialog._save_and_close(dlg)  # type: ignore[arg-type]
    assert cfg["minimise_to_tray"] is True


def test_save_writes_the_tray_choice_when_the_option_is_usable(monkeypatch) -> None:
    from app.dialogs import advanced as adv

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    cfg = _base_cfg()
    dlg = _fake_dialog(_fake_app(cfg), _tray_supported=True, _minimise_to_tray=_V(True))
    adv.AdvancedDialog._save_and_close(dlg)  # type: ignore[arg-type]
    assert cfg["minimise_to_tray"] is True
