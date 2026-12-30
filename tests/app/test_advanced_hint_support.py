"""Spelling hints stay editable even when the selected engine ignores them."""
import pytest

from app.dialogs import advanced
from core.backends.availability import UNAVAILABLE_MARK, VALUE_TO_LABEL
from tests.core.test_advanced_simplified import make_dialog  # noqa: F401

PROMPT = "What it is about (helps with spelling)"
NAMES = "Names and unusual words"


@pytest.mark.parametrize("engine, ignored", [
    ("faster_whisper", ()), ("cloud_stt", ()), (None, ()), ("future", ()),
    ("whisper_cpp", (NAMES,)), ("mlx_whisper", (NAMES,)),
    ("nvidia_asr", (PROMPT, NAMES)), ("tinyasr", (PROMPT, NAMES)), ("kirinki", (PROMPT, NAMES)),
    ("google_cloud_stt", (PROMPT, NAMES)),
])
def test_hint_matrix(engine, ignored):
    for prompt in (" ", "می‌روم"):
        for names in ("\t", "李明"):
            labels = [label for label, value in ((PROMPT, prompt), (NAMES, names))
                      if label in ignored and value.strip()]
            expected = "Unavailable: " + ", ".join(labels) if labels else ""
            assert advanced._hint_warning(engine, prompt, names) == expected


def test_hint_switch(make_dialog, monkeypatch, tmp_path):  # noqa: F811
    from core import config
    from tests.core.test_advanced_simplified import _fake_app, _fake_dialog

    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    monkeypatch.setenv("WHISPER_TELEMETRY_URL", "")
    for _ in range(2):
        dlg = make_dialog(transcribe_backend="whisper_cpp", hotwords="علی‌رضا",
                          telemetry_opt_in=False, update_check_enabled=False)
        note = dlg._hint_note
        assert note.winfo_manager() == "grid" and note.cget("text") == "Unavailable: " + NAMES
        assert int(note.cget("wraplength")) > 0
        dlg._search_text.set("unusual")
        assert dlg._search_hits and note not in dlg._search_hits
        dlg._hotwords.set(" ")
        assert not note.winfo_manager()
        dlg._initial_prompt.set("تهران")
        assert not note.winfo_manager()
        dlg._backend_display.set(VALUE_TO_LABEL["tinyasr"] + UNAVAILABLE_MARK)
        assert note.cget("text") == "Unavailable: " + PROMPT
        dlg._hotwords.set("علی‌رضا")
        assert note.cget("text") == "Unavailable: " + PROMPT + ", " + NAMES
        for label in ("unknown", VALUE_TO_LABEL["faster_whisper"]):
            dlg._backend_display.set(label)
            assert not note.winfo_manager()
        assert dlg.app.app_config["initial_prompt"] == ""
        variables = dlg._initial_prompt, dlg._hotwords, dlg._backend_display
        dlg._backend_display.set(VALUE_TO_LABEL["tinyasr"])
        saved = _fake_dialog(_fake_app(dlg.app.app_config), _initial_prompt=variables[0],
                             _hotwords=variables[1], _backend_display=variables[2])
        advanced.AdvancedDialog._save_and_close(saved)
        cfg = config.load_config(fetch_online=False)
        assert cfg["transcribe_backend"] == "tinyasr"
        assert (cfg["initial_prompt"], cfg["hotwords"]) == ("تهران", "علی‌رضا")
        dlg.destroy()
        assert all(not var.trace_info() for var in variables)


def test_arabic_labels_are_formatted_once():
    from app import i18n

    before = i18n.current_language()
    try:
        i18n.set_language("ar")
        labels = ", ".join(i18n.text_in("ar", key) for key in (PROMPT, NAMES))
        assert advanced._hint_warning("tinyasr", "تهران", "محمد") == i18n._(
            "Unavailable: {reason}", reason=labels)
    finally:
        i18n.set_language(before)


def test_tinyasr_warning_uses_existing_translation(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from app import i18n

    monkeypatch.setattr(i18n, "_STATE", i18n._STATE)
    dialog = SimpleNamespace(_engine_warning=Mock(), _engine_warning_var=Mock())
    detail = "TinyASR needs Deno. Install Deno from the Download tab."
    for lang in ("en", "fa", "ar", "he", "de"):
        i18n.set_language(lang)
        status = advanced.EngineStatus("tinyasr", False, detail, True)
        advanced.AdvancedDialog._set_engine_warning(dialog, status)
        assert i18n._(detail) in dialog._engine_warning_var.set.call_args.args[0]
        status = advanced.EngineStatus("tinyasr", False, "Unrecognized reason", True)
        advanced.AdvancedDialog._set_engine_warning(dialog, status)
        dialog._engine_warning_var.set.assert_called_with("⚠ Unrecognized reason")
    i18n.set_language("en")
    missing = "TinyASR files for this language are missing or damaged. Download them in Advanced settings."
    advanced.AdvancedDialog._set_engine_warning(dialog, advanced.EngineStatus("tinyasr", False, missing, True))
    assert "(open its setup line below)" in dialog._engine_warning_var.set.call_args.args[0]


def test_kirinki_language_and_removal(make_dialog, monkeypatch):
    from tkinter import messagebox
    from app.dialogs import advanced as adv

    dlg = make_dialog(transcribe_backend="kirinki", kirinki_language="ja", tinyasr_language="fa",
                      telemetry_opt_in=False, work_offline=True, update_check_enabled=False)
    assert dlg._engine_setup_frames["kirinki"].winfo_manager() == "pack"
    assert not dlg._engine_setup_frames["tinyasr"].winfo_manager()
    assert dlg._kirinki_language.get() == "ja" and dlg._tiny_language.get() == "fa"
    requests = []
    monkeypatch.setattr(messagebox, "askyesno", lambda title, text, **kw: requests.append((text, kw)) or False)
    monkeypatch.setattr(adv, "tinyasr_files", lambda *a, **kw: pytest.fail("cancelled removal"))
    dlg._tinyasr_files(True, True)
    text, kw = requests.pop()
    assert "Kirinki · Feanor Labs" in text and "133 MB" in text and kw["default"] == "no"
    assert all(adv.tinyasr_labels()[code] in text for code in adv.KIRINKI_MODELS)
