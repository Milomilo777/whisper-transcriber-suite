"""Both media files still exist and their names disagree."""
import json
import threading
from types import SimpleNamespace

from app.dialogs import viewer_exports
from tests.timing import HANG_TIMEOUT


def test_save_leaves_another_recordings_markdown_alone(tmp_path, monkeypatch):
    from core import transcriber

    monkeypatch.setattr(transcriber, "config", {"output_filename_template": "{base}.{ext}"})
    audio = tmp_path / "answer.wav"
    video = tmp_path / "answer.mp4"
    audio.write_bytes(b"first")
    video.write_bytes(b"second")
    base = str(tmp_path / "answer")
    first = [{"start": 0.1, "end": 0.4, "text": "Yes"}]
    second = [{"start": 0.6, "end": 1.2, "text": "Yes"}]
    transcriber._write_outputs(base, first, str(audio), ["md"], chapters=[])
    transcriber._write_outputs(base, second, str(video), ["json"], chapters=[])
    document = tmp_path / "answer.md"
    before = document.read_bytes()
    assert b"answer.wav" in before
    transcript = tmp_path / "answer.json"
    opened = json.loads(transcript.read_text(encoding="utf-8-sig"))

    scan = viewer_exports.scan_exports(str(transcript), opened, str(video))
    assert str(document) not in scan.synced
    assert str(document) in viewer_exports.scan_exports(str(transcript), opened, str(audio)).synced
    edited = [{**opened[0], "text": "Yesterday"}]
    transcript.write_text(json.dumps(edited), encoding="utf-8")
    viewer_exports.update_exports(str(transcript), edited, scan)

    assert document.read_bytes() == before


def test_repaired_playback_does_not_replace_source_for_export_scan(tmp_path):
    from app.dialogs.transcript_viewer import TranscriptViewer

    segments = [{"start": 0, "end": 1, "text": "Yes"}]
    doc = tmp_path / "answer.md"
    doc.write_bytes(viewer_exports.render_bytes("md", segments, "answer.wav"))
    window = SimpleNamespace(
        json_path=str(tmp_path / "answer.json"), media_path="repaired.wav",
        _comparison_media_path="answer.wav", _scan_generation=0,
        _scan_fast_done=threading.Event(), _scan_done=threading.Event(),
        _synced_siblings={}, _sibling_plan={}, _sibling_unchecked=set(),
        after=lambda *args: None, _start_scan=lambda: None,
    )
    TranscriptViewer._scan_siblings(window, json.dumps(segments))
    window._scan_start()
    assert window._scan_done.wait(HANG_TIMEOUT)
    assert window._sibling_plan[str(doc)] == ("md", "answer.wav")
