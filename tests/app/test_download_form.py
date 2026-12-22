"""The compact Download form (tabs.build_download_tab, 2026-10-22).

The link, the folder with the mode, a "More options" disclosure and the two buttons. Quality,
subtitles, subtitled video, cookies, speed limit and time range sit behind the disclosure: closed
on a new install, remembered in ``download_more_options_open``, and opened for the session by a
choice that changes the download, so none is ever hidden. The quality choices and the after-download
toggles are WrapRows that flow onto a second line when the window is too narrow. Needs Tk.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

import pytest

from app.widgets import tabs
from app.widgets.wrap_row import WrapRow
from tests.app.test_i18n_wave_4 import _StubApp


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as exc:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {exc}")
    r.withdraw()
    yield r
    r.destroy()


WIDE = 1100  # the page width of a default (960-px minimum) window and more


def _build(root: tk.Tk, config: dict | None = None, width: int = WIDE) -> _StubApp:
    app = _StubApp(root)
    app.app_config = dict(config or {})
    frame = ttk.Frame(root)
    tabs.build_download_tab(app, frame)  # type: ignore[arg-type]
    # A page of a known width, as the tab's scroller gives it (a withdrawn root alone lays
    # its frames out 1 px wide). The size takes effect only on a frame Tk has laid out once.
    frame.pack(anchor="nw")  # no fill: the frame's own size counts, not the root's
    root.update_idletasks()
    frame.configure(width=width, height=700)
    frame.pack_propagate(False)
    root.update_idletasks()
    app.page = frame  # type: ignore[attr-defined]
    return app


def _grid_row(widget: tk.Misc) -> int:
    return int(widget.grid_info()["row"])


def test_more_options_starts_closed_and_holds_what_few_downloads_need(root: tk.Tk) -> None:
    app = _build(root)
    more = app.download_more_options
    assert not more.is_open and not more.body.winfo_manager()
    body = str(more.body)
    assert str(app.download_cookies_combo).startswith(body)
    assert str(app.download_start_scale).startswith(body)
    assert str(app.download_quality_row).startswith(body)
    assert str(app.download_after_row).startswith(body)
    assert app.app_config.get("download_more_options_open") is None  # nothing written at build


def test_more_options_state_is_read_from_and_written_to_the_config(root: tk.Tk) -> None:
    app = _build(root, {"download_more_options_open": True})
    more = app.download_more_options
    assert more.is_open and more.body.winfo_manager() == "pack"
    more.toggle()
    assert app.app_config["download_more_options_open"] is False
    assert not more.body.winfo_manager()


@pytest.mark.parametrize("side", ["start", "end"])
def test_a_set_time_range_opens_more_options_without_saving_it(root: tk.Tk, side: str) -> None:
    app = _build(root)
    var = app.download_start_time_var if side == "start" else app.download_end_time_var
    var.set("0:00:45")
    more = app.download_more_options
    assert more.is_open and more.body.winfo_manager() == "pack"
    assert "download_more_options_open" not in app.app_config  # a session reveal, not a preference


@pytest.mark.parametrize("name", ["download_subtitles_var", "make_subbed_video_var"])
def test_a_ticked_extra_opens_more_options_without_saving_it(root: tk.Tk, name: str) -> None:
    app = _build(root)
    getattr(app, name).set(True)
    assert app.download_more_options.is_open
    assert "download_more_options_open" not in app.app_config


def test_saved_subtitles_open_more_options_at_the_start(root: tk.Tk) -> None:
    app = _build(root, {"download_subtitles_enabled": True})
    assert app.download_more_options.is_open


def test_a_zero_or_invalid_bound_leaves_more_options_closed(root: tk.Tk) -> None:
    app = _build(root)
    app.download_start_time_var.set("0:00:00")
    app.download_end_time_var.set("garbage")
    assert not app.download_more_options.is_open


def test_a_set_range_does_not_reopen_what_the_user_closed_again_until_it_changes(root: tk.Tk) -> None:
    app = _build(root)
    app.download_end_time_var.set("0:01:00")
    app.download_more_options.toggle()  # the person closes it
    assert not app.download_more_options.is_open
    app.download_end_time_var.set("0:02:00")  # a new bound shows it again
    assert app.download_more_options.is_open


def test_the_first_level_is_link_folder_mode_and_the_two_buttons(root: tk.Tk) -> None:
    app = _build(root)
    top = app.download_more_options.master
    assert _grid_row(app.download_more_options) == 2
    labels = {str(w.cget("text")): _grid_row(w) for w in top.winfo_children()
              if isinstance(w, ttk.Label) and str(w.cget("text")).strip("\u24d8 ")}
    assert labels == {"Video link": 0, "Folder": 1}
    # the mode sits on the folder row, next to Browse
    assert str(app.download_mode_combo.master.grid_info()["row"]) == "1"
    # Both submit buttons stay side by side on the last row.
    actions = top.nametowidget("actions")
    assert _grid_row(actions) > 4
    assert _grid_row(actions.nametowidget("download")) == _grid_row(actions.nametowidget("transcribe"))


@pytest.mark.parametrize("last", [False, True])
def test_link_buttons_submit_and_remember_their_own_action(root, last):
    app = _build(root, {"auto_transcribe_after_download": last, "output_formats": ["vtt"]})
    actions = app.download_more_options.master.nametowidget("actions")
    download, speech = (actions.nametowidget(name) for name in ("download", "transcribe"))
    assert str((speech if last else download).cget("style")) == "Accent.TButton"
    assert str(speech.cget("text")) == "Download and transcribe"
    saved, started = [], []
    app._save_auto_transcribe_pref = lambda: saved.append(app.auto_transcribe_var.get())
    app.add_download = lambda: started.append(app.auto_transcribe_var.get())
    app.download_folder_var.set(r"C:\زیر‌نویس\片段")
    assert actions.nametowidget("folder").get() == app.download_folder_var.get()
    for button, choice in [(speech, True), (download, False)]:
        button.invoke()
        assert saved[-1] == started[-1] == choice
        assert str(button.cget("style")) == "Accent.TButton"
        assert ("VTT" in str(actions.nametowidget("formats").cget("text"))) == choice
        # Only what the form does not say already: the types with a transcript, never the folder.
        assert bool(actions.nametowidget("formats").winfo_manager()) == choice
        assert not actions.nametowidget("folder").winfo_manager()
    app.auto_transcribe_var.set(True)  # Quick start can still change Enter's default.
    assert str(speech.cget("style")) == "Accent.TButton"
    assert started == [True, False]


def test_model_warning_does_not_hold_the_download_or_survive_a_new_choice(root, tmp_path, monkeypatch):
    import threading
    from tests.timing import HANG_TIMEOUT

    app = _build(root, {"storage_folder": str(tmp_path / "離線")})
    app._engine_uses_whisper_model = lambda: True
    app.model_ready = False
    app.download_url_var.set("https://example.org/video")
    started = []
    app.add_download = lambda: started.append(True)
    actions = app.download_more_options.master.nametowidget("actions")
    warning = actions.nametowidget("warning")
    threads = []

    def unreachable(*args):
        threads.append(threading.current_thread())
        return True

    monkeypatch.setattr(tabs, "_model_folder_unavailable", unreachable)
    actions.nametowidget("transcribe").invoke()
    assert started == [True]
    app.posted.get(timeout=HANG_TIMEOUT)()
    assert threads[0] is not threading.current_thread()
    assert warning.winfo_manager() == "grid"
    actions.nametowidget("transcribe").invoke()
    actions.nametowidget("download").invoke()
    app.posted.get(timeout=HANG_TIMEOUT)()
    assert not warning.winfo_manager()


def test_model_warning_distinguishes_missing_storage_from_first_model(tmp_path):
    root = tmp_path / "زیر‌نویس"
    assert tabs._model_folder_unavailable(str(root), str(root / "models"), "")
    root.mkdir()
    assert not tabs._model_folder_unavailable(str(root), str(root / "models"), "")
    assert not tabs._model_folder_unavailable("", str(root), str(root / "tiny"))
    assert not tabs._model_folder_unavailable("", "", "")


def test_download_result_previews_transcript_subfolder_only_for_speech(root, tmp_path):
    import time
    from tests.timing import HANG_TIMEOUT

    app = _build(root, {"output_filename_template": "transcripts/{base}.{ext}"})
    app.after = root.after
    preview = app.download_more_options.master.nametowidget("actions.folder")
    source = tmp_path / "فیلم‌ها"
    app.download_folder_var.set(str(source))
    assert preview.get() == str(source)
    app.auto_transcribe_var.set(True)
    deadline = time.monotonic() + HANG_TIMEOUT
    while app.posted.empty() and time.monotonic() < deadline:
        root.update()
        time.sleep(.01)
    app.posted.get_nowait()()
    assert preview.get() == str(source / "transcripts")
    assert preview.winfo_manager() == "grid"  # another folder than the one in the form
    assert not source.exists()
    app.auto_transcribe_var.set(False)
    assert preview.get() == str(source)
    assert not preview.winfo_manager()


def test_every_moved_widget_keeps_its_variable(root: tk.Tk) -> None:
    app = _build(root)
    pairs = [
        (app.download_mode_combo, None),
        (app.audio_format_combo, app.audio_format_var),
        (app.video_format_combo, app.video_format_var),
        (app.output_format_combo, app.output_format_var),
        (app.download_cookies_combo, app.download_cookies_var),
    ]
    for widget, var in pairs:
        assert widget.winfo_exists()
        if var is not None:
            assert str(widget.cget("textvariable")) == str(var)
    assert app.subtitle_lang_combo.winfo_exists() and app.download_start_scale.winfo_exists()
    # the caption shortcut button is built but, as before, not shown until captions are found
    assert app.caption_shortcut_button.winfo_exists() and not app.caption_shortcut_button.winfo_manager()


def test_first_duration_moves_initially_disabled_sliders(root):
    from app.app import App

    app = _build(root)
    app.download_start_time_var.set("30")
    app.download_end_time_var.set("60")
    assert app.download_start_scale.instate(["disabled"])
    assert app.download_end_scale.instate(["disabled"])
    assert not app.download_start_scale.winfo_manager()  # no length yet: nothing to drag along
    App.set_download_duration(app, 120)
    assert app.download_start_scale.winfo_manager() == app.download_end_scale.winfo_manager() == "grid"
    assert app.download_start_scale.get() == 30
    assert app.download_end_scale.get() == 60
    App.set_download_duration(app, 0)
    assert not app.download_end_scale.winfo_manager()


def test_the_quality_boxes_are_grey_until_a_link_is_read(root):
    from app.app import App

    app = _build(root)
    combos = (app.audio_format_combo, app.video_format_combo)
    App.update_download_mode(app)
    assert all(combo.instate(["disabled"]) for combo in combos)
    for combo in combos:
        combo["values"] = ["one"]
    App.update_download_mode(app)
    assert all(str(combo.cget("state")) == "readonly" for combo in combos)
    app.download_mode_var.set("Audio")
    App.update_download_mode(app)
    assert str(app.audio_format_combo.cget("state")) == "readonly"
    assert app.video_format_combo.instate(["disabled"])


def test_the_table_heads_are_plain_capitalised_words(root):
    app = _build(root)
    heads = [app.download_tree.heading(c, "text") for c in app.download_tree["columns"]]
    assert heads == ["Title", "Link", "Format", "Status", "Progress", "Time"]


def test_the_quality_row_falls_back_to_more_lines_when_narrow(root: tk.Tk) -> None:
    app = _build(root, {"download_more_options_open": True})
    row: WrapRow = app.download_quality_row
    cells = [w for w in row.winfo_children() if w.winfo_manager() == "grid"]
    assert len(cells) == 3 and row.line_count == 1
    assert {int(c.grid_info()["row"]) for c in cells} == {0}
    one_line = sum(c.winfo_reqwidth() for c in cells) + 2 * 18
    row.reflow(one_line)  # exactly enough
    assert row.line_count == 1
    row.reflow(one_line - 1)
    assert row.line_count == 2
    assert [int(c.grid_info()["row"]) for c in cells] == [0, 0, 1]
    row.reflow(max(c.winfo_reqwidth() for c in cells))  # one cell per line
    assert row.line_count == 3
    row.reflow(one_line + 200)  # wide again: back to one line
    assert row.line_count == 1 and {int(c.grid_info()["row"]) for c in cells} == {0}


def test_a_cell_that_grows_later_wraps_the_after_download_row(root: tk.Tk) -> None:
    """The subtitle status label gets text after a lookup; the row must wrap then too,
    not only when the row itself resizes (review of f75f607f)."""
    app = _build(root, {"download_more_options_open": True}, width=960)
    row: WrapRow = app.download_after_row
    cell = app.subtitle_lang_combo.master
    assert row.line_count == 1
    # With the transcription checkbox gone the old example fits on one line on
    # some desktops. Size the probe for this font so only the second cell fits.
    other = next(w for w in row.winfo_children() if w is not cell)
    target = row.winfo_width() - cell.winfo_reqwidth() - other.winfo_reqwidth() // 2
    probe = ttk.Label(root, text="m" * 100)
    extra = round(100 * target / probe.winfo_reqwidth())
    probe.destroy()
    app.subtitle_status_var.set("m" * extra)
    root.update_idletasks()
    assert row.line_count > 1
    assert cell.winfo_x() + cell.winfo_reqwidth() <= row.winfo_width()
    app.subtitle_status_var.set("")
    root.update_idletasks()
    assert row.line_count == 1


@pytest.mark.parametrize("rtl", [False, True])
def test_wide_single_cell_does_not_push_other_line_outside(root, monkeypatch, rtl):
    monkeypatch.setattr(tabs.rtl_layout, "active", lambda: rtl)
    row = WrapRow(root)
    row.place(x=0, y=0, width=700)
    cells = [ttk.Frame(row, width=w, height=30) for w in (210, 190, 610)]
    for cell in cells:
        row.add(cell)
    root.update_idletasks()
    assert row.line_count == 2
    for cell in cells:
        assert 0 <= cell.winfo_x() <= row.winfo_width() - cell.winfo_reqwidth()


def test_the_format_lists_drop_down_wider_than_their_boxes(root: tk.Tk) -> None:
    """A format entry is longer than the Quality row's boxes: the drop-down list opens
    wider (a derived style's postoffset, set right before each post), while the plain
    TCombobox style, and so every other combobox, keeps Tk's default."""
    app = _build(root, {"download_more_options_open": True}, width=960)
    combo = app.audio_format_combo
    combo.configure(state="readonly")
    combo["values"] = ["251 | webm | medium | 130k | a:opus | 3.45MiB | extra long description"]
    combo.current(0)
    style = ttk.Style(root)
    assert str(combo.cget("style")).endswith(".TCombobox") and combo.cget("style") != "TCombobox"
    assert not style.lookup("TCombobox", "postoffset")
    # Key events and posting need a shown window.
    root.deiconify()
    root.geometry("+0+0")
    root.update()
    combo.tk.call("ttk::combobox::Post", str(combo))
    root.update()
    try:
        popdown = str(combo.tk.call("ttk::combobox::PopdownWindow", str(combo)))
        popdown_width = int(root.tk.call("winfo", "width", popdown))
    finally:
        combo.tk.call("ttk::combobox::Unpost", str(combo))
    offset = [int(v) for v in root.tk.splitlist(style.lookup(str(combo.cget("style")), "postoffset"))]
    assert offset[2] > 0, offset
    assert popdown_width >= combo.winfo_width() + offset[2] - 2, (popdown_width, combo.winfo_width(), offset)


def test_the_rows_follow_the_page_width(root: tk.Tk) -> None:
    """A narrow page wraps the quality row through Tk's own resize events; a wide page
    unwraps it again (the row must not request the one-line width, or the form would be
    clipped instead of resized and never wrap)."""
    app = _build(root, {"download_more_options_open": True})
    row: WrapRow = app.download_quality_row
    cells = [w for w in row.winfo_children() if w.winfo_manager() == "grid"]
    one_line = sum(c.winfo_reqwidth() for c in cells) + 2 * 18
    assert row.line_count == 1 and row.winfo_width() >= one_line
    page = app.page  # type: ignore[attr-defined]
    page.configure(width=one_line // 2)
    root.update_idletasks()
    assert row.line_count >= 2
    page.configure(width=WIDE)
    root.update_idletasks()
    assert row.line_count == 1
    # the form never asks for more than its widest cell on that row, so the page is never clipped
    assert row.winfo_reqwidth() < one_line


def test_transcript_slot_does_not_shrink_on_retry(root):
    app = _build(root)
    button = app.download_action_buttons["transcript"]
    width = button.winfo_reqwidth()
    button.configure(text="Transcribe")
    root.update_idletasks()
    assert button.winfo_reqwidth() == width
