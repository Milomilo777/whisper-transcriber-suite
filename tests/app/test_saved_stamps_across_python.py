"""What one Python version saved about a file must be recognized by the next one."""
from __future__ import annotations

import json
import os
from queue import Queue

import pytest

from app.domain.tasks import VideoDownloadTask
from app.services import download_service as ds
from core import _checkpoint, burn_subs, paths
from tests.app.test_download_reuse import saved  # noqa: F401 - fixture

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Only Windows volume numbers changed")
LOW = 0xFFFFFFFF


def _as_saved(device: int, how: str) -> int:
    """The number of the same volume as Python 3.11 or 3.12 reported it, or of another volume."""
    return {"3.11": device & LOW, "3.12": (0x5648C1D2 << 32) | (device & LOW), "other": (device & LOW) ^ 1}[how]


@pytest.fixture(params=["3.11", "3.12", "other"])
def version(request, monkeypatch):
    monkeypatch.setattr(paths, "keeps_file_identity", lambda _path: True)
    monkeypatch.setattr(_checkpoint, "keeps_file_identity", lambda _path: True)
    monkeypatch.setattr(ds, "keeps_file_identity", lambda _path: True)
    return request.param


def test_an_interrupted_transcription_is_offered_again(tmp_path, monkeypatch, version):
    monkeypatch.setattr(_checkpoint, "partials_dir", lambda: tmp_path)
    media = tmp_path / "talk.wav"
    media.write_bytes(b"sound")
    _checkpoint.write_checkpoint(
        str(media), backend="b", model_name="m", language="en", language_probability=1.0, cfg_fingerprint="c",
        last_end_time=1.0, segments=[{"start": 0.0, "end": 1.0, "text": "hi"}], checkpoint_time=1.0,
        resume_id="a" * 32)
    data = _checkpoint.load_checkpoint(str(media))
    assert data is not None
    # What is written now is the form that Python 3.11 builds already in use understand.
    assert data["source_file_stamp"][0] == media.stat().st_dev & LOW
    data["source_file_stamp"][0] = _as_saved(media.stat().st_dev, version)
    assert (_checkpoint.media_identity_problem(data) == "") is (version != "other")
    assert (_checkpoint.matching_resume_source(data, str(media)) is not None) is (version != "other")


def test_a_download_waiting_for_its_transcript_comes_back(saved, version):  # noqa: F811
    svc, task, path = saved
    task.status, task.auto_transcribe = "running", True
    svc.app.download_events = Queue()
    svc._post_terminal("done_full", task, {"status": "finished", "saved_path": str(path)}, None)
    record, = svc.app.history.pending_downloads()
    record = json.loads(json.dumps(record))
    stamp = record["media_info"]["stamp"]
    assert stamp[0] == path.stat().st_dev & LOW
    stamp[0] = _as_saved(path.stat().st_dev, version)
    row = svc._saved_row(record)
    assert (row is not None) is (version != "other")
    if row is not None:
        assert not ds._changed_download(row, str(path))


def test_a_remounted_stick_may_number_the_download_anew(saved, monkeypatch):  # noqa: F811
    _svc, _task, path = saved
    device, inode, size, written = ds._media_stamp(str(path))
    monkeypatch.setattr(ds, "keeps_file_identity", lambda _path: False)
    assert ds._saved_media_stamp([device + 1, inode + 1, size, written], str(path))
    assert not ds._saved_media_stamp([device + 1, inode + 1, size, written + 1], str(path))
    assert not ds._saved_media_stamp([device + 1, inode + 1, size + 1, written], str(path))


def test_the_claim_on_a_partial_download_still_holds(tmp_path, monkeypatch, version):
    media = tmp_path / "Talk.mp4.part"
    media.write_bytes(b"half")
    store = tmp_path / "claims.json"
    monkeypatch.setattr(ds, "_claims_path", lambda: str(store))
    now = ds._media_stamp(str(media))
    assert now is not None
    ds._save_claims({"talk": {**ds._new_claim("k", VideoDownloadTask("u", str(tmp_path), "MP4", {})),
                              "identities": {str(media): [_as_saved(media.stat().st_dev, version), *now[1:]]}}})
    assert (ds._load_claims()["talk"]["identities"][str(media)] == now) is (version != "other")


def test_a_crashed_burn_still_owns_its_placeholder(tmp_path, monkeypatch, version):
    monkeypatch.setattr(burn_subs, "_journal_dir", lambda: str(tmp_path / "journal"))
    (tmp_path / "journal").mkdir()
    placeholder = tmp_path / "Talk-subbed.mp4"
    placeholder.touch()
    info = placeholder.stat()
    record = {"pid": 0x7FFFFFF0, "pid_started": 1.0, "tmp_dir": "", "tmp_out": "", "placeholder": str(placeholder),
              "placeholder_id": [_as_saved(info.st_dev, version), info.st_ino, info.st_mtime_ns], "publishing": False}
    (tmp_path / "journal" / "1-a.json").write_text(json.dumps(record), "utf-8")
    burn_subs.sweep_stale_burns()
    assert placeholder.exists() is (version == "other")


@pytest.mark.parametrize("junk", [None, [], "x", ["a", 1], [True, 1], [1.5, 2]])
def test_an_unusable_saved_stamp_is_left_as_it_is(junk):
    assert paths.saved_stamp(junk) == junk
