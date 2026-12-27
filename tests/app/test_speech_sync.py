import random
import threading
from unittest.mock import Mock

import numpy as np
import pytest

from core import recording_speech as speech, subtitle_sync as sync
from app.dialogs import viewer_sync as ui


def cues():
    # Pauses of different lengths: cues at a steady beat fit at every beat, so nothing tells their place.
    rng, t, made = random.Random(120), 5., []
    for _ in range(35):
        end = t + 1 + rng.random()*4
        made.append(dict(start=t, end=end, text="می‌گوید"))
        t = end + rng.uniform(.4, 3)
    return made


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
    for delay, told in ((.13, 0), (-.2, 0), (.25, .25), (-.3, -.3)):
        moved = [(r["start"]+delay, r["end"]+delay) for r in rows]
        assert speech.match(rows, moved) == sync.Fit(1, pytest.approx(told))
    assert speech.match(rows, []) is None
    assert speech.match(rows, spans[:22]) is None
    assert speech.match(rows, [(i, i+.49) for i in range(200)]) is None
    beat = [dict(start=i*6+5, end=i*6+8, text="می‌گوید") for i in range(35)]
    assert speech.match(beat, [(r["start"]+2, r["end"]+2) for r in beat]) is None


def talk(count, seed=7):
    """A talk: long stretches of speech with short pauses, a cue every few seconds."""
    rng, t, spans = random.Random(seed), 2., []
    for _ in range(count):
        end = t + rng.uniform(2, 14)
        spans.append((t, end))
        t = end + rng.uniform(.35, .9)
    return spans


def lines(spans, ratio=1., delay=0., seed=3):
    rng, rows = random.Random(seed), []
    for a, b in spans:
        while b - a > .6:  # a person's subtitles: not to the hundredth, and some shorter than the speech
            end = min(b, a + rng.uniform(2, 5))
            rows.append(dict(start=(a+rng.uniform(0, .1))*ratio+delay, end=(end-rng.uniform(0, .1))*ratio+delay, text="بله"))
            a = end
    return rows


def test_continuous_speech():
    """Nearly all real talks were refused: speech overlaps itself at any place, only the pauses tell."""
    spans = talk(60)
    assert speech.match(lines(spans), spans) == sync.Fit(1, 0)
    fit = speech.match(lines(spans, delay=7.4), spans)
    assert fit is not None and fit.ratio == 1 and fit.delay == pytest.approx(-7.4, abs=.12)
    assert speech.match(lines(spans, delay=7.4), talk(60, seed=8)) is None
    later = spans[30][0]
    cut = [r if r["start"] < later else dict(r, start=r["start"]+5, end=r["end"]+5) for r in lines(spans)]
    assert speech.match(cut, spans) is None


def test_a_changed_speed():
    spans = talk(130)
    fit = speech.match(lines(spans, 24/25), spans)
    assert fit is not None and fit.ratio == pytest.approx(25/24) and fit.delay == pytest.approx(0, abs=.12)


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
