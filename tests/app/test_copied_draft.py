from pathlib import Path

import pytest

from core.subtitle_translate import Draft, Line


def paired(target, *texts):
    return Draft(Path("a.srt"), target,
                 [Line(i, i + 5, s, "A very long speaker: ", s) for i, s in enumerate(texts)],
                 Path("draft.db"))


@pytest.mark.parametrize("target,text", [
    ("zh-Hant", "abcdefghijkl"), ("fa-IR", "This is the original."),
    ("ja", "This is the original."), ("ko", "This is the original."),
    ("ar", "This is the original."), ("th", "This is the original."),
    ("en-US", "او می‌گوید که امروز اینجاست"), ("en", "هذا النص باللغة العربية"),
    ("en", "這是一行沒有翻譯的中文字幕"), ("en", "ข้อความภาษาไทยต้นฉบับ"),
    ("en", "これはほんやくされていません"), ("en", "이것은번역되지않은문장입니다"),
    ("fa", "abcdefghijklmnopqr中文"),
    ("en", "ｺﾚﾊﾎﾝﾔｸｻﾚﾃｲﾏｾﾝ"),
])
def test_pair(target, text):
    draft = paired(target, text, text)
    assert draft.copied(0) and draft.copied(1)


@pytest.mark.parametrize("target,text", [
    ("fa", "هذا النص باللغة العربية"), ("en", "Đây là một câu tiếng Việt"),
    ("vi", "This is the original."), ("fr", "This is the original."),
    ("ar", "1234567890123456"), ("zh", "ABC-XYZ 42 NASA UNESCO"),
    ("th", "John Smith"), ("fa", "abcdefghijk"), ("fa", "abcdefghijklmnopq中文"),
    ("fa", '"John", "Jane"'), ("fa", "https://example.com/longer than"),
    ("ar", "person@example.com"), ("fa", "<b>Jonathan</b>"),
    ("fa", '“John Smith”, “Jane Brown”'), ("en", '«محمد رضایی»، «سارا موسوی»'),
])
def test_silent(target, text):
    draft = paired(target, text, text)
    assert not draft.copied(0) and not draft.copied(1)


def test_exact_adjacent():
    draft = paired("fa", "A café in the city", "See this message now", "One more example")
    draft.lines[0].translation = "<i>A CAFE\u0301</i>  in\nthe city"
    draft.lines[1].translation += " www.example.com a@example.org"
    assert all(draft.copied(i) for i in range(3))
    draft.lines[1].translation += " changed"
    assert not any(draft.copied(i) for i in range(3))


def test_changed_expression_is_not_an_email():
    draft = paired("fa", "Calculate the total price@quantity", "Another sentence")
    draft.lines[0].translation = "Calculate the total cost@quantity"
    assert not draft.copied(1)


def test_restore_and_export(tmp_path):
    source = tmp_path / "متن.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:05,000\nThis is the first.\n\n"
                      "2\n00:00:06,000 --> 00:00:11,000\nThis is the second.\n\n", encoding="utf8")
    draft = Draft.open(source, "fa", folder=tmp_path)
    for i, line in enumerate(draft.lines):
        draft.keep(i, line.original, i)
    before = draft.save().read_bytes()
    reopened = Draft.open(source, "fa", folder=tmp_path)
    assert reopened.copied(0) and reopened.copied(1)
    assert reopened.save(destination=tmp_path / "again.srt").read_bytes() == before
