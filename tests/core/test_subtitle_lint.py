import json

import pytest

from core import subtitle_lint as lint


def run(capsys, *args):
    status = lint.main([*map(str, args), "--json"])
    out = capsys.readouterr()
    assert "private" not in out.out and "private" not in out.err
    return status, [json.loads(line) for line in out.out.splitlines()]


CUE = "1\n00:00:00,000 --> 00:00:02,000\nمی‌روم\u00a0،\nprivate\n\n"


def test_literal_and_patterns(tmp_path, capsys):
    a = tmp_path / "[a].srt"
    a.write_text(CUE, encoding="utf-8-sig")
    b = tmp_path / "b.vtt"
    b.write_text("WEBVTT\n\n00:00.000 --> 00:02.000\nprivate ,\nYes\nNo", encoding="utf-8")
    assert run(capsys, a) == (0, [{"input": 1, "issues": []}])
    status, rows = run(capsys, a, tmp_path / "*.*", b, tmp_path / "*.srt")
    assert status == 1 and len(rows) == 2
    assert rows[1]["input"] == 2
    assert {i["code"] for i in rows[1]["issues"]} == {"punctuation_space", "too_many_lines"}
    assert all(i["cue"] == 1 and i["severity"] == "warning" for i in rows[1]["issues"])


@pytest.mark.parametrize("bad", ["2\nbad --> time\nprivate", "2\n00:03,000 -> 00:04,000\nprivate",
                                 "2\n00:03,000 --> 00:04,000"])
def test_dropped_cue(tmp_path, capsys, bad):
    path = tmp_path / "private.srt"
    path.write_text(CUE + bad + "\n\n3\n00:05,000 --> 00:07,000\nOK", encoding="utf-8")
    status, rows = run(capsys, path)
    assert status == 2 and rows[0]["issues"] == [{"code": "input_error", "severity": "error"}]


def test_language_gap_and_errors(tmp_path, capsys):
    p = tmp_path / "private.json"
    p.write_text(json.dumps(dict(language="en-US", segments=[
        dict(start=0, end=2, text="'Hello\""), dict(start=2.082, end=4, text="private")])))
    empty = tmp_path / "empty.srt"
    empty.touch()
    status, rows = run(capsys, empty, tmp_path / "*.missing", tmp_path, p)
    assert status == 2 and len(rows) == 4
    assert [(i["cue"], i["code"]) for i in rows[-1]["issues"]] == [
        (1, "mismatched_quotes"), (2, "gap_too_small")]


def test_bounded(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(lint, "_MAX_FILES", 1)
    for name in ("a.srt", "b.srt"):
        (tmp_path / name).write_text(CUE, encoding="utf-8")
    assert run(capsys, tmp_path / "*.srt")[0] == 2


@pytest.mark.parametrize("timing", ["00:00:61,000 --> 00:00:63,000", "00:01,000 --> 00:03,000oops"])
def test_invalid_clock(tmp_path, capsys, timing):
    p = tmp_path / "test.srt"
    p.write_text(timing + "\nprivate", encoding="utf-8")
    assert run(capsys, p)[0] == 2


@pytest.mark.parametrize("body", ["<i>Hello ,</i>", "Set it to .5", "Install .NET", "Edit .gitignore"])
def test_protected_import(tmp_path, capsys, body):
    p = tmp_path / "test.srt"
    p.write_text("00:01,000 --> 00:03,000\n" + body, encoding="utf-8")
    assert run(capsys, p)[0] == 0


def test_private_arguments(capsys):
    with pytest.raises(SystemExit):
        lint.main(["--private.srt"])
    assert "private" not in capsys.readouterr().err
    assert lint.main(["first.srt", "--json", "private.srt"]) == 2
    assert len(capsys.readouterr().out.splitlines()) == 2


def test_missing_header(tmp_path, capsys):
    path = tmp_path / "bad.vtt"
    path.write_text("00:00.000 --> 00:02.000\nHi")
    assert run(capsys, path)[0] == 2


def test_size_limit(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(lint, "_MAX_BYTES", 20)
    path = tmp_path / "large.srt"
    path.write_text(CUE, encoding="utf-8")
    assert run(capsys, path)[0] == 2


def test_suffix_is_format_specific(tmp_path, capsys):
    path = tmp_path / "line.srt"
    path.write_text("00:01,000 --> 00:03,000 garbage:yes\nOK")
    assert run(capsys, path)[0] == 2


def test_other_line_after_markup(tmp_path, capsys):
    path = tmp_path / "line.vtt"
    path.write_text("WEBVTT\n\n00:01.000 --> 00:03.000 align:start\n<i>Hello</i>\nBye ,")
    status, rows = run(capsys, path)
    assert status == 1 and rows[0]["issues"][0]["code"] == "punctuation_space"
