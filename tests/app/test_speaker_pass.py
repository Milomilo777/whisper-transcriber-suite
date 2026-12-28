"""The speaker pass owns one revision and never transcribes or saves it."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv, viewer_reread
from core import diarization, media_audio
from core.history import HistoryDB


@pytest.fixture
def case(tmp_path, monkeypatch):
    from app.dialogs import viewer_speakers as sp

    source = tmp_path / "می‌گوید.wav"
    source.write_bytes(b"recording")
    path = tmp_path / "edited.json"
    path.write_text("[]")
    db = HistoryDB(tmp_path / "runs.db")
    row = db.insert_transcription(str(source))
    db.finish_transcription(row, "finished", [str(path)])
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v.master = SimpleNamespace(history=db)
    v.media_path, v.json_path = str(source), str(path)
    v._disk_stamp = tv._file_stamp(str(path))
    v._dirty = v._closing = False
    v._clip_row = Mock()
    v._show_clip_progress = Mock()
    v._find_dialog = None
    v._show_speaker_column = v._populate_listbox = Mock()
    v._mark_unsaved = Mock()
    v.segments = [dict(start=i, end=i+1, text=t, words=[{"word": t}])
                  for i, t in enumerate("می‌گوید قال 你 ไทย Việt English".split())]
    v._saved_segments = v.segments
    v._run_file_job = lambda work, name, done: (work(), done())
    monkeypatch.setattr(sp, "notify", Mock())
    monkeypatch.setattr(sp.messagebox, "askyesno", Mock(return_value=True))
    monkeypatch.setattr(diarization, "is_available", lambda: True)
    monkeypatch.setattr(media_audio, "probe_audio_tracks", lambda p: [0])
    monkeypatch.setattr(media_audio, "probe_replacement_audio", lambda p, i: ("ok", 6))
    monkeypatch.setattr(diarization, "diarize", Mock(return_value=[
        diarization.DiarSegment(0, 2, "A"), diarization.DiarSegment(3, 6, "B")]))
    yield sp, v, source
    db.close()
    assert not viewer_reread._slot.locked()


def test_labels_only_and_undo(case):
    sp, v, source = case
    original = v.segments
    sp.start(v, original)
    assert [c.get("speaker") for c in v.segments] == ["A", "A", None, "B", "B", "B"]
    assert all(a["words"] is b["words"] for a, b in zip(original, v.segments))
    sp.start(v, v.segments)
    diarization.diarize.assert_called_once()
    v._undo_edit()
    assert v.segments is original and not v._dirty


@pytest.mark.parametrize("reason", [
    "revision", "close", "cancel", "rename", "reopen", "media", "json", "word", "translation",
    "dirty", "draft", "missing", "empty", "busy", "limit", "track", "duration", "clip", "stamp",
    "negative", "infinite", "zero", "order", "model", "failed", "declined", "generation",
    "source_path", "output_path", "label", "replaced", "bad_options", "draft_opened",
    "translated", "alias", "stale_edge", "start_failure", "same_bytes", "late_swap", "exit",
])
def test_reject(case, reason, monkeypatch):
    sp, v, source = case
    old = v.segments
    v._apply_edit = Mock()
    if reason == "word":
        old[1]["words"][0]["speaker"] = "A"
    if reason == "translation":
        old[1]["translation"] = "hola"
    if reason == "dirty":
        v._dirty = True
    if reason == "draft":
        v._ear = Mock()
    if reason == "missing":
        source.unlink()
    if reason == "empty":
        diarization.diarize.return_value = []
    if reason == "limit":
        monkeypatch.setattr(tv, "_UNDO_BUDGET", 1)
    if reason == "track":
        monkeypatch.setattr(media_audio, "probe_audio_tracks", lambda p: [0, 1])
    if reason == "duration":
        old[-1]["end"] = 7
    if reason == "stale_edge":
        old[1]["split_boundary"] = ["obsolete", "edge"]
    if reason == "start_failure":
        v._run_file_job = Mock(side_effect=RuntimeError())
    if reason in ("late_swap", "exit"):
        def job(work, name, done):
            work()
            if name == "verify-speakers":
                if reason == "late_swap":
                    source.write_bytes(b"new")
                else:
                    tv.finish_exports_before_exit(timeout=0)
            done()
        v._run_file_job = job
    if reason in ("clip", "stamp", "bad_options", "translated", "alias"):
        db = v.master.history
        row = db.insert_transcription(str(source), task="translate" if reason == "translated" else "transcribe",
                                      run_options={"clip_start": 1} if reason in ("clip", "alias") else {})
        output = v.json_path.replace("edited.json", "./edited.json") if reason == "alias" else v.json_path
        db.finish_transcription(row, "finished", [output])
        if reason == "stamp":
            source.write_bytes(b"changed")
        if reason == "bad_options":
            db._conn.execute("UPDATE transcriptions SET run_options='broken'")
    if reason in ("negative", "infinite", "zero", "order"):
        old[1]["start"] = {"negative": -1, "infinite": float("inf"), "zero": 2, "order": 0.5}[reason]
    if reason == "model":
        monkeypatch.setattr(diarization, "is_available", lambda: False)
    if reason == "failed":
        diarization.diarize.side_effect = RuntimeError()
    if reason == "busy":
        with viewer_reread._slot:
            sp.start(v, old)
        diarization.diarize.assert_not_called()
        return

    def race(*args, **kwargs):
        if reason == "draft_opened":
            v._cue_drafts = {Mock()}
        if reason == "same_bytes":
            path = source.with_name("edited.json")
            path.rename(path.with_suffix(".old"))
            path.write_text("[]")
        if reason == "revision":
            v.segments = old.copy()
        if reason == "close":
            v._closing = True
        if reason == "cancel":
            v._cancel_clip()
        if reason == "rename":
            source.rename(source.with_suffix(".other"))
        if reason == "reopen":
            v._saved_segments = old.copy()
        if reason == "media":
            source.write_bytes(b"new")
        if reason == "json":
            source.with_name("edited.json").write_text("[1]")
        if reason == "generation":
            v._clip_cancel = None
        if reason == "source_path":
            v.media_path += ".other"
        if reason == "output_path":
            v.json_path += ".other"
        if reason == "label":
            old[0]["speaker"] = "Manual"
        if reason == "replaced":
            source.rename(source.with_suffix(".old"))
            source.write_bytes(b"recording")
        return reason != "declined"

    sp.messagebox.askyesno.side_effect = race
    sp.start(v, old)
    v._apply_edit.assert_not_called()

@pytest.mark.parametrize("mode", ["apply", "changed", "delay", "decline"])
def test_stereo_pass(case, mode, monkeypatch):
    sp, v, source = case
    from tests.app.test_stereo_labels import record

    record(source, [(1000, 0)] * 1000 + [(0, -1000)] * 1000 + [(0, 0)] * 4000)
    db = v.master.history
    db.finish_transcription(db.insert_transcription(str(source)), "finished", [v.json_path])
    monkeypatch.setattr(media_audio, "probe_audio_tracks", lambda p, **kw: [SimpleNamespace(channels=2)])
    monkeypatch.setattr(media_audio, "audio_delay", lambda p, **kw: int(mode == "delay"))
    monkeypatch.setattr(diarization, "is_available", lambda: False)

    def answer(title, text, **kw):
        assert "Left channel" in text and "Right channel" in text
        if mode == "changed":
            source.write_bytes(b"replaced")
        return mode != "decline"

    sp.messagebox.askyesno.side_effect = answer
    old = v.segments
    sp.start(v, old, stereo=True)
    diarization.diarize.assert_not_called()
    if mode == "apply":
        assert [c.get("speaker") for c in v.segments] == ["Left channel", "Right channel"] + [None] * 4
        v._undo_edit()
    assert v.segments is old
