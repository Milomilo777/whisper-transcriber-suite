import random
import threading
from unittest.mock import Mock

import numpy as np
import pytest

from core import recording_speech as speech, subtitle_sync as sync
from app.dialogs import viewer_sync as ui


def cues():
    rng = random.Random(120)
    return [dict(start=i*6+5, end=i*6+6+rng.random()*4, text="می‌گوید") for i in range(35)]


@pytest.mark.parametrize("active", [True, False])
def test_preview_escape_from_viewer(active):
    import tkinter as tk

    root = tk.Tk()
    try:
        viewer = tk.Toplevel(root)
        viewer.update()
        (viewer if active else root).focus_force()
        viewer.update()
        applied = Mock()
        closed = []

        def escape():
            panel = next(w for w in viewer.winfo_children() if isinstance(w, tk.Toplevel))
            target = viewer.focus_get()
            if active:
                (target or viewer).event_generate("<KeyPress-Escape>", state=0x8)
                closed.append(not panel.winfo_exists())
            else:
                closed.append(target is root and bool(panel.winfo_exists()))
            if panel.winfo_exists():
                panel.destroy()

        def mapped(event):
            if isinstance(event.widget, tk.Toplevel) and event.widget.master is viewer:
                viewer.after(150, escape)

        root.bind_all("<Map>", mapped, add="+")
        viewer.after(5000, viewer.destroy)
        ui.preview(viewer, "می‌روم", [0, 1, 2], applied, lambda: True)
        assert closed == [True]
        applied.assert_not_called()
    finally:
        root.destroy()


def test_recording():
    rows = cues()
    spans = [(r["start"]+2, r["end"]+2) for r in rows]
    assert speech.match(rows, spans) == sync.Fit(1, 2)
    assert speech.match(rows, []) is None
    assert speech.match(rows, spans[:22]) is None
    assert speech.match(rows, [(i, i+.49) for i in range(200)]) is None
    hits = np.zeros(12001)
    hits[6000:6006] = 36
    assert sync._peak(hits, 100, True) == .025
    hits[6006] = 36
    assert sync._peak(hits, 100, True) is None


def test_seams_and_cancel():
    import io
    event = threading.Event()
    data = io.BytesIO(bytes(32000*125))
    def voiced(audio, **kwargs):
        assert len(audio) <= 62*16000
        return [dict(start=0, end=len(audio))]
    assert speech.blocks(data, 125, event, voiced) == [(0, 125)]
    data.seek(0)
    with pytest.raises(ValueError):
        speech.blocks(data, 130, event, voiced)
    event.set()
    with pytest.raises(InterruptedError):
        speech.blocks(data, 125, event, voiced)


@pytest.mark.parametrize("change", ["cancel", "revision", "file", "track", "close", "again", "ok"])
def test_worker(tmp_path, monkeypatch, change):
    path = tmp_path / "صدا.wav"
    path.write_bytes(b"sound")
    rows = cues()
    v = Mock(_closing=False, segments=rows, media_path=str(path), _speech_cancel=None)
    v._chosen_audio_track.return_value = 1
    pending = []
    v._run_file_job.side_effect = lambda work, name, done: pending.extend([work, done])
    monkeypatch.setattr(speech, "scan", lambda *args: ([(r["start"]+2,r["end"]+2) for r in rows], 230))
    monkeypatch.setattr(ui, "preview", lambda v, title, points, apply, current: apply())
    ui.run(v, 32000000)
    pending[0]()
    if change == "cancel":
        ui.run(v, 32000000)
    if change == "revision":
        v.segments = rows.copy()
    if change == "file":
        path.write_bytes(b"new recording")
    if change == "track":
        v._chosen_audio_track.return_value = 0
    if change == "close":
        v._closing = True
    if change == "again":
        v._speech_cancel = threading.Event()
    pending[1]()
    assert v._apply_edit.call_count == (change == "ok")


def test_cancel_stalled_decoder():
    cancel = threading.Event()
    cancel.set()
    proc = Mock()
    speech._watch(proc, cancel, threading.Event())
    proc.kill.assert_called_once()


def test_clip_end():
    rows = cues()
    spans = [(r["start"]+2, r["end"]+2) for r in rows]
    rows.append(dict(start=225,end=226))
    assert speech.match(rows, spans, 220) is None

def test_listen_after_source_change():
    v = Mock()
    ui.listen(v, 6., lambda: False)
    v._seek_to.assert_not_called()
    v._ear.leave.return_value = False
    ui.listen(v, 6., lambda: True)
    v._seek_to.assert_not_called()
