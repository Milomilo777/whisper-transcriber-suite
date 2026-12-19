"""A finished job evicted while a handler still serves it, and the folders eviction leaves behind.

The job table is capped: a new submission evicts the oldest finished job, copying its outputs to
``outputs_root`` and deleting its folder. A handler that already holds the Job (the OpenAI route
waits for it, a download looked it up) must still answer from the archived copy, not with a 500 or
a 404 while the result sits on disk. And a folder the delete could not finish (on Windows a file a
handler still has open) must stay reclaimable by the start-up purge.

Hermetic: a stub transcribe writes a JSON sidecar, the server binds an ephemeral loopback port.
"""
from __future__ import annotations

import http.client
import json
import os
import sys
import threading
import time
import uuid

import pytest

from core.server import jobs as jobs_mod
from core.server.httpd import JobHTTPServer, JobRequestHandler
from core.server.jobs import STATUS_ERROR, STATUS_FINISHED, JobManager

from tests.timing import HANG_TIMEOUT

SEGMENTS = [{"start": 0.0, "end": 1.5, "text": "Hello world"}]


def _json_transcribe(task, progress_cb=None, log_cb=None, language_cb=None):
    base, _ = os.path.splitext(task.file_path)
    path = f"{base}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(SEGMENTS, f)
    task.output_paths = [path]
    task.detected_language = "en"
    if progress_cb:
        progress_cb(100)


class _Server:
    """A manager capped at one job, behind a real loopback HTTP server."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path

    def __enter__(self):
        self.manager = JobManager(
            _json_transcribe,
            jobs_root=str(self.tmp_path / "server_jobs"),
            outputs_root=str(self.tmp_path / "server_outputs"),
            record_history=False,
            max_jobs=1,
        )
        self.manager.start()
        self.server = JobHTTPServer(("127.0.0.1", 0), self.manager)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.manager.stop()

    def finished_job(self):
        job_id = self.manager.submit_upload("clip.mp4", b"RAWMEDIA", ["json"])
        deadline = time.monotonic() + HANG_TIMEOUT
        while time.monotonic() < deadline:
            job = self.manager.get(job_id)
            if job is not None and job.status in (STATUS_FINISHED, STATUS_ERROR):
                break
            time.sleep(0.02)
        assert job is not None and job.status == STATUS_FINISHED
        return job

    def evict(self, job):
        """What the next submission does once the table is full: evict the finished job."""
        self.manager.submit_upload("later.mp4", b"RAWMEDIA", ["json"])
        assert self.manager.get(job.job_id) is None, "the finished job was not evicted"
        assert not os.path.isdir(job.work_dir), "the evicted job's folder is still there"

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()


@pytest.mark.parametrize("during_cleanup", [False, True])
def test_eviction_preserves_saved_edits_to_history_transcript(tmp_path, monkeypatch, during_cleanup):
    from pathlib import Path

    from app.dialogs import viewer_exports
    from core import history
    from core.writers import json_writer

    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "history.db")
    manager = JobManager(_json_transcribe, jobs_root=str(tmp_path / "jobs"),
                         outputs_root=str(tmp_path / "archive"), max_jobs=1)
    try:
        first = manager.submit_upload("clip.mp4", b"media", ["json"])
        held = manager.get(first)
        manager._run_one(held)
        with history.HistoryDB() as db:
            row, = db.list_transcriptions()
        assert row["status"] == STATUS_FINISHED
        path, = row["output_paths"]
        assert Path(path).is_relative_to(tmp_path / "archive")
        segments = json.loads(Path(path).read_bytes())
        assert segments[0]["text"] == "Hello world"
        segments[0]["text"] = "Corrected by the editor"
        edited = json_writer.write(segments, preserve_metadata=True).encode("utf-8")

        def save():
            viewer_exports.write_atomically(path, edited, expect_stamp=viewer_exports.file_stamp(path),
                                            check_missing=True)
            assert Path(path).read_bytes() == edited

        if during_cleanup:
            discard = jobs_mod._rmtree_quiet

            def edit_before_delete(folder):
                if folder == held.work_dir:
                    save()
                discard(folder)

            monkeypatch.setattr(jobs_mod, "_rmtree_quiet", edit_before_delete)
        else:
            save()

        manager.submit_upload("next.mp4", b"media", ["json"])
        assert manager.get(first) is None
        with history.HistoryDB() as db:
            reopened, = db.list_transcriptions()
        saved, = reopened["output_paths"]
        assert json.loads(Path(saved).read_bytes())[0]["text"] == "Corrected by the editor"
        assert saved == path and Path(saved).read_bytes() == edited
        original = manager.output_candidates(held, "json")[-1]
        assert json.loads(Path(original).read_bytes()) == SEGMENTS
    finally:
        manager.stop()


def test_cleanup_after_restart_keeps_edited_archive_and_original(tmp_path):
    from pathlib import Path

    manager = JobManager(_json_transcribe, jobs_root=str(tmp_path / "jobs"),
                         outputs_root=str(tmp_path / "archive"), record_history=False)
    first = manager.submit_upload("clip.mp4", b"media", ["json"])
    job = manager.get(first)
    manager._run_one(job)
    live, archive = manager.output_candidates(job, "json")
    manager._write_keep_file(job, [live], uncertain=True)
    Path(archive).write_bytes(b"edited")
    manager.stop()
    assert manager._discard_dir(job.work_dir, None)
    assert Path(archive).read_bytes() == b"edited"
    copies = list((tmp_path / "archive").rglob("clip.json"))
    assert len(copies) == 2
    assert json.loads(next(p for p in copies if p != Path(archive)).read_bytes()) == SEGMENTS


def _multipart(boundary: str) -> bytes:
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"clip.mp4\"\r\nContent-Type: audio/mpeg\r\n\r\nRAWMEDIA\r\n",
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\nwhisper-1\r\n",
        f"--{boundary}--\r\n",
    ]
    return "".join(parts).encode()


# --- (a) the OpenAI route re-looked the job up after waiting for it -----------


def test_openai_answer_comes_from_the_archive_when_the_job_is_evicted_while_waiting(
    tmp_path, monkeypatch,
):
    original = JobRequestHandler._wait_for_job

    def wait_then_evict(self, job):
        finished = original(self, job)
        # The next submission arrives right after the job ends and evicts it.
        srv.manager.submit_upload("later.mp4", b"RAWMEDIA", ["json"])
        assert srv.manager.get(job.job_id) is None
        return finished

    monkeypatch.setattr(JobRequestHandler, "_wait_for_job", wait_then_evict)
    with _Server(tmp_path) as srv:
        boundary = "----evict"
        status, body = srv.request(
            "POST", "/v1/audio/transcriptions", body=_multipart(boundary),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    assert status == 200, body
    assert json.loads(body.decode("utf-8")) == {"text": "Hello world"}


# --- (b) the download looked the file up, then eviction took it ---------------


def test_download_comes_from_the_archive_when_eviction_removes_the_file_after_the_lookup(
    tmp_path, monkeypatch,
):
    real_isfile = os.path.isfile
    state = {"target": "", "armed": False}

    def isfile_then_evict(path):
        found = real_isfile(path)
        if state["armed"] and os.path.normcase(os.path.abspath(path)) == state["target"]:
            state["armed"] = False
            srv.evict(job)  # between the lookup's check and the read
        return found

    with _Server(tmp_path) as srv:
        job = srv.finished_job()
        state["target"] = os.path.normcase(os.path.abspath(job.outputs[0][1]))
        monkeypatch.setattr(os.path, "isfile", isfile_then_evict)
        state["armed"] = True
        status, body = srv.request("GET", f"/api/jobs/{job.job_id}/result?fmt=json")
        monkeypatch.undo()
    assert status == 200, body
    assert json.loads(body.decode("utf-8")) == SEGMENTS


def test_download_of_a_job_that_is_still_in_the_table_is_unchanged(tmp_path):
    with _Server(tmp_path) as srv:
        job = srv.finished_job()
        status, body = srv.request("GET", f"/api/jobs/{job.job_id}/result?fmt=json")
        missing_status, _ = srv.request("GET", f"/api/jobs/{job.job_id}/result?fmt=docx")
        gone_status, _ = srv.request("GET", f"/api/jobs/{uuid.uuid4().hex}/result?fmt=json")
    assert status == 200 and json.loads(body.decode("utf-8")) == SEGMENTS
    assert missing_status == 404 and gone_status == 404


# --- (c) a folder eviction could not finish deleting ---------------------------


def _delete_all_but(stuck_name: str):
    """A stand-in for ``_rmtree_quiet`` on Windows: a file still open elsewhere survives."""

    def rmtree(path: str) -> None:
        for root, _dirs, files in os.walk(path, topdown=False):
            for name in files:
                if name != stuck_name:
                    os.unlink(os.path.join(root, name))

    return rmtree


def _age(path: str, seconds: float) -> None:
    old = time.time() - seconds
    os.utime(path, (old, old))


def test_a_folder_eviction_cannot_fully_delete_stays_marked_and_the_next_start_reclaims_it(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(jobs_mod, "_rmtree_quiet", _delete_all_but("clip.json"))
    with _Server(tmp_path) as srv:
        job = srv.finished_job()
        srv.manager.submit_upload("later.mp4", b"RAWMEDIA", ["json"])
        assert srv.manager.get(job.job_id) is None
        left = job.work_dir
        assert os.path.isfile(os.path.join(left, "clip.json")), "the stand-in did not leave the file"
        assert os.path.isfile(os.path.join(left, jobs_mod._JOB_DIR_MARKER)), (
            "the folder lost its owner marker, so no purge ever judges it again")
    monkeypatch.undo()
    _age(left, 7 * 60 * 60)  # the owner is gone (stopped above) and the folder is old
    second = JobManager(
        _json_transcribe, jobs_root=str(tmp_path / "server_jobs"),
        outputs_root=str(tmp_path / "server_outputs"), record_history=False)
    try:
        second.start()
        assert not os.path.isdir(left), "the leftover folder was never reclaimed"
    finally:
        second.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to delete an open file")
def test_a_file_a_handler_holds_open_does_not_orphan_the_folder(tmp_path):
    with _Server(tmp_path) as srv:
        job = srv.finished_job()
        with open(job.outputs[0][1], "rb"):  # what a download in progress holds
            srv.manager.submit_upload("later.mp4", b"RAWMEDIA", ["json"])
            assert srv.manager.get(job.job_id) is None
            left = job.work_dir
            assert os.path.isdir(left), "Windows deleted a file that is open"
            assert os.path.isfile(os.path.join(left, jobs_mod._JOB_DIR_MARKER))
    _age(left, 7 * 60 * 60)
    second = JobManager(
        _json_transcribe, jobs_root=str(tmp_path / "server_jobs"),
        outputs_root=str(tmp_path / "server_outputs"), record_history=False)
    try:
        second.start()
        assert not os.path.isdir(left)
    finally:
        second.stop()


# --- (c) the purge and folders an earlier build already left without a marker --


def _leftover(tmp_path, *, archived: bool = True, same: bool = True, age_h: float = 7,
              extra: dict | None = None) -> str:
    """A marker-less job folder holding one output, with (or without) its archived copy."""
    name = uuid.uuid4().hex
    folder = tmp_path / "server_jobs" / name
    folder.mkdir(parents=True)
    (folder / "clip.json").write_text(json.dumps(SEGMENTS), encoding="utf-8")
    for rel, text in (extra or {}).items():
        (folder / rel).write_text(text, encoding="utf-8")
    if archived:
        copy = tmp_path / "server_outputs" / name[:12]
        copy.mkdir(parents=True)
        (copy / "clip.json").write_text(
            json.dumps(SEGMENTS) if same else json.dumps([{"start": 0, "end": 1, "text": "other"}]),
            encoding="utf-8")
    _age(str(folder), age_h * 60 * 60)
    return str(folder)


def _start_purge(tmp_path) -> None:
    manager = JobManager(
        _json_transcribe, jobs_root=str(tmp_path / "server_jobs"),
        outputs_root=str(tmp_path / "server_outputs"), record_history=False)
    try:
        manager.start()
    finally:
        manager.stop()


def test_the_purge_removes_an_old_marker_less_folder_that_holds_only_archived_copies(tmp_path):
    folder = _leftover(tmp_path)
    _start_purge(tmp_path)
    assert not os.path.isdir(folder)


@pytest.mark.parametrize("case", ["no archived copy", "different content", "too recent", "unknown extra file"])
def test_the_purge_keeps_every_marker_less_folder_it_cannot_prove_is_a_leftover(tmp_path, case):
    folder = _leftover(
        tmp_path,
        archived=case != "no archived copy",
        same=case != "different content",
        age_h=1 if case == "too recent" else 7,
        extra={"notes.txt": "only copy"} if case == "unknown extra file" else None,
    )
    _start_purge(tmp_path)
    assert os.path.isfile(os.path.join(folder, "clip.json")), f"{case}: a folder with history was deleted"


# --- (d) the MCP get_result tool re-looked the output up after holding the job --------


def test_mcp_get_result_reads_the_archive_when_the_job_is_evicted_after_lookup(tmp_path, monkeypatch):
    from core.server import mcp

    with _Server(tmp_path) as srv:
        job = srv.finished_job()
        original_get = srv.manager.get

        def get_then_evict(job_id):
            found = original_get(job_id)
            monkeypatch.setattr(srv.manager, "get", original_get)  # only the tool's own lookup
            srv.evict(job)  # the next submission evicts it right after the tool looked it up
            return found

        monkeypatch.setattr(srv.manager, "get", get_then_evict)
        result = mcp._get_result({"job_id": job.job_id, "format": "json"}, srv.manager)
        assert "Hello world" in result["content"][0]["text"]
