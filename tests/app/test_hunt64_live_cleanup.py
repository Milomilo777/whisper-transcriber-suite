"""Files placed in a stopped Live session's folder belong to their writers."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pathlib import Path

from app.widgets import live_tab
from core import live
from tests.timing import HANG_TIMEOUT


def test_failed_probe_does_not_adopt_an_in_place_write(tmp_path, monkeypatch):
    session = live.LiveSession(lambda path: "", str(tmp_path))
    target = tmp_path / "live-session.wav"

    def fail_probe(rec):
        target.write_bytes(b"independent content")
        raise RuntimeError("probe failed")

    monkeypatch.setattr(live._rec.Recorder, "start", fail_probe)
    with pytest.raises(RuntimeError, match="probe failed"):
        session.start()
    assert session.wait_drained(timeout=HANG_TIMEOUT)
    assert not session.finish_recording()
    assert target.read_bytes() == b"independent content"


def test_save_cannot_replace_the_recording_during_capture(tmp_path, monkeypatch):
    target = tmp_path / "live-session.wav"
    target.write_bytes(b"audio")
    session = live.LiveSession(lambda path: "", str(tmp_path))
    session.recording_path = str(target)
    app = SimpleNamespace(live_session=session, live_lines=["first"], log=Mock())
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: str(target))
    monkeypatch.setattr(live_tab, "show_error", Mock())
    assert not live_tab._save(app)
    assert target.read_bytes() == b"audio"


@pytest.mark.parametrize("following", [True, False])
@pytest.mark.parametrize("removed", [True, False])
def test_clear_recovers_every_line_after_journal_change(tmp_path, following, removed):
    session = live.LiveSession(lambda path: "", str(tmp_path))
    session._journal("first")
    target = Path(session.journal_path)
    if removed:
        target.unlink()
    else:
        target.write_text("outside changes", encoding="utf-8")
    lines = ["first"]
    if following:
        session._journal("second")
        lines.append("second")
    app = SimpleNamespace(live_session=session, live_lines=list(lines), live_text=Mock())
    live_tab._clear(app)
    assert not app.live_lines
    assert Path(session.journal_path).read_text(encoding="utf-8").splitlines() == lines
    if not removed:
        assert target.read_text(encoding="utf-8") == "outside changes"


def test_clear_refuses_without_a_complete_recovery_copy(tmp_path, monkeypatch):
    session = live.LiveSession(lambda path: "", str(tmp_path))
    session._journal("first")
    Path(session.journal_path).write_text("outside changes", encoding="utf-8")
    app = SimpleNamespace(live_session=session, live_lines=["first"], live_text=Mock(),
                          log=Mock(), live_status_var=Mock())
    monkeypatch.setattr(live.tempfile, "NamedTemporaryFile", Mock(side_effect=OSError("full")))
    live_tab._clear(app)
    assert app.live_lines == ["first"]


@pytest.mark.parametrize("filename", [
    live.JOURNAL_NAME, "live-session.wav", "chunk-interview.wav", "chunk-000001.wav",
])
def test_saving_held_session_preserves_independent_file(tmp_path, monkeypatch, filename):
    work = tmp_path / "run"
    session = live.LiveSession(lambda path: "original words", str(work))
    pcm = b"\x00\x10" * 16000
    session.recording_path = live.write_wav(str(work / "live-session.wav"), pcm, 16000)
    session._consume_one((1, pcm, 0.0, 16000))
    app = SimpleNamespace(
        live_session=session, live_transcriber=None, live_lines=[], live_text=Mock(),
        live_status_var=Mock(), live_start_btn=Mock(), live_stop_btn=Mock(),
        live_source_combo=Mock(), live_lang_combo=Mock(), live_device_combo=Mock(),
        live_source_var=Mock(), live_model_btn=Mock(), live_model_dl_btn=Mock(),
        _live_saved_count=0, _live_held=[], log=Mock(),
    )
    live_tab._stopped(app, live_tab._finish_recording(session, False))
    assert app.live_lines == ["original words"] and app._live_held

    independent = tmp_path / filename
    if filename == live.JOURNAL_NAME:
        independent.write_text("correction by the editor\n", encoding="utf-8")
    else:
        live.write_wav(str(independent), b"\x00\x20" * 8000, 16000)
    expected = independent.read_bytes()
    target = independent.replace(work / filename)

    export = tmp_path / "export.txt"
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: str(export))
    assert live_tab._save(app)
    assert export.read_text(encoding="utf-8") == "original words\n"
    assert target.is_file() and target.read_bytes() == expected


def test_live_journal_replaced_while_listening_is_left_alone(tmp_path):
    session = live.LiveSession(lambda path: "live words", str(tmp_path / "run"))
    pcm = b"\x00\x10" * 16000
    session._consume_one((1, pcm, 0.0, 16000))
    other = tmp_path / "other.txt"
    other.write_text("editor copy", encoding="utf-8")
    target = other.replace(session.journal_path)
    session._consume_one((2, pcm, 1.0, 16000))
    session.transcript_saved = True
    session.finish_recording()
    assert target.read_text(encoding="utf-8") == "editor copy"


@pytest.mark.parametrize("when", ["before_start", "before_stop"])
def test_live_recording_replacement_is_never_adopted(tmp_path, monkeypatch, when):
    recorder = Mock(last_error=None)
    recorder.is_running.return_value = False
    monkeypatch.setattr(live._rec, "Recorder", lambda **kw: recorder)
    session = live.LiveSession(lambda path: "", str(tmp_path))
    target = tmp_path / "live-session.wav"
    other = tmp_path / "other.wav"
    other.write_bytes(b"independent audio")
    if when == "before_start":
        other.replace(target)
        with pytest.raises(FileExistsError):
            session.start()
        recorder.start.assert_not_called()
    else:
        session.start()
        try:
            other.replace(target)
        finally:
            session.stop()
    session.finish_recording()
    assert target.read_bytes() == b"independent audio"


@pytest.mark.parametrize("contents", [b"", b"independent audio"])
def test_device_probe_cannot_truncate_a_replaced_live_wav(tmp_path, monkeypatch, contents):
    from core import recorder

    session = live.LiveSession(lambda path: "", str(tmp_path))
    other = tmp_path / "replacement.wav"
    other.write_bytes(contents)

    def probe(rec):
        other.replace(rec.output_path)
        with pytest.raises(OSError, match="changed"):
            rec._open_wave(16000)

    monkeypatch.setattr(recorder.Recorder, "start", probe)
    session.start()
    session.stop()  # also exercise the empty-file fallback
    session.finish_recording()
    assert (tmp_path / "live-session.wav").read_bytes() == contents
