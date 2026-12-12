"""Exercise the recovery instruction given after the exit wait expires."""

from types import SimpleNamespace

from app.app import _not_updated_message
from app.dialogs import transcript_viewer as viewer, viewer_exports as exports


def test_exit_does_not_recommend_a_save_that_leaves_subtitles_stale(tmp_path, monkeypatch):
    monkeypatch.setattr("app.app._", lambda text, **values: text.format(**values))
    transcript = tmp_path / "talk.json"
    subtitles = tmp_path / "talk.srt"
    old = [{"start": 0.0, "end": 2.0, "text": "Thursday"}]
    edited = [dict(old[0], text="Friday")]
    subtitles.write_bytes(exports.render_bytes("srt", old, ""))
    transcript.write_bytes(exports.render_bytes("json", edited, ""))
    message = _not_updated_message([str(subtitles)])
    assert subtitles.name in message
    assert "saved JSON transcript" in message

    # After restart no update thread or old scan survives. Save without an edit.
    segments = exports.segments_from_json(transcript.read_text(encoding="utf-8"))
    scan = exports.scan_exports(str(transcript), segments, None)
    reopened = SimpleNamespace(_dirty=False, segments=segments, json_path=str(transcript))
    viewer.TranscriptViewer._save_changes(reopened)
    if b"Friday" in subtitles.read_bytes():
        return
    # Even a fresh edit will not replace an export the new scan cannot match.
    exports.update_exports(str(transcript), [dict(edited[0], text="Saturday")], scan)
    if b"Saturday" not in subtitles.read_bytes():
        assert "open the transcript again and save it once more" not in message
