"""Reading paragraphs preserve the timeline and logical Unicode."""
from __future__ import annotations

import errno
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.dialogs import transcript_viewer as tv
from app.dialogs import viewer_exports
from core import segment_ops


def test_reading_groups_persian_and_chinese_by_speaker_and_pause():
    cues = [
        {"start": 1, "end": 2, "speaker": "الف", "text": "سلام، حال شما چطور است؟"},
        {"start": 3, "end": 4, "speaker": "الف", "text": "خوبم، ممنون."},
        {"start": 6, "end": 7, "speaker": "ب", "text": "你好。"},
        {"start": 7, "end": 8, "speaker": "ب", "text": "今天很好。"},
        {"start": 11, "end": 12, "speaker": "ب", "text": "再见！"},
    ]
    paragraphs = segment_ops.reading_paragraphs(cues)
    assert [(p.start, p.speaker, p.text) for p in paragraphs] == [
        (1, "الف", "سلام، حال شما چطور است؟ خوبم، ممنون."),
        (6, "ب", "你好。今天很好。"),
        (11, "ب", "再见！"),
    ]
    for fmt in ("txt", "md"):
        body = segment_ops.render_reading(paragraphs, fmt)
        assert body.count("\n\n") == 2
        assert "你好。今天很好。" in body
        assert "خوبم" in body
        assert "\u202b" not in body


def test_reading_caps_a_single_long_unpunctuated_cue():
    text = "这是没有标点的一段长中文" * 80
    paragraphs = segment_ops.reading_paragraphs([{"start": 13, "end": 20, "text": text}])
    assert len(paragraphs) > 1
    assert all(len(p.text) <= 420 and p.start == 13 for p in paragraphs)
    assert "".join(p.text for p in paragraphs) == text


def test_reading_export_refuses_an_existing_file(tmp_path, monkeypatch):
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.segments = [{"start": 1, "end": 2, "text": "سلام"}]
    viewer.json_path = str(tmp_path / "transcript.json")
    target = tmp_path / "transcript.txt"
    target.write_bytes(b"original")
    errors = []
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", lambda **k: str(target))
    monkeypatch.setattr(tv, "show_error", lambda *a, **k: errors.append(a))
    viewer._export_paragraphs("txt")
    assert target.read_bytes() == b"original"
    assert errors
    elsewhere = tmp_path / "transcript.paragraphs.txt"
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", lambda **k: str(elsewhere))
    monkeypatch.setattr(tv, "notify", lambda *a, **k: None)
    viewer._export_paragraphs("txt")
    assert elsewhere.read_text(encoding="utf-8") == "سلام\n"


@pytest.fixture
def copy_viewer(monkeypatch):
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer._w = ".viewer"  # Tk uses the widget path in assertion messages.
    viewer.segments = [
        {"start": 0, "end": 1, "speaker": "A", "text": "First"},
        {"start": 1, "end": 2, "speaker": "A", "text": "line."},
        {"start": 2, "end": 3, "speaker": "B", "text": "Old"},
    ]
    viewer.filtered_indices = [0]
    viewer._dirty = False
    viewer._populate_listbox = lambda: None
    viewer.clipboard_clear = MagicMock()
    viewer.clipboard_append = MagicMock()
    viewer.clipboard_get = MagicMock(return_value="A: First line.\n\nB: Old\n")
    monkeypatch.setattr(tv, "notify", MagicMock())
    return viewer


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_copy_full_transcript_matches_plain_export_after_edits(copy_viewer, tmp_path, monkeypatch, newline):
    viewer = copy_viewer
    viewer.json_path = str(tmp_path / "source.json")
    viewer._apply_cue_text(2, "سلام،\nدنیا! *42*", "Edit cue text")
    monkeypatch.setattr(tv, "ask_text", lambda *a, **k: "ب")
    viewer._rename_speaker("B")
    target = tmp_path / "paragraphs.txt"
    picker = MagicMock(return_value=str(target))
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", picker)
    viewer._export_paragraphs("txt")
    tv.notify.reset_mock()

    viewer.clipboard_get = lambda: viewer.clipboard_append.call_args.args[0].replace("\n", newline)
    viewer._copy_full_transcript()
    picker.assert_called_once()
    viewer.clipboard_clear.assert_called_once()
    viewer.clipboard_append.assert_called_once_with("A: First line.\n\nب: سلام، دنیا! *42*\n")
    assert viewer.clipboard_append.call_args.args[0].encode("utf-8") == target.read_bytes()
    assert viewer._dirty and viewer.filtered_indices == [0]
    tv.notify.assert_called_once_with(viewer, "Copied.", "success")


def test_copy_menu_counts_all_paragraphs_only_when_lines_are_hidden(copy_viewer, monkeypatch):
    viewer = copy_viewer
    viewer.master = None
    widgets = MagicMock()
    monkeypatch.setattr(tv, "tk", widgets)
    monkeypatch.setattr(tv, "ttk", MagicMock())
    monkeypatch.setattr(tv.script_fonts, "use_text_font", lambda _w: None)
    menu = widgets.Menu.return_value
    entries = []
    menu.add_command.side_effect = lambda **kw: entries.append(kw)
    menu.add_separator.side_effect = lambda: entries.append(None)
    menu.index.side_effect = lambda which: len(entries) - 1 if which == "end" else None
    viewer._build_reading_controls(MagicMock(), MagicMock())
    copy = entries.index(dict(label="Copy full transcript", command=viewer._copy_full_transcript))
    assert entries[copy + 1] is None
    assert entries[-1]["command"] == viewer._open_json_folder
    post = widgets.Menu.call_args.kwargs["postcommand"]
    viewer._reading_enabled.get.return_value = False
    post()
    menu.entryconfigure.assert_called_with(copy, label="Copy all paragraphs (2)")
    viewer.filtered_indices = []
    viewer.segments[2]["speaker"] = "A"
    post()
    menu.entryconfigure.assert_called_with(copy, label="Copy all paragraphs (1)")
    viewer._reading_enabled.get.return_value = True
    post()
    menu.entryconfigure.assert_called_with(copy, label="Copy full transcript")
    viewer._reading_enabled.get.return_value = False
    viewer.filtered_indices = [0, 1, 2]
    post()
    menu.entryconfigure.assert_called_with(copy, label="Copy full transcript")


@pytest.mark.parametrize("failure", ["clear", "append", "read", "truncated"])
def test_copy_full_transcript_never_confirms_a_failed_copy(copy_viewer, failure):
    viewer = copy_viewer
    if failure == "truncated":
        viewer.clipboard_get = lambda: "A: First line."
    else:
        method = "get" if failure == "read" else failure
        setattr(viewer, "clipboard_" + method, MagicMock(side_effect=tv.tk.TclError("busy")))
    viewer._copy_full_transcript()
    tv.notify.assert_called_once_with(viewer, "Could not copy the transcript.", "warning")


def test_copy_empty_transcript_preserves_clipboard(copy_viewer):
    viewer = copy_viewer
    viewer.segments = [{"text": " \r\n", "speaker": "A"}]
    viewer._copy_full_transcript()
    viewer.clipboard_clear.assert_not_called()
    viewer.clipboard_append.assert_not_called()
    tv.notify.assert_called_once_with(viewer, "The transcript is empty.", "info")


@pytest.mark.parametrize("destination_exists", [False, True])
def test_new_paragraph_export_on_a_volume_without_hard_links(tmp_path, monkeypatch, destination_exists):
    destination = tmp_path / "paragraphs.md"
    if destination_exists:
        destination.write_bytes(b"earlier export")

    def unsupported_link(*_args):
        raise OSError(errno.ENOTSUP, "hard links unavailable")

    monkeypatch.setattr(viewer_exports, "os", SimpleNamespace(
        name="posix", path=os.path, stat=os.stat, fstat=os.fstat, unlink=os.unlink, link=unsupported_link,
    ))
    content = "سلام\n".encode("utf-8")
    if destination_exists:
        with pytest.raises(FileExistsError):
            viewer_exports.write_atomically(str(destination), content, create_only=True)
        assert destination.read_bytes() == b"earlier export"
    else:
        stamp = viewer_exports.write_atomically(str(destination), content, create_only=True)
        assert stamp == viewer_exports.file_stamp(str(destination))
        assert destination.read_bytes() == content
    assert list(tmp_path.iterdir()) == [destination]


def _held_twice(monkeypatch, meanwhile=lambda: None):
    real, tries = os.replace, []

    def replace(src, dst):
        tries.append(dst)
        if len(tries) < 3:
            meanwhile()
            raise PermissionError(13, "held by a scanner")
        real(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    return tries


def test_save_waits_for_a_file_that_is_held_for_a_moment(tmp_path, monkeypatch):
    target = tmp_path / "talk.json"
    target.write_bytes(b"old")
    tries = _held_twice(monkeypatch)
    viewer_exports.write_atomically(str(target), b"new", viewer_exports.file_stamp(str(target)))
    assert target.read_bytes() == b"new" and len(tries) == 3
    assert [p.name for p in tmp_path.iterdir()] == ["talk.json"]


def test_save_keeps_what_the_other_program_wrote_while_it_waited(tmp_path, monkeypatch):
    target = tmp_path / "talk.json"
    target.write_bytes(b"old")
    _held_twice(monkeypatch, lambda: target.write_bytes(b"written by the other program"))
    with pytest.raises(viewer_exports.ChangedWhileBuilding):
        viewer_exports.write_atomically(str(target), b"new", viewer_exports.file_stamp(str(target)))
    assert target.read_bytes() == b"written by the other program"
    assert [p.name for p in tmp_path.iterdir()] == ["talk.json"]


@pytest.mark.parametrize("count", [1, 3])
def test_a_word_file_of_an_older_version_still_matches(tmp_path, count):
    pytest.importorskip("docx")
    import io
    import zipfile

    segments = [{"start": i, "end": i + 1, "text": f"Line {i}"} for i in range(count)]
    now = viewer_exports.render_bytes("docx", segments, "talk.mp3")
    new = f"{count} segment{'' if count == 1 else 's'} \u00b7 ".encode()

    def rewritten(old, fresh):
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(now)) as source, zipfile.ZipFile(out, "w") as target:
            assert old in source.read("word/document.xml")
            for name in source.namelist():
                data = source.read(name)
                target.writestr(name, data.replace(old, fresh) if name == "word/document.xml" else data)
        return viewer_exports.signature("docx", out.getvalue())

    mine = viewer_exports.signature("docx", now)
    assert mine is not None
    assert rewritten(new, f"{count} segment(s) \u00b7 ".encode()) == mine
    assert rewritten(new, f"{count + 1} segments \u00b7 ".encode()) != mine
    assert rewritten(b"Line 0", b"Line 9") != mine
