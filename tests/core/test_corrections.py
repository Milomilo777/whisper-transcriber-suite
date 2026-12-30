"""The user's own corrections: exact cases (core.corrections)."""
from __future__ import annotations

import copy
import json

import pytest

from core import convert, corrections, segment_ops, task_settings
from core import transcriber as tr
from core.backends.base import LanguageInfo
from core.config import DEFAULT_CONFIG, PROJECT_ALLOWED_KEYS
from core.task import TranscriptionTask
from core.writers import get_writer
from core.writers.base import words_match_text
from tests.core.test_transcription_endpoint_bounds import (  # noqa: F401
    Segment, endpoint_case, install_model, output_task,
)


def fix(rules: str, text: str) -> str:
    return corrections.correct_text(text, corrections.parse(rules).rules)[0]


def cue(text: str, **extra) -> dict:
    words = text.split()
    return {"start": 0.0, "end": float(len(words)), "text": text, "words": [
        {"start": float(i), "end": i + 0.8, "word": word, "probability": 0.5 + i / 100}
        for i, word in enumerate(words)], **extra}


@pytest.mark.parametrize("rules, before, after", [
    # Whole words, in every place a word can stand.
    ("Ann = Anne", "Ann, Anna and Hann. (Ann) Ann's Ann-Marie", "Anne, Anna and Hann. (Anne) Anne's Ann-Marie"),
    ("jon = John", "Jon jon JON", "Jon John JON"),
    ("New York = Boston", "New York, New Yorker", "Boston, New Yorker"),
    ("Don = Dawn", "Don said don't. Don't! Don’t. Don'ts", "Dawn said don't. Don't! Don’t. Dawn'ts"),
    # Longest first, one pass, no chains.
    ("York = Leeds\nNew York = Boston", "New York and York", "Boston and Leeds"),
    ("a = b\nb = c", "a b", "b c"),
    ("a = b\nb = a", "a b a", "b a b"),
    ("Smith = John Smith", "Smith met John Smith.", "John Smith met John Smith."),
    ("Smith = John Smith", "John Smith met Smith.", "John Smith met John Smith."),
    ("رضا = آقای رضا", "آقای رضا می‌رود و رضا", "آقای رضا می‌رود و آقای رضا"),
    ("x = one\nx = two", "x", "two"),
    ("Jon\xa0⟹\xa0John", "Jon", "John"),
    ("Smith = John Smith", "John Smith Smith", "John Smith John Smith"),
    ("アン = X", "Aアン アンナ", "AX アンナ"),
    ("مي = X\nمی = Y", "مي می", "X Y"),
    # Literal text: nothing in a rule is a pattern.
    (r"a.c = \1 \g<0>", "abc a.c", r"abc \1 \g<0>"),
    ("C++ = CPP", "C++ C++11 C+", "CPP C++11 C+"),
    (".* = all", "text .* text", "text .* text"),
    ("(x) = y", "(x) f(x)", "y f(x)"),
    # Numbers and addresses are one word.
    ("5 = five", "5 3.5 5,2 10:5 5.", "five 3.5 5,2 10:5 five."),
    ("ann = Anne", "ann ann.lee@example.com x@ann.org", "Anne ann.lee@example.com x@ann.org"),
    # Accents and dots are other letters; the two ways to encode one accent are not.
    ("schon = bereits", "schon schön", "bereits schön"),
    ("Müller = Mueller", "Mu\u0308ller Muller", "Mueller Muller"),
    ("Mu\u0308ller = Mueller", "Müller", "Mueller"),
    ("Jose = Joseph", "Jose Jose\u0301", "Joseph Jose\u0301"),
    ("Straße = Gasse", "Straße Strasse Hauptstraße", "Gasse Strasse Hauptstraße"),
    ("ısı = heat", "ısı isi ISI İSİ", "heat isi ISI İSİ"),
    ("isi = X", "ısı isi", "ısı X"),
    ("İsa = Musa", "İsa Isa I\u0307sa", "Musa Isa Musa"),
    # Persian: a half-space missing on one side matches, a half-space elsewhere is another word.
    ("محمد\u200cرضا = رضا", "محمدرضا و محمد\u200cرضا", "رضا و رضا"),
    ("محمدرضا = رضا", "محمد\u200cرضا", "رضا"),
    ("نامه\u200cای = برگه\u200cای", "نام\u200cهای نامه\u200cای", "نام\u200cهای برگه\u200cای"),
    ("می خواهم = می\u200cخواهم", "می خواهم می\u200cخواهم", "می\u200cخواهم می\u200cخواهم"),
    ("نامهای = نام\u200cهای", "نامه\u200cای نامهای", "نامه\u200cای نام\u200cهای"),
    ("علی = رضا", "علی، علیرضا علی\u200cها علي؟", "رضا، علیرضا علی\u200cها رضا؟"),
    # Arabic: alef maksura and vowel marks make other words.
    ("علي = عمر", "علي على عليّ", "عمر على عليّ"),
    # Scripts without spaces: two characters or more, and katakana words stay whole.
    ("张维 = 张伟", "我叫张维。张维好", "我叫张伟。张伟好"),
    ("张 = 章", "张维", "张维"),
    ("AI = 人工智能", "我用AI写", "我用人工智能写"),
    ("アン = 杏", "アンさんとアンナ", "杏さんとアンナ"),
    ("สมชาย = สมหญิง", "คุณสมชายครับ", "คุณสมหญิงครับ"),
])
def test_what_a_rule_changes(rules, before, after):
    assert fix(rules, before) == after


@pytest.mark.parametrize("line", [
    "um =", "um = ", "= x", " = ", "um = \u200c", "um = \u200e", "just words", "x = x", "张 = 章", "... = x", "=",
])
def test_a_rule_that_would_delete_or_do_nothing_is_refused(line):
    rules, refused = corrections.parse(f"\n{line}\nJon = John\n")
    assert [entry.strip() for entry in refused] == [line.strip()]
    assert corrections.correct_text(f"um x Jon {line}", rules) == (f"um x John {line}", 1)


@pytest.mark.parametrize("value", [None, 5, ["a = b"], {"a": "b"}, True, "", "\n \n"])
def test_a_setting_that_is_not_text_means_no_rules(value):
    assert corrections.parse(value) == (corrections.Rules(), [])


def test_taking_a_rule_back_does_not_swap_two_names():
    text = corrections.add_rule("Ann = Anne", "Smith", "Smyth")
    text = corrections.add_rule(text, "Smyth", "Smith")
    assert text == "Ann = Anne\nSmyth = Smith"
    assert corrections.correct_text("Smith met Smyth", corrections.parse(text).rules)[0] == "Smith met Smith"


def test_a_letter_is_not_the_name_of_a_language():
    rules = corrections.parse("C = C++\nF = f").rules
    text, count = corrections.correct_text("I write C#, C++, F# and C code.", rules)
    assert (text, count) == ("I write C#, C++, F# and C++ code.", 1)


def test_add_rule_keeps_the_other_lines_and_replaces_the_same_word():
    text = "Jon = Jack\nstray line\nAnn = Anne"
    assert corrections.add_rule(text, " Jon ", "John") == "stray line\nAnn = Anne\nJon = John"
    assert corrections.add_rule(None, "a\nb", "c") == "a b = c"
    assert corrections.add_rule("", "a=b", "c = d") == "a=b = c = d"
    assert fix("a=b = c = d", "a=b") == "c = d"
    for wrong, right in (("Jon", ""), ("Jon", " "), ("", "x"), ("Jon", "Jon"), ("a = b", "c"), ("张", "章")):
        assert corrections.add_rule("", wrong, right) is None


def test_whole_spelling():
    assert corrections.whole_spelling("Jon, Jonas", 0, 3) == "Jon"
    assert corrections.whole_spelling("Jon, Jonas", 5, 8) is None
    assert corrections.whole_spelling(" Jon ", 0, 5) == "Jon"
    assert corrections.whole_spelling("Jo\u0301n", 0, 2) is None


def test_words_follow_the_correction_one_to_one():
    before = cue("Hello Jon, new york!")
    after, count = corrections.correct_segments([before], corrections.parse("Jon = John\nnew york = Los Angeles").rules)
    assert count == 2
    assert [w["word"] for w in after[0]["words"]] == ["Hello", "John,", "Los", "Angeles!"]
    assert [(w["start"], w["end"], w["probability"]) for w in after[0]["words"]] == [
        (w["start"], w["end"], w["probability"]) for w in before["words"]]
    assert after[0]["recognized_text"] == "Hello Jon, new york!"
    assert "recognized_text" not in before and before["text"] == "Hello Jon, new york!"


def test_words_stay_inside_the_time_they_replace_when_the_count_changes():
    after, _ = corrections.correct_segments([cue("the Smiths left")], corrections.parse("Smiths = John Smith").rules)
    words = after[0]["words"]
    assert [w["word"] for w in words] == ["the", "John", "Smith", "left"]
    assert (words[1]["start"], words[2]["end"]) == (1.0, 1.8)
    assert words[1]["end"] == words[2]["start"] and 1.0 < words[1]["end"] < 1.8
    after, _ = corrections.correct_segments([cue("in New York city")], corrections.parse("New York = NYC").rules)
    assert [(w["word"], w["start"], w["end"]) for w in after[0]["words"]] == [
        ("in", 0.0, 0.8), ("NYC", 1.0, 2.8), ("city", 3.0, 3.8)]


def test_word_records_that_cannot_follow_are_dropped_not_wrong():
    for words in ([{"word": "other"}], [{"word": "Jon"}, "x"], [{"word": "Jon", "start": "?", "end": 1}]):
        seg = {"start": 0, "end": 1, "text": "Jon", "words": words}
        after, count = corrections.correct_segments([seg], corrections.parse("Jon = John Paul").rules)
        assert count == 1 and after[0]["text"] == "John Paul" and "words" not in after[0]
    untouched = {"start": 0, "end": 1, "text": "Ann", "words": [{"word": "other"}]}
    after, _ = corrections.correct_segments([untouched], corrections.parse("Jon = John").rules)
    assert after[0] is untouched
    assert corrections._word_spans("a", [{"word": "b"}]) is None
    stale, _ = corrections.correct_segments([dict(cue("Jo"), text="Jon")], corrections.parse("Jon = Jo").rules)
    assert "words" not in stale[0]


def _pipeline(monkeypatch, rules, segments):
    monkeypatch.setattr(tr, "config", {**DEFAULT_CONFIG, "corrections": rules})
    task = TranscriptionTask("talk.wav")
    logs: list[str] = []
    tr._run_post_pipeline(task, segments, "en", logs.append)
    return segments, logs


def test_the_transcriber_corrects_every_output_and_logs_no_text(monkeypatch):
    segments, logs = _pipeline(monkeypatch, "Jhon = John\nbroken", [cue("Jhon and Jhon met Jhonny")])
    log = "\n".join(logs)
    assert "2 place(s)" in log and "1 line(s)" in log
    assert not {"Jhon", "John", "broken"} & set(log.replace("\n", " ").split())
    for fmt in ("srt", "vtt", "txt", "tsv", "ass"):
        body = get_writer(fmt)(segments, "talk.wav")
        assert "Jhonny" in body and body.count("John") == 2 and "Jhon " not in body
    entry = json.loads(get_writer("json")(segments, "talk.wav"))[0]
    assert entry["text"] == "John and John met Jhonny"
    assert entry["recognized_text"] == "Jhon and Jhon met Jhonny"
    assert words_match_text(entry)


def test_a_failure_in_the_corrections_never_costs_the_transcript(monkeypatch):
    def broken(*_args):
        raise RuntimeError("Jon secret")

    before = [cue("Jon")]
    monkeypatch.setattr(tr._corrections, "correct_segments", broken)
    segments, logs = _pipeline(monkeypatch, "Jon = John", copy.deepcopy(before))
    assert segments == before
    assert any("not applied" in line for line in logs) and not any("secret" in line for line in logs)


def test_the_list_travels_like_hotwords_but_not_in_a_shared_folder():
    assert DEFAULT_CONFIG["corrections"] == ""
    assert task_settings.snapshot({"corrections": "a = b"})["corrections"] == "a = b"
    assert "corrections" not in PROJECT_ALLOWED_KEYS


def test_partial_subtitles_are_corrected_too(monkeypatch, tmp_path):
    media = tmp_path / "talk.wav"
    media.write_bytes(b"x")
    monkeypatch.setattr(tr, "config", {**DEFAULT_CONFIG, "corrections": "Jon = John"})
    task = TranscriptionTask(str(media))
    tr._save_partial_subtitles(task, [cue("Jon spoke")], None)
    assert "John spoke" in (tmp_path / "talk.partial.srt").read_text("utf-8")


def test_the_recognised_line_survives_convert_split_and_join(tmp_path):
    after, _ = corrections.correct_segments([cue("Jon spoke here")], corrections.parse("Jon = John").rules)
    text = get_writer("json")(after, "")
    assert convert._parse_json(text, "x.json")[0]["recognized_text"] == "Jon spoke here"
    left, right = segment_ops.split_viewer_cue(after[0], 4)
    assert segment_ops.join_viewer_cues(left, right)["recognized_text"] == "Jon spoke here"
    other = {"start": 5.0, "end": 6.0, "text": "Next line"}
    assert segment_ops.join_viewer_cues(after[0], other)["recognized_text"] == "Jon spoke here Next line"


def test_remember_keeps_the_rules_of_another_window(monkeypatch, tmp_path):
    from core import config

    monkeypatch.setattr(config, "config_path", lambda: str(tmp_path / "config.json"))
    config.save_config({"hotwords": "x", "corrections": "Ann = Anne"})
    live = config.LoadedConfig({"hotwords": "x", "corrections": ""}, {"hotwords": "x", "corrections": ""})
    assert corrections.remember(live, ["Jon", "jon", "John"], "John") == ["Jon = John", "jon = John"]
    assert live["corrections"] == "Ann = Anne\nJon = John\njon = John"
    # A line added elsewhere afterwards survives the app's next save of something else.
    config.update_config(lambda cfg: cfg.__setitem__("corrections", cfg["corrections"] + "\nx = y"))
    live["hotwords"] = "z"
    config.save_config(live)
    saved = json.loads((tmp_path / "config.json").read_text("utf-8"))
    assert saved["corrections"].endswith("jon = John\nx = y") and saved["hotwords"] == "z"
    assert corrections.remember(live, ["Jon"], "") == []


@pytest.mark.parametrize("rules, before, after", [
    # A hyphen between letters is part of the word...
    ("co = company", "co co-op micro-co (co) co- -co", "company co-op micro-co (company) company- -company"),
    ("op = opus", "co-op op", "co-op opus"),
    ("co = company", "co\u2010op co\u2011op", "co\u2010op co\u2011op"),
    ("کار = شغل", "کار کم-کار", "شغل کم-کار"),
    # ... between numbers or as a dash it is not, and a rule with a hyphen says it itself.
    ("5 = five", "5-6", "five-6"),
    ("covid = Covid", "covid-19", "Covid-19"),
    ("Ann = Anne", "Ann - Marie, Ann--Marie", "Anne - Marie, Anne--Marie"),
    ("co-op = coop", "co-op co-op-shop micro-co-op", "coop coop-shop micro-coop"),
    ("Ann-Marie = Annemarie", "Ann-Marie Ann", "Annemarie Ann"),
])
def test_a_hyphenated_word_is_one_word(rules, before, after):
    assert fix(rules, before) == after


def test_part_of_a_hyphenated_word_is_no_whole_spelling():
    assert corrections.whole_spelling("a co-op", 2, 4) is None
    assert corrections.whole_spelling("a co-op", 2, 7) == "co-op"


@pytest.mark.parametrize("engine", ["whisper", "whisper_cpp", "cloud_stt"])
def test_a_cancel_after_the_corrections_does_not_apply_them_again(endpoint_case, monkeypatch, engine):
    monkeypatch.setitem(tr.config, "corrections", "Jon = John\nJohn = Joan")
    task = output_task(endpoint_case)
    task.clip_start = 0.5
    correct = tr._apply_corrections

    def post(task, segments, lang, log_cb, *args, **kwargs):
        segments[:] = correct(segments, log_cb)
        task.cancelled = True
        return 0

    class Engine:
        def transcribe_to_segments(self, *args, **kwargs):
            return [{"start": 0.0, "end": 1.0, "text": "Jon and John spoke"}], LanguageInfo("en", 0.9)

    monkeypatch.setattr(tr, "_run_post_pipeline", post)
    if engine == "whisper":
        install_model(monkeypatch, [Segment(0.0, 1.0, "Jon and John spoke")], duration=1.988)
        tr.transcribe(task)
    else:
        tr._transcribe_via_alt_backend(engine, task, None, None, None, backend=Engine())
    assert "John and Joan spoke" in endpoint_case.audio.with_suffix(".partial.srt").read_text("utf-8")


@pytest.mark.parametrize("amount", ["12\u202f345", "۱۲\xa0۳۴۵", "١٢\u202f٣٤٥", "12，345", "12’345", "12\u202f\u200f345"])
def test_amount_corrections(amount):
    a, b = amount[:2], amount[-3:]
    assert fix(f"{a} = A\n{b} = B", f"{amount} {a} {b}") == f"{amount} A B"
    assert fix(f"{amount} = X", amount) == "X"


@pytest.mark.parametrize("word,sep", [("Jon", " "), ("می‌روم", " "), ("张维", "")])
def test_joined_originals(word, sep):
    rows = [dict(text="John", recognized_text=word, start=i, end=i + 1) for i in (0, 1)]
    joined = segment_ops.join_viewer_cues(*rows)
    saved = convert._parse_json(get_writer("json")([joined], ""), "x.json")
    assert saved[0]["recognized_text"] == word + sep + word
    halves = segment_ops.split_viewer_cue(dict(rows[0], text="안녕 세상"), 2)
    restored = segment_ops.join_viewer_cues(*convert._parse_json(get_writer("json")(halves, ""), "x.json"))
    assert (restored["text"], restored["recognized_text"]) == ("안녕 세상", word)
