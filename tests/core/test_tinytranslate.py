import threading
from pathlib import Path

import pytest

from core import tinytranslate as tt
from core.subtitle_translate import Draft, StaleDraft


def draft(tmp_path, name="متن.srt"):
    path = tmp_path / name
    if not path.exists():
        path.write_text("1\n00:00:00,001 --> 00:00:01,200\n<i>Hello</i> ۱۲\nthere!\n\n"
                        "2\n00:00:02,000 --> 00:00:04,000\nYes\n", encoding="utf8")
    return Draft.open(path, "fa", folder=tmp_path)


def test_durable_and_only_empty(tmp_path):
    d = draft(tmp_path)
    d.keep(1, "می‌روم", 0)
    stale = draft(tmp_path)
    tt.fill(d, "en", lambda s: "سلام", threading.Event(), lambda *_: None)
    with pytest.raises(StaleDraft):
        stale.suggest(0, "en", "bad")
    again = draft(tmp_path)
    assert again.lines[1].translation == "می‌روم"
    assert again.lines[0].machine == "en"
    assert again.lines[0].translation == "<i>سلام</i> ۱۲\nسلام"
    with pytest.raises(ValueError):
        again.save()
    again.keep(0, again.lines[0].translation, 1)
    assert not draft(tmp_path).lines[0].machine
    assert "<i>سلام</i> ۱۲\nسلام" in again.save().read_text("utf8")


@pytest.mark.parametrize("bad", ["", " ", "go go go go", "می‌روم می‌روم می‌روم می‌روم", "你你你你你你", "why 4", "x\ny", "a", "https://new"])
def test_faults(bad):
    assert not tt.translate_line("We arrived at the station yesterday.", lambda _: bad)
    assert tt.translate_line("I go", lambda _: "می‌روم") == "می‌روم"


@pytest.mark.parametrize("word", ["می‌روم", "مَرْحَبًا", "你好", "ไทย", "Chào", "Hello"])
def test_protected(word):
    assert tt.translate_line("Ana: <i>Hey</i> ١۲.3 https://x.org/1\nHi", lambda _: word) == (
        f"Ana: <i>{word}</i> ١۲.3 https://x.org/1\n{word}")


@pytest.mark.parametrize("sentence", [
    "He told me: run away", "Remember this one thing my friend: never go back there",
    "او گفت: فرار کن", "他说：快跑",
])
def test_colon_is_dialogue(sentence):
    seen = []
    assert tt.translate_line(sentence, lambda s: seen.append(s) or "translated") == "translated"
    assert seen == [sentence]


def test_repeated_speaker_across_cues(tmp_path):
    d = Draft.open(tmp_path / "x.json", "fa", folder=tmp_path, segments=[
        dict(start=i, end=i+1, text=text) for i, text in enumerate(
            ["مریم: Go", "- مریم: Run", "SPEAKER_00: Stop", "Speaker 1: Listen", "- John: Here",
             "Mary Jane: Hi", "Dr. Smith: Hello", "He told me: wait", "He told me: go",
             "علی‌رضا: Wait", "علی‌رضا: Go"])])
    seen = []
    tt.fill(d, "en", lambda s: seen.append(s) or "سلام", threading.Event(), lambda *_: None)
    assert seen == ["Go", "Run", "Stop", "Listen", "Here", "Hi", "Hello", "He told me: wait",
                    "He told me: go", "Wait", "Go"]


def test_clear_machine_preserves_human_work_and_unlocks_source(tmp_path):
    def reopen():
        return Draft.open(tmp_path / "x.json", "fa", folder=tmp_path, segments=[
            dict(start=i, end=i+1, text=str(i)) for i in range(5)])
    d = reopen()
    d.keep(0, "Written", 0)
    for i in range(1, 5):
        d.suggest(i, "en", "Draft" if i != 4 else "")
    d.keep(1, "Edited", 1, accept=False)
    stale = reopen()
    d.keep(2, "Draft", 2)
    with pytest.raises(StaleDraft):
        stale.clear_machine()
    assert reopen().lines[3].translation == "Draft"
    d.clear_machine()
    again = reopen()
    assert [line.translation for line in again.lines] == ["Written", "Edited", "Draft", "", ""]
    assert not any(line.machine for line in again.lines)
    tt.fill(again, "ar", lambda _: "سلام", threading.Event(), lambda *_: None)
    assert [line.machine for line in reopen().lines] == ["", "", "", "ar", "ar"]


def test_cancel_reopen(tmp_path):
    d = draft(tmp_path)
    cancel = threading.Event()
    tt.fill(d, "en", lambda _: "سلام", cancel, lambda *_: cancel.set())
    again = draft(tmp_path)
    assert again.empty == 1 and again.lines[0].machine == "en"
    with pytest.raises(ValueError):
        tt.fill(again, "ar", lambda _: "سلام", threading.Event(), lambda *_: None)
    tt.fill(again, "en", lambda _: "سلام", threading.Event(), lambda *_: None)
    assert draft(tmp_path).empty == 0


def test_bad_lines_stay_empty(tmp_path):
    d = draft(tmp_path)
    tt.fill(d, "en", lambda _: "", threading.Event(), lambda *_: None)
    again = draft(tmp_path)
    assert again.empty == 2 and all(line.machine for line in again.lines)
    tt.fill(again, "en", lambda _: "درود", threading.Event(), lambda *_: None)
    assert not draft(tmp_path).empty


def test_vtt(tmp_path):
    p = tmp_path / "中文.vtt"
    p.write_text("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n<v Ana><b>Hi</b> &amp; hello</v>\n")
    d = draft(tmp_path, p.name)
    tt.fill(d, "en", lambda _: "سلام", threading.Event(), lambda *_: None)
    text = d.save(allow_machine=True).read_text("utf8")
    assert "<v Ana><b>سلام</b> &amp; سلام</v>" in text and "Ana:" not in text


def test_manifest():
    assert len(tt.LANGUAGES) == 82
    assert len(tt.files("en", "fa")) == 6
    for code in tt.LANGUAGES:
        for pair in [(code, "en"), ("en", code)]:
            if pair[0] != pair[1]:
                assert all(n > 0 and len(h) == 64 for n, h in tt.files(*pair).values())
    for pair in [("en","en"), ("en","../fa"), ("fa","zh-Hant")]:
        with pytest.raises(ValueError):
            tt.files(*pair)

def test_script_and_truncation():
    for lang, good in [("ar","أهلاً"), ("fa","می‌روم"), ("zh","你好"), ("th","สวัสดี"), ("en","Hello"), ("de","Hallo")]:
        assert tt.matches_script(good, lang)
        assert not tt.matches_script("سلام" if lang in {"en","de"} else "Hello", lang)
    assert not tt.translate_line("Hello", lambda _: "Hi", "fa")
    assert not tt.translate_line("真的" * 100, lambda _: pytest.fail("oversize sent to engine"))
    assert not tt.translate_line("Hello everyone", lambda _: "Hello…")
    assert not tt.translate_line("Hi", lambda _: "")
    assert tt.translate_line("Hello…", lambda _: "سلام…") == "سلام…"
    assert tt.translate_line("Ana: Meet at 12:30", lambda _: "سلام") == "Ana: سلام 12:30"
    assert tt.translate_line("Meet at 12:30", lambda _: "سلام") == "سلام 12:30"


def test_install_guards(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(tt, "find_deno", lambda: "deno")
    monkeypatch.setattr(tt.downloads, "download_verified", lambda *args, **kw: calls.append((args, kw)))
    missing = tt.missing(tmp_path, "en", "fa")
    cancel = threading.Event()

    def install(keys):
        tt.install(tmp_path, "en", "fa", keys, cancel, lambda *_: None)

    with pytest.raises(tt.downloads.DownloadError):
        install([])
    monkeypatch.setattr(tt.offline, "_override", True)
    with pytest.raises(tt.offline.OfflineModeError):
        install(missing)
    monkeypatch.setattr(tt.offline, "_override", False)
    cancel.set()
    with pytest.raises(tt.downloads.DownloadCancelled):
        install(missing)
    cancel.clear()
    assert not calls
    install(missing)
    assert len(calls) == 6
    for (url, path), kw in calls:
        assert url == f"https://raw.githubusercontent.com/dkaraush/tinytranslate/{tt.PIN}/{path.relative_to(tmp_path).as_posix()}"
        assert (kw["size"], kw["sha256"]) == tt.files("en","fa")[path.relative_to(tmp_path).as_posix()]
    monkeypatch.setattr(tt.distribution, "is_store_build", lambda: True)
    with pytest.raises(tt.Unavailable):
        install(missing)


def test_markers_and_hand_edits(tmp_path):
    d = draft(tmp_path)
    d.suggest(0, "en", "درود")
    d.keep(0, "درود", 1, accept=False)
    assert draft(tmp_path).lines[0].machine == "en"
    with pytest.raises(StaleDraft):
        d.suggest(0, "en", "another")
    d.keep(0, "می‌روم", 1, accept=False)
    assert not draft(tmp_path).lines[0].machine
    assert draft(tmp_path).lines[0].translation == "می‌روم"

def test_same_size_damage_and_retry(monkeypatch, tmp_path):
    import hashlib

    monkeypatch.setattr(tt, "find_deno", lambda: "deno")
    for key in tt.files("en", "fa"):
        value = b"right"
        monkeypatch.setitem(tt._ASSETS, key, (len(value), hashlib.sha256(value).hexdigest()))
        path = tmp_path / key
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(value)
    assert not tt.missing(tmp_path, "en", "fa")
    key = "web/tinytranslate.wasm"
    (tmp_path / key).write_bytes(b"wrong")
    assert tt.missing(tmp_path, "en", "fa") == [key]
    monkeypatch.setattr(tt.offline, "_override", False)
    monkeypatch.setattr(tt.downloads, "download_verified", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError):
        tt.install(tmp_path, "en", "fa", [key], threading.Event(), lambda *_: None)
    assert tt.missing(tmp_path, "en", "fa") == [key]
    monkeypatch.setattr(tt.downloads, "download_verified", lambda url, dest, **kw: dest.write_bytes(value))
    tt.install(tmp_path, "en", "fa", [key], threading.Event(), lambda *_: None)
    assert not tt.missing(tmp_path, "en", "fa")


def test_duplicate_and_crash(tmp_path):
    d = draft(tmp_path)
    d.suggest(0, "en", "درود")
    tt.fill(d, "en", lambda _: "درود", threading.Event(), lambda *_: None)
    assert not draft(tmp_path).lines[1].translation
    with pytest.raises(RuntimeError):
        tt.fill(d, "en", lambda _: "سلام", threading.Event(),
                lambda *_: (_ for _ in ()).throw(RuntimeError()))
    assert draft(tmp_path).lines[1].translation == "سلام"


@pytest.mark.parametrize("stop_at", [1, 5, 9])
def test_restart_twice(tmp_path, stop_at):
    p = tmp_path / "تست.json"
    import json
    p.write_text(json.dumps([dict(start=i, end=i+1, speaker="مریم", text="First") for i in range(10)]))
    cancel = threading.Event()
    tt.fill(draft(tmp_path, p.name), "en", lambda _: "سلام", cancel,
            lambda n, total: cancel.set() if n == stop_at else None)
    assert draft(tmp_path, p.name).empty == 10 - stop_at
    d = draft(tmp_path, p.name)
    tt.fill(d, "en", lambda _: "درود", threading.Event(), lambda *_: None)
    content = d.save(allow_machine=True).read_text("utf8")
    assert content.count("مریم: ") == 10 and content.count("سلام") == stop_at


def test_speaker_echo_and_oversize():
    for label in ("Speaker 02: ", "گوینده ۱۲: ", "Linh: "):
        assert tt.translate_line(label + "Hello", lambda _: "Hola") == label + "Hola"
    assert tt.translate_line("Hello everyone", lambda s: s, "es") == ""
    assert tt.translate_line("Okay.", lambda s: s, "de") == "Okay."
    assert tt.translate_line("a" * 100000, lambda _: pytest.fail("oversize cue sent")) == ""


def test_markup_is_bound_to_source(tmp_path):
    def open_track(name, body):
        p = tmp_path / name
        p.write_text(f"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n{body}\n")
        return draft(tmp_path, name)
    first = open_track("one.vtt", "<b>Hello</b>")
    first.suggest(0, "en", "<b>سلام</b>")
    first.keep(0, first.lines[0].translation, 0)
    assert open_track("two.vtt", "Hello").empty == 1
    voice = open_track("v.vtt", "<v Ana>Hi &amp; bye</v>")
    voice.keep(0, "<v Ana>سلام & خداحافظ</v>", 0)
    assert "<v Ana>سلام &amp; خداحافظ</v>" in voice.save().read_text("utf8")


def test_failure_cannot_clear_sibling(tmp_path):
    def open_cut(start):
        return Draft.open(tmp_path / "x.json", "es", folder=tmp_path,
                          segments=[dict(start=start, end=start+1, text="Hello")])
    first = open_cut(0)
    first.suggest(0, "en", "")
    open_cut(1).keep(0, "Manually reviewed", 0)
    first.keep(0, "", 0)
    assert open_cut(1).lines[0].translation == "Manually reviewed"


def test_pre_upgrade_formatted_draft_after_plain_open(tmp_path):
    import sqlite3
    from contextlib import closing
    plain = tmp_path / "plain.vtt"
    body = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHello\n"
    plain.write_text(body)
    old = draft(tmp_path, plain.name)
    old.keep(0, "Hand", 0)
    with closing(sqlite3.connect(old.database)) as db, db:
        db.execute("DROP TABLE suggestions")
    assert draft(tmp_path, plain.name).lines[0].translation == "Hand"
    tagged = tmp_path / "tagged.vtt"
    tagged.write_text(body.replace("Hello","<b>Hello</b>"))
    assert draft(tmp_path, tagged.name).lines[0].translation == "Hand"


def test_number_context_and_fallback():
    assert tt.translate_line("2 minutes ago.", lambda s: "Vor 2 Minuten.", "de") == "Vor 2 Minuten."
    assert tt.translate_line("2 minutes ago.", lambda s: "۲ دقیقه پیش.", "fa") == "2 دقیقه پیش."
    assert tt.translate_line("۲ days", lambda s: "3 Tage" if "۲" in s else "Tage", "de") == "۲ Tage"
    assert tt.translate_line("2 / 7", lambda s: pytest.fail("numbers only"), "en") == "2 / 7"
    assert tt.translate_line("۲ days", lambda s: "3 bis 5 Tage" if "۲" in s else "Tage", "de") == "۲ Tage"


def test_reader_is_a_file_not_a_long_command(tmp_path, monkeypatch):
    seen = []

    def start(cmd, **_):
        seen.extend(cmd)
        raise OSError

    monkeypatch.setattr(tt, "find_deno", lambda: "deno")
    monkeypatch.setattr(tt.subprocess, "Popen", start)
    with pytest.raises(OSError):
        tt.run(tmp_path, draft(tmp_path), "en", threading.Event(), lambda *_: None)
    script = next(a for a in seen if a.endswith(".mjs"))
    assert Path(script).parent == tmp_path and Path(script).read_bytes().decode() == tt._HOST
    assert "base64" not in " ".join(seen)
