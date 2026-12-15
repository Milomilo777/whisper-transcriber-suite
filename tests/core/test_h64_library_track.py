"""A track change should be visible to the player or to the reader."""
from types import SimpleNamespace

from app.app import App
from app.dialogs import share_page
from core.writers import json_writer


def test_share_page_distinguishes_two_selected_tracks_on_the_same_timeline(tmp_path, monkeypatch):
    media = tmp_path / "film.mp4"
    media.write_bytes(b"stand-in for the linked container")
    transcript = tmp_path / "film.json"
    destination = tmp_path / "film.html"
    monkeypatch.setattr(share_page, "ask_options", lambda *a, **kw: (share_page.ACTION_SAVE, False))
    monkeypatch.setattr(share_page.filedialog, "asksaveasfilename", lambda **kw: str(destination))

    def export(track, repaired=False):
        cue = {"start": 1, "end": 2, "text": "Welcome", "audio_track": track}
        if repaired:
            cue["audio_repaired"] = True
        transcript.write_text(json_writer.write([cue]), encoding="utf-8")
        App._save_shareable_page_for(SimpleNamespace(), str(media), str(transcript))
        page = destination.read_text(encoding="utf-8")
        destination.unlink()
        return page

    first = export(0)
    second = export(1)
    # Hold destination, transcript and template constant. A generic script
    # mentioning tracks cannot distinguish these two playback requests.
    assert first == export(0)
    assert second == export(1)
    assert first != second or "<audio " not in second
    assert 'data-track="0"' in first and "audio track 1" in first
    assert 'data-track="1"' in second and "audio track 2" in second
    assert '<audio id="wts-audio" hidden' in second
    assert "audio.audioTracks" in second
    assert '<audio id="wts-audio" controls' in export(None)
    assert 'data-track="1"' in export(1, repaired=True)


def test_single_track_repair_copy_needs_no_stream_selection(tmp_path, monkeypatch):
    from core import _checkpoint
    from core.writers import html_transcript

    monkeypatch.setattr(_checkpoint, "partials_dir", lambda: tmp_path)
    media = tmp_path / "repaired-audio-1-abcdefgh.wav"
    media.write_bytes(b"selected track")
    page = tmp_path / "copy.html"
    cue = {"text": "Welcome", "audio_track": 1, "audio_repaired": True}
    html_transcript.write_page([cue], str(media), out_path=str(page))
    assert '<audio id="wts-audio" controls' in page.read_text(encoding="utf-8")
