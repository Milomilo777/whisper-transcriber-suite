"""Only fake device and model boundaries. Tk and the disk are real."""
import time
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
import wave

import pytest

from app.dialogs import voice_note as ui
from core import voice_note as vn


@pytest.mark.parametrize("live", [False, True])
def test_voice_menu_flow(tmp_path, monkeypatch, live):
    root = tk.Tk()
    root.withdraw()
    source = tmp_path / "می‌روم.wav"
    with wave.open(str(source), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        wav.writeframes(b"ab" * 16000)
    folder = tmp_path / "Dropbox" / "中文"
    folder.mkdir(parents=True)
    root.app_config = {}
    root.log = lambda line: None
    take = root._live_take = SimpleNamespace(
        mode="mic", recording_path=str(source), is_idle=lambda: True, hold_for_transcription=True,
        _take_stamps={str(source): source.stat()}, delivered_files=lambda ext: [])
    monkeypatch.setattr(ui.filedialog, "askopenfilename", lambda **kw: str(source))
    monkeypatch.setattr(ui.filedialog, "askdirectory", lambda **kw: str(folder))
    notices, errors, calls = [], [], []
    monkeypatch.setattr(ui, "notify", lambda parent, msg: notices.append(msg))
    monkeypatch.setattr(ui, "show_error", lambda *args: errors.append(args))
    def recognize(audio, *args, **kwargs):
        calls.append(audio)
        if len(calls) == 1:
            raise OSError
        return "می‌روم"

    monkeypatch.setattr(vn, "transcribe", recognize)
    decisions = iter([False, True, True])

    def approve(title, prompt, **kw):
        assert kw["default"] == "no"
        assert str(folder) in prompt
        return next(decisions)

    monkeypatch.setattr(ui.messagebox, "askyesno", approve)

    def drain():
        end = time.monotonic() + 10
        while button.cancel and time.monotonic() < end:
            root.update()
            time.sleep(.01)
        assert not button.cancel and not errors

    try:
        button = ui.VoiceMenu(root, root, lambda: "fa")
        button.pack()
        button._choices()
        button.menu.invoke(0 if live else 1)
        drain()
        assert not list(folder.iterdir()) and not calls
        button.menu.invoke(0 if live else 1)
        drain()
        assert len(calls) == 2 and calls[0] == calls[1]
        assert len(notices) == 1
        assert not live or not take.note_pending
        path, = (p for p in folder.glob("*.md") if not p.stem.endswith(" transcript"))
        transcript, = folder.glob("* transcript.md")
        assert "می‌روم" in transcript.read_text(encoding="utf-8")
        monkeypatch.setattr(ui.filedialog, "askopenfilename", lambda **kw: str(path))
        played = []
        monkeypatch.setattr(button, "_play", played.append)
        button._choose("play")
        drain()
        assert played == [calls[0]]
    finally:
        root.destroy()


@pytest.mark.parametrize("replace", ["file", "destination", "retry"])
def test_replacement_during_consent(tmp_path, monkeypatch, replace):
    from threading import Event

    root = tk.Tk()
    root.withdraw()
    root.app_config = {}
    root.log = lambda msg: None
    folder = tmp_path / "Dropbox" / "中文"
    folder.mkdir(parents=True)

    def make(name, data):
        source = tmp_path / name
        with wave.open(str(source), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "NONE"))
            wav.writeframes(data * 16000)
        return source

    source = make("الف.wav", b"ab")
    other = make("ب.wav", b"cd")
    errors = []
    calls = []
    monkeypatch.setattr(ui.filedialog, "askopenfilename", lambda **kw: str(source))
    monkeypatch.setattr(ui.filedialog, "askdirectory", lambda **kw: str(folder))
    monkeypatch.setattr(ui, "show_error", lambda *args: errors.append(args))
    monkeypatch.setattr(ui, "notify", lambda *args: None)
    def fail(*args, **kwargs):
        calls.append(args[0])
        if len(calls) == 1:
            raise OSError
        return "wrong"

    def swap(*args, **kw):
        if not calls:
            if replace == "file":
                other.replace(source)
            elif replace == "destination":
                folder.rename(tmp_path / "中国")
                folder.mkdir(parents=True)
        elif replace == "retry" and len(calls) == 1:
            original = next(folder.glob("*.md")).rename(folder / "یادداشت.md")
            vn.create(other, folder, Event()).path.replace(original)
        else:
            return False
        return True

    monkeypatch.setattr(vn, "transcribe", fail)
    monkeypatch.setattr(ui.messagebox, "askyesno", swap)
    try:
        button = ui.VoiceMenu(root, root, lambda: "fa")
        button._choose("file")
        end = time.monotonic() + 5
        while button.cancel and time.monotonic() < end:
            root.update()
            time.sleep(.01)
        assert errors and len(calls) == int(replace == "retry")
        if replace != "retry":
            assert not list(folder.iterdir())
    finally:
        root.destroy()


@pytest.mark.parametrize("case", ["live", "file", "partial", "busy", "revision", "retry"])
def test_ready_without_model(tmp_path, monkeypatch, case):
    import json
    from core import config
    root = tk.Tk()
    root.withdraw()
    source = tmp_path / "ไทย.wav"
    with wave.open(str(source), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        wav.writeframes(b"ab" * 16000)
    folder = tmp_path / "中文"
    folder.mkdir()
    root.app_config = {"voice_note_folder": str(folder)}
    root.log = lambda line: None
    root.queue = [] if case == "partial" else [SimpleNamespace(status="running")]
    root.live_lines = ["earlier", "می‌روم"]
    root._live_session_start_line = 1
    root._live_offset = 90.
    root._live_segments = [dict(start=0., end=90., text="earlier"), dict(start=90., end=91., text="می‌روم")]
    if case == "file":
        source.with_suffix(".json").write_text(json.dumps([dict(start=0., end=1., text="می‌روم")]))
    take = root._live_take = SimpleNamespace(
        mode="mic", recording_path=str(source), is_idle=lambda: True, hold_for_transcription=True,
        started_wall=time.mktime((2026, 12, 30, 18, 55, 1, 0, 0, -1)), _text_events=1,
        incomplete_reason="lost" if case in ("partial", "busy") else "",
        _take_stamps={str(source): source.stat()}, delivered_files=lambda ext: [])
    calls, dialogs, saves, notices = [], [], [], []
    monkeypatch.setattr(ui.filedialog, "askopenfilename", lambda **kw: str(source))
    monkeypatch.setattr(ui.filedialog, "askdirectory",
                        lambda **kw: dialogs.append(kw["initialdir"]) or str(folder))
    monkeypatch.setattr(ui, "notify", lambda parent, msg: notices.append(msg))
    monkeypatch.setattr(ui, "show_error", lambda *args: pytest.fail("save failed"))
    monkeypatch.setattr(config, "save_config", lambda cfg: saves.append(cfg["voice_note_folder"]))
    answers = []
    def approve(*args, **kwargs):
        answers.append(case)
        return case in ("revision", "retry") and len(answers) == 1

    monkeypatch.setattr(ui.messagebox, "askyesno", approve)
    if case == "revision":
        from threading import Event
        note = vn.create(source, folder, Event(), title="2026-12-30 18.55 Voice note")
        note.transcript.write_bytes(b"mine")
    if case == "retry":
        write = vn._write

        def fail_once(path, *args):
            if " transcript" in path.stem and not answers:
                raise OSError
            return write(path, *args)

        monkeypatch.setattr(vn, "_write", fail_once)
    monkeypatch.setattr(vn, "transcribe", lambda *a, **kw: calls.append(1) or "fallback")
    try:
        button = ui.VoiceMenu(root, root, lambda: "fa")
        if case == "file":
            button._choose("file")
        else:
            button._choose("live", take)
        end = time.monotonic() + 5
        while button.cancel and time.monotonic() < end:
            root.update()
            time.sleep(.01)
        assert not button.cancel and dialogs == [str(folder)] and saves == dialogs and notices
        assert answers == ([case] if case in ("revision", "retry") else [])
        assert calls == ([1] if case == "partial" else [])
        stem = "ไทย" if case == "file" else "2026-12-30 18.55 Voice note"
        assert (folder / (stem + ".md")).exists()
        text = folder / (stem + " transcript.md")
        if case == "revision":
            assert text.read_bytes() == b"mine"
            text = text.with_stem(text.stem + " (2)")
        if case == "busy":
            assert not text.exists()
        else:
            body = text.read_text(encoding="utf8")
            assert ("fallback" if case == "partial" else "**00:00:00** می‌روم") in body
            assert "earlier" not in body
    finally:
        root.destroy()
