"""On Linux the cut list of a recording with a long Japanese, Chinese or Thai name cannot be saved.

Real code: app/dialogs/rough_files.py Job.__init__ and Job.save, viewer_exports.write_atomically.
Stand-ins: the media probe, core.rough_cut.Script and the lock files of other app windows.
"""
import sys
from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace
from threading import Event

import pytest

from app.dialogs import rough_files, viewer_exports


@pytest.mark.skipif(sys.platform in ("win32", "darwin"), reason="these file systems count characters, not bytes")
@pytest.mark.parametrize("stem", ["会" * 80, "a" * 80], ids=["japanese-240-bytes", "latin-80-bytes"])
def test_cut_list_can_be_saved(tmp_path, monkeypatch, stem):
    source, transcript = tmp_path / f"{stem}.mp4", tmp_path / f"{stem}.json"
    source.write_bytes(b"video")  # both names are legal: 244 and 245 bytes
    transcript.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(rough_files.share_page, "verify_source", lambda *a: None)
    monkeypatch.setattr(rough_files.media_audio, "repair_identity", lambda path: [5, 1, 1])
    monkeypatch.setattr(rough_files.media_audio, "selected_digest", lambda path, identity: "digest")
    monkeypatch.setattr(rough_files.rough_render, "probe",
                        lambda *a: SimpleNamespace(ordinal=0, duration=10.0, tracks=1))
    monkeypatch.setattr(rough_files, "Script",
                        lambda rows, duration: SimpleNamespace(items=[0, 1], cuts=lambda ids: [(0.0, 1.0)]))

    monkeypatch.setattr(viewer_exports, "transcript_locks", lambda *paths: nullcontext())
    # Which link errors mean "no hard links here": an empty stand-in, a name that is too long is none of them.
    monkeypatch.setattr(import_module("core.server.mcp_files"), "_LINK_UNAVAILABLE", frozenset(), raising=False)

    job = rough_files.Job(source, transcript, viewer_exports.file_stamp(str(transcript)), None, 0, [], Event())
    job.save({0})
    assert job.side.is_file()
