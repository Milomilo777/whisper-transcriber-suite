"""A viewer Save must respect edits made outside the transcript JSON."""
import pytest

from app.dialogs import transcript_viewer as tv
from core.writers import json_writer


@pytest.mark.parametrize("when", ["before", "during", "unverified"])
def test_new_srt_requires_the_opened_json_revision(tmp_path, monkeypatch, when):
    from core import _checkpoint

    path = tmp_path / "talk.json"
    path.write_text(json_writer.write([{"start": 0, "end": 2, "text": "Draft"}]), encoding="utf-8")
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.json_path = str(path)
    viewer._synced_siblings = {}
    viewer._sibling_plan = {}
    viewer._sibling_unchecked = set()
    viewer._wait_for_subtitle_files = lambda: None
    if when == "unverified":
        def fail_stat(fd):
            raise OSError("cannot inspect transcript")

        with monkeypatch.context() as patch:
            patch.setattr(tv.os, "fstat", fail_stat)
            viewer._load_segments()
        assert viewer.segments and viewer._disk_stamp is None
    else:
        viewer._load_segments()
    errors = []
    monkeypatch.setattr(tv, "show_error", lambda *args, **kw: errors.append(args))
    monkeypatch.setattr(tv, "notify", lambda *_: None)

    def correct(*args):
        path.write_bytes(path.read_bytes().replace(b"Draft", b"Final"))

    if when == "before":
        correct()
    else:
        monkeypatch.setattr(_checkpoint, "_flush_to_disk", correct)
    assert viewer._export_srt_for_subtitle_edit() is None
    assert errors and not path.with_suffix(".srt").exists()
    assert not viewer._synced_siblings


def test_failed_json_load_cannot_create_an_empty_srt(tmp_path, monkeypatch):
    path = tmp_path / "broken.json"
    path.write_bytes(b"[{")
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.json_path = str(path)
    viewer._wait_for_subtitle_files = lambda: None
    monkeypatch.setattr(tv.messagebox, "showerror", lambda *args, **kwargs: None)
    monkeypatch.setattr(tv, "show_error", lambda *args, **kwargs: None)
    viewer._load_segments()
    assert viewer._export_srt_for_subtitle_edit() is None
    assert not path.with_suffix(".srt").exists()


def test_dirty_srt_export_cannot_adopt_an_intermediate_json_revision(tmp_path, monkeypatch):
    from core import _checkpoint

    path = tmp_path / "talk.json"
    path.write_text(json_writer.write([{"start": 0, "end": 2, "text": "Draft"}]), encoding="utf-8")
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.json_path = str(path)
    viewer._synced_siblings = {}
    viewer._sibling_plan = {}
    viewer._sibling_unchecked = set()
    viewer._wait_for_subtitle_files = lambda: None
    viewer._populate_listbox = lambda: None
    viewer._load_segments()
    viewer._apply_cue_text(0, "Unsaved", "Edit cue")
    original = path.stat()
    data = path.read_bytes()
    path.write_bytes(data.replace(b"Draft", b"Other"))

    def restore(*args):
        path.write_bytes(data)
        tv.os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))

    monkeypatch.setattr(_checkpoint, "_flush_to_disk", restore)
    monkeypatch.setattr(tv, "notify", lambda *_: None)
    viewer._export_srt_for_subtitle_edit()
    assert "Draft" in path.with_suffix(".srt").read_text(encoding="utf-8")


def test_subtitle_edit_does_not_replace_an_srt_that_arrives_during_export(tmp_path, monkeypatch):
    path = tmp_path / "talk.json"
    subtitle = path.with_suffix(".srt")
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.json_path = str(path)
    viewer.segments = [{"start": 0, "end": 2, "text": "Draft"}]
    path.write_text(json_writer.write(viewer.segments), encoding="utf-8")
    viewer._synced_siblings = {}
    viewer._sibling_plan = {}
    viewer._sibling_unchecked = set()
    viewer._wait_for_subtitle_files = lambda: None
    viewer._app_config = lambda: {}
    opened, errors = [], []
    monkeypatch.setattr(tv.subtitle_edit_ui, "open_in_subtitle_edit", lambda *args: opened.append(args))
    monkeypatch.setattr(tv, "notify", lambda *_: None)
    monkeypatch.setattr(tv, "show_error", lambda *a, **kw: errors.append(a))
    manual = b"1\n00:00:00,000 --> 00:00:02,000\nFinal wording\n"

    def find_editor_while_another_program_saves(*args, **kwargs):
        if not subtitle.exists():
            with subtitle.open("xb") as stream:
                stream.write(manual)
        return "SubtitleEdit.exe"

    monkeypatch.setattr(tv.subtitle_edit, "find_subtitle_edit", find_editor_while_another_program_saves)
    viewer._open_in_subtitle_edit()
    assert subtitle.read_bytes() == manual
    assert str(subtitle) not in viewer._synced_siblings
    assert errors and not opened


def test_clean_viewer_creates_srt_from_latest_saved_json(tmp_path, monkeypatch):
    path = tmp_path / "talk.json"
    path.write_text(json_writer.write([{"start": 0, "end": 2, "text": "Draft"}]), encoding="utf-8")
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.json_path = str(path)
    viewer._synced_siblings = {}
    viewer._sibling_plan = {}
    viewer._sibling_unchecked = set()
    viewer._wait_for_subtitle_files = lambda: True
    viewer._app_config = lambda: {}
    viewer._load_segments()
    path.write_text(json_writer.write([{"start": 0, "end": 2, "text": "Final"}]), encoding="utf-8")
    opened = []
    monkeypatch.setattr(tv, "notify", lambda *_: None)
    monkeypatch.setattr(tv.subtitle_edit, "find_subtitle_edit", lambda *args: "SubtitleEdit.exe")
    monkeypatch.setattr(tv.subtitle_edit_ui, "open_in_subtitle_edit", lambda *args: opened.append(args[-1]))
    viewer._open_in_subtitle_edit()
    subtitle = path.with_suffix(".srt")
    assert opened == [str(subtitle)]
    assert "Final" in subtitle.read_text(encoding="utf-8")
    assert viewer.segments[0]["text"] == "Draft"
    assert viewer._disk_stamp != tv._file_stamp(str(path))


def test_failed_json_load_cannot_create_an_empty_subtitle(tmp_path, monkeypatch):
    path = tmp_path / "talk.json"
    path.write_text('["not a cue"]', encoding="utf-8")
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.json_path = str(path)
    viewer._wait_for_subtitle_files = lambda: True
    viewer._synced_siblings = {}
    viewer._sibling_plan = {}
    viewer._sibling_unchecked = set()
    errors = []
    monkeypatch.setattr(tv.messagebox, "showerror", lambda *a, **kw: None)
    monkeypatch.setattr(tv, "show_error", lambda *a, **kw: errors.append(a))
    monkeypatch.setattr(tv, "notify", lambda *_: None)
    viewer._load_segments()
    assert viewer._export_srt_for_subtitle_edit() is None
    assert errors and not path.with_suffix(".srt").exists()


def test_new_srt_edited_immediately_after_publication_is_not_adopted(tmp_path, monkeypatch):
    path = tmp_path / "talk.json"
    subtitle = path.with_suffix(".srt")
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.json_path = str(path)
    viewer.segments = [{"start": 0, "end": 2, "text": "Draft"}]
    viewer._synced_siblings = {}
    viewer._sibling_plan = {}
    viewer._sibling_unchecked = set()
    viewer._wait_for_subtitle_files = lambda: None
    monkeypatch.setattr(tv, "notify", lambda *_: None)
    write = tv._write_text_atomically

    def edit_after_write(*args, **kwargs):
        stamp = write(*args, **kwargs)
        subtitle.write_bytes(b"External edits")
        return stamp

    monkeypatch.setattr(tv, "_write_text_atomically", edit_after_write)
    assert viewer._export_srt_for_subtitle_edit() == str(subtitle)
    scan = tv.viewer_exports.ScanResult(viewer._synced_siblings, viewer._sibling_plan)
    report = tv.viewer_exports.update_exports(str(path), viewer.segments, scan)
    assert report.stale == [str(subtitle)]
    assert subtitle.read_bytes() == b"External edits"
