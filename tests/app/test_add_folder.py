"""Recursive additions, transcript evidence and the folder decision window."""
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import folder_scan as fs
from core import burn_subs
from core.history import HistoryDB


def populate(root, *names):
    for name in names:
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()


def finished_history(outputs):
    return SimpleNamespace(list_transcriptions=lambda limit: [
        dict(status="finished", file_path=path, output_paths=paths, run_options={})
        for path, paths in outputs.items()
    ])


def write_subtitle(path):
    path.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")


def test_tree_natural_order_and_skips(tmp_path):
    populate(tmp_path, "Lecture 10.mp3", "Lecture 2.wav",
             "Lecture 2.srt", "Lecture 10.txt", ".hidden/a.wav", "._file.wav",
             "中文/می‌خواهم ۲.wav", "中文/می‌خواهم ۲.vtt", "中文/新/abc.mp4",
             "中文/新/abc.docx", "orphan-subbed.mp4", "tmp.f137.mp4.part")
    staged = tmp_path / ".burn-staged.mp4"
    staged.write_bytes(b"encoded")
    burn_subs._publish_burn(str(staged), str(tmp_path / "Lecture 10-subbed.mp4"), False)
    (tmp_path / "中文/می‌خواهم ۲.json").write_text('{"segments":[{"text":"spoken"}]}', encoding="utf-8")
    result = fs.scan([str(tmp_path)])
    assert [Path(p).name for p in result.selected()] == [
        "Lecture 2.wav", "Lecture 10.mp3", "orphan-subbed.mp4", "abc.mp4"]
    assert len(result.selected(skip_done=False)) == 5
    assert len(result.selected(include_subfolders=False)) == 3
    assert result.done == {str(tmp_path / "中文/می‌خواهم ۲.wav")}


def test_only_the_apps_burn_and_placeholder_are_skipped(tmp_path):
    recordings = ("درس.wav", "درس-subbed.wav", "درس-subbed (2).wav", "film.mp4", "other-subbed.mp4")
    for name in (*recordings, "film-subbed.mp4", "film-subbed (2).mp4", ".burn-abcdefgh.mp4"):
        (tmp_path / name).write_bytes(name.encode())
    staged = tmp_path / ".burn-staged.mp4"
    staged.write_bytes(b"encoded")
    burn_subs._publish_burn(str(staged), str(tmp_path / "custom.mp4"), False)
    reserved = burn_subs.reserve_output_path(str(tmp_path / "next-subbed.mp4"))
    active = Path(burn_subs._create_burn_temp(str(tmp_path), ".mp4"))
    active.write_bytes(b"partial")
    try:
        assert sorted(fs.scan([str(tmp_path)]).selected()) == sorted(str(tmp_path / n) for n in recordings)
        for target in (tmp_path / "custom.mp4", Path(reserved), active):
            staged.write_bytes(b"another recording")
            staged.replace(target)
            assert not fs.watch_skip_reason(str(target))
        assert len(fs.scan([str(tmp_path)]).selected()) == len(recordings) + 2  # hidden names stay out
    finally:
        burn_subs.release_reserved_path(reserved)


def test_configured_json_and_bad_json(tmp_path):
    populate(tmp_path, "ทดสอบ.mp4", "bài.wav", "other.wav", "results/ทดสอบ-out.json")
    (tmp_path / "results/ทดสอบ-out.json").write_text('{"segments":[{"text":"hi"}]}')
    (tmp_path / "bài.json").write_text('{"segments": "no"}')
    (tmp_path / "other.json").write_text('{"segments": [')
    result = fs.scan([str(tmp_path)], config={"output_filename_template": "results/{base}-out.{ext}"})
    assert result.done == {str(tmp_path / "ทดสอบ.mp4")}


def test_segment_wrapper_requires_text_on_every_row(tmp_path):
    import json

    rows = {"می‌روم": [None, 17], "中文": [{"start": 0, "end": 1, "scene": "x.jpg"}],
            "mixed": [{"text": "ok"}, {"text": 22}], "empty": [], "one": [{"text": "one"}], "bài": [{"text": "yes"}]}
    for name, segments in rows.items():
        (tmp_path / f"{name}.mp3").touch()
        (tmp_path / f"{name}.json").write_text(json.dumps({"segments": segments}))
    result = fs.scan([str(tmp_path)])
    assert result.done == {str(tmp_path / f"{name}.mp3") for name in ("one", "bài")}


def test_translation_checks_english_writer_stem_and_template(tmp_path):
    from core.translate_task import translated_base
    from core.writers.json_writer import write

    populate(tmp_path, "เสียง.mp3", "เสียง2.mp3", "เสียง3.mp3", "normal.mp3")
    text = write([{"start": 0, "end": 1, "text": "Hello"}])
    for name, suffix in (("เสียง", ".json"), ("เสียง2", ".en.json"), ("เสียง3", ".th.json")):
        Path(translated_base(str(tmp_path / name)) + suffix).write_text(text, encoding="utf-8")
    (tmp_path / "normal.json").write_text(text, encoding="utf-8")
    config = {"output_filename_template": "{base}.{lang}.{ext}", "language": "th"}
    result = fs.scan([str(tmp_path)], config=config)
    assert result.done == {str(tmp_path / "normal.mp3")}
    result = fs.scan([str(tmp_path)], config=dict(config, translate_to_english=True))
    assert result.selected() == [str(tmp_path / "เสียง3.mp3")]


def test_cap_counts_unfinished_after_history_filter(tmp_path):
    populate(tmp_path, *(f"{i:04}.wav" for i in range(1001)))
    outputs = {}
    for i in range(1000):
        subtitle = tmp_path / f"{i:04}.srt"
        write_subtitle(subtitle)
        outputs[str(subtitle.with_suffix(".wav"))] = [str(subtitle)]
    history = finished_history(outputs)
    result = fs.scan([str(tmp_path)], history=history)
    assert result.selected() == [str(tmp_path / "1000.wav")]
    assert len(result.done) == 1000 and not result.capped
    assert len(result.selected(skip_done=False)) == fs.MAX_FILES


def test_dialog_limits_additions_after_toggling_skip(folder_app, monkeypatch):
    import threading
    from app.dialogs.add_folder import FolderDialog

    dialog = FolderDialog(folder_app, threading.Event())
    checked = []
    monkeypatch.setattr(dialog, "_read_lengths", checked.extend)
    files = [f"{i}.wav" for i in range(fs.MAX_FILES + 1)]
    dialog.show_result(fs.ScanResult(files=files, done=set(files[:-1])))
    assert checked == [files[-1]]
    assert not dialog.warning.cget("text")
    assert 0 < len(dialog.skipped.get_children()) < len(files) - 1
    dialog.skip_done.invoke()
    assert dialog.warning.cget("text")
    dialog.after(40, folder_app.quit)
    folder_app.mainloop()
    assert not dialog.skipped.get_children()
    dialog.add.invoke()
    assert folder_app.queued == files[:-1]


def test_recognises_writer_array_including_large_transcript(tmp_path):
    from core.writers.json_writer import write

    populate(tmp_path, "talk.wav", "other.wav", "long.wav")
    for name, n in [("talk", 1), ("long", 1200)]:
        text = write([{"start": i, "end": i + 1, "text": "سلام"} for i in range(n)])
        (tmp_path / f"{name}.json").write_text(text, encoding="utf-8")
    (tmp_path / "other.json").write_text('[{"not": "cues"}]')
    assert fs.scan([str(tmp_path)]).selected() == [str(tmp_path / "other.wav")]


def test_history_one_query_existing_outputs_only(tmp_path):
    populate(tmp_path, "a.wav", "b.wav", "c.wav", "other/a.srt", "other/b.srt")
    write_subtitle(tmp_path / "other/a.srt")
    write_subtitle(tmp_path / "other/b.srt")
    db = HistoryDB(tmp_path / "test.sqlite")
    try:
        for name, status in [("a", "finished"), ("b", "failed"), ("c", "finished")]:
            row = db.insert_transcription(os.path.join(str(tmp_path), ".", name + ".wav"))
            db.finish_transcription(row, status, [str(tmp_path / "other" / (name + ".srt"))])
        queries = []
        db._conn.set_trace_callback(queries.append)
        result = fs.scan([str(tmp_path)], history=db)
        assert result.done == {str(tmp_path / "a.wav")}
        assert len([q for q in queries if "SELECT" in q.upper()]) == 1
    finally:
        db.close()


@pytest.mark.skipif(os.name == "nt", reason="creating symlinks can require elevation")
def test_only_follows_chosen_root_link(tmp_path):
    populate(tmp_path, "media/a.wav", "outside/b.wav", "outside/a.json")
    (tmp_path / "outside/a.json").write_text('{"segments": [{"text":"spoken"}]}')
    root = tmp_path / "media"
    (root / "loop").symlink_to(root)
    (root / "file.wav").symlink_to(tmp_path / "outside/b.wav")
    (root / "a.json").symlink_to(tmp_path / "outside/a.json")
    (root / "link").symlink_to(tmp_path / "outside")
    result = fs.scan([str(root)])
    assert result.selected() == [str(root / "a.wav")]
    assert set(result.unavailable) == {str(p) for p in root.iterdir() if p.name != "a.wav"}
    assert fs.scan([str(root / "link")]).selected() == [str(tmp_path / "outside/b.wav")]
    both = fs.scan([str(root / "link"), str(tmp_path / "outside")])
    assert both.selected() == [str(tmp_path / "outside/b.wav")]


def test_cap_dedupe_and_cancel(tmp_path):
    populate(tmp_path, *(f"{i}.wav" for i in range(1001)))
    result = fs.scan([str(tmp_path), str(tmp_path)], files=[str(tmp_path / "0.wav")])
    assert result.capped and len(set(result.selected())) == 1000
    assert not fs.scan([str(tmp_path)], cancelled=lambda: True).selected()


@pytest.mark.parametrize("attr", [0x1000, 0x400000, 0x40000, 0x400])
def test_never_probe_cloud_files_or_junctions(tmp_path, monkeypatch, attr):
    populate(tmp_path, "movie.ts", "a.wav", "a.json")
    (tmp_path / "a.json").write_text('{"segments": [{"text":"spoken"}]}')
    original = os.lstat

    def metadata(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if Path(path).name in {"movie.ts", "a.json"}:
            return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=attr)
        return info

    monkeypatch.setattr(os, "lstat", metadata)
    monkeypatch.setattr(fs, "is_media_file", lambda path: "movie.ts" not in path or pytest.fail("probe"))
    assert fs.scan([str(tmp_path)]).selected() == [str(tmp_path / "a.wav")]


@pytest.mark.parametrize("names", [
    ("1.wav", "2.wav"),
    ("lecture.f12.wav", "lecture.f251.webm", "lecture.fhls-abc.wav", "lecture.temp.wav",
     "lecture.wav", "other.wav", "tmp.f137.mp4"),
])
def test_simple_drop_has_no_dialog(tmp_path, names):
    from app.dialogs.add_folder import add_folder

    populate(tmp_path, *names, "tmp.f137.mp4.part", "lecture.wav.part-Frag1", "lecture.wav.ytdl")
    queued = []
    app = SimpleNamespace(_closing=False, app_config={}, history=None,
                          _run_input_check=lambda work, done: done(work()),
                          _bulk_enqueue=lambda paths, **kw: queued.extend(paths))
    add_folder(app, [str(tmp_path)], dropped=True)
    assert queued == [str(tmp_path / name) for name in names]


def test_one_recording_beside_skipped_ones_is_shown_for_review(tmp_path, monkeypatch):
    from app import app as application
    from app.dialogs import add_folder as module

    populate(tmp_path, "1.wav", "2.wav")
    left_out = str(tmp_path / "2.wav")
    result = fs.ScanResult(files=[str(tmp_path / "1.wav")], unavailable=[left_out])
    monkeypatch.setattr(module, "scan", lambda *a, **kw: result)
    picked, shown = [], []
    monkeypatch.setattr(application, "_pick_dropped_file", lambda app, path: picked.append(path))
    monkeypatch.setattr(module, "FolderDialog", lambda app, stop: SimpleNamespace(show_result=shown.append))
    app = SimpleNamespace(_closing=False, app_config={}, history=None,
                          _run_input_check=lambda work, done: done(work()))
    module.add_folder(app, [str(tmp_path)], dropped=True)
    assert shown == [result] and not picked


@pytest.fixture
def folder_app():
    import tkinter as tk

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    root._closing = False
    root.app_config = {}
    root.history = None
    root._run_input_check = lambda work, done: done(work())
    root.queued = []
    root._bulk_enqueue = lambda paths, **kw: root.queued.extend(paths)
    try:
        yield root
    finally:
        root.destroy()


@pytest.mark.parametrize("language", ["en", "fa"])
def test_track_picker_shapes_media_text_and_keeps_ordinal(folder_app, monkeypatch, language):
    from tkinter import ttk
    from app import i18n, rtl_shaping
    from app.dialogs.media_audio import choose_audio_track, AudioTrack

    name = "clip 01 گفتگو.mkv"
    title = "تسجيل"
    tracks = [AudioTrack(0, "", "", 1, True), AudioTrack(1, "ar", title, 2, False)]

    def select(dialog):
        body, = dialog.winfo_children()
        label = next(w for w in body.winfo_children() if isinstance(w, ttk.Label))
        choice = next(w for w in body.winfo_children() if isinstance(w, ttk.Combobox))
        assert label.cget("text") == rtl_shaping.screen(name)
        assert rtl_shaping.screen(title) in choice.cget("values")[1]
        choice.current(1)
        next(w for w in body.winfo_children() if isinstance(w, ttk.Button)
             and w.cget("style") == "Accent.TButton").invoke()

    monkeypatch.setattr(folder_app, "wait_window", select)
    previous = i18n.current_language()
    try:
        i18n.set_language(language)
        assert choose_audio_track(folder_app, name, tracks) == 1
    finally:
        i18n.set_language(previous)
    assert tracks[1].title == title


def test_skipped_paths_are_shaped_for_display_only(folder_app, monkeypatch):
    import threading
    from app import rtl_shaping
    from app.dialogs.add_folder import FolderDialog

    dialog = FolderDialog(folder_app, threading.Event())
    monkeypatch.setattr(dialog, "_read_lengths", lambda paths: None)
    path = "media/تسجيل 02.wav"
    dialog.show_result(fs.ScanResult(files=[path], done={path}))
    iid, = dialog.skipped.get_children()
    assert dialog.skipped.set(iid, "path") == rtl_shaping.screen(path)
    dialog.skip_done.invoke()
    dialog.add.invoke()
    assert folder_app.queued == [path]


def test_multi_drop_shows_skipped_and_can_override(tmp_path, folder_app, monkeypatch):
    import threading
    from app.dialogs import add_folder as dialog

    populate(tmp_path, "one/录音.wav", "two/آواز/تست.wav")
    (tmp_path / "one/录音.json").write_text('{"segments":[{"text":"spoken"}]}')
    release = threading.Event()
    monkeypatch.setattr(dialog, "media_duration", lambda path: release.wait(5))
    try:
        dialog.add_folder(folder_app, [str(tmp_path / "one"), str(tmp_path / "two")], dropped=True)
        folder_app.update()
        window, = folder_app.winfo_children()
        assert window.skip.get() and window.include.get()
        assert "录音.wav" in str(window.skipped.item(window.skipped.get_children()[0], "values"))
        assert not window.add.instate(["disabled"])
        window.subfolders.invoke()
        assert window.add.instate(["disabled"])
        window.skip_done.invoke()
        window.add.invoke()
        assert folder_app.queued == [str(tmp_path / "one/录音.wav")]
    finally:
        release.set()


def test_cancel_drops_late_scan(tmp_path, folder_app):
    from app.dialogs.add_folder import add_folder
    from app.i18n import _

    pending = []
    folder_app._run_input_check = lambda work, done: pending.append((work, done))
    populate(tmp_path, "1.wav")
    add_folder(folder_app, [str(tmp_path)])
    window, = folder_app.winfo_children()
    assert window.title() == _("Add a folder")
    window.cancel.invoke()
    work, done = pending[0]
    done(work())
    assert not folder_app.winfo_children() and not folder_app.queued


def test_flat_drop_must_not_autoqueue_after_backend_change(tmp_path, folder_app):
    from app.dialogs.add_folder import add_folder

    pending = []
    folder_app._run_input_check = lambda work, done: pending.append((work, done))
    populate(tmp_path, "1.wav")
    add_folder(folder_app, [str(tmp_path)], dropped=True)
    work, done = pending[0]
    folder_app.app_config["transcribe_backend"] = "gemini"
    done(work())
    assert not folder_app.queued
    window, = folder_app.winfo_children()
    window.cancel.invoke()


def test_long_skipped_paths_scroll_without_widening_dialog(folder_app, monkeypatch):
    import threading
    from app.dialogs.add_folder import FolderDialog

    dialog = FolderDialog(folder_app, threading.Event())
    monkeypatch.setattr(dialog, "_read_lengths", lambda paths: None)
    path = ("می‌خواهم/" * 25) + "lecture.wav"
    dialog.show_result(fs.ScanResult(files=[path], done={path}))
    # Windows maps the tree on a window event, after the idle geometry pass.
    folder_app.update()
    assert dialog.skipped.winfo_ismapped()
    assert dialog.winfo_reqwidth() <= 960
    assert dialog.skipped.xview()[1] < 1
    dialog.skipped.xview_moveto(1)
    folder_app.update()
    assert dialog.skipped.xview()[0] > 0
    assert dialog.add.instate(["disabled"])
    dialog.skip_done.invoke()
    assert not dialog.add.instate(["disabled"])


@pytest.mark.skipif(os.name == "nt", reason="creating symlinks can require elevation")
def test_root_below_link_is_allowed_but_linked_template_subfolder_is_not(tmp_path):
    populate(tmp_path, "folder/sub/hello.wav", "original.wav", "folder/original.json")
    (tmp_path / "folder/original.json").write_text('{"segments": [{"text":"spoken"}]}')
    (tmp_path / "link").symlink_to(tmp_path / "folder")
    assert fs.scan([str(tmp_path / "link/sub")]).files == [str(tmp_path / "folder/sub/hello.wav")]
    assert fs.is_local_file(str(tmp_path / "link/sub/hello.wav"))
    assert fs.is_local_file(str(tmp_path / "folder/sub/hello.wav"))
    result = fs.scan([str(tmp_path)], config={"output_filename_template": "link/{base}.{ext}"})
    assert not result.done


@pytest.mark.skipif(os.name == "nt", reason="creating symlinks can require elevation")
def test_history_output_below_link_checks_only_the_file(tmp_path):
    populate(tmp_path, "中文/می‌روم.wav", "中文/missing.wav", "exports/می‌روم.srt")
    write_subtitle(tmp_path / "exports/می‌روم.srt")
    (tmp_path / "alias").symlink_to(tmp_path / "exports")
    history = finished_history({
        str(tmp_path / f"中文/{name}.wav"): [str(tmp_path / f"alias/{name}.srt")]
        for name in ("می‌روم", "missing")
    })
    result = fs.scan([str(tmp_path / "中文")], history=history)
    assert result.done == {str(tmp_path / "中文/می‌روم.wav")}
    assert result.selected() == [str(tmp_path / "中文/missing.wav")]


@pytest.mark.skipif(os.name == "nt", reason="creating symlinks can require elevation")
def test_history_matches_old_source_spelling_under_chosen_alias(tmp_path):
    populate(tmp_path, "media/sub/เสียง.wav", "media/sub/เสียง.srt")
    write_subtitle(tmp_path / "media/sub/เสียง.srt")
    (tmp_path / "alias").symlink_to(tmp_path / "media")
    history = finished_history({
        str(tmp_path / "alias/sub/เสียง.wav"): [str(tmp_path / "alias/sub/เสียง.srt")]
    })
    result = fs.scan([str(tmp_path / "alias")], history=history)
    assert result.done == {str(tmp_path / "media/sub/เสียง.wav")}


def test_history_online_only_output_does_not_hide_source(tmp_path, monkeypatch):
    populate(tmp_path, "عربي.wav", "عربي.srt")
    source, output = tmp_path / "عربي.wav", tmp_path / "عربي.srt"
    write_subtitle(output)
    history = finished_history({os.path.normcase(str(source)): [str(output)]})
    original = os.lstat

    def metadata(path, *args, **kwargs):
        if Path(path) == output:
            return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400000)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", metadata)
    assert fs.scan([str(tmp_path)], history=history).selected() == [str(source)]


def test_marked_tree_pruned_before_enumeration(tmp_path, monkeypatch):
    root = tmp_path / "درس‌ها"
    private = root / "شخصی"
    populate(tmp_path, ".wts-skip")
    populate(root, "درس.wav", "شخصی/.wts-skip", "شخصی/中文/.wts-skip",
             *(f"شخصی/中文/{i}.wav" for i in range(101)))
    picked = str(private / "中文/0.wav")
    (private / "中文/0.json").write_text('[{"text":"spoken","start":0,"end":1}]')
    with monkeypatch.context() as patch:
        scandir = os.scandir

        def guarded(path):
            assert Path(path) == root
            return scandir(path)

        patch.setattr(os, "scandir", guarded)
        result = fs.scan([str(root)], files=[picked])
        assert set(result.selected()) == {picked, str(root / "درس.wav")}
        assert result.marked == 1
        assert not fs.scan([str(private)]).files
    (private / ".wts-skip").unlink()
    (private / "中文/.wts-skip").unlink()
    assert len(fs.scan([str(root)]).files) == 102


@pytest.mark.parametrize("error", [PermissionError, OSError])
def test_marker_error_skips_only_affected_folder(tmp_path, monkeypatch, error):
    populate(tmp_path, "ไทย/a.wav", "ไทย2/b.wav")
    blocked = tmp_path / "ไทย"
    original = os.lstat

    def inspect(path, *args, **kwargs):
        if path == str(blocked / ".wts-skip"):
            raise error()
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", inspect)
    result = fs.scan([str(tmp_path)])
    assert result.files == [str(tmp_path / "ไทย2/b.wav")]
    assert result.unavailable == [str(blocked)] and not result.marked


def test_directory_is_not_a_marker(tmp_path):
    populate(tmp_path, ".wts-skip/a.wav", "b.wav")
    assert fs.scan([str(tmp_path)]).files == [str(tmp_path / "b.wav")]


@pytest.mark.parametrize("mode, attr", [(stat.S_IFREG, 0x400), (stat.S_IFLNK, 0)])
def test_link_is_not_a_marker(tmp_path, monkeypatch, mode, attr):
    populate(tmp_path, "a.wav", ".wts-skip")
    original = os.lstat

    def metadata(path, *args, **kwargs):
        if path == str(tmp_path / ".wts-skip"):
            return SimpleNamespace(st_mode=mode, st_file_attributes=attr)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", metadata)
    assert fs.scan([str(tmp_path)]).files == [str(tmp_path / "a.wav")]


@pytest.mark.parametrize("count", [0, 1, 2])
def test_marked_drop_review(tmp_path, folder_app, monkeypatch, count):
    from app.dialogs import add_folder as dialog

    populate(tmp_path, "秘密/.wts-skip", "秘密/a.wav", *(f"{i}.wav" for i in range(count)))
    monkeypatch.setattr(dialog, "media_duration", lambda path: None)
    dialog.add_folder(folder_app, [str(tmp_path)], dropped=True)
    window, = folder_app.winfo_children()
    assert "Skipped 1 marked folder" in window.warning["text"]
    assert ".wts-skip" in window.warning["text"]
    assert window.add.instate(["disabled"]) == (count == 0)
    window.cancel.invoke()
    assert not folder_app.queued


def test_unavailable_folder_review(tmp_path, folder_app, monkeypatch):
    from app.dialogs import add_folder as dialog

    result = fs.ScanResult(unavailable=[str(tmp_path)])
    monkeypatch.setattr(dialog, "scan", lambda *a, **kw: result)
    dialog.add_folder(folder_app, [str(tmp_path)], dropped=True)
    window, = folder_app.winfo_children()
    assert "could not be checked" in window.warning["text"]
