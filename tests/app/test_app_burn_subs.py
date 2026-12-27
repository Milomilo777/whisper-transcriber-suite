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
    monkeypatch.setattr(transcript_viewer, "can_burn_subtitle", lambda app, path, raw: checked.append((path, raw)) or False)
    monkeypatch.setattr(threads, "safe_thread", lambda *a, **kw: pytest.fail("burn started too soon"))
    appmod.App._burn_subs_for(SimpleNamespace(log=lambda text: None),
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
    monkeypatch.setattr(threads, "safe_thread", lambda fn, **kw: waiting.append(fn))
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
    monkeypatch.setattr(threads, "safe_thread", lambda fn, **kw: waiting.append(fn))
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
    appmod.App._burn_subs_for(SimpleNamespace(_burn_subs_failed=failures.append),
                             SimpleNamespace(file_path=str(media), output_paths=[str(srt)]))
    assert len(failures) == 1 and srt.name in failures[0]


def test_manual_burn_rejects_change_during_approval(tmp_path, monkeypatch):
    from app.dialogs import transcript_viewer

    media, srt = tmp_path / "film.mp4", tmp_path / "film.srt"
    media.touch()
    srt.write_bytes(b"draft")
    failures = []
    monkeypatch.setattr(appmod.filedialog, "asksaveasfilename", lambda **kw: str(tmp_path / "out.mp4"))
    monkeypatch.setattr(transcript_viewer, "can_burn_subtitle", lambda *_: bool(srt.write_bytes(b"final")))
    appmod.App._burn_subs_for(SimpleNamespace(_burn_subs_failed=failures.append),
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
