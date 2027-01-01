"""A corrected subtitle hit from the library opens without the saved corrections.

Real code: app/dialogs/library.py prepare_hit, app/dialogs/transcript_viewer.py prepare_transcript.
Stand-in: core.library_index.segments, a small SRT reader.
"""
import json
import re
from pathlib import Path
from types import SimpleNamespace

from app.dialogs import library, viewer_exports

SRT = "1\n00:00:01,000 --> 00:00:02,000\nhelo wrold\n"


def rows(side, raw):
    found = re.findall(r"(\d\d):(\d\d):(\d\d),(\d\d\d) --> .*\n(.+)", raw.decode("utf-8"))
    return [{"start": int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000, "end": 2.0, "text": text}
            for h, m, s, ms, text in found]


def test_reopened_library_hit_shows_the_saved_corrections(tmp_path, monkeypatch):
    monkeypatch.setattr(library.lib, "segments", rows)
    media, side = tmp_path / "talk.mp4", tmp_path / "talk.srt"
    media.write_bytes(b"video")
    side.write_text(SRT, encoding="utf-8", newline="\n")
    hit = SimpleNamespace(json_path=str(side), pair=SimpleNamespace(side=side, media=media))

    target, first = library.prepare_hit(hit)
    assert json.loads(first.raw)[0]["text"] == "helo wrold"  # the first visit shows the subtitle
    # The user corrects the line and presses Save: the viewer writes the cues to exactly this name.
    Path(target).write_text(json.dumps([{"start": 1.0, "end": 2.0, "text": "hello world"}]), encoding="utf-8")

    again, prepared = library.prepare_hit(hit)
    assert again == target
    assert json.loads(prepared.raw.decode("utf-8"))[0]["text"] == "hello world"
    # Without the stamp of the file on disk the next Save takes the user's own file for a foreign change.
    assert prepared.stamp == viewer_exports.file_stamp(target)
