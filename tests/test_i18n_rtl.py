"""Right-to-left catalogs on Windows: direction marks per line, the platform gate, plain() (no Tk root).

Tk draws every string with a left-to-right base direction, so a Persian line with a Latin word, a
number or a trailing ":" comes out in the wrong order. On Windows ``app.i18n`` wraps each line of
a right-to-left catalog's translation in RIGHT-TO-LEFT EMBEDDING ... POP DIRECTIONAL FORMATTING;
the English fallback and the pseudo-locale never get them, and macOS and Linux are not offered
right-to-left catalogs yet. Texts that leave the screen (log file, clipboard) go through
``plain()``. The platform is chosen with a patched ``sys.platform``; the marks are written here as
``chr(0x202B)`` / ``chr(0x202C)`` so a test never depends on the module's own constants.
Property tests: tests/test_i18n_rtl_properties.py.
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import i18n, rtl_shaping

RLE = chr(0x202B)
PDF = chr(0x202C)
NBSP = chr(0xA0)
LRE, LRO, RLO = chr(0x202A), chr(0x202D), chr(0x202E)
ISOLATES = {chr(c) for c in range(0x2066, 0x206A)}
RLM, LRM = chr(0x200F), chr(0x200E)

FA = {
    "Save": "ذخیره",
    "Interface language:": "زبان رابط:",
    "Saved {name}": "{name} ذخیره شد",
    "Model {model} ({size} GB)": "مدل {model} ({size} GB)",
    "First line.\n\nSecond line: {n} files\n{path}": "خط اول.\n\nخط دوم: {n} فایل\n{path}",
    "Indented": "  تورفته  ",
    "Broken {name}": "خراب {other}",
    "Already marked": RLE + "علامت‌دار" + PDF,
    "Latin only": "Whisper",
    "{n} file": ["{n} فایل", "{n} فایل"],
    "menu\x04Open": "باز کردن",
    "Status:\r\nready": "وضعیت:\r\nآماده",
}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(i18n, "_WARNED", set())
    monkeypatch.setattr(i18n, "_DOC_CACHE", {})
    monkeypatch.setattr(i18n, "_OS_LANGUAGE", [])
    monkeypatch.delenv(i18n.ENV_LANGUAGE, raising=False)
    i18n.set_language("en")
    yield
    i18n.set_language("en")


@pytest.fixture
def locales(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    folder = tmp_path / "locales"
    folder.mkdir()
    monkeypatch.setattr(i18n, "locales_dir", lambda: folder)
    return folder


def write_catalog(folder: Path, code: str, messages: dict[str, Any], status: str = "reviewed") -> None:
    lang = i18n.LANGUAGES_BY_CODE[code]
    doc = {"_meta": {"code": code, "name": lang.endonym, "direction": lang.direction,
                     "status": status, "plural": lang.plural}, "messages": messages}
    (folder / f"{code}.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def on(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    # "linux" here means Linux WITHOUT arabic-reshaper / python-bidi (the display shaping of
    # tests/test_rtl_shaping.py is off), the situation these tests describe.
    monkeypatch.setattr(rtl_shaping, "available", lambda: False)


@pytest.fixture
def fa_windows(locales: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_catalog(locales, "fa", FA)
    on(monkeypatch, "win32")
    assert i18n.set_language("fa") == "fa"


# --- R1 the marks ----------------------------------------------------------------------------------

def test_a_translated_line_is_wrapped(fa_windows: None) -> None:
    assert i18n.rtl_marks() is True
    assert i18n._("Save") == RLE + "ذخیره" + PDF
    # The trailing colon stays inside, so it is drawn at the left end of the Persian line.
    assert i18n._("Interface language:") == RLE + "زبان رابط:" + PDF


def test_placeholders_are_inside_the_marks(fa_windows: None) -> None:
    assert i18n._("Saved {name}", name="report.txt") == RLE + "report.txt ذخیره شد" + PDF
    assert i18n._("Model {model} ({size} GB)", model="large-v3", size=3) == \
        RLE + "مدل large-v3 (" + LRE + "3" + NBSP + "GB" + PDF + ")" + PDF


def test_each_line_gets_its_own_pair_and_empty_or_latin_lines_none(fa_windows: None) -> None:
    out = i18n._("First line.\n\nSecond line: {n} files\n{path}", n=3, path="C:/x/a.txt")
    assert out.split("\n") == [RLE + "خط اول." + PDF, "", RLE + "خط دوم: 3 فایل" + PDF, "C:/x/a.txt"]


def test_carriage_returns_stay_outside(fa_windows: None) -> None:
    assert i18n._("Status:\r\nready") == RLE + "وضعیت:" + PDF + "\r\n" + RLE + "آماده" + PDF


def test_edge_whitespace_stays_outside_so_strip_still_works(fa_windows: None) -> None:
    out = i18n._("Indented")
    assert out == "  " + RLE + "تورفته" + PDF + "  "
    assert out.strip() == RLE + "تورفته" + PDF


def test_pgettext_ngettext_translate_and_lazy_are_wrapped(fa_windows: None) -> None:
    assert i18n.pgettext("menu", "Open") == RLE + "باز کردن" + PDF
    assert i18n.ngettext("{n} file", "{n} files", 2) == RLE + "2 فایل" + PDF
    assert i18n.translate(i18n.N_("Save")) == RLE + "ذخیره" + PDF
    assert i18n.lazy("Saved {name}", name="a")() == RLE + "a ذخیره شد" + PDF


def test_a_line_without_a_right_to_left_letter_is_left_alone(fa_windows: None) -> None:
    assert i18n._("Latin only") == "Whisper"


def test_already_wrapped_text_is_not_wrapped_twice(fa_windows: None) -> None:
    assert i18n._("Already marked") == RLE + "علامت‌دار" + PDF
    once = i18n._("Saved {name}", name="x")
    assert i18n.embed_rtl(once) == once


def test_two_translated_texts_still_compare_equal(fa_windows: None) -> None:
    # A label stored on a widget and the same label built again (combobox maps, cookie "(off)").
    assert i18n._("Save") == i18n._("Save")
    assert i18n.pgettext("menu", "Open") in {i18n.pgettext("menu", "Open"): 1}


def test_english_fallback_gets_no_marks(fa_windows: None) -> None:
    assert i18n._("Not in the catalog") == "Not in the catalog"
    assert i18n._("Not in the catalog {x}", x="ی") == "Not in the catalog ی"
    # A translation whose placeholders do not fit falls back to the English text: no marks.
    assert i18n._("Broken {name}", name="n") == "Broken n"
    assert i18n.ngettext("{n} folder", "{n} folders", 2) == "2 folders"


def test_english_and_left_to_right_catalogs_get_no_marks(locales: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    on(monkeypatch, "win32")
    write_catalog(locales, "de", {"Save": "Speichern", "Saved {name}": "{name} gespeichert"})
    assert i18n._("Save") == "Save"
    i18n.set_language("de")
    assert i18n.rtl_marks() is False
    assert i18n._("Save") == "Speichern"
    assert i18n._("Saved {name}", name="ذخیره.txt") == "ذخیره.txt gespeichert"


def test_pseudo_locale_gets_no_marks(monkeypatch: pytest.MonkeyPatch) -> None:
    on(monkeypatch, "win32")
    i18n.set_language(i18n.PSEUDO_LOCALE)
    out = i18n._("Saved {name}", name="ذخیره")
    assert RLE not in out and PDF not in out and out.startswith("[")


@pytest.mark.parametrize("platform", ["linux"])
def test_no_marks_where_rtl_is_not_offered(locales: Path, monkeypatch: pytest.MonkeyPatch,
                                           platform: str) -> None:
    """Linux: an explicit fa still loads (translators), without the marks."""
    write_catalog(locales, "fa", FA)
    on(monkeypatch, platform)
    assert i18n.set_language("fa") == "fa"
    assert i18n.current_direction() == "rtl"
    assert i18n.rtl_marks() is False
    assert i18n._("Save") == "ذخیره"


def test_macos_gets_the_marks_like_windows(locales: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Checked with real clicks on macOS 10.15 (2026-10-26): CoreText joins the letters and the
    # embedding marks give each line its right-to-left base, as on Windows.
    write_catalog(locales, "fa", FA)
    on(monkeypatch, "darwin")
    assert i18n.set_language("fa") == "fa"
    assert i18n.rtl_marks() is True
    assert i18n._("Save") == RLE + "ذخیره" + PDF


def test_the_isolates_are_never_emitted(fa_windows: None) -> None:
    texts = [i18n._(k) for k in FA if "{" not in k and "\x04" not in k]
    texts.append(i18n._("First line.\n\nSecond line: {n} files\n{path}", n=1, path="p"))
    assert texts and not any(ISOLATES & set(t) for t in texts)


# --- embed_rtl / plain as functions ------------------------------------------------------------------

def test_plain_removes_the_embedding_marks_only() -> None:
    marked = LRE + "a" + PDF + RLE + "ب" + PDF + LRO + "c" + RLO + "d" + PDF
    assert i18n.plain(marked) == "aبcd"
    # Marks plain() does not own stay: RLM, LRM and the isolates (never emitted here).
    other = RLM + "x" + LRM + chr(0x2067) + "y" + chr(0x2069)
    assert i18n.plain(other) == other


def test_plain_of_the_marked_text_is_the_catalog_text(fa_windows: None) -> None:
    assert i18n.plain(i18n._("Saved {name}", name="report.txt")) == "report.txt ذخیره شد"
    assert i18n.plain(i18n._("First line.\n\nSecond line: {n} files\n{path}", n=2, path="p")) == \
        "خط اول.\n\nخط دوم: 2 فایل\np"


def test_a_line_of_two_wrapped_values_with_text_between_is_wrapped_as_a_whole() -> None:
    # "{a} ب {c}" filled with two translated values: starts with RLE and ends with PDF, but the
    # middle letter is outside both pairs, so the whole line still needs its own pair.
    line = RLE + "الف" + PDF + " ب " + RLE + "ج" + PDF
    assert i18n.embed_rtl(line) == RLE + line + PDF
    assert i18n.embed_rtl(RLE + line + PDF) == RLE + line + PDF


# --- R2 the platform gate ----------------------------------------------------------------------------

def test_rtl_is_ready_on_windows_and_macos_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    assert i18n.RTL_LAYOUT_READY is None  # decided by the platform, not forced
    assert i18n.RTL_PLATFORMS == frozenset({"win32", "darwin"})
    for platform, ready in (("win32", True), ("darwin", True), ("linux", False)):
        on(monkeypatch, platform)
        assert i18n.rtl_layout_ready() is ready, platform


@pytest.mark.parametrize("platform,listed", [
    ("win32", ["en", "de", "ar", "fa", "he"]), ("darwin", ["en", "de", "ar", "fa", "he"]),
    ("linux", ["en", "de"]),
])
def test_picker_offers_rtl_catalogs_on_windows_and_macos(locales: Path, monkeypatch: pytest.MonkeyPatch,
                                                         platform: str, listed: list[str]) -> None:
    for code in ("de", "ar", "fa", "he"):
        write_catalog(locales, code, {}, status="machine")
    on(monkeypatch, platform)
    assert [lang.code for lang in i18n.available_languages()] == listed


@pytest.mark.parametrize("platform,chosen", [("win32", "fa"), ("darwin", "fa"), ("linux", "en")])
def test_auto_takes_a_reviewed_rtl_catalog_only_where_it_is_offered(
        locales: Path, monkeypatch: pytest.MonkeyPatch, platform: str, chosen: str) -> None:
    write_catalog(locales, "fa", FA, status="reviewed")
    on(monkeypatch, platform)
    statuses = i18n.catalog_statuses()
    assert i18n.resolve_language("auto", os_language="fa-IR", available=statuses) == chosen
    # An explicit code still loads it everywhere (translators checking their work).
    assert i18n.resolve_language("fa", os_language=None, available=statuses) == "fa"


def test_forcing_the_flag_wins_over_the_platform(locales: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_catalog(locales, "he", {}, status="reviewed")
    on(monkeypatch, "win32")
    monkeypatch.setattr(i18n, "RTL_LAYOUT_READY", False)
    assert i18n.rtl_layout_ready() is False
    assert i18n.resolve_language("auto", os_language="he", available=i18n.catalog_statuses()) == "en"
    on(monkeypatch, "linux")
    monkeypatch.setattr(i18n, "RTL_LAYOUT_READY", True)
    assert i18n.rtl_layout_ready() is True
    assert i18n.resolve_language("auto", os_language="he", available=i18n.catalog_statuses()) == "he"


# --- R3 texts that leave the screen -------------------------------------------------------------------

def test_app_log_writes_the_plain_text_to_the_log_file(fa_windows: None,
                                                       caplog: pytest.LogCaptureFixture) -> None:
    from app.app import App

    log = logging.getLogger("test.rtl.ui")
    msg = i18n._("Saved {name}", name="report.txt")
    assert RLE in msg
    with caplog.at_level(logging.INFO, logger="test.rtl.ui"):
        App.log(SimpleNamespace(_ui_logger=log, txt=None), msg)  # type: ignore[arg-type]
    assert [r.getMessage() for r in caplog.records] == ["report.txt ذخیره شد"]
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="test.rtl.ui"):  # not a text: logged as before
        App.log(SimpleNamespace(_ui_logger=log, txt=None), RuntimeError("boom"))  # type: ignore[arg-type]
    assert [r.getMessage() for r in caplog.records] == ["boom"]


def test_a_lost_notice_is_logged_plain(fa_windows: None, monkeypatch: pytest.MonkeyPatch,
                                       caplog: pytest.LogCaptureFixture) -> None:
    import tkinter as tk

    from app.widgets import notice

    class _Gone:
        def post(self, *_a: Any) -> None:
            raise tk.TclError("window closing")

    monkeypatch.setattr(notice, "host_for", lambda _w: _Gone())
    with caplog.at_level(logging.INFO, logger=notice.logger.name):
        notice.notify(object(), i18n._("Save"))  # type: ignore[arg-type]
    assert any(r.getMessage().endswith(": ذخیره") for r in caplog.records)
    assert not any(RLE in r.getMessage() or PDF in r.getMessage() for r in caplog.records)


def test_viewer_notice_failure_is_logged_plain(fa_windows: None, monkeypatch: pytest.MonkeyPatch,
                                               caplog: pytest.LogCaptureFixture) -> None:
    from app.dialogs import transcript_viewer as tv

    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("no window")

    monkeypatch.setattr(tv, "notify", boom)
    with caplog.at_level(logging.WARNING, logger=tv.logger.name):
        tv.TranscriptViewer._notice_quietly(object(), i18n._("Save"), "info")  # type: ignore[arg-type]
    assert [r.getMessage() for r in caplog.records] == ["Could not show the notice: ذخیره"]


class _Clip:
    def __init__(self, data: str = "") -> None:
        self.data = data
        self.clip: list[str] = []

    def get(self, *_a: Any) -> str:
        return self.data

    def clipboard_clear(self) -> None:
        self.clip.clear()

    def clipboard_append(self, text: str) -> None:
        self.clip.append(text)


def test_console_copy_all_copies_plain_text(fa_windows: None) -> None:
    from app.widgets import console

    txt = _Clip("Started\n" + i18n._("Saved {name}", name="a.srt"))
    console._copy_all(txt)  # type: ignore[arg-type]
    assert txt.clip == ["Started\na.srt ذخیره شد"]


def test_network_log_copy_is_plain_text(fa_windows: None) -> None:
    from app.widgets.offline_status import NetworkLogWindow

    def noop(*_a: Any, **_kw: Any) -> None:
        return None

    win = _Clip()
    win.winfo_exists = lambda: True  # type: ignore[attr-defined]
    win.text = SimpleNamespace(configure=noop, delete=noop, insert=noop)  # type: ignore[attr-defined]
    win.verify_button = SimpleNamespace(configure=noop)  # type: ignore[attr-defined]
    win._verifying = False  # type: ignore[attr-defined]
    win._show_answer = noop  # type: ignore[attr-defined]
    win.content = lambda: i18n._("Save") + "\n  12:00  " + i18n._("Interface language:")  # type: ignore[attr-defined]
    NetworkLogWindow.refresh(win)  # type: ignore[arg-type]
    NetworkLogWindow.copy_all(win)  # type: ignore[arg-type]
    assert win.clip == ["ذخیره\n  12:00  زبان رابط:"]
    win.content = lambda: i18n._("Saved {name}", name="later.txt")  # type: ignore[attr-defined]
    NetworkLogWindow.copy_all(win)  # type: ignore[arg-type]
    assert win.clip == ["ذخیره\n  12:00  زبان رابط:"]


def test_every_row_of_a_wrapped_line_starts_right_to_left() -> None:
    """Tk wraps a label at any space and draws each row alone: a row without its own mark shows its
    words around a Latin word in the wrong order and its full stop on the wrong side."""
    text = ("این مدل با موتور محلی transformers اجرا می‌شود (حدود 3.5 GB) و گزینه‌های "
            "Google Cloud Speech to Text را نادیده می‌گیرد.")
    out = i18n.embed_rtl(text)
    assert all(word.startswith(RLE) for word in out.split(" "))
    assert "Google" + NBSP + "Cloud" + NBSP + "Speech" + NBSP + "to" + NBSP + "Text" in out
    assert i18n.plain(out) == text
    assert i18n.embed_rtl(out) == out


def test_a_long_latin_phrase_may_still_wrap() -> None:
    phrase = "one two three four five six seven eight nine ten"
    assert phrase in i18n.embed_rtl("متن " + phrase + " پایان")


def test_a_number_or_a_dash_after_a_latin_word_stays_beside_it() -> None:
    """Windows drew "talk60.mp4 ... 54% done" as "54% done ... talk60.mp4": the name went to the
    far end of the line. The mark after it is invisible, and plain() takes it out again."""
    divider = RLE * 2 + chr(0x200F) + PDF * 2
    for text, mark in (("Team meeting.mp3: 54% انجام شد", "mp3:" + divider), ("فایل talk60.mp4 — 12 دقیقه", "mp4" + divider)):
        out = i18n.embed_rtl(text)
        assert mark + " " + RLE in out
        assert i18n.plain(out) == text
    assert divider not in i18n.embed_rtl("Team meeting.mp3: در 53% لغو شد همین حالا")


def test_a_symbol_goes_last_beside_a_right_to_left_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tk draws a symbol of another font as a piece of its own, from left to right: last in the
    string is where a right-to-left line begins on the screen."""
    text = i18n.embed_rtl("لغو شد")
    monkeypatch.setattr(i18n, "_STATE", i18n._Catalog("fa", {}, 2, i18n._one_other, "rtl", rtl_marks=True))
    assert i18n.with_mark("⊘", text) == text + " ⊘"
    assert i18n.with_mark("⊘", "cancelled") == "⊘ cancelled"  # not translated yet
    assert i18n.with_mark("▸", text) == text + " ◂"  # a closed section points to its words
    assert i18n.with_mark("▾", text) == text + " ▾"
    assert i18n.with_mark("▸", "More") == "▸ More"
    assert i18n.closed_mark(i18n.embed_rtl("جزئیات ▸")) == i18n.embed_rtl("جزئیات ◂")
    assert i18n.closed_mark("Show details ▸") == "Show details ▸"
    monkeypatch.setattr(i18n, "_STATE", i18n._Catalog("en", {}, 2, i18n._one_other, "ltr"))
    assert i18n.with_mark("⊘", "cancelled") == "⊘ cancelled"


def test_a_single_row_is_never_longer_than_tk_draws_in_one_piece(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(i18n, "_STATE", i18n._Catalog("fa", {}, 2, i18n._one_other, "rtl", rtl_marks=True))
    monkeypatch.setattr(i18n.sys, "platform", "win32")
    short = i18n.embed_rtl("فایل talk60.mp4 — 12 دقیقه")
    assert i18n.plain(i18n.one_row(short)) == i18n.plain(short)
    assert i18n.one_row("finished") == "finished"
    row = i18n.one_row(i18n.embed_rtl("این یک پیام بسیار طولانی است و " * 20))
    assert len(row.encode("utf-8")) <= i18n._ROW_BYTES
    assert row.startswith(RLE) and row.endswith("…" + PDF)
    assert i18n.plain(row).startswith("این یک پیام")


def test_a_wrapped_right_to_left_row_stays_within_what_tk_draws_in_one_piece(monkeypatch: pytest.MonkeyPatch) -> None:
    """A longer row came out with its last words at its beginning."""
    monkeypatch.setattr(i18n.sys, "platform", "win32")
    limit = i18n.longest_row(lambda text: 7 * len(i18n.plain(text)))
    shown = i18n.embed_rtl("امروز دربارهٔ یک موضوع مهم صحبت می‌کنیم که خیلی‌ها دربارهٔ آن سؤال دارند " * 3)
    row = ""
    for word in shown.split(" "):  # wrapped like Tk does
        if 7 * len(i18n.plain(row + word)) > limit:
            assert 100 < len(row.encode("utf-8")) <= i18n._ROW_BYTES
            row = ""
        row += word + " "
    monkeypatch.setattr(i18n.sys, "platform", "linux")
    assert i18n.longest_row(len) == 0


@pytest.mark.parametrize("line, address", [
    ("نشانی را با  ?token=YOURPASSWORD  باز کنید", "?token=YOURPASSWORD"),
    ("العنوان يبدأ بـ https:// دائما", "https://"),
    ("הכתובת (מתחילה ב-https://)", "https://"),
    ("یہ پتہ http://192.168.1.5:8765/?token=a کھولیں۔", "http://192.168.1.5:8765/?token=a"),
    ("ببینید: https://x.org/a_(b)?c=1&d=2.", "https://x.org/a_(b)?c=1&d=2"),
])
def test_an_address_in_a_right_to_left_sentence_keeps_its_order(line: str, address: str) -> None:
    out = i18n.embed_rtl(line)
    assert chr(0x202A) + address + PDF in out
    assert i18n.plain(out) == line and i18n.embed_rtl(out) == out


@pytest.mark.parametrize("line", ["آیا می‌خواهید؟ a=b", "چرا?", "نسبت 3:4 // تمام", "Anna: سلام"])
def test_a_sentence_without_an_address_gets_no_mark_for_one(line: str) -> None:
    assert chr(0x202A) not in i18n.embed_rtl(line)


@pytest.mark.parametrize("address", ["?token=YOURPASSWORD", "https://", "http://192.168.1.5:8765/?a=1"])
def test_an_address_keeps_its_order_on_linux(address: str) -> None:
    pytest.importorskip("arabic_reshaper")
    pytest.importorskip("bidi")
    from app import rtl_shaping

    line = f"نشانی {address} را باز کنید"
    shown = rtl_shaping.visual(line)
    assert address in shown and rtl_shaping.logical(shown) == line


@pytest.mark.parametrize("line, path", [
    ("4 فایل خروجی در /home/me/Downloads ذخیره شد", "/home/me/Downloads"),
    ("/home/me ساخته شد", "/home/me"),
    ("پوشه: ~/Music/new.srt", "~/Music/new.srt"),
    ("پوشه («/tmp») باز نشد", "/tmp"),
    ("در /home/me/Downloads/ تمام", "/home/me/Downloads/"),
    ("در /home/me/Downloads/", "/home/me/Downloads/"),
    ("در /home/me/Downloads، تمام", "/home/me/Downloads"),
    ("در /home/me/؛ تمام", "/home/me/"),
    ("در /home/me؟", "/home/me"),
    ("«/home/me/a.srt»، باز شد", "/home/me/a.srt"),
    ("فایل /home/me/a(1).srt.", "/home/me/a(1).srt"),
])
def test_a_path_keeps_its_first_slash_on_linux(line: str, path: str) -> None:
    pytest.importorskip("arabic_reshaper")
    pytest.importorskip("bidi")
    from app import rtl_shaping

    shown = rtl_shaping.visual(line, logical_input=True)
    assert path in shown and "/" not in shown.replace(path, "")
    assert rtl_shaping.logical(shown) == line
    assert path in "".join(row.shown for row in rtl_shaping.rows(line))


@pytest.mark.parametrize("line, shown", [("سلام / a", "a / "), ("و/یا", "/"), ("نسبت 24/7 است", " 24/7 "),
                                         ("در /home/رضا/new ذخیره شد", "/home/ ")])
def test_a_slash_that_begins_no_path_stays_as_it_was_on_linux(line: str, shown: str) -> None:
    pytest.importorskip("arabic_reshaper")
    pytest.importorskip("bidi")
    from app import rtl_shaping

    assert shown in rtl_shaping.visual(line, logical_input=True)
    assert rtl_shaping._forced(line, "R") == line


@pytest.mark.parametrize("line, sign", [("زیرنویس کوتاه (.srt)", "(.srt)"), ("فایل .docx ذخیره شد", " .docx "),
                                        ("جایگزینی (⇧⌘F)", "(⇧⌘F)"),
                                        ("پیش‌نمایش جابه‌جایی -2.870 ثانیه‌ای", "-2.870"),
                                        ("جابه‌جایی +0.250 ثانیه", "+0.250")])
def test_an_ending_and_a_mac_key_keep_their_first_sign_on_linux(line: str, sign: str) -> None:
    pytest.importorskip("arabic_reshaper")
    pytest.importorskip("bidi")
    from app import rtl_shaping

    shown = rtl_shaping.visual(line, logical_input=True)
    assert sign in shown and rtl_shaping.logical(shown) == line


def test_a_path_keeps_its_slashes_where_marks_are_used():
    """macOS showed "Users/me/in/": the first slash went to the other end of the path."""
    def embedded(path):
        return "\u202a" + path + "\u202c"

    line = i18n.embed_rtl("2 فایل خروجی در /Users/me/in ذخیره شد")
    assert embedded("/Users/me/in") in line and i18n.plain(line) == "2 فایل خروجی در /Users/me/in ذخیره شد"
    assert embedded("/Users/me/in") in i18n.one_row(line)
    assert embedded("~/Music/") in i18n.embed_rtl("در ~/Music/، تمام")
    assert "\u202a" not in i18n.embed_rtl("و/یا در 1/2 مانده")
    assert "(" + embedded("⇧⌘F") + ")" in i18n.embed_rtl("جستجو و جایگزینی (⇧⌘F)")
    assert "(" + embedded(".srt") + ")" in i18n.embed_rtl("زیرنویس کوتاه (.srt)")
    assert embedded("-2.870") in i18n.embed_rtl("پیش‌نمایش جابه‌جایی -2.870 ثانیه‌ای")
    assert "\u202a" not in i18n.embed_rtl("فایل talk.srt آماده است.")
    assert "\u202a" not in i18n.embed_rtl("بین 5-10 ثانیه")
