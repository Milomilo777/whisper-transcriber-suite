"""The route from the operating system into the queue."""
from types import SimpleNamespace
from unittest.mock import Mock

from app.app import App


def test_folder_drop_is_deferred_and_combined(tmp_path, monkeypatch):
    first, second = tmp_path / "中文", tmp_path / "دو‌تا"
    for path in first, second:
        path.mkdir()
        (path / "lecture.wav").write_bytes(b"test")
    calls = []
    app = SimpleNamespace(_closing=False, app_config={}, _run_input_check=lambda work, done: calls.append((work, done)),
                          _bulk_enqueue=Mock(), log=Mock())
    dialog = Mock()
    monkeypatch.setattr("app.dialogs.add_folder.add_folder", dialog)
    paths = [str(first), str(second)]
    App.open_paths(app, paths)
    app._bulk_enqueue.assert_not_called()
    work, done = calls.pop()
    done(work())
    dialog.assert_called_once_with(app, paths, dropped=True, files=[])


def test_changed_folder_file_is_not_probed(tmp_path, monkeypatch):
    path = tmp_path / "changed.ts"
    path.write_bytes(b"x")
    probe = Mock()
    monkeypatch.setattr("core.watcher.is_transcribable", probe)
    monkeypatch.setattr("app.services.folder_scan.is_local_file", lambda p: False)
    app = SimpleNamespace(_closing=False, app_config={}, _apply_task_options=lambda t: True,
                          _run_input_check=lambda work, done: done(work()), _prepare_batch=Mock())
    App._bulk_enqueue(app, [str(path)], folder=True)
    probe.assert_not_called()
    app._prepare_batch.assert_called_once_with([], [], [str(path)], [])

def test_folder_batch_deduplicates_by_identity_without_pairwise_disk_checks(tmp_path):
    from app.services.folder_scan import source_key

    first = tmp_path / "درس‌دو.wav"
    first.touch()
    second = tmp_path / "二.wav"
    second.hardlink_to(first)
    third = tmp_path / "other.wav"
    third.touch()
    assert source_key(str(first)) == source_key(str(second))
    assert source_key(str(first)) != source_key(str(third))


def test_damaged_large_json_does_not_hide_a_recording(tmp_path):
    from app.services.folder_scan import scan
    (tmp_path / "lecture.wav").touch()
    (tmp_path / "lecture.json").write_text('[{"start":0,"end":1,"text":"ok"},' + " " * 70000 + 'bad]')
    assert len(scan([str(tmp_path)]).selected()) == 1

def test_long_writer_output_keeps_work_without_history(tmp_path):
    from app.services.folder_scan import scan
    (tmp_path / "long.wav").touch()
    with (tmp_path / "long.json").open("w", encoding="utf8") as stream:
        cue = '{"start":0,"end":1,"text":"' + "中" * 500 + '"}'
        stream.write("[")
        for i in range(12000):
            stream.write((",\n" if i else "") + cue)
        stream.write("]")
    assert not scan([str(tmp_path)]).selected()

def test_large_queue_does_not_measure_every_name_in_one_tick(monkeypatch):
    import tkinter as tk
    from tkinter import ttk
    import pytest
    from core.task import TranscriptionTask
    import app.widgets.tabs as tabs
    import app.app as desktop
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    try:
        tree = ttk.Treeview(root, columns=("file", "status", "language", "time"))
        fit = Mock(wraps=tabs.fit_tree_cell)
        monkeypatch.setattr(tabs, "fit_tree_cell", fit)
        shape = Mock(wraps=desktop.ltr_base)
        monkeypatch.setattr(desktop, "ltr_base", shape)
        tasks = [TranscriptionTask(f"جلسه‌ {i}.wav") for i in range(1000)]
        app = SimpleNamespace(tree=tree, row_map={}, queue=tasks,
                              fmt_time=lambda t: "", _selected_tasks=lambda: [],
                              _refresh_window_title=lambda: None, _ensure_animation=lambda: None,
                              _update_queue_action_bar=lambda: None, _auto_select_running_row=lambda: None)
        App.refresh(app)
        assert len(tree.get_children()) == 1000
        assert 0 < fit.call_count <= 100
        assert shape.call_count <= 100
        first = tree.get_children()[0]
        tasks[0].status = "running"
        App.refresh(app)
        assert tree.get_children()[0] == first
        assert "transcribing" in tree.item(first, "values")[1].lower()
    finally:
        root.destroy()


def test_scaled_queue_keeps_every_column_and_header_button(monkeypatch):
    import tkinter as tk
    from tkinter import ttk
    import pytest
    from app import dpi
    from app.widgets.tabs import build_queue_tab

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    scale = root.tk.call("tk", "scaling")
    try:
        root.tk.call("tk", "scaling", 2.0)
        monkeypatch.setattr(dpi, "_process_factor", 1.5)
        root.geometry("960x640")
        app = Mock(device_badge_var=tk.StringVar(root), status_var=tk.StringVar(root))
        parent = ttk.Frame(root)
        parent.pack(fill="both", expand=True)
        build_queue_tab(app, parent)
        header = app.queue_clear_btn.master.master
        title = next(w for w in header.winfo_children() if isinstance(w, ttk.Label)
                     and str(w.cget("text")) == "Your transcription jobs")
        app.queue_clear_btn.configure(text="Remove all completed transcription jobs from the queue")
        app.queue_clear_btn.pack()
        root.update()
        assert app.tree.xview() == (0., 1.)
        assert app.queue_clear_btn.winfo_width() == app.queue_clear_btn.winfo_reqwidth()
        assert str(title.cget("text")) == "Queue"
        root.geometry("1440x900")
        root.update()
        assert app.tree.xview() == (0., 1.)
        assert str(title.cget("text")) == "Your transcription jobs"
    finally:
        root.tk.call("tk", "scaling", scale)
        root.destroy()
