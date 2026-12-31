"""A stopped take owns its speaker review, independently of later Live takes."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import live_speakers as ls, live_tab
from core import diarization as d, returning_speakers as voices


@pytest.mark.parametrize("text", ["می‌روم", "عَرَبِيّ ١٢", "你好", "ภาษาไทย", "Việt", "hello"])
def test_only_clear_turns(text):
    turns = [d.DiarSegment(0, 2, "A"), d.DiarSegment(2, 3, "B"),
             d.DiarSegment(3, 4, "A"), d.DiarSegment(5, 6, "A"),
             d.DiarSegment(5.2, 5.4, "B"), d.DiarSegment(7, 7.4, "B")]
    rows = [dict(start=a, end=b, speaker=s, text=text) for a, b, s in
            [(0, 2, ""), (2, 4, ""), (5, 6, ""), (7, 8, ""), (0, 2, "Mic"), (0, 5, "")]]
    result = d.assign_speakers_to_segments(rows, turns, unambiguous=True)
    assert [r["speaker"] for r in result] == ["A", "", "", "", "Mic", ""]
    assert all(r["text"] == text for r in result)
    assert d.assign_speakers_to_segments([dict(start=2, end=4)], turns)[0]["speaker"] == "B"


@pytest.fixture
def take(tmp_path, monkeypatch):
    audio = tmp_path / "جلسه‌ی ۱.wav"
    audio.write_bytes(b"test audio")
    session = SimpleNamespace(mode="mic", keep_recording=True, delivery_stamps=lambda: stamps)
    stamps = {str(audio): audio.stat()}
    app = SimpleNamespace(live_lines=["first", "می‌روم", "hello"], _live_session_start_line=1,
                          _live_offset=9, _live_segments=[
                              dict(text=t, start=i*4+5, end=i*4+9, speaker="")
                              for i, t in enumerate(["first", "می‌روم", "hello"])],
                          live_speakers_var=Mock(get=lambda: True), live_project=Mock(current=lambda: 0))
    monkeypatch.setattr(d, "diarize", Mock(return_value=[d.DiarSegment(0, 4, "X"), d.DiarSegment(4, 8, "Y")]))
    return app, session, audio


def test_saved_review(take):
    app, session, audio = take
    job = ls.snapshot(app, session)
    occupied = audio.with_suffix(".txt")
    occupied.write_text("mine")
    job.run(session, str(audio))
    assert occupied.read_text() == "mine"
    assert audio.with_name(audio.stem+"-2.txt").read_text(encoding="utf8") == "می‌روم\nhello\n"
    assert job.saved.read_text(encoding="utf8") == "Speaker 1?: می‌روم\nSpeaker 2?: hello\n"
    assert app.live_lines[1] == "می‌روم"
    assert job.rows[0]["start"] == 0


@pytest.mark.parametrize("case", ["dual", "loopback", "off", "keep", "cleared", "source"])
def test_consent(take, case):
    app, session, _ = take
    if case == "off":
        app.live_speakers_var.get = lambda: False
    elif case == "keep":
        session.keep_recording = False
    elif case == "cleared":
        session.cleared_unsaved_text = True
    elif case == "source":
        app._live_segments[-1]["speaker"] = "Computer"
    else:
        session.mode = case
    assert ls.snapshot(app, session) is None


@pytest.mark.parametrize("case", ["changed", "cancel", "crash", "full", "before"])
def test_no_false_publication(take, monkeypatch, case):
    app, session, audio = take
    job = ls.snapshot(app, session)
    if case == "before":
        audio.write_bytes(b"replacement")

    def analyse(*args, **kwargs):
        assert audio.with_suffix(".txt").is_file()
        if case == "changed":
            audio.write_bytes(b"unrelated")
        if case == "cancel":
            job.stop.set()
        if case == "crash":
            raise RuntimeError
        if case == "full":
            monkeypatch.setattr(live_tab, "_save_text_atomically", Mock(side_effect=OSError))
        return [d.DiarSegment(0, 4, "X")]

    monkeypatch.setattr(d, "diarize", analyse)
    with pytest.raises((OSError, RuntimeError)):
        job.run(session, str(audio))
    assert not job.saved
    assert len(list(audio.parent.glob("*.txt"))) == int(case != "before")
    assert audio.exists() and app.live_lines[1] == "می‌روم"

def test_delivery_is_claimed_once(take, tmp_path):
    app, session, audio = take
    job = session.speaker_review = ls.snapshot(app, session)
    app.app_config = {"download_folder": str(tmp_path)}
    app.post_to_main = Mock()
    session.deliver_recording = Mock(return_value=[])
    session.delivered_files = Mock(return_value=[str(audio)])
    live_tab._deliver_recording(app, session, str(audio))
    for worker in app._live_deliveries:
        worker.join(5)
    assert job.done.is_set() and job.saved
    live_tab._deliver_recording(app, session, str(audio))
    for worker in app._live_deliveries:
        worker.join(5)
    assert d.diarize.call_count == 1


def test_no_audio_finishes(take, tmp_path):
    app, session, audio = take
    job = session.speaker_review = ls.snapshot(app, session)
    app.app_config = {"download_folder": str(tmp_path)}
    app.post_to_main = Mock()
    session.deliver_recording = Mock(return_value=[])
    session.delivered_files = Mock(return_value=[])
    live_tab._deliver_recording(app, session, str(audio))
    for worker in app._live_deliveries:
        worker.join(5)
    assert job.done.is_set() and not job.saved
    d.diarize.assert_not_called()


@pytest.mark.parametrize("project", ["", "Interview"])
def test_project_selection(take, monkeypatch, project):
    app, session, audio = take
    app.live_project = Mock(current=lambda: int(bool(project)), get=lambda: project)
    person = SimpleNamespace(id=3, vector=[1.0], name="می‌نا")
    book = Mock(return_value={"Interview": [person], "Other": [SimpleNamespace(id=8)]})
    monkeypatch.setattr(voices, "catalog", book)
    monkeypatch.setattr(voices, "analyse", lambda *a: [None, None])

    def vote(label, pairs, bank):
        assert list(bank) == [3]
        return SimpleNamespace(key=3, lines=label.lines & {0})

    monkeypatch.setattr(voices, "suggest", vote)
    job = ls.snapshot(app, session)
    job.run(session, str(audio))
    assert book.called == bool(project)
    assert job.rows[0]["speaker"] == ("می‌نا?" if project else "Speaker 1?")
    assert job.rows[1]["speaker"] == "Speaker 2?"


def test_late_result_does_not_replace_next_take(take, monkeypatch):
    app, session, audio = take
    app.after = Mock()
    app.live_speaker_cancel = Mock()
    app.live_status_text = Mock()
    app.live_status_var = Mock()
    app.log = Mock()
    redraw = Mock()
    monkeypatch.setattr(live_tab, "_redraw_review", redraw)
    ls.begin(app, session)
    job = session.speaker_review
    ls.finish(job, session, [str(audio)])
    ls.cancel(app)
    assert job.stop.is_set()
    app.after.call_args.args[1]()
    redraw.assert_not_called()
    assert app.live_lines[-1] == "hello"


def test_marks_and_rtl_survive(take, monkeypatch):
    app, _, _ = take
    app.live_lines[1] = "Speaker 1?: می‌روم"
    app._live_decorations = {1: ["★ 00:01\n", "★ 00:02\n"]}
    app.live_text = Mock(spec=live_tab.ReadingText)
    app.live_text.yview.return_value = (0., 1.)
    monkeypatch.setattr(live_tab.script_fonts, "tag_script_lines", Mock())
    monkeypatch.setattr(live_tab, "_selected_language_code", lambda _: "")
    live_tab._redraw_review(app)
    calls = app.live_text.add_text.call_args_list
    assert [c.args[0] for c in calls] == ["first\n", "★ 00:01\n", "★ 00:02\n", app.live_lines[1]+"\n", "hello\n"]
    assert calls[3].kwargs["rtl"] and not calls[4].kwargs["rtl"]


def test_retry_after_failure(take, monkeypatch):
    app, session, audio = take
    app.log = app.live_speaker_cancel = app.live_status_var = app.live_status_text = Mock()
    app.after = Mock()
    app._live_take = session
    app.app_config = {"download_folder": str(audio.parent)}
    session.recording_path = str(audio)
    session.deliver_recording = Mock(return_value=[])
    session.delivered_files = lambda _: [str(audio)]
    redraw = Mock()
    monkeypatch.setattr(live_tab, "_redraw_review", redraw)
    ls.begin(app, session)
    job = session.speaker_review
    d.diarize.side_effect = RuntimeError
    ls.finish(job, session, [str(audio)])
    app.after.call_args.args[1]()
    assert not job.saved
    d.diarize.side_effect = None
    ls.retry(app)
    assert app._live_review.done.wait(5)
    app.after.call_args.args[1]()
    assert app.live_lines == ["first", "Speaker 1?: می‌روم", "Speaker 2?: hello"]
    assert len(list(audio.parent.glob("*.txt"))) == 2
    redraw.assert_called_once()


def test_unreported_final(take):
    app, session, _ = take
    session.unreported_text_events = 1
    assert ls.snapshot(app, session) is None


def test_forgotten_voice(take, monkeypatch):
    app, session, audio = take
    app.live_project = Mock(current=lambda: 1, get=lambda: "Interview")
    person = SimpleNamespace(id=3, vector=[1.0], name="می‌نا")
    monkeypatch.setattr(voices, "catalog", Mock(side_effect=[{"Interview": [person]}, {}]))
    monkeypatch.setattr(voices, "analyse", lambda *a: [None, None])
    monkeypatch.setattr(voices, "suggest", lambda label, *a: SimpleNamespace(key=3, lines=label.lines))
    job = ls.snapshot(app, session)
    job.run(session, str(audio))
    assert "می‌نا" not in job.saved.read_text(encoding="utf8")


def test_rewritten_audio(take, monkeypatch):
    import os

    app, session, audio = take
    job = ls.snapshot(app, session)

    def swapped(*args, **kwargs):
        info = audio.stat()
        audio.write_bytes(b"fake audio")
        os.utime(audio, ns=(info.st_atime_ns, info.st_mtime_ns))
        return [d.DiarSegment(0, 4, "X")]

    monkeypatch.setattr(d, "diarize", swapped)
    with pytest.raises(OSError):
        job.run(session, str(audio))
    assert not job.saved


def test_late_cancel_keeps_completed_result(take, monkeypatch):
    app, session, audio = take
    app.after = Mock()
    app.live_status_text = app.live_status_var = app.live_speaker_cancel = app.log = Mock()
    monkeypatch.setattr(live_tab, "_redraw_review", Mock())
    ls.begin(app, session)
    job = session.speaker_review
    ls.finish(job, session, [str(audio)])
    ls.request_stop(app)
    app.after.call_args.args[1]()
    assert app.live_lines[-1] == "Speaker 2?: hello"


@pytest.mark.parametrize("adverse", ["replacement", "missing", "invalid"])
def test_retry_identity_and_original(take, adverse):
    import os

    app, session, audio = take
    app.live_status_text = app.live_speaker_cancel = app.live_status_var = Mock()
    app.after = app.post_to_main = app.log = Mock()
    app.app_config = {"download_folder": str(audio.parent)}
    app._live_take = session
    session.deliver_recording = Mock(return_value=[])
    session.delivered_files = lambda _: [str(audio)]
    session.recording_path = str(audio)
    ls.begin(app, session)
    first = session.speaker_review
    d.diarize.side_effect = RuntimeError
    ls.finish(first, session, [str(audio)])
    app.after.call_args.args[1]()
    if adverse == "replacement":
        info = audio.stat()
        audio.write_bytes(b"fake audio")
        os.utime(audio, ns=(info.st_atime_ns, info.st_mtime_ns))
    elif adverse == "missing":
        first.original.rename(audio.with_suffix(".moved"))
    else:
        first.original.write_bytes(b"\xff")
    d.diarize.side_effect = None
    ls.retry(app)
    retry = app._live_review
    assert retry.done.wait(5)
    if adverse == "replacement":
        assert not retry.saved
    else:
        assert retry.saved and retry.original.read_text(encoding="utf8") == "می‌روم\nhello\n"
    assert app._live_deliveries and session.deliver_recording.called


def test_numbering_across_takes(take):
    app, session, audio = take
    app._live_segments[0].update(speaker="Speaker 1?")
    app._live_speaker_count = 1
    job = ls.snapshot(app, session)
    job.run(session, str(audio))
    assert job.saved.read_text(encoding="utf8").startswith("Speaker 2?:")


def test_bridge_cannot_hide_incompatible_turns(monkeypatch):
    pairs = [([x, y, z] + [0.]*509,)*2
             for x, y, z in [(.7, 0, .51**.5), (.8, .6, 0), (.8, -.6, 0)]]
    rows = [dict(start=i*4, end=i*4+4, speaker="S") for i in range(3)]
    person = SimpleNamespace(id=1, name="Host", vector=[1.] + [0.]*511)
    monkeypatch.setattr(voices, "catalog", lambda: {"P": [person]})
    monkeypatch.setattr(voices, "analyse", lambda *_: pairs)
    ls.Review._names(SimpleNamespace(rows=rows, project="P", stop=None), "voice.wav")
    assert all(row["speaker"] == "S" for row in rows)
