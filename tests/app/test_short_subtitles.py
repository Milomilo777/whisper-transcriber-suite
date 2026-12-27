from types import SimpleNamespace

import pytest

from app.dialogs import short_subtitles as short


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    monkeypatch.setattr(short, "notify", lambda *a, **kw: None)
    monkeypatch.setattr(short, "show_error", lambda *a, **kw: None)
    return SimpleNamespace(segments=[dict(text="A longer sentence. " * 18, start=0, end=14)],
                           json_path=str(tmp_path / "film.json"), _closing=False,
                           _run_file_job=lambda work, name, done, *a: (work(), done()))


def test_short_file_is_independent(tmp_path, viewer, monkeypatch):
    own = tmp_path / "film.srt"
    copy = tmp_path / "film.short.srt"
    original = viewer.segments
    for path in (own, copy):
        monkeypatch.setattr(short.filedialog, "asksaveasfilename", lambda **kw: str(path))
        short.run(viewer, "en", export=True)
    assert not own.exists()
    assert copy.read_bytes().count(b"-->") > 1
    assert viewer.segments is original
    copy.write_bytes(b"other export")
    short.run(viewer, "en", export=True)
    assert copy.read_bytes() == b"other export"


def test_one_edit_and_stale_result(viewer):
    applied = []
    viewer._apply_edit = lambda rows, label: applied.append(rows)
    short.run(viewer, "en")
    assert len(applied) == 1 and len(applied[0]) > 1

    def refresh(work, name, done, *args):
        work()
        viewer.segments = []
        done()

    viewer._run_file_job = refresh
    short.run(viewer, "en")
    assert len(applied) == 1


def test_real_viewer_history_undo(viewer, monkeypatch):
    from app.dialogs import transcript_viewer as tv

    editor = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    editor.__dict__.update(viewer.__dict__)
    editor._dirty = False
    editor._active_segment_idx = editor._find_dialog = editor._row_menu = None
    editor._populate_listbox = lambda: None
    editor.language = "en"
    short.run(editor, "en")
    assert editor._dirty and len(editor.segments) > 1
    editor._undo_edit()
    assert not editor._dirty and editor.segments == viewer.segments


@pytest.mark.parametrize("stem", ["color", "می‌نویسم", "中文"])
def test_same_name_in_delivery_folder(tmp_path, viewer, monkeypatch, stem):
    viewer.json_path = str(tmp_path / (stem + ".json"))
    target = tmp_path / "Delivery" / (stem + ".srt")
    target.parent.mkdir()
    monkeypatch.setattr(short.filedialog, "asksaveasfilename", lambda **kw: str(target))
    short.run(viewer, "en", export=True)
    assert target.read_bytes().count(b"-->") > 1
    target.write_bytes(b"another export")
    short.run(viewer, "en", export=True)
    assert target.read_bytes() == b"another export"

@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("text", ["می‌روم خانه", "نعم هنا", "last line"])
def test_background_split_during_cue_dialog(viewer, monkeypatch, split, text):
    from app.dialogs import transcript_viewer as tv

    editor = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    editor.__dict__.update(viewer.__dict__)
    editor._dirty = False
    monkeypatch.setattr(tv, "notify", lambda *a: None)
    editor._ear = editor._find_dialog = editor._row_menu = None
    editor._populate_listbox = lambda: None
    editor.language = "en"
    editor.segments.append(dict(start=15, end=18, text=text))
    original = editor.segments
    pending = []
    editor._run_file_job = lambda work, name, done, *a: (work(), pending.append(done))
    short.run(editor, "en")

    def dialog(*args):
        pending.pop()()
        assert not editor._apply_edit([dict(original[0], text="other")], "Replace")
        return SimpleNamespace(result=(text.index(" "), None) if split else text + "!")

    monkeypatch.setattr(tv, "SplitCueDialog" if split else "EditCueDialog", dialog)
    (editor._open_split_cue if split else editor._edit_cue_text)(1)
    assert editor.segments[0] == original[0]
    assert [r["text"] for r in editor.segments[1:]] == (text.split() if split else [text + "!"])
    editor._undo_edit()
    assert editor.segments is original
    editor._redo_edit()
    short.run(editor, "en")
    pending.pop()()
    assert len(editor.segments) > 3


def test_rejected_split_does_not_advertise_undo(viewer, monkeypatch):
    notices = []
    monkeypatch.setattr(short, "notify", lambda *a: notices.append(a))
    viewer._apply_edit = lambda rows, label: False
    short.run(viewer, "en")
    assert not notices
