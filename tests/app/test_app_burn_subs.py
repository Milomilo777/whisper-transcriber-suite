import pytest
from pathlib import Path
from types import SimpleNamespace
from app import app as appmod
import core.burn_subs as burn_subs
import core._threads as threads


def test_manual_burn_stops_when_an_editor_is_still_updating_the_subtitles(tmp_path, monkeypatch):
    from app.dialogs import transcript_viewer

    media = tmp_path / "film.mp4"
    media.write_bytes(b"original")
    srt = tmp_path / "film.srt"
    srt.write_bytes(b"previous draft")
    checked = []
    monkeypatch.setattr(appmod.filedialog, "asksaveasfilename", lambda **kw: str(tmp_path / "out.mp4"))
    monkeypatch.setattr(transcript_viewer, "can_burn_subtitle", lambda app, path, raw, **kw: checked.append((path, raw)) or False)
    monkeypatch.setattr(threads, "safe_thread", lambda fn, name: fn() if name == "read-burn-subtitles" else pytest.fail("burn started too soon"))
    appmod.App._burn_subs_for(SimpleNamespace(log=lambda text: None, post_to_main=lambda fn: fn()),
                             SimpleNamespace(file_path=str(media), output_paths=[str(srt)]))
    assert checked == [(str(srt), b"previous draft")]


@pytest.mark.parametrize("existing", [False, True])
def test_two_save_dialogs_for_one_name_keep_both_burns(tmp_path, monkeypatch, existing):
    media = tmp_path / "film.mp4"
    media.write_bytes(b"original")
    output = tmp_path / "film-subbed.mp4"
    if existing:
        output.write_bytes(b"approved replacement")
    waiting, saved, failures = [], [], []
    app = SimpleNamespace(log=lambda text: None, post_to_main=lambda fn: fn(),
                          _burn_subs_done=saved.append, _burn_subs_failed=failures.append)
    monkeypatch.setattr(threads, "safe_thread", lambda fn, name: fn() if name == "read-burn-subtitles" else waiting.append(fn))
    monkeypatch.setattr(appmod.filedialog, "asksaveasfilename", lambda **kw: str(output))
    monkeypatch.setattr(burn_subs, "_journal_dir", lambda: str(tmp_path / "journal"))
    monkeypatch.setattr(burn_subs, "bundled_binary", lambda name: name)
    monkeypatch.setattr(burn_subs, "probe_media", lambda _: burn_subs.MediaInfo(1, True, "aac"))

    def encode(cmd, **kwargs):
        Path(cmd[-1]).write_bytes((Path(kwargs["cwd"]) / "subs.srt").read_bytes())

    monkeypatch.setattr(burn_subs, "_run_ffmpeg", encode)
    for word in ("first", "second"):
        srt = tmp_path / f"{word}.srt"
        srt.write_text(f"1\n00:00:00,000 --> 00:00:01,000\n{word}\n", encoding="utf-8")
        appmod.App._burn_subs_for(app, SimpleNamespace(file_path=str(media), output_paths=[str(srt)]))
    for work in reversed(waiting):
        work()
    assert not failures and len(set(saved)) == 2
    assert saved[0] == str(output)
    assert [Path(p).read_bytes().splitlines()[-1] for p in saved] == [b"second", b"first"]
    assert all(burn_subs.is_own_output(p) and not burn_subs.is_reserved(p) for p in saved)

def test_manual_burn_subs_returns_correct_path(tmp_path, monkeypatch):
    video = tmp_path / "vid.mp4"
    srt = tmp_path / "sub.srt"
    out = tmp_path / "out.mp4"
    salvaged = tmp_path / "out (2).mp4"

    video.write_bytes(b"vid")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\ntest\n", encoding="utf-8")

    captured = []
    fake_app = SimpleNamespace(
        log=lambda msg: None,
        post_to_main=lambda f: f(),
        _burn_subs_done=captured.append,
        _burn_subs_failed=lambda msg: None
    )

    task = SimpleNamespace(file_path=str(video), output_paths=[str(srt)])

    monkeypatch.setattr(threads, "safe_thread", lambda fn, name="": fn())
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **kw: str(out))

    def fake_burn(v, s, o, **kw):
        return str(salvaged)
    monkeypatch.setattr(burn_subs, "burn", fake_burn)

    appmod.App._burn_subs_for(fake_app, task)
    assert captured == [str(salvaged)]

def test_manual_burn_subs_handles_none_fallback(tmp_path, monkeypatch):
    video = tmp_path / "vid.mp4"
    srt = tmp_path / "sub.srt"
    out = tmp_path / "out.mp4"

    video.write_bytes(b"vid")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\ntest\n", encoding="utf-8")

    captured = []
    fake_app = SimpleNamespace(
        log=lambda msg: None,
        post_to_main=lambda f: f(),
        _burn_subs_done=captured.append,
        _burn_subs_failed=lambda msg: None
    )

    task = SimpleNamespace(file_path=str(video), output_paths=[str(srt)])

    monkeypatch.setattr(threads, "safe_thread", lambda fn, name="": fn())
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **kw: str(out))

    def fake_burn(v, s, o, **kw):
        return None
    monkeypatch.setattr(burn_subs, "burn", fake_burn)

    appmod.App._burn_subs_for(fake_app, task)
    assert captured == [str(out)]



@pytest.mark.parametrize("original", ["می‌روم".encode(), b"caf\xe9"])
@pytest.mark.parametrize("direct", [False, True])
def test_manual_burn_keeps_approved_bytes(tmp_path, monkeypatch, original, direct):
    media, srt, out = (tmp_path / name for name in ("film.mp4", "字幕.srt", "out.mp4"))
    media.write_bytes(b"video")
    header = b"1\n00:00:00,000 --> 00:00:01,000\n"
    srt.write_bytes(header + original)
    waiting, saved = [], []
    app = SimpleNamespace(log=lambda text: None, post_to_main=lambda fn: fn(),
                          _burn_subs_done=saved.append, _burn_subs_failed=pytest.fail)
    monkeypatch.setattr(threads, "safe_thread", lambda fn, name: fn() if name == "read-burn-subtitles" else waiting.append(fn))
    monkeypatch.setattr(appmod.filedialog, "asksaveasfilename", lambda **kw: str(out))
    monkeypatch.setattr(burn_subs, "_journal_dir", lambda: str(tmp_path / "journal"))
    monkeypatch.setattr(burn_subs, "bundled_binary", lambda name: name)
    monkeypatch.setattr(burn_subs, "probe_media", lambda _: burn_subs.MediaInfo(1, True, "aac"))

    def encode(cmd, **kwargs):
        Path(cmd[-1]).write_bytes((Path(kwargs["cwd"]) / "subs.srt").read_bytes())

    monkeypatch.setattr(burn_subs, "_run_ffmpeg", encode)
    replacement = header + b"x" * len(original)
    if direct:
        def probe(_):
            srt.write_bytes(replacement)
            return burn_subs.MediaInfo(1, True, "aac")

        monkeypatch.setattr(burn_subs, "probe_media", probe)
        saved.append(burn_subs.burn(str(media), str(srt), str(out),
                                    manual_target=burn_subs.manual_target(str(out))))
    else:
        appmod.App._burn_subs_for(app, SimpleNamespace(file_path=str(media), output_paths=[str(srt)]))
        srt.write_bytes(replacement)
        waiting.pop()()
    assert saved == [str(out)] and original in out.read_bytes()


def test_manual_burn_missing_at_approval(tmp_path, monkeypatch):
    media, srt = tmp_path / "film.mp4", tmp_path / "film.srt"
    media.touch()
    srt.touch()
    failures = []

    def choose(**kwargs):
        srt.unlink()
        return str(tmp_path / "out.mp4")

    monkeypatch.setattr(appmod.filedialog, "asksaveasfilename", choose)
    monkeypatch.setattr(threads, "safe_thread", lambda fn, **kw: fn())
    appmod.App._burn_subs_for(SimpleNamespace(_burn_subs_failed=failures.append, log=lambda _: None,
                                             post_to_main=lambda fn: fn()),
                             SimpleNamespace(file_path=str(media), output_paths=[str(srt)]))
    assert len(failures) == 1 and srt.name in failures[0]


def test_manual_burn_rejects_change_during_approval(tmp_path, monkeypatch):
    from app.dialogs import transcript_viewer

    media, srt = tmp_path / "film.mp4", tmp_path / "film.srt"
    media.touch()
    srt.write_bytes(b"draft")
    failures = []
    monkeypatch.setattr(appmod.filedialog, "asksaveasfilename", lambda **kw: str(tmp_path / "out.mp4"))
    monkeypatch.setattr(burn_subs, "burn", lambda *a, **kw: pytest.fail("changed subtitles reached encoder"))
    monkeypatch.setattr(transcript_viewer, "_subtitle_state", lambda *_: "stale")
    monkeypatch.setattr(transcript_viewer.messagebox, "askyesno", lambda *a, **kw: bool(srt.write_bytes(b"final")))
    monkeypatch.setattr(threads, "safe_thread", lambda fn, **kw: fn())
    appmod.App._burn_subs_for(SimpleNamespace(_burn_subs_failed=failures.append, log=lambda _: None,
                                             post_to_main=lambda fn: fn()),
                             SimpleNamespace(file_path=str(media), output_paths=[str(srt)]))
    assert len(failures) == 1


def test_manual_burn_checks_snapshot_against_published_save(tmp_path, monkeypatch):
    import threading
    from app.dialogs import transcript_viewer as tv

    srt = tmp_path / "film.srt"
    srt.write_bytes(b"final")
    path = str(srt)
    ready = threading.Event()
    ready.set()
    stamp = tv._file_stamp(path)
    save = tv._SubtitleSave(ready, {path: stamp}, path, stamp)
    monkeypatch.setitem(tv._SUBTITLE_SAVES, path, save)
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: False)
    assert tv.can_burn_subtitle(None, path, b"final")
    assert not tv.can_burn_subtitle(None, path, b"draft")


@pytest.mark.parametrize("changed", [False, "save", "disk"])
def test_burn_reads_off_main(tmp_path, monkeypatch, changed):
    from app.dialogs import transcript_viewer as tv
    import threading

    media, srt, transcript = (tmp_path / n for n in ("film.mp4", "字.srt", "film.json"))
    media.touch()
    srt.write_bytes("می‌روم".encode())
    transcript.write_bytes(b"{}")
    path = str(srt)
    ready = threading.Event()
    ready.set()
    save = tv._SubtitleSave(ready, {path: tv._file_stamp(path)}, str(transcript), tv._file_stamp(str(transcript)))
    monkeypatch.setitem(tv._SUBTITLE_SAVES, path, save)
    work, ui, reads, burned, errors = [], [], [], [], []
    stamp = tv._file_stamp

    def track(*args):
        reads.append(args[0])
        if changed == "disk" and args[0] == str(transcript):
            srt.write_bytes(b"edited")
        return stamp(*args)

    monkeypatch.setattr(tv, "_file_stamp", track)
    app = SimpleNamespace(log=lambda _: None, post_to_main=ui.append, _burn_subs_done=lambda _: None,
                          _burn_subs_failed=errors.append)
    monkeypatch.setattr(appmod.filedialog, "asksaveasfilename", lambda **kw: str(tmp_path / "out.mp4"))
    monkeypatch.setattr(threads, "safe_thread", lambda fn, **kw: work.append(fn))
    monkeypatch.setattr(burn_subs, "burn", lambda *a, **kw: burned.append(kw["approved_srt"]))
    read = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda p: reads.append(p) or read(p))
    appmod.App._burn_subs_for(app, SimpleNamespace(file_path=str(media), output_paths=[path]))
    assert not reads
    work.pop()()
    assert not burned
    if changed == "save":
        monkeypatch.delitem(tv._SUBTITLE_SAVES, path)
    before = reads.copy()
    ui.pop()()
    assert reads == before
    if changed:
        assert errors and not work
        return
    assert not errors
    work.pop()()
    assert burned == ["می‌روم".encode()]


def test_switchable_escape_from_queue(tmp_path, monkeypatch):
    import tkinter as tk
    from core import soft_subs

    video = tmp_path / "فیلم.mp4"
    video.touch()
    srt = video.with_suffix(".srt")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nA\n")
    task = SimpleNamespace(file_path=str(video), output_paths=[str(srt)])
    root = tk.Tk()
    results = []

    def copy(*args, cancel, **kwargs):
        root.update()
        (root.focus_get() or root).event_generate("<KeyPress-Escape>", state=0x8)
        results.append(cancel.is_set())
        raise InterruptedError

    try:
        root.post_to_main = lambda fn: fn()
        root.log = lambda msg: None
        root.update()
        root.focus_force()
        root.update()
        monkeypatch.setattr(appmod.messagebox, "askokcancel", lambda *a, **kw: True)
        monkeypatch.setattr(appmod.messagebox, "showerror", lambda *a, **kw: pytest.fail("not cancelled"))
        monkeypatch.setattr(appmod.filedialog, "asksaveasfilename", lambda **kw: str(tmp_path / "b.mp4"))
        monkeypatch.setattr(threads, "safe_thread", lambda fn, **kw: fn())
        monkeypatch.setattr(soft_subs, "save", copy)
        appmod.App._burn_subs_for(root, task, switchable=True)
        assert results == [True]
    finally:
        root.destroy()


def test_switchable_cancel(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from core import soft_subs
    video = tmp_path / "a.mp4"
    video.touch()
    srt = tmp_path / "a.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nA\n")
    app = SimpleNamespace(log=lambda msg: None, post_to_main=lambda fn: fn())
    task = SimpleNamespace(file_path=str(video), output_paths=[str(srt)])
    window = Mock()
    callbacks = {}
    window.bind.side_effect = lambda name, fn: callbacks.update({name: fn})
    monkeypatch.setattr(appmod.tk, "Toplevel", lambda parent: window)
    monkeypatch.setattr(appmod.ttk, "Button", Mock())
    monkeypatch.setattr(appmod.ttk, "Label", Mock())
    monkeypatch.setattr(appmod.messagebox, "askokcancel", lambda *a, **kw: True)
    monkeypatch.setattr(appmod.filedialog, "asksaveasfilename", lambda **kw: str(tmp_path / "b.mp4"))
    monkeypatch.setattr(threads, "safe_thread", lambda fn, **kw: fn())

    def cancel(*args, **kwargs):
        callbacks["<Escape>"](None)
        assert kwargs["cancel"].is_set()
        raise InterruptedError

    monkeypatch.setattr(soft_subs, "save", cancel)
    monkeypatch.setattr(appmod.messagebox, "showerror", lambda *a, **kw: pytest.fail("unexpected error"))
    appmod.App._burn_subs_for(app, task, switchable=True)
    window.destroy.assert_called_once()
