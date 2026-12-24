"""Per-script fonts for file names and transcript lines (app.theme.script_fonts).

Samples are CLDR autonyms and territory names (the names the languages give themselves), one or
more per writing system of the caption-language list.
"""
from __future__ import annotations

import logging
import re
import sys
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

import pytest

from app.domain.languages import SUBTITLE_LANGUAGES
from app.theme import script_fonts, tokens

ZWJ = chr(0x200D)
SRI_LANKA = "ශ්" + ZWJ + "රී ලංකාව"  # Sinhala conjunct joined by ZERO WIDTH JOINER

# (language code, sample, expected font key)
SAMPLES = [
    ("hi", "हिन्दी", "indic"),
    ("mr", "मराठी", "indic"),
    ("ne", "नेपाली", "indic"),
    ("bn", "বাংলা", "indic"),
    ("gu", "ગુજરાતી", "indic"),
    ("pa", "ਪੰਜਾਬੀ", "indic"),
    ("ta", "தமிழ்", "indic"),
    ("te", "తెలుగు", "indic"),
    ("kn", "ಕನ್ನಡ", "indic"),
    ("ml", "മലയാളം", "indic"),
    ("si", "සිංහල", "sinhala"),
    ("si", SRI_LANKA, "sinhala"),
    ("my", "မြန်မာ", "myanmar"),
    ("th", "ไทย", "thai"),
    ("lo", "ລາວ", "lao"),
    ("km", "ខ្មែរ", "khmer"),
    ("ja", "日本語", "ja"),
    ("zh-Hans,zh-CN", "中文（简体）", "zh-hans"),
    ("zh-Hant,zh-TW", "中文（繁體）", "zh-hant"),
    ("ko", "한국어", None),
    ("ru", "русский", None),
    ("el", "Ελληνικά", None),
    ("hy", "հայերեն", None),
    ("ka", "ქართული", None),
    ("am", "አማርኛ", None),
    ("ar", "العربية", None),
    ("fa", "فارسی", None),
    ("iw", "עברית", None),
    ("en", "English", None),
    ("vi", "Tiếng Việt", None),
    ("yo", "Èdè Yorùbá", None),
]


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """Pretend to run on Windows with every family of the table installed (the set can be edited)."""
    installed = set(tokens.FONT_FAMILIES_WINDOWS.values())
    monkeypatch.setattr(script_fonts, "_on_windows", lambda: True)
    monkeypatch.setattr(script_fonts, "installed_families", lambda _w: frozenset(installed))
    monkeypatch.setattr(script_fonts, "_missing_logged", set())
    return installed


@pytest.fixture
def root():
    r = tk.Tk()
    r.withdraw()
    try:
        yield r
    finally:
        r.destroy()


# ------------------------------------------------------------------ choosing a font

@pytest.mark.parametrize(("language", "text", "key"), SAMPLES)
def test_font_key_per_writing_system(language: str, text: str, key: str | None) -> None:
    assert script_fonts.font_key(text, language) == key
    # File names wrap the name in Latin; the script still decides.
    assert script_fonts.font_key(f"interview_{text}.mp4", language) == key


def test_every_language_of_the_list_with_a_special_script_is_sampled() -> None:
    codes = {c.split(",")[0] for _name, c in SUBTITLE_LANGUAGES if c}
    special = {"hi", "mr", "ne", "bn", "gu", "pa", "ta", "te", "kn", "ml", "si", "my", "th", "lo", "km",
               "ja", "zh-Hans", "zh-Hant"}
    assert special <= codes, "the caption-language list lost a language this test covers"
    sampled = {lang.split(",")[0] for lang, _text, key in SAMPLES if key is not None}
    assert special == sampled


def test_kana_makes_han_japanese_without_a_language() -> None:
    assert script_fonts.font_key("にほんご") == "ja"
    assert script_fonts.font_key("日本語のテスト") == "ja"
    assert script_fonts.font_key("日本語のテスト", "zh") == "ja"


@pytest.mark.parametrize(("language", "key"), [
    ("zh", "zh-hans"), ("zh-CN", "zh-hans"), ("zh_Hans", "zh-hans"), ("zh-Hant", "zh-hant"),
    ("zh-TW", "zh-hant"), ("zh-HK", "zh-hant"), ("yue", "zh-hant"), ("ja", "ja"), ("JA", "ja"),
    ("ko", None), ("", None), (None, None), ("auto", None),
])
def test_han_without_kana_follows_the_language(language: str | None, key: str | None) -> None:
    assert script_fonts.font_key("中文", language) == key


def test_the_script_with_most_characters_wins_and_ties_are_stable() -> None:
    assert script_fonts.text_script("ไทย ไทย မြန်") == "thai"
    assert script_fonts.text_script("ไ မ") == "myanmar"  # tie: the taller marks first
    assert script_fonts.text_script("ไ မ") == script_fonts.text_script("မ ไ")


@pytest.mark.parametrize(("cp", "script"), [
    (0x08FF, None), (0x0900, "indic"), (0x0D7F, "indic"), (0x0D80, "sinhala"), (0x0DFF, "sinhala"),
    (0x0E00, "thai"), (0x0E7F, "thai"), (0x0E80, "lao"), (0x0F00, None), (0x1000, "myanmar"),
    (0x109F, "myanmar"), (0x10A0, None), (0x1780, "khmer"), (0x3040, "kana"), (0x4E00, "han"),
    (0x9FFF, "han"), (0xAC00, None), (0x20000, "han"), (0x0041, None), (0x0627, None),
])
def test_script_of_range_edges(cp: int, script: str | None) -> None:
    assert script_fonts.script_of(chr(cp)) == script


def test_only_sinhala_myanmar_and_han_get_a_font_of_their_own() -> None:
    # Indic scripts, Thai, Lao and Khmer fit Segoe UI's line; a font of their own would only make
    # Tk draw whole lines as one run, which it cuts every 200 bytes (see the module docstring).
    ranges = {s for _a, _b, s in script_fonts._RANGES} - {"kana", "han"}
    assert ranges == {"indic", "sinhala", "myanmar", "thai", "lao", "khmer"}
    assert set(tokens.FONT_FAMILIES_WINDOWS) == {"ui", "sinhala", "myanmar", "ja", "zh-hans", "zh-hant"}


def test_family_for_on_windows(windows: set[str]) -> None:
    assert script_fonts.family_for("မြန်မာ", installed=windows) == "Myanmar Text"
    assert script_fonts.family_for(SRI_LANKA, installed=windows) == "Nirmala UI"
    assert script_fonts.family_for("中文", "zh-TW", installed=windows) == "Microsoft JhengHei UI"
    assert script_fonts.family_for("English", installed=windows) is None
    for text in ("हिन्दी", "ไทย", "ລາວ", "ខ្មែរ", "தமிழ்"):
        assert script_fonts.family_for(text, installed=windows) is None, text


def test_a_missing_font_keeps_the_default_and_is_logged_once(
        windows: set[str], caplog: pytest.LogCaptureFixture) -> None:
    windows.discard("Myanmar Text")
    with caplog.at_level(logging.INFO, logger="app.theme.script_fonts"):
        assert script_fonts.family_for("မြန်မာ", installed=windows) is None
        assert script_fonts.family_for("interview_မြန်မာ.mp4", installed=windows) is None
    assert [r.getMessage() for r in caplog.records].count(
        "Font 'Myanmar Text' is not installed; myanmar text keeps the default font") == 1
    assert script_fonts.family_for("සිංහල", installed=windows) == "Nirmala UI"


def test_other_platforms_keep_their_fonts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(script_fonts, "_on_windows", lambda: False)
    assert script_fonts.family_for("မြန်မာ", installed={"Myanmar Text"}) is None


# ------------------------------------------------------------------------- tk.Text

def _font_of_line(text: tk.Text, line: int) -> str | None:
    names = [t for t in text.tag_names(f"{line}.0") if t.startswith("script-font-")]
    return str(text.tag_cget(names[0], "font")) if names else None


def test_text_box_gets_a_proportional_font_and_per_line_script_fonts(windows: set[str], root: tk.Tk) -> None:
    text = tk.Text(root)
    assert script_fonts.use_text_font(text)
    # The family that was asked for; a resolved Font would report the stand-in on a machine
    # without Segoe UI (the table is installed only in the fake above).
    assert root.tk.splitlist(str(text.cget("font")))[0] == "Segoe UI"
    assert int(text.cget("spacing1")) == int(text.cget("spacing3")) == tokens.TEXT_LINE_GAP > 0
    text.insert("1.0", "\n".join(["English line", "မြန်မာ", SRI_LANKA, "हिन्दी", "日本語", "ไทย"]))
    script_fonts.tag_script_lines(text, language="ja")
    assert _font_of_line(text, 1) is None
    assert "Myanmar Text" in str(_font_of_line(text, 2))
    assert "Nirmala UI" in str(_font_of_line(text, 3))
    assert _font_of_line(text, 4) is None  # Hindi: Segoe UI's line fits it
    assert "Yu Gothic UI" in str(_font_of_line(text, 5))
    assert _font_of_line(text, 6) is None  # Thai: likewise
    # A short line is one piece: the tag covers the whole line, so the line gets that font's height.
    tag = next(t for t in text.tag_names("2.0") if t.startswith("script-font-"))
    assert [str(i) for i in text.tag_ranges(tag)] == ["2.0", text.index("2.end")]


@pytest.mark.parametrize("lines", [14, 12, 6, 2])
def test_text_box_keeps_its_pixel_height(windows: set[str], root: tk.Tk, lines: int) -> None:
    # Taller lines at the same line count pushed the Live tab's buttons below a 900-pixel window.
    text = tk.Text(root, height=lines)
    before = text.winfo_reqheight()
    assert script_fonts.use_text_font(text)
    after = text.winfo_reqheight()
    line = tkfont.Font(root=root, font=text.cget("font")).metrics("linespace") + 2 * tokens.TEXT_LINE_GAP
    assert before - line < after <= before
    assert 1 <= int(text.cget("height")) <= lines


def test_retagging_follows_edits(windows: set[str], root: tk.Tk) -> None:
    text = tk.Text(root)
    text.insert("1.0", "မြန်မာ\nEnglish")
    script_fonts.tag_script_lines(text)
    assert _font_of_line(text, 1) is not None
    text.delete("1.0", "1.end")
    text.insert("1.0", "now Latin")
    text.insert("2.0", "සිංහල ")
    script_fonts.tag_script_lines(text)
    assert _font_of_line(text, 1) is None
    assert "Nirmala UI" in str(_font_of_line(text, 2))


def _script_tags(text: tk.Text, index: str) -> list[str]:
    return [t for t in text.tag_names(index) if t.startswith("script-font-")]


def test_retagging_drops_tags_that_typed_characters_inherited(windows: set[str], root: tk.Tk) -> None:
    text = tk.Text(root)
    text.insert("1.0", "မမ")
    script_fonts.tag_script_lines(text)
    text.insert("1.1", "abc")  # typed between tagged characters: inherits the Myanmar tag
    text.delete("1.4")
    text.delete("1.0")
    assert text.get("1.0", "1.end") == "abc" and _script_tags(text, "1.0")
    script_fonts.tag_script_lines(text)
    assert _script_tags(text, "1.0") == []
    text.delete("1.0", "end")
    text.insert("1.0", "မမ")
    script_fonts.tag_script_lines(text)
    text.insert("1.1", "සිංහලසිංහල")  # now mostly Sinhala, all of it inherited the Myanmar tag
    script_fonts.tag_script_lines(text)
    assert _script_tags(text, "1.0") == ["script-font-Nirmala_UI"]


def test_appending_tags_only_the_new_lines(windows: set[str], root: tk.Tk) -> None:
    text = tk.Text(root)
    text.insert("end", "မြန်မာ\n")
    script_fonts.tag_script_lines(text)
    start = text.index("end-1c")
    text.insert("end", "සිංහල\n")
    script_fonts.tag_script_lines(text, start, "end")
    assert "Myanmar Text" in str(_font_of_line(text, 1))
    assert "Nirmala UI" in str(_font_of_line(text, 2))


# Tk on Windows draws a run of one font in pieces of about 200 bytes, cut anywhere: a tagged
# line must reach Tk in pieces under that size, each cut after a space or between clusters.
_CLUSTER_ALPHABET = (
    ["ශ", "ර", "ක", "ල", "ං", "ා", "ි", "ී", "්", ZWJ]           # Sinhala letters, signs, al-lakuna
    + ["မ", "ြ", "န", "်", "ာ", chr(0x1039), "က"]                  # Myanmar, incl. the stacking virama
    + ["ខ", "្", "ម", "ែ", "រ"]                                    # Khmer, incl. coeng
    + ["क", "्", "ष", "ि"]                                          # Devanagari
    + ["เ", "ก", "ไ", "ท", "ย"]                                    # Thai, incl. vowels written first
    + ["中", "文", " ", "_", "a", chr(0x1F600)]                     # Han, space, ASCII, outside the BMP
)


def _tk_size(s: str) -> int:
    return sum(script_fonts._tk_bytes(c) for c in s)


def _cut_is_safe(line: str, j: int) -> bool:
    return line[j - 1].isspace() or script_fonts._cluster_boundary(line, j)


def test_run_pieces_are_lossless_small_and_cut_between_clusters() -> None:
    import random

    rng = random.Random(242)
    forced = 0
    for _ in range(600):
        line = "".join(rng.choice(_CLUSTER_ALPHABET) for _ in range(rng.randrange(0, 400)))
        pieces = script_fonts.run_pieces(line)
        assert "".join(line[a:b] for a, b in pieces) == line  # nothing lost or reordered
        assert all(a < b for a, b in pieces) and [a for a, _b in pieces[1:]] == [b for _a, b in pieces[:-1]]
        for a, b in pieces:
            assert _tk_size(line[a:b]) <= script_fonts.RUN_BYTES
        for _a, b in pieces[:-1]:
            if not _cut_is_safe(line, b):
                # Only allowed when no safe cut exists in the whole piece (one endless cluster).
                a = next(a for a, bb in pieces if bb == b)
                assert not any(_cut_is_safe(line, j) for j in range(a + 1, b)), (line, b)
                forced += 1
    assert forced < 30  # random marks make a few unsplittable clusters; real text has none


def test_run_pieces_prefer_spaces_and_respect_clusters() -> None:
    sri = "ශ්" + ZWJ + "රී"  # 15 bytes, one cluster
    line = (sri + " ") * 20
    pieces = script_fonts.run_pieces(line)
    assert len(pieces) > 1 and all(line[b - 1] == " " for _a, b in pieces[:-1])
    for prefix in ("", "a", "ab", "abc", "abcd"):  # shift where the byte limit falls
        nospace = prefix + sri * 30  # no space at all: cut between the conjuncts, never inside one
        cuts = [b for _a, b in script_fonts.run_pieces(nospace)[:-1]]
        assert cuts and all((b - len(prefix)) % len(sri) == 0 for b in cuts)
        khmer = prefix + "ខ្មែរ" * 40  # two syllables, ខ្មែ + រ; the coeng (U+17D2) stacks the next consonant
        cuts = [b for _a, b in script_fonts.run_pieces(khmer)[:-1]]
        assert cuts and all(khmer[b - 1] != chr(0x17D2) and (b - len(prefix)) % 5 in (0, 4) for b in cuts)
    # Explicit clusters (not the module's own rule): a cut never follows a Thai vowel written
    # before its consonant, a Myanmar stacking virama or a Devanagari virama.
    virama = {"thai": "", "myanmar": chr(0x1039), "hindi": "्"}
    for prefix in ("", "a", "ab", "abc"):  # shift where the byte limit falls
        thai = prefix + "เกไท" * 60
        cuts = [b for _a, b in script_fonts.run_pieces(thai)[:-1]]
        assert cuts and all(thai[b - 1] not in "เไ" for b in cuts)
        myanmar = prefix + ("က" + virama["myanmar"] + "ကမ") * 60
        cuts = [b for _a, b in script_fonts.run_pieces(myanmar)[:-1]]
        assert cuts and all(myanmar[b - 1] != virama["myanmar"] for b in cuts)
        hindi = prefix + "क्ष" * 80
        cuts = [b for _a, b in script_fonts.run_pieces(hindi)[:-1]]
        assert cuts and all(hindi[b - 1] != virama["hindi"] and hindi[b] != virama["hindi"] for b in cuts)
        sinhala = prefix + "ක්ෂ" * 80  # al-lakuna without a joiner: still kept with what follows
        cuts = [b for _a, b in script_fonts.run_pieces(sinhala)[:-1]]
        assert cuts and all(sinhala[b - 1] != chr(0x0DCA) for b in cuts)
    assert script_fonts.run_pieces("") == []
    assert script_fonts.run_pieces("short") == [(0, 5)]


def test_tk_index_counts_an_astral_character_by_tk_version() -> None:
    line = "a" + chr(0x1F600) + "b"
    assert script_fonts._tk_index(line, 3) == 4              # Tk 8.6: two UTF-16 halves
    assert script_fonts._tk_index(line, 3, tk_major=9) == 3  # Tk 9: one character
    assert script_fonts._tk_index(line, 1, tk_major=9) == script_fonts._tk_index(line, 1) == 1


def test_long_lines_are_tagged_in_alternating_pieces(windows: set[str], root: tk.Tk) -> None:
    text = tk.Text(root)
    sri = "ශ්" + ZWJ + "රී "
    line = sri * 30 + chr(0x1F600) + sri * 10  # an emoji: Tk 8.6 counts it as two characters, Tk 9 as one
    text.insert("1.0", line + "\nEnglish")
    script_fonts.tag_script_lines(text)
    ranges = []
    for tag in ("script-font-Nirmala_UI", "script-font-Nirmala_UI-b"):
        r = [str(i) for i in text.tag_ranges(tag)]
        ranges += list(zip(r[::2], r[1::2]))
    ranges.sort(key=lambda p: int(p[0].split(".")[1]))
    assert len(ranges) == len(script_fonts.run_pieces(line)) > 1
    assert ranges[0][0] == "1.0" and ranges[-1][1] == text.index("1.end")
    for (_a, b), (c, _d) in zip(ranges, ranges[1:]):
        assert b == c  # contiguous: every character in exactly one piece
    for a, b in ranges:
        assert _tk_size(text.get(a, b)) <= script_fonts.RUN_BYTES
    assert text.tag_cget("script-font-Nirmala_UI", "font") == text.tag_cget("script-font-Nirmala_UI-b", "font")


def test_text_box_unchanged_off_windows(monkeypatch: pytest.MonkeyPatch, root: tk.Tk) -> None:
    monkeypatch.setattr(script_fonts, "_on_windows", lambda: False)
    monkeypatch.setattr(script_fonts.sys, "platform", "linux")
    text = tk.Text(root)
    before = str(text.cget("font"))
    assert not script_fonts.use_text_font(text)
    text.insert("1.0", "မြန်မာ")
    script_fonts.tag_script_lines(text)
    assert str(text.cget("font")) == before
    assert int(text.cget("spacing1")) == int(text.cget("spacing3")) == 0
    assert _font_of_line(text, 1) is None


def test_text_box_on_a_mac_gets_the_font_of_the_system(monkeypatch: pytest.MonkeyPatch, root: tk.Tk) -> None:
    monkeypatch.setattr(script_fonts, "_on_windows", lambda: False)
    monkeypatch.setattr(script_fonts.sys, "platform", "darwin")
    text = tk.Text(root, height=6)
    before = text.winfo_reqheight()
    assert script_fonts.use_text_font(text)
    assert str(text.cget("font")) == "TkTextFont" and text.winfo_reqheight() <= before


def test_text_box_keeps_its_font_when_segoe_ui_is_missing(windows: set[str], root: tk.Tk) -> None:
    windows.discard("Segoe UI")
    text = tk.Text(root)
    before = str(text.cget("font"))
    assert not script_fonts.use_text_font(text)
    assert str(text.cget("font")) == before


# ------------------------------------------------------------------------ Treeview

def _rowheight(style: ttk.Style, name: str) -> int:
    return int(str(style.lookup(name, "rowheight") or 0))


def test_tree_row_gets_the_script_font_and_only_that_tree_grows(windows: set[str], root: tk.Tk) -> None:
    style = ttk.Style(root)
    style.configure("Treeview", rowheight=10)  # no font fits, not even a little smaller
    tree = ttk.Treeview(root, columns=("file",), show="headings")
    other = ttk.Treeview(root, columns=("file",), show="headings")
    assert script_fonts.tree_row_tags(tree, "interview_2026.mp4") == ()
    assert str(tree.cget("style")) == ""
    tags = script_fonts.tree_row_tags(tree, "interview_မြန်မာ.mp4")
    assert tags == ("script-font-Myanmar_Text",)
    assert "Myanmar Text" in str(tree.tag_configure(tags[0], "font"))
    name = str(tree.cget("style"))
    font = tkfont.Font(root=root, font=tree.tag_configure(tags[0], "font"))
    assert font.cget("size") == script_fonts._tree_font_size(root)  # full size when it cannot fit
    assert re.fullmatch(r"WtsRows\d+\.Treeview", name)
    assert _rowheight(style, name) == font.metrics("linespace") + 3
    assert str(other.cget("style")) == ""
    assert _rowheight(style, "Treeview") == 10
    # Rows insert with the tag; a second Myanmar row reuses tag and style.
    tree.insert("", "end", values=("x",), tags=tags)
    assert script_fonts.tree_row_tags(tree, "မြန်မာ") == tags
    assert str(tree.cget("style")) == name


def test_tree_rows_only_grow(windows: set[str], root: tk.Tk) -> None:
    style = ttk.Style(root)
    style.configure("Treeview", rowheight=10)  # every font below needs more
    tree = ttk.Treeview(root, columns=("file",), show="headings")
    script_fonts.tree_row_tags(tree, "සිංහල")
    first = _rowheight(style, str(tree.cget("style")))
    script_fonts.tree_row_tags(tree, "မြန်မာ")
    tall = _rowheight(style, str(tree.cget("style")))
    script_fonts.tree_row_tags(tree, "中文", language="zh")
    assert 10 < first <= tall == _rowheight(style, str(tree.cget("style")))
    assert script_fonts.tree_row_tags(tree, "हिन्दी ไทย ខ្មែរ") == ()  # Segoe UI's row fits these


def test_a_row_font_shrinks_to_fit_the_rows_before_the_tree_grows(windows: set[str], root: tk.Tk) -> None:
    # A taller row style would cost a list rows on screen (Downloads showed 6 of its 8).
    style = ttk.Style(root)
    size = script_fonts._tree_font_size(root)

    def line(s: int) -> int:
        return int(tkfont.Font(root=root, family="Myanmar Text", size=s).metrics("linespace"))

    full, rows = line(size), line(size - (1 if size > 0 else -1))
    if rows >= full:
        pytest.skip("this machine's Myanmar font has the same line height at both sizes")
    style.configure("Treeview", rowheight=rows)  # the full size does not fit, one step smaller does
    for columns in (("file",), ("file", "status", "progress")):
        tree = ttk.Treeview(root, columns=columns, show="headings", height=8)
        root.update_idletasks()
        before = tree.winfo_reqheight()
        tags = script_fonts.tree_row_tags(tree, "interview_မြန်မာ.mp4")
        assert tags == ("script-font-Myanmar_Text",)
        font = tkfont.Font(root=root, font=tree.tag_configure(tags[0], "font"))
        if len(columns) == 1:
            assert font.metrics("linespace") <= rows
            assert abs(font.cget("size")) >= abs(size) * script_fonts._ROW_MIN_SCALE
        else:  # status and progress bar take the font too: the tree's own size, like other rows
            assert font.cget("size") == size
        assert str(tree.cget("style")) == ""
        tree.insert("", "end", values=("interview_မြန်မာ.mp4",) * len(columns), tags=tags)
        root.update_idletasks()
        assert tree.winfo_reqheight() == before  # still 8 rows in the same pixels


def test_long_sinhala_and_myanmar_rows_keep_the_default_font(windows: set[str], root: tk.Tk) -> None:
    # One font makes the whole row one Tk run, cut after byte 200 even inside a cluster.
    tree = ttk.Treeview(root, columns=("file",), show="headings")
    myanmar = "မြန်မာ"  # 18 bytes
    assert script_fonts.tree_row_tags(tree, myanmar * 11 + "ab") == ("script-font-Myanmar_Text",)  # 200
    assert script_fonts.tree_row_tags(tree, myanmar * 11 + "abc") == ()
    assert script_fonts.tree_row_tags(tree, " ".join([myanmar] * 20)) == ()
    assert script_fonts.tree_row_tags(tree, " ".join([myanmar] * 20) + ZWJ) == ()  # Sinhala's rule
    sinhala = "සිංහල"  # 15 bytes, no joiner
    assert script_fonts.tree_row_tags(tree, sinhala * 13 + "abcde") == ("script-font-Nirmala_UI",)
    assert script_fonts.tree_row_tags(tree, (sinhala + " ") * 13) == ()  # 208 bytes
    assert script_fonts.tree_row_tags(tree, "မြန်မာ_2026.mp4") == ("script-font-Myanmar_Text",)
    # Only the cells in that script count: a long Latin line next to a short name is no reason.
    assert script_fonts.tree_row_tags(tree, "မြန်မာ.mp4", "a" * 400) == ("script-font-Myanmar_Text",)
    # Han has no clusters to split: a long Japanese row keeps its font.
    assert script_fonts.tree_row_tags(tree, "日本語のテスト" * 20) == ("script-font-Yu_Gothic_UI",)


def test_long_sinhala_rows_with_joined_conjuncts_keep_their_font(windows: set[str], root: tk.Tk) -> None:
    # Under the default font Tk splits the run around every ZERO WIDTH JOINER, so each conjunct
    # falls apart; one font breaks at most one cluster per ~200 bytes, so it wins at any length.
    sri = "ශ්" + ZWJ + "රී"  # one conjunct, 15 bytes
    line = "ශ්" + ZWJ + "රී ලංකාවේ ප්" + ZWJ + "රධාන නගරය කොළඹ වන අතර ක්" + ZWJ + "රිකට් ක්" + ZWJ + "රීඩාව"
    for columns in (("file",), ("file", "status", "progress", "time", "size")):
        tree = ttk.Treeview(root, columns=columns, show="headings")
        for text in (sri * 14, (sri + " ") * 40, " ".join([line] * 6), "a" * 300 + sri):
            assert script_fonts.tree_row_tags(tree, text) == ("script-font-Nirmala_UI",), len(text)
        # a short file name next to a long transcript line with conjuncts (the search results)
        tags = script_fonts.tree_row_tags(tree, "සිංහල.mp3", (line + " ") * 5)
        assert tags == ("script-font-Nirmala_UI",)
        # the same words without a joiner are plain Sinhala: over 200 bytes they keep the default
        assert script_fonts.tree_row_tags(tree, " ".join([line.replace(ZWJ, "")] * 2)) == ()


def test_lists_with_more_columns_give_han_no_font(windows: set[str], root: tk.Tk) -> None:
    # A row tag restyles every column: a Han font drew the queue's progress bar twice as wide.
    queue = ttk.Treeview(root, columns=("file", "status", "progress"), show="headings")
    single = ttk.Treeview(root, columns=("file",), show="headings")
    for text, language in (("interview_日本語のテスト.mp4", None), ("中文.mp4", "zh"), ("中文.mp4", "zh-TW")):
        assert script_fonts.tree_row_tags(queue, text, language=language) == ()
        assert script_fonts.tree_row_tags(single, text, language=language) != ()
    assert script_fonts.tree_row_tags(queue, "interview_မြန်မာ.mp4") == ("script-font-Myanmar_Text",)
    assert script_fonts.tree_row_tags(queue, "interview_සිංහල.mp4") == ("script-font-Nirmala_UI",)


def test_tree_rows_change_no_style_once_the_theme_is_prepared(
        windows: set[str], root: tk.Tk, monkeypatch: pytest.MonkeyPatch) -> None:
    # Setting a ttk style option sends <<ThemeChanged>> to every widget, and sv_ttk then resets
    # each Entry / Combobox font: rows that need taller lines must only switch the tree's style.
    # The script fonts are taller than Segoe UI by construction: a machine without them (Linux,
    # macOS) draws every family in one fallback face, so the line heights are pinned here.
    monkeypatch.setattr(script_fonts, "_linespace",
                        lambda _w, family, _size: 18 if family == "Segoe UI" else 60)
    style = ttk.Style(root)
    style.configure("Treeview", rowheight=10)
    entry = ttk.Entry(root)
    seen: list[int] = []
    entry.bind("<<ThemeChanged>>", lambda _e: seen.append(1), add="+")
    script_fonts.apply_theme_fonts(root)
    root.update()
    assert seen, "control: setting a style option does send <<ThemeChanged>>"
    seen.clear()
    tree = ttk.Treeview(root, columns=("file",), show="headings")
    for text in ("မြန်မာ.mp3", "සිංහල.mp3", "中文.mp3", "日本語のテスト.mp3"):
        assert script_fonts.tree_row_tags(tree, text, language="zh")
    root.update()
    assert str(tree.cget("style")).startswith("WtsRows")
    assert seen == []


def test_tree_row_keeps_the_default_when_the_font_is_missing(windows: set[str], root: tk.Tk) -> None:
    windows.discard("Nirmala UI")
    tree = ttk.Treeview(root, columns=("file",), show="headings")
    assert script_fonts.tree_row_tags(tree, "हिन्दी.mp3") == ()
    assert str(tree.cget("style")) == ""


def test_tree_rows_survive_a_theme_switch(windows: set[str], root: tk.Tk) -> None:
    style = ttk.Style(root)
    style.configure("Treeview", rowheight=10)
    tree = ttk.Treeview(root, columns=("file",), show="headings")
    assert script_fonts.tree_row_tags(tree, "မြန်မာ")
    name = str(tree.cget("style"))
    need = _rowheight(style, name)
    style.theme_use("alt" if style.theme_use() != "alt" else "clam")
    style.configure("Treeview", rowheight=10)
    assert _rowheight(style, name) < need  # the new theme knows nothing of the taller style
    script_fonts.apply_theme_fonts(root)  # what the app runs after every theme switch
    assert _rowheight(style, name) == need


# ------------------------------------------------ the theme fonts and right-to-left text

def _theme_font(root: tk.Tk, name: str) -> tuple[str, str]:
    font = tkfont.nametofont(name, root=root)
    return str(font.cget("family")), str(font.cget("weight"))


def test_every_theme_font_is_segoe_ui_after_every_theme_switch(
    windows: set[str], root: tk.Tk, monkeypatch: pytest.MonkeyPatch,
) -> None:
    sv_ttk = pytest.importorskip("sv_ttk")
    windows.add("Segoe UI Semibold")
    if sys.platform == "darwin":  # the face is only pretended there, so its substitute is rightly made bold
        monkeypatch.setattr(script_fonts.fonts, "embolden_substitutes", lambda _root: False)
    for theme in ("light", "dark", "light"):
        sv_ttk.set_theme(theme, root)
        script_fonts.apply_theme_fonts(root)
        for name in script_fonts._THEME_FONTS:
            strong = name in script_fonts._STRONG_THEME_FONTS
            assert _theme_font(root, name) == ("Segoe UI Semibold" if strong else "Segoe UI", "normal")
    assert not script_fonts.use_ui_family(root)  # already right: no font call


def test_theme_fonts_without_a_semibold_face_are_bold(windows: set[str], root: tk.Tk) -> None:
    pytest.importorskip("sv_ttk").set_theme("light", root)
    script_fonts.use_ui_family(root)
    assert _theme_font(root, "SunValleyBodyStrongFont") == ("Segoe UI", "bold")
    assert _theme_font(root, "SunValleyBodyFont") == ("Segoe UI", "normal")


@pytest.mark.parametrize("case", ["other system", "font missing"])
def test_theme_fonts_stay_as_they_are(
    case: str, windows: set[str], root: tk.Tk, monkeypatch: pytest.MonkeyPatch,
) -> None:
    if case == "other system":
        monkeypatch.setattr(script_fonts, "_on_windows", lambda: False)
    else:
        windows.discard("Segoe UI")
    pytest.importorskip("sv_ttk").set_theme("light", root)
    before = [_theme_font(root, name) for name in script_fonts._THEME_FONTS]
    assert not script_fonts.use_ui_family(root)
    assert [_theme_font(root, name) for name in script_fonts._THEME_FONTS] == before


def _ink_columns(window: tk.Toplevel) -> list[bool]:
    """Which pixel columns of the window hold ink, read from what Windows really painted."""
    import ctypes
    from ctypes import wintypes

    user, gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    for function, result, args in (
        (user.GetDC, wintypes.HDC, [wintypes.HWND]),
        (user.ReleaseDC, ctypes.c_int, [wintypes.HWND, wintypes.HDC]),
        (user.PrintWindow, wintypes.BOOL, [wintypes.HWND, wintypes.HDC, wintypes.UINT]),
        (gdi.CreateCompatibleDC, wintypes.HDC, [wintypes.HDC]),
        (gdi.CreateCompatibleBitmap, wintypes.HBITMAP, [wintypes.HDC, ctypes.c_int, ctypes.c_int]),
        (gdi.SelectObject, wintypes.HGDIOBJ, [wintypes.HDC, wintypes.HGDIOBJ]),
        (gdi.DeleteObject, wintypes.BOOL, [wintypes.HGDIOBJ]),
        (gdi.DeleteDC, wintypes.BOOL, [wintypes.HDC]),
        (gdi.GetDIBits, ctypes.c_int, [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                       ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]),
    ):
        function.restype, function.argtypes = result, args
    width, height, hwnd = window.winfo_width(), window.winfo_height(), window.winfo_id()
    screen = user.GetDC(None)
    memory, bitmap = gdi.CreateCompatibleDC(screen), gdi.CreateCompatibleBitmap(screen, width, height)
    try:
        old = gdi.SelectObject(memory, bitmap)
        user.PrintWindow(hwnd, memory, 2)
        gdi.SelectObject(memory, old)
        header = (ctypes.c_uint32 * 10)(40, width, ctypes.c_uint32(-height).value, (32 << 16) | 1)
        pixels = ctypes.create_string_buffer(width * height * 4)
        gdi.GetDIBits(memory, bitmap, 0, height, pixels, header, 0)
    finally:
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(memory)
        user.ReleaseDC(None, screen)
    raw = pixels.raw
    return [any(raw[4 * (y * width + x) + 1] < 128 for y in range(height)) for x in range(width)]


@pytest.mark.skipif(not script_fonts._on_windows(), reason="the word order of Tk's GDI text")
@pytest.mark.parametrize("long, short", [("مممممممممممم", "ما"), ("שששששששששששש", "שם")])
@pytest.mark.parametrize("font", ["SunValleyBodyFont", "SunValleyBodyStrongFont"])
def test_the_words_of_right_to_left_text_are_drawn_from_the_right(
    root: tk.Tk, font: str, long: str, short: str,
) -> None:
    """A long and a short word: read from the right, the short second word is at the left."""
    pytest.importorskip("sv_ttk").set_theme("light", root)
    script_fonts.apply_theme_fonts(root)
    window = tk.Toplevel(root, background="white")
    window.overrideredirect(True)
    window.geometry("+20+20")
    label = tk.Label(window, text=f"{long} {short}", font=font, background="white", foreground="black",
                     borderwidth=0, padx=0, pady=0)
    label.pack()
    ink: list[int] = []
    for _attempt in range(40):  # the desktop shows a new window a few frames later
        window.update()
        ink = [x for x, dark in enumerate(_ink_columns(window)) if dark]
        if 0 < len(ink) < window.winfo_width():
            break
        time.sleep(0.05)
    else:
        pytest.skip("this session does not paint windows")
    gap, at = max((b - a, a) for a, b in zip(ink, ink[1:]))
    assert gap >= 3, "the space between the words must be the widest gap"
    assert at < (ink[0] + ink[-1]) / 2


# ------------------------------------------------------------------ the app's widgets

def test_viewer_rows_carry_the_script_font_next_to_the_colours(
        windows: set[str], root: tk.Tk, tmp_path) -> None:
    import json

    from app.dialogs.transcript_viewer import TranscriptViewer

    segs = [
        {"start": 0.0, "end": 1.0, "text": "English",
         "words": [{"start": 0.0, "end": 1.0, "word": "English", "probability": 0.95}]},
        {"start": 1.0, "end": 2.0, "text": "မြန်မာ",
         "words": [{"start": 1.0, "end": 2.0, "word": "မြန်မာ", "probability": 0.3}]},
    ]
    p = tmp_path / "scripts.json"
    p.write_text(json.dumps(segs, ensure_ascii=False), encoding="utf-8")
    viewer = TranscriptViewer(root, str(p))
    viewer.withdraw()
    try:
        first, second = viewer.tree.get_children()
        assert tuple(viewer.tree.item(first, "tags")) == ("conf_high",)
        assert tuple(viewer.tree.item(second, "tags")) == ("conf_low", "script-font-Myanmar_Text")
        viewer._set_active_segment(1)
        assert tuple(viewer.tree.item(second, "tags")) == (
            "active", "conf_low", "script-font-Myanmar_Text")
        viewer._set_ai_result("English\nသတင်း")
        assert "Myanmar Text" in str(_font_of_line(viewer._ai_result_text, 2))
        assert _font_of_line(viewer._ai_result_text, 1) is None
    finally:
        viewer._on_close()


def test_viewer_ai_results_use_the_transcript_language_the_app_passed(
        windows: set[str], root: tk.Tk, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    import types

    from app.dialogs.transcript_viewer import TranscriptViewer
    from core import _threads

    p = tmp_path / "zh.json"
    p.write_text(json.dumps([{"start": 0.0, "end": 1.0, "text": "中文"}], ensure_ascii=False),
                 encoding="utf-8")
    monkeypatch.setattr(_threads, "safe_thread", lambda fn, **_k: fn())
    runner = types.SimpleNamespace(summarise=lambda _t: "中文摘要", translate=lambda _t, target_language: "中文")
    viewer = TranscriptViewer(root, str(p), language="zh-TW")
    viewer.withdraw()
    try:
        monkeypatch.setattr(viewer, "_app_config", lambda: {"ai_enabled": True})
        monkeypatch.setattr(viewer, "_get_llm_runner", lambda: (runner, None))
        monkeypatch.setattr(viewer, "_post_to_main", lambda fn: fn())
        viewer._run_summarise()
        assert "Microsoft JhengHei UI" in str(_font_of_line(viewer._ai_result_text, 1))
        # A translation is in the target language, not the transcript's: no regional guess.
        viewer._run_translate_preview()
        from app.i18n import _
        from core.llm import ai_result_is_saved

        result = viewer._ai_pending_result
        assert result.text == "中文" and ai_result_is_saved(result)
        assert viewer._ai_result_text.get("1.0", "end-1c") == (
            "中文\n\n" + _("Recovery copy: {path}", path=result.saved_path)
        )
        assert viewer._ai_copy_text == "中文"
        assert _font_of_line(viewer._ai_result_text, 1) is None
    finally:
        viewer._on_close()


def test_the_task_language_reaches_the_viewer(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import types

    import app.app as app_mod
    from app.dialogs import transcript_viewer

    seen: list[tuple] = []
    monkeypatch.setattr(transcript_viewer, "TranscriptViewer",
                        lambda master, path, **kw: seen.append(("viewer", path, kw.get("language"))))
    p = tmp_path / "t.json"
    p.write_text("[]", encoding="utf-8")
    transcript_viewer.open_viewer(None, str(p), language="ja")  # type: ignore[arg-type]
    assert seen == [("viewer", str(p), "ja")]

    calls: list[tuple] = []
    monkeypatch.setattr(app_mod, "_open_transcript_viewer",
                        lambda master, path, **kw: calls.append((path, kw.get("language"))))
    fake = types.SimpleNamespace()
    app_mod.App.open_transcript_viewer_for(fake, str(tmp_path / "t.mp4"), str(p), "zh-TW")  # type: ignore[arg-type]
    app_mod.App.open_transcript_viewer_for(fake, str(tmp_path / "t.mp4"), None, "ja")  # type: ignore[arg-type]
    assert calls == [(str(p), "zh-TW"), (str(p), "ja")]  # the second one found t.json beside t.mp4
