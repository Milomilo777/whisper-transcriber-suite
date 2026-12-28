from types import SimpleNamespace

import pytest

from app.dialogs import timed_words as tw


def row(text):
    return dict(start=0, end=1, text=text, words=[dict(start=0, end=1, word=text)])


@pytest.mark.parametrize("text", ["However,", "'1", "001", "می‌گوید", "中文", "ไทย", "نعم", "đúng"])
def test_a_word_is_written_as_it_is(text):
    cells = tw.render([row(text)]).decode().splitlines()[1].split("\t")
    assert cells == ["1", "1", "0", "1000", text, ""]


@pytest.mark.parametrize("text, cell", [("=1", "'=1"), ("+2", "'+2"), ("-2", "'-2"), ("@x", "'@x"), ('"x"', '"""x"""')])
def test_a_spreadsheet_calculates_no_word(text, cell):
    assert tw.render([row(text)]).decode().splitlines()[1].split("\t")[4] == cell


@pytest.mark.parametrize("score", [True, None, float("nan"), -1, 2, "0.7", 0, 1, 0.5])
def test_score(score):
    r = row("a\\b\tc\nd")
    r["words"][0]["probability"] = score
    line = tw.render([r]).decode().splitlines()[1]
    expected = str(score) if type(score) in (int, float) and 0 <= score <= 1 else ""
    assert line.endswith("\ta\\\\b\\tc\\nd\t" + expected)


def test_incomplete():
    with pytest.raises(ValueError):
        tw.render([{**row("hi"), "text": "hi there"}])


@pytest.mark.parametrize("srt", [True, False])
def test_create_only(tmp_path, monkeypatch, srt):
    viewer = SimpleNamespace(segments=[row("yes")], json_path=str(tmp_path / "test.json"),
                             _closing=False, _run_file_job=lambda work, name, done, path: (work(), done()))
    path = tmp_path / ("می‌گوید.srt" if srt else "می‌گوید.tsv")
    monkeypatch.setattr(tw, "notify", lambda *a: None)
    monkeypatch.setattr(tw, "show_error", lambda *a, **kw: None)

    def cancel(**kw):
        assert kw["filetypes"] == [(path.suffix[1:].upper(), "*" + path.suffix)]
        assert kw["defaultextension"] == path.suffix
        return ""

    monkeypatch.setattr(tw.filedialog, "asksaveasfilename", cancel)
    tw.export(viewer, srt=srt)
    assert not path.exists()
    monkeypatch.setattr(tw.filedialog, "asksaveasfilename", lambda **kw: str(path))
    tw.export(viewer, srt=srt)
    assert path.read_bytes() == tw.render(viewer.segments, srt=srt)
    path.write_bytes(b"keep")
    tw.export(viewer, srt=srt)
    assert path.read_bytes() == b"keep"
