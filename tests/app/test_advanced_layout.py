"""Advanced settings as a person meets it: the everyday settings are open and first, the
expert ones closed but findable (links, search), and Cancel does not drop edits silently."""
from __future__ import annotations

from typing import Any

import pytest

from app.widgets.disclosure import Disclosure
from core.backends.availability import VALUE_TO_LABEL
from tests.core.test_advanced_simplified import make_dialog  # noqa: F401  (a fixture)


def _closed_groups(widget: Any) -> list[Disclosure]:
    """The closed groups around ``widget``, from the inside out."""
    found = []
    while widget is not None:
        if isinstance(widget, Disclosure) and not widget.is_open:
            found.append(widget)
        widget = widget.master
    return found


def _by_text(parent: Any, text: str) -> Any:
    for child in parent.winfo_children():
        if "text" in child.keys() and str(child.cget("text")) == text:
            return child
        found = _by_text(child, text)
        if found is not None:
            return found
    return None


@pytest.mark.parametrize("text", [
    "Interface language:", "Theme:", "New versions:", "TXT", "Word (DOCX)", "PDF", "Whisper model",
    "Transcripts are saved next to the file they come from.",
    "Reduce background noise before transcribing", "Auto-transcribe new files dropped here",
])
def test_everyday_settings_are_open(make_dialog, text: str) -> None:  # noqa: F811
    setting = _by_text(make_dialog()._scroll_body, text)
    assert setting is not None
    assert _closed_groups(setting) == []


@pytest.mark.parametrize("text", [
    "Engine", "Model folder", "Skip silent parts", "Separate voices from music first (slow)",
    "Flag doubtful lines", "More exact word times (slower)", "Limit GPU temperature", "ELAN",
    "What it is about (helps with spelling)", "Where the AI runs", "Cut out of downloaded videos:",
])
def test_expert_settings_are_behind_a_closed_group(make_dialog, text: str) -> None:  # noqa: F811
    setting = _by_text(make_dialog()._scroll_body, text)
    assert setting is not None
    assert _closed_groups(setting)


def test_a_group_with_something_in_use_opens_by_itself(make_dialog) -> None:  # noqa: F811
    dialog = make_dialog(transcribe_backend="whisper_cpp", output_formats=["srt", "elan"])
    assert _closed_groups(dialog._engine_combo) == []
    assert _closed_groups(_by_text(dialog._scroll_body, "ELAN")) == []


@pytest.mark.parametrize(("words", "label"), [
    ("skip silent", "Skip silent parts"),
    ("vad", "Skip silent parts"),  # the technical name, from the help text
    ("voices", "Separate voices from music first (slow)"),
    ("sponsorblock", "Cut out of downloaded videos:"),
    ("RECOGNIZING", "Names and unusual words"),
    ("theme", "Theme:"),
])
def test_search_opens_the_group_of_the_setting(make_dialog, words: str, label: str) -> None:  # noqa: F811
    dialog = make_dialog()
    dialog._search_text.set(words)
    hit = dialog._search_hits[0]
    assert str(hit.cget("text")).lstrip("▸▾ ") == label
    assert _closed_groups(hit) == []
    assert dialog._search_mark.place_info()["in"] == hit


def test_search_walks_through_the_matches_and_says_when_there_is_none(make_dialog) -> None:  # noqa: F811
    dialog = make_dialog()
    dialog._search_text.set("folder")
    hits = list(dialog._search_hits)
    assert len(hits) > 1
    dialog._find_setting(following=True)
    assert dialog._search_hits[0] is hits[1]
    assert dialog._search_note.cget("text") == ""

    dialog._search_text.set("zzzz")
    assert dialog._search_note.cget("text") == "No match"
    assert not dialog._search_mark.winfo_manager()
    dialog._search_text.set("  ")
    assert dialog._search_note.cget("text") == ""


def test_search_leaves_out_the_setup_of_an_engine_that_is_not_picked(make_dialog) -> None:  # noqa: F811
    dialog = make_dialog(transcribe_backend="faster_whisper")
    dialog._search_text.set("identify speakers")
    assert dialog._search_hits == []
    dialog = make_dialog(transcribe_backend="google_cloud_stt")
    dialog._search_text.set("identify speakers")
    assert dialog._search_hits
    assert dialog._engine_setup_frames["google_cloud_stt"].is_open() is True


def test_section_links_work_by_keyboard(make_dialog) -> None:  # noqa: F811
    dialog = make_dialog()
    links = {str(w.cget("text")): w for w in dialog._nav_links if w.winfo_class() == "TLabel"}
    link = links["AI Tools"]
    assert str(link.cget("takefocus")) in ("1", "True")
    for key in ("<Return>", "<KP_Enter>", "<space>", "<Button-1>"):
        assert link.bind(key)
    target = dict(dialog._nav_targets)["AI Tools"]
    assert _closed_groups(target)
    dialog._show(target)
    assert _closed_groups(target) == []


def _answers(monkeypatch: pytest.MonkeyPatch, answer: bool) -> list[str]:
    from tkinter import messagebox

    asked: list[str] = []

    def _ask(_title: str, message: str, **_options: Any) -> bool:
        asked.append(message)
        return answer

    monkeypatch.setattr(messagebox, "askyesno", _ask)
    return asked


def test_cancel_without_a_change_just_closes(make_dialog, monkeypatch) -> None:  # noqa: F811
    asked = _answers(monkeypatch, False)
    dialog = make_dialog()
    dialog._search_text.set("folder")          # looking around is not a change
    dialog._show(dict(dialog._nav_targets)["Downloads"])
    dialog._on_close()
    assert asked == []
    assert not dialog.tk.call("winfo", "exists", str(dialog))


@pytest.mark.parametrize("edit", [
    lambda d: d._format_vars["pdf"].set(True),
    lambda d: d._watched_folder.set("D:/in"),
    lambda d: d._gpu_temperature_c.set("8x"),  # half-typed
    lambda d: d._theme.set("dark"),
    lambda d: d._sb_vars["intro"].set(True),
    lambda d: d._backend_display.set(VALUE_TO_LABEL["whisper_cpp"]),
])
def test_cancel_with_a_change_asks_once(make_dialog, monkeypatch, edit) -> None:  # noqa: F811
    asked = _answers(monkeypatch, False)
    dialog = make_dialog()
    edit(dialog)
    dialog._on_close()
    assert asked == ["Discard changes?"]
    assert dialog.winfo_exists()

    asked = _answers(monkeypatch, True)
    dialog._on_close()
    assert asked == ["Discard changes?"]
    assert not dialog.tk.call("winfo", "exists", str(dialog))


def test_the_window_opens_at_a_sensible_size_and_can_shrink(make_dialog, monkeypatch) -> None:  # noqa: F811
    from app import dpi
    from app.dialogs import advanced as adv

    monkeypatch.setattr(dpi, "_windows_work_area", lambda _w: (0, 0, 3840, 2100))
    placed: list[str] = []
    monkeypatch.setattr(adv.AdvancedDialog, "geometry", lambda _self, size="": placed.append(size))
    monkeypatch.setattr(dpi, "fit_size", lambda _w, width, height, **_: (width, height))
    dialog = make_dialog()
    width, height = (int(n) for n in placed[-1].split("+")[0].split("x"))
    assert width == dpi.scaled(dialog, 1000)
    assert height == dpi.scaled(dialog, 760)
    least_width, least_height = dialog.minsize()
    assert least_width < width
    assert least_height < height
    # On Linux the desktop can enlarge only the text; the window has to grow with it.
    dialog.destroy()
    monkeypatch.setattr(dpi, "_linux_text_factor", lambda _w: 4.0)
    dialog = make_dialog()
    assert placed[-1].startswith("4000x3040+") and dialog.minsize() == (3600, 1920)


@pytest.mark.parametrize("factor", [1.0, 2.0])
def test_the_list_beside_the_page_grows_with_enlarged_text(make_dialog, monkeypatch, factor) -> None:  # noqa: F811
    from app import dpi

    # At 200 % "App behaviour" and "Downloads" were broken inside the word.
    monkeypatch.setattr(dpi, "_linux_text_factor", lambda _w: factor)
    dialog = make_dialog()
    factor = max(factor, dpi.scale_factor(dialog))
    assert int(str(dialog._nav_frame.cget("width"))) == round(132 * factor)
    links = [w for w in dialog._nav_links if "wraplength" in w.keys() and str(w.cget("wraplength")) not in ("", "0")]
    assert links and {int(str(w.cget("wraplength"))) for w in links} == {round(122 * factor)}


def test_restore_defaults_says_that_nothing_is_saved_yet(make_dialog, monkeypatch) -> None:  # noqa: F811
    from app.dialogs import advanced as adv

    notices: list[str] = []
    monkeypatch.setattr(adv, "notify", lambda _widget, text, *_a: notices.append(text))
    dialog = make_dialog(vad_enabled=False)
    dialog._on_restore_defaults()
    assert dialog._vad_enabled.get() is True
    assert notices == ["The defaults are back. Click Save to keep them."]


def test_a_theme_picked_here_is_saved_and_applied(make_dialog, monkeypatch) -> None:  # noqa: F811
    from app.dialogs import advanced as adv

    monkeypatch.setattr(adv, "save_config", lambda _cfg: None)
    dialog = make_dialog(theme="light")
    root = dialog.app
    applied: list[str] = []
    root.theme_var = type("Var", (), {"set": lambda _self, value: applied.append(value)})()
    root.apply_theme = lambda: applied.append("applied")
    dialog._theme.set("dark")
    dialog._save_and_close()
    assert root.app_config["theme"] == "dark"
    assert applied == ["dark", "applied"]


def test_model_labels_follow_the_interface_language(monkeypatch) -> None:
    from app import i18n, model_text

    label = "Belle Large v3 Turbo — Chinese only (~1.6 GB)"
    slug = "belle-large-v3-turbo-zh"
    monkeypatch.setattr(i18n, "current_language", lambda: "en")
    assert model_text.localize_model_label({}, slug, label) == label

    from core.model_manager import MODEL_REGISTRY

    slug, entry = next((s, e) for s, e in MODEL_REGISTRY.items() if e.get("language") == "zh")
    monkeypatch.setattr(i18n, "current_language", lambda: "de")
    shown = model_text.localize_model_label({}, slug, str(entry["label"]))
    assert shown.startswith("Belle Large v3 Turbo · ")
    assert "Chinese" in shown and "GB" in shown and "only" not in shown
    assert model_text.localize_model_label({}, "my-own-model", "my-own-model") == "my-own-model"


def test_only_the_keyboard_scrolls_the_page_to_the_focus(make_dialog, monkeypatch) -> None:  # noqa: F811
    from types import SimpleNamespace

    dialog = make_dialog()
    scrolled: list[Any] = []
    monkeypatch.setattr(dialog, "_scroll_to", lambda widget, _margin: scrolled.append(widget))
    combo = dialog._engine_combo
    # Partly below the visible part of the page, wherever this window stands.
    monkeypatch.setattr(combo, "winfo_rooty", lambda: dialog._scroll_canvas.winfo_rooty() - 5)
    focus = SimpleNamespace(widget=combo)
    dialog._on_focus_in(focus)
    assert scrolled == [combo]  # as before any click
    # <Button-2>: a press that opens no list in this test.
    combo.event_generate("<ButtonPress-2>", x=2, y=2)
    dialog._on_focus_in(focus)
    combo.event_generate("<ButtonRelease-2>", x=2, y=2)
    dialog._on_focus_in(focus)  # the focus event may come after a quick release
    assert scrolled == [combo]
    dialog._leave_text(None)  # Tab out of the corrections box, which keeps its key to itself
    dialog._on_focus_in(focus)
    assert scrolled == [combo, combo]
    combo.event_generate("<ButtonPress-2>", x=2, y=2)
    assert dialog._pointer_used
    # Any key in the window. Its command is run directly: a key event needs the desktop's focus.
    command = dialog.bind("<KeyPress>").split("[", 1)[1].split()[0]
    dialog.tk.call(command, *["0"] * 19)
    dialog._on_focus_in(focus)
    assert scrolled == [combo, combo, combo]


def test_search_finds_labels_that_are_shaped_for_linux(make_dialog, monkeypatch) -> None:  # noqa: F811
    pytest.importorskip("arabic_reshaper")
    pytest.importorskip("bidi")
    from app import rtl_shaping

    dialog = make_dialog()
    label = _by_text(dialog._scroll_body, "Skip silent parts")
    name = "رد کردن بخش\u200cهای ساکت"
    shown = rtl_shaping.visual(name, logical_input=True)
    assert str(shown) != name
    label.configure(text=str(shown))
    dialog._search_text.set("بخش\u200cهای ساکت")
    assert dialog._search_hits[:1] == [label]
    hint = next(w for w in _help_signs(dialog._scroll_body))
    hint.help_text = shown
    dialog._search_text.set("رد کردن")
    assert len(dialog._search_hits) == 2


def _help_signs(parent: Any) -> Any:
    for child in parent.winfo_children():
        if getattr(child, "help_text", None) is not None:
            yield child
        yield from _help_signs(child)


@pytest.mark.parametrize(("words", "text", "found"), [
    ("ai", "tell me when a new version is available", False),
    ("ai", "where the ai runs", True),
    ("srt", "name.srt / .vtt", True),
    ("form", "output formats", True),
    ("mat", "output formats", False),
    ("obsidian", "an obsidian_vault", True),
    ("vault", "an obsidian_vault", True),
    ("\u683c\u5f0f", "\u8f93\u51fa\u683c\u5f0f", True),  # Chinese: "format" in "output format"
    ("ai", "\u4f7f\u7528ai\u5de5\u5177", True),
    ("\u8a8d\u8b58", "\u97f3\u58f0\u8a8d\u8b58", True),  # Japanese
    ("\u0e20\u0e32\u0e29\u0e32", "\u0e40\u0e25\u0e37\u0e2d\u0e01\u0e20\u0e32\u0e29\u0e32", True),  # Thai
    ("\u0644\u063a\u0629", "\u0627\u0644\u0644\u063a\u0629", True),  # Arabic: after the article
])
def test_search_matches_from_the_start_of_a_word(words: str, text: str, found: bool) -> None:
    from app.dialogs.advanced import _sort_text, _word_in

    assert _word_in(_sort_text(words), _sort_text(text)) is found


def _on_screen(make_dialog) -> Any:  # noqa: F811
    """A dialog with a real size: Tk shows no dialog of a hidden main window."""
    dialog = make_dialog()
    dialog.master.deiconify()
    dialog.master.update()
    dialog.deiconify()
    dialog.update()
    return dialog


def test_it_can_open_at_a_section(make_dialog) -> None:  # noqa: F811
    dialog = _on_screen(make_dialog)
    dialog.show_section("AI Tools")
    dialog.update()
    section = dict(dialog._nav_targets)["AI Tools"]
    assert dialog._scroll_canvas.yview()[0] > 0
    assert 0 <= section.winfo_rooty() - dialog._scroll_canvas.winfo_rooty() < dialog._scroll_canvas.winfo_height()
    if hasattr(section, "is_open"):
        assert section.is_open if isinstance(section.is_open, bool) else section.is_open()


def test_a_notice_takes_room_from_the_page_and_covers_nothing(make_dialog) -> None:  # noqa: F811
    dialog = _on_screen(make_dialog)
    height = dialog._scroll_canvas.winfo_height()
    dialog._on_restore_defaults()
    dialog.update()
    strip = dialog._wts_notice_host.frame
    canvas = dialog._scroll_canvas
    save = _by_text(dialog, "Save")
    assert canvas.winfo_height() < height
    assert canvas.winfo_rooty() + canvas.winfo_height() <= strip.winfo_rooty()
    assert strip.winfo_rooty() + strip.winfo_height() <= save.winfo_rooty()
    dialog._wts_notice_host.dismiss()
    dialog.update()
    assert canvas.winfo_height() == height


def test_it_is_shown_complete(make_dialog, monkeypatch) -> None:  # noqa: F811
    """On a slow computer the half-built page was seen for seconds (cut and doubled ticks)."""
    from app.dialogs import advanced

    order: list[str] = []
    shown, hidden = advanced.AdvancedDialog.deiconify, advanced.AdvancedDialog.withdraw
    monkeypatch.setattr(advanced.AdvancedDialog, "withdraw", lambda self: (order.append("hidden"), hidden(self))[1])
    monkeypatch.setattr(advanced.rtl_layout, "mirror_window", lambda _w: order.append("turned"))
    monkeypatch.setattr(advanced.AdvancedDialog, "deiconify",
                        lambda self: (order.append("shown"), shown(self))[1])
    make_dialog()
    assert order == ["hidden", "turned", "shown"]


def test_language_search_finds_compound_label_first(make_dialog):
    from app import i18n

    previous = i18n.current_language()
    try:
        i18n.set_language("de")
        dialog = make_dialog(telemetry_opt_in=False, update_check_enabled=False)
        dialog._search_text.set("Sprache")
        assert dialog._search_hits[0] is _by_text(dialog._scroll_body, "Oberflächensprache:")
        dialog._search_text.set("Oberfläche Sprache")
        assert dialog._search_hits[0] is _by_text(dialog._scroll_body, "Oberflächensprache:")
    finally:
        i18n.set_language(previous)
