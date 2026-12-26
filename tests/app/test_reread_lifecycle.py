"""The worker owns one reading of one recording, including during desktop shutdown."""
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import viewer_reread as rr
from core import process_exit, reread


def test_override_does_not_borrow_the_tiny_budget(tmp_path, monkeypatch):
    folder = tmp_path / "faster-whisper-large-v3"
    folder.mkdir()
    (folder / "model.bin").write_bytes(b"x")
    config = dict(whisper_model="tiny", model_path=str(folder), hub_folder=str(tmp_path / "hub"))
    models = rr.choices(config)
    external = next(c for c in models if c.config["model_path"] == str(folder))
    monkeypatch.setattr(rr.hardware, "available_ram_mb", lambda: 3500)
    assert not reread.fits(external.slug)
    assert reread.fits("tiny")
    monkeypatch.setattr(rr.hardware, "available_ram_mb", lambda: 7000)
    assert reread.fits(external.slug)


@pytest.mark.parametrize("change", ["during", "after", "same", "cached", "indexed", "gap"])
def test_only_the_recording_that_was_read_can_be_applied(tmp_path, monkeypatch, change):
    path = tmp_path / "گفت‌وگو.wav"
    path.write_bytes(b"original")
    other = tmp_path / "录音.wav"
    other.write_bytes(b"replaced")
    stamp = path.stat()
    os.utime(other, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    dlg = rr.Compare.__new__(rr.Compare)
    lines = [dict(start=0, end=1, text="old")]
    player = SimpleNamespace(loaded=True, route=(str(other), 0, 1000)) if change == "cached" else None
    if change in ("indexed", "gap"):
        import shutil
        if not shutil.which("ffmpeg"):
            pytest.skip("ffmpeg required for audio fixtures")
        path = path.with_suffix(".mkv")
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=duration=3"]
        for gap in (False, True) if change == "gap" else (False,):
            output = tmp_path / "录音.mkv"
            effect = ["-af", r"asetpts=PTS+gte(T\,1)/TB"] if gap else []
            subprocess.run([*cmd, *effect, "-c:a", "libopus", str(output)], check=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            os.replace(output, path)
            if not gap:
                route = rr.viewer_sound.prepare(str(path), 0, Event())
                assert route[0] == str(path)
                player = SimpleNamespace(loaded=True, route=route)
    dlg.viewer = SimpleNamespace(master=SimpleNamespace(), segments=lines, _ear=None, _sound=player,
                                 media_path=str(path), _apply_edit=Mock())
    dlg.source, dlg.track, dlg.sound = str(path), 0, None
    dlg.part = reread.Selection(lines, [0])
    dlg.status = dlg.destroy = dlg.use = dlg.fill = dlg.new = Mock()
    dlg.model = dlg.language = Mock()
    dlg.model.current.return_value = 0
    dlg.models = [rr.Choice("tiny", "Tiny", {"model_path": "test"}, True)]
    dlg.languages = ["fa"]
    dlg.settings = rr.Defaults(0, "fa", {})
    dlg.cancel = Event()
    monkeypatch.setattr(rr, "_slot", Mock())
    rr._slot.locked.return_value = False
    monkeypatch.setattr(reread, "fits", lambda slug: True)
    monkeypatch.setattr(rr.live_model, "is_downloaded", lambda c: True)

    def worker(request, cancel):
        if change in ("indexed", "gap"):
            assert request["indexed"] is (change == "indexed")
            return [(.1, .5, "original")]
        text = Path(request["path"]).read_text()
        if change == "during":
            os.replace(other, path)
        return [(.1, .5, text)]

    monkeypatch.setattr(reread, "run", worker)
    dlg.background = lambda work, done, **kw: done(work())
    dlg.read()
    if change == "after":
        os.replace(other, path)
    if dlg.preview:
        dlg.apply()
    if change in ("after", "during"):
        dlg.viewer._apply_edit.assert_not_called()
    else:
        assert dlg.viewer._apply_edit.call_args.args[0][0]["text"] == "original"


def test_quit_waits_for_the_registered_reader(tmp_path, monkeypatch):
    marker = tmp_path / "pid"
    code = "import os,time,pathlib; pathlib.Path(%r).write_text(str(os.getpid())); time.sleep(6)" % str(marker)
    monkeypatch.setattr(reread, "python_command", lambda: [sys.executable, "-c", code])
    cancel = Event()

    def work():
        try:
            reread.run({}, cancel)
        except InterruptedError:
            pass

    thread = Thread(target=work)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not marker.exists() or not marker.stat().st_size:
            assert time.monotonic() < deadline
            time.sleep(.01)
        pid = int(marker.read_text())
        assert process_exit.pid_alive(pid)
        monkeypatch.setattr(process_exit, "_flush_everything", lambda: None)
        exited = []
        monkeypatch.setattr(process_exit, "_hard_exit", lambda code: exited.append(not process_exit.pid_alive(pid)))
        process_exit.end_process()
        assert exited == [True]
    finally:
        cancel.set()
        thread.join(5)
    assert not thread.is_alive()


@pytest.mark.parametrize("alive", [True, False])
def test_reader_stops_after_parent_death(tmp_path, alive):
    marker = tmp_path / "done"
    script = """
from core import reread
import pathlib, time
def load(**kwargs):
    time.sleep(1.5)
    pathlib.Path(%r).touch()
    return []
reread.recognize = load
reread.main()
""" % str(marker)
    payload = json.dumps(dict(parent_pid=os.getpid() if alive else 0)).encode()
    child = subprocess.run([sys.executable, "-c", script], input=payload, timeout=12,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert child.returncode == (0 if alive else 1)
    assert marker.exists() == alive
