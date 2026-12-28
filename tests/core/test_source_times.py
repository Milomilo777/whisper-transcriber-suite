"""A new write time alone (a copier, a sync program, a mark of the web) does not end a job; new content does."""
from __future__ import annotations

import os
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.transcription_service import changed_source_text, transcribe_command
from core import _checkpoint, media_audio, paths, transcriber as tr
from core.backends import cloud_stt
from core.task import TranscriptionTask, restore_input_identities, source_unchanged

LARGE = 9 * 1024**2
CHANGED = "The selected file changed. Choose it again."
INCOMPLETE = "This file is not complete yet. Try again later."


@pytest.fixture(params=[40_000, LARGE], ids=["small", "large"])
def source(tmp_path, request):
    path = tmp_path / "گفتگو 録音.wav"
    path.write_bytes(os.urandom(request.param))
    os.utime(path, (1_700_000_000, 1_700_000_000))
    return path


def touch(path):
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))


def mark(path):
    if os.name != "nt":
        pytest.skip("NTFS streams")
    with open(f"{path}:Zone.Identifier", "w") as stream:
        stream.write("[ZoneTransfer]\r\nZoneId=3\r\n")


def edit(path):
    """Another 6 % between the three places that ``recording_digest`` reads."""
    size = path.stat().st_size
    with path.open("r+b") as stream:
        stream.seek(size // 4)
        stream.write(bytes(size * 6 // 100))
    touch(path)


def append(path):
    with path.open("ab") as stream:
        stream.write(b"more")


def rewrite(path):
    path.write_bytes(os.urandom(path.stat().st_size + 1))


def replace(path):
    other = path.with_name("other")
    other.write_bytes(os.urandom(path.stat().st_size))
    other.replace(path)


HARMLESS = [touch, mark]
CONTENT = [(edit, CHANGED), (append, INCOMPLETE), (rewrite, CHANGED), (replace, CHANGED)]


def _chosen(path):
    task = TranscriptionTask(str(path))
    task.source_identity = media_audio.repair_identity(path)
    media_audio._observe_recordings([task])
    return task


def _started(task):
    """The worker's copy, at the start of its run."""
    worker = TranscriptionTask(task.file_path)
    restore_input_identities(worker, transcribe_command(task), strict=True)
    assert source_unchanged(worker, refresh=True)
    tr._note_run_identity(worker)
    if worker.checkpoint_reader:
        worker.checkpoint_reader.join(3)
    return worker, tr._source_before_processing(worker), paths.audio_input_guard(task.file_path, require_stamp=True)


@pytest.mark.parametrize("change", HARMLESS)
def test_a_new_write_time_passes_every_check(source, change):
    task = _chosen(source)
    worker, before, guard = _started(task)
    change(source)
    guard()
    tr._check_processed_source(worker, before)
    assert source_unchanged(task, quick=True) and source_unchanged(task)
    _started(task)


@pytest.mark.parametrize("change, said", CONTENT)
def test_other_content_still_stops_the_job(source, change, said):
    from app.services.transcription_service import failure_reason

    task = _chosen(source)
    worker, before, guard = _started(task)
    change(source)
    for check in (guard, lambda: tr._check_processed_source(worker, before)):
        with pytest.raises((OSError, RuntimeError)) as stopped:
            check()
        assert failure_reason(task.file_path, stopped.value) == said
    assert tr._source_change(worker)
    again = TranscriptionTask(task.file_path)
    restore_input_identities(again, transcribe_command(task), strict=True)
    assert not source_unchanged(again, refresh=True)
    assert changed_source_text(task) == said


@pytest.mark.parametrize("lasting", [False, True])
def test_an_id_that_changes_when_the_file_is_opened(source, monkeypatch, lasting):
    """As on an SMB share on a Mac, for a name with a composed letter."""
    worker, before, _guard = _started(_chosen(source))
    monkeypatch.setattr(tr, "keeps_file_identity", lambda _path: lasting)
    device, inode, *rest = tr._publication_stamp(str(source))
    worker.publication_stamp = (device, inode + 1, *rest)
    size, written, number = source.stat().st_size, source.stat().st_mtime_ns, source.stat().st_ino
    worker.source_identity = (size, written, number + 1)
    if lasting:
        assert "was changed" in tr._source_change(worker)
        with pytest.raises(RuntimeError):
            tr._check_processed_source(worker, before)
        return
    assert tr._source_change(worker) == ""
    tr._check_processed_source(worker, before)
    edit(source)  # other content is still told, whatever the ID
    os.utime(source, ns=(written, written))
    assert "was changed" in tr._source_change(worker)


def test_the_window_reads_no_content_for_a_new_write_time(source, monkeypatch):
    task = _chosen(source)
    touch(source)
    monkeypatch.setattr(media_audio, "content_sample", lambda _path: pytest.fail("read on the Tk thread"))
    assert source_unchanged(task, quick=True)


def test_a_recording_that_was_not_sampled_yet_is_refused_as_before(tmp_path):
    path = tmp_path / "talk.wav"
    path.write_bytes(os.urandom(LARGE))
    task = TranscriptionTask(str(path))
    task.source_identity = media_audio.repair_identity(path)
    touch(path)
    assert not source_unchanged(task, quick=True) and not source_unchanged(task, refresh=True)


def test_the_check_of_a_live_recording_with_marks_stays_strict(source):
    task = _chosen(source)
    task.live_marks = [1.0]
    touch(source)
    assert not source_unchanged(task, quick=True) and not source_unchanged(task, refresh=True)


@pytest.mark.parametrize("change, kept", [(touch, True), (mark, True), (edit, False), (replace, False), (append, False)])
@_checkpoint.resume_reads(lambda: False)
def test_saved_progress_is_found_again_after_a_new_write_time(source, change, kept, monkeypatch):
    worker, before, _guard = _started(_chosen(source))
    monkeypatch.setattr(tr, "config", {})
    tr._write_periodic_checkpoint(worker, [{"start": 0.0, "end": 1.0, "text": "one"}], 1.0, "en", 1.0, None)
    saved = _checkpoint.load_checkpoint(str(source))
    assert saved and saved["source_sample"]
    change(source)
    assert (_checkpoint.media_identity_problem(saved) == "") is kept
    assert (_checkpoint.matching_resume_source(saved, str(source)) is not None) is kept
    saved.pop("source_sample")
    assert _checkpoint.media_identity_problem(saved) and not _checkpoint.matching_resume_source(saved, str(source))


@pytest.mark.parametrize("change, kept", [(touch, True), (edit, False), (append, False)])
def test_a_cloud_engine_goes_on_after_a_new_write_time(source, change, kept):
    identity = cloud_stt._source_identity(str(source))
    change(source)
    assert cloud_stt._same_source(str(source), identity) is kept


@pytest.mark.parametrize("during", [False, True])
def test_cloud_edit_between_sample_blocks(tmp_path, during):
    source = tmp_path / "می‌روم.wav"
    source.write_bytes(bytes(44 + 180 * 32000))
    chunk = tmp_path / "chunk.flac"
    path = str(source)
    identity = cloud_stt._source_identity(path)
    touch(source)
    assert cloud_stt._encode_checked(lambda *_: "first", path, 0, 90, identity) == "first"

    def change():
        with source.open("r+b") as stream:
            stream.seek(44 + 90250 * 32)
            stream.write(b"x" * 6400)
        touch(source)

    def encode(*_):
        assert during
        change()
        chunk.touch()
        return str(chunk)

    if not during:
        change()
    with pytest.raises(RuntimeError, match="recording changed"):
        cloud_stt._encode_checked(encode, path, 90, 180, identity)
    assert not chunk.exists()


def test_a_file_still_being_copied_is_named_when_it_is_added(tmp_path, monkeypatch, run_batch_checks_inline):
    path = tmp_path / "talk.wav"
    path.write_bytes(os.urandom(100_000))
    task = _chosen(path)
    told = []
    app = run_batch_checks_inline(SimpleNamespace(queue=[], log=told.append))
    app._ensure_transcribe_ready = lambda: append(path) or True
    monkeypatch.setattr("app.app.show_error", lambda *args, **_kw: told.append(args[2]))
    task.audio_check = ("ok", [object()])
    app._enqueue_checked_file(task)
    assert told == [INCOMPLETE] and app.queue == []


def test_a_job_that_was_not_added_by_hand_can_wait_through_a_new_write_time(source, monkeypatch):
    """A repeated job and a finished download take another way into the queue."""
    import app.app as app_module

    monkeypatch.setattr(media_audio, "start_recording_samples", media_audio._observe_recordings)
    task = TranscriptionTask(str(source))
    task.source_identity = media_audio.repair_identity(source)
    app_module._queue_approved(SimpleNamespace(queue=[], app_config={}, download_queue=[]), task)
    touch(source)
    assert source_unchanged(task, quick=True) and source_unchanged(task, refresh=True)


@pytest.mark.parametrize("change, said", [
    (lambda path: path.unlink(), "File not found: check the path, or click Browse files..."),
    (append, INCOMPLETE), (rewrite, CHANGED),
], ids=["unplugged", "still copied", "rewritten"])
def test_a_waiting_file_says_why_it_cannot_start(tmp_path, monkeypatch, change, said):
    from tests.core.test_task_settings import _service_with

    path = tmp_path / "گفتگو 録音.wav"
    path.write_bytes(os.urandom(100_000))
    task = _chosen(path)
    service, _worker, sent = _service_with({}, [task], monkeypatch)
    service.app.refresh = lambda: None
    change(path)
    service.dispatch_waiting()
    assert (task.status, task.error_reason, sent) == ("error", said, [])


@pytest.mark.parametrize("folder", ["", "x" * 60 + "/" + "y" * 200], ids=["short", "long"])
@pytest.mark.parametrize("name", ["interview.wav", "می‌روم.wav", "صوت.mp3", "中文.mp4", "ไทย.wav", "bài nói.m4a"])
def test_a_recording_without_read_permission_is_named_in_plain_words(folder, name):
    from app.services.transcription_service import failure_reason

    path = os.path.join(os.sep, "media", folder, name)
    said = failure_reason(path, PermissionError(13, "Permission denied", path))
    hint = " Allow access in System Settings, Privacy & Security, Files and Folders." if sys.platform == "darwin" else ""
    assert said == f"{name} could not be read as audio or video." + hint
    other = failure_reason(path, PermissionError(13, "Permission denied", path + ".srt"))
    assert other.startswith("Transcription failed: ")


def test_a_rewritten_passage_of_a_few_seconds_shows(tmp_path):
    """30 minutes of speech: 8 seconds anywhere are more than the distance between two blocks."""
    size = 1800 * 32_000
    path = tmp_path / "talk.wav"
    with path.open("wb") as stream:
        stream.truncate(size)
    before = media_audio.content_sample(path)
    for second in (57, 850, 1791):
        with path.open("r+b") as stream:
            stream.seek(second * 32_000)
            stream.write(b"x" * (8 * 32_000))
        assert media_audio.content_sample(path) != before
        with path.open("r+b") as stream:
            stream.seek(second * 32_000)
            stream.write(bytes(8 * 32_000))
        assert media_audio.content_sample(path) == before


def test_repeating_many_rows_starts_one_reader(tmp_path, monkeypatch):
    import app.app as app_module

    rows, started = [], []
    for number in range(30):
        path = tmp_path / f"{number}.wav"
        path.write_bytes(b"sound" * 100)
        row = TranscriptionTask(str(path))
        row.status = "error"
        rows.append(row)
    monkeypatch.setattr(media_audio, "start_recording_samples", lambda tasks: started.append(list(tasks)))
    monkeypatch.setattr(app_module, "_confirm_task_model", lambda *_args: True)
    monkeypatch.setattr(app_module, "_model_still_ready", lambda *_args: True)
    monkeypatch.setattr(app_module.App, "_load_worker", lambda *_args: True)
    monkeypatch.setattr(app_module.App, "_task_has_checkpoint", lambda *_args: False)
    app = SimpleNamespace(queue=list(rows), app_config={}, download_queue=[], refresh=lambda: None)
    app_module.App._start_reruns(app, rows, {id(row): media_audio.repair_identity(Path(row.file_path)) for row in rows})
    assert len(app.queue) == 30 and not set(map(id, rows)) & set(map(id, app.queue))
    assert started == [app.queue]


@pytest.mark.parametrize("change, end", [(touch, 2.0), (mark, 2.0), (edit, None)])
def test_the_length_is_still_measured_after_a_new_write_time(tmp_path, change, end):
    path = tmp_path / "talk.wav"
    with wave.open(str(path), "wb") as sound:
        sound.setparams((1, 2, 16000, 0, "NONE", ""))
        sound.writeframes(os.urandom(2 * 32_000))
    task = TranscriptionTask(str(path))
    tr._note_run_identity(task)
    change(path)
    tr._remember_audio_end(task, str(path))
    assert task._audio_end == end

@_checkpoint.resume_reads(lambda: False)
def test_resume_checks_between_sample_blocks(tmp_path, monkeypatch):
    path = tmp_path / "می‌روم.wav"
    path.write_bytes(b"a" * LARGE)
    task = TranscriptionTask(str(path))
    monkeypatch.setattr(tr, "config", {})
    tr._note_run_identity(task)
    task.checkpoint_reader.join(3)
    tr._write_periodic_checkpoint(task, [{"start": 0., "end": 1., "text": "private"}], 1., "en", 1., None)
    data = _checkpoint.load_checkpoint(str(path))
    touch(path)
    assert _checkpoint.matching_resume_source(data, str(path))
    with path.open("r+b") as stream:
        stream.seek(8192)
        stream.write(b"b")
    touch(path)
    assert not _checkpoint.matching_resume_source(data, str(path))
    assert _checkpoint.media_identity_problem(data)

def test_cancel_verifying_selected_progress(tmp_path, monkeypatch):
    path = tmp_path / "check.wav"
    path.write_bytes(b"x" * LARGE)
    task = TranscriptionTask(str(path))
    tr._note_run_identity(task)
    task.checkpoint_reader.join(3)
    tr._write_periodic_checkpoint(task, [{"start": 0., "end": 1., "text": "saved"}], 1., "en", 1., None)
    task.resume_from_checkpoint = _checkpoint.load_checkpoint(str(path))["resume_id"]
    touch(path)
    original = _checkpoint.source_digest

    def stop(path, st, cancelled):
        task.cancelled = True
        assert not original(path, st, cancelled)
        return ""

    monkeypatch.setattr(_checkpoint, "source_digest", stop)
    assert tr.resume_transcription(task)
    assert task.cancelled and _checkpoint.load_checkpoint(str(path))["resume_id"] == task.resume_from_checkpoint

def test_resume_reads_once_per_stamp(tmp_path, monkeypatch):
    path = tmp_path / "中文.wav"
    path.write_bytes(b"audio")
    original = _checkpoint.source_digest
    reads = []

    def counted(*args):
        reads.append(1)
        return original(*args)

    monkeypatch.setattr(_checkpoint, "source_digest", counted)
    with _checkpoint.resume_reads(lambda: False):
        st = path.stat()
        for _ in range(2):
            assert _checkpoint.checkpoint_digest(str(path), st, lambda: False)
        assert len(reads) == 1
        touch(path)
        assert _checkpoint.checkpoint_digest(str(path), path.stat(), lambda: False)
        assert len(reads) == 2
    assert not original(str(path), st)

def test_background_proof(tmp_path, monkeypatch):
    import threading

    path = tmp_path / "می‌روم 中文.mp3"
    path.write_bytes(b"x" * LARGE)
    task = TranscriptionTask(str(path))
    started, release, done = threading.Event(), threading.Event(), threading.Event()
    original = _checkpoint.source_digest

    def slow(path, st, cancelled):
        started.set()
        release.wait(2)
        done.set()
        return original(path, st, cancelled)

    monkeypatch.setattr(_checkpoint, "source_digest", slow)
    tr._note_run_identity(task)
    assert started.wait(1) and not done.is_set()
    write = lambda: tr._write_periodic_checkpoint(task, [{"start": 0., "end": 1., "text": "saved"}], 1., "en", 1., None)
    write()
    early = _checkpoint.load_checkpoint(str(path))
    assert "source_sample" not in early
    release.set()
    task.checkpoint_reader.join(3)
    write()
    assert _checkpoint.load_checkpoint(str(path))["source_sample"] == original(str(path), path.stat())
    touch(path)
    assert not _checkpoint.matching_resume_source(early, str(path))

@pytest.mark.parametrize("action", ["cancel", "finish", "touch", "error"])
def test_discard_background_proof(tmp_path, monkeypatch, action):
    path = tmp_path / "中文.mp3"
    path.write_bytes(b"a" * LARGE)
    task = TranscriptionTask(str(path))
    import threading
    release = threading.Event()
    observed = []

    def read(name, st, stopped):
        release.wait(3)
        observed.append(stopped())
        if action == "error":
            raise OSError()
        return "stale"

    monkeypatch.setattr(_checkpoint, "source_digest", read)
    tr._note_run_identity(task)
    reader = task.checkpoint_reader
    if action == "cancel":
        task.cancelled = True
    if action == "finish":
        task.checkpoint_reader = None
    if action == "touch":
        touch(path)
    release.set()
    reader.join(3)
    assert observed == [action in ("cancel", "finish")]
    assert not task.checkpoint_digest


def test_reuse_full_read(tmp_path, monkeypatch):
    path = tmp_path / "test.mp3"
    for size in (100, LARGE):
        path.write_bytes(b"x" * size)
        task = TranscriptionTask(str(path))
        with _checkpoint.resume_reads(lambda: False):
            expected = _checkpoint.checkpoint_digest(str(path), path.stat(), lambda: False) if size == LARGE else media_audio.content_sample(path)
            with monkeypatch.context() as patch:
                patch.setattr(_checkpoint, "source_digest", lambda *a: pytest.fail("duplicate read"))
                tr._note_run_identity(task)
                assert task.checkpoint_reader is None and task.checkpoint_digest == expected

def test_reuse_alias_and_small_resume(tmp_path, monkeypatch):
    path = tmp_path / "小.mp3"
    path.write_bytes(b"x")
    task = TranscriptionTask(str(path))
    with _checkpoint.resume_reads(lambda: False):
        expected = _checkpoint.checkpoint_digest(os.path.join(tmp_path, ".", path.name), path.stat(), lambda: False)
        monkeypatch.setattr(tr, "input_sample", lambda _: pytest.fail("second read"))
        tr._note_run_identity(task)
        assert expected == task.run_source_sample == task.checkpoint_digest


def test_no_reader_for_completed_progress(tmp_path):
    path = tmp_path / "done.mp3"
    path.write_bytes(b"a" * LARGE)
    task = TranscriptionTask(str(path))
    tr._note_run_identity(task, completed=True)
    assert task.checkpoint_reader is None

def test_discovery_defers_proof(tmp_path, monkeypatch):
    from app.app import _interrupted_checkpoint

    path = tmp_path / "متن‌من.mp3"
    path.write_bytes(b"x" * LARGE)
    task = TranscriptionTask(str(path))
    task.run_id = "a" * 16
    monkeypatch.setattr(tr, "config", {})
    tr._note_run_identity(task)
    task.checkpoint_reader.join(3)
    tr._write_periodic_checkpoint(task, [{"start": 0., "end": 1., "text": "saved"}], 1., "en", 1., None)
    saved = _checkpoint.load_checkpoint(str(path))
    touch(path)
    original = _checkpoint.source_digest
    monkeypatch.setattr(_checkpoint, "source_digest", lambda *a: pytest.fail("read during discovery"))
    row = dict(file_path=str(path), run_options={"checkpoint_dispatch": {"selected": saved["resume_id"]}})
    for _ in range(20):
        assert _interrupted_checkpoint(row) == saved["resume_id"]
        assert _checkpoint.unfinished_part(str(path), {}, model_name=saved["model_name"])
    assert _checkpoint.load_owned_checkpoint(str(path), task.run_id)
    assert not _checkpoint.load_selected_checkpoint(str(path), saved["resume_id"])
    assert not _checkpoint.matching_resume_source(saved, str(path))
    assert _checkpoint.media_identity_problem(saved)
    monkeypatch.setattr(_checkpoint, "source_digest", original)
    with path.open("r+b") as stream:
        stream.seek(8192)
        stream.write(b"b")
    with _checkpoint.resume_reads(lambda: False):
        assert not _checkpoint.matching_resume_source(saved, str(path))

def test_finish_stops_reader(tmp_path, monkeypatch):
    path = tmp_path / "صدا.mp3"
    path.write_bytes(b"x" * LARGE)
    task = TranscriptionTask(str(path))
    readers = []
    monkeypatch.setattr(tr, "_choose_default_track", lambda *a: None)
    monkeypatch.setattr(tr, "_prepare_task_input", lambda t, stack: readers.append(t.checkpoint_reader))
    tr.transcribe(task)
    assert readers[0] and task.checkpoint_reader is None
    readers[0].join(3)


def test_windows_digest_allows_rename(tmp_path):
    path = tmp_path / "صدا.mp3"
    path.write_bytes(b"voice")
    with open(str(path), "rb", opener=_checkpoint._digest_open) as reader:
        path.rename(path.with_suffix(".wav"))
        assert reader.read() == b"voice"

@pytest.mark.parametrize("code,description", [(1, "Operation not permitted"), (13, "Permission denied")])
@pytest.mark.parametrize("folder", ["Documents", "Desktop", "Downloads", "Volumes/媒体"])
def test_mac_input_permissions(monkeypatch, code, description, folder):
    from app.services import transcription_service as service
    path = f"/{folder}/می‌روم.wav"
    monkeypatch.setattr(service.sys, "platform", "darwin")
    reason = service.failure_reason(path, str(PermissionError(code, description, path)))
    assert reason == ("می‌روم.wav could not be read as audio or video. "
                      "Allow access in System Settings, Privacy & Security, Files and Folders.")
    assert "Settings" not in service.failure_reason(path, PermissionError(code, description, path + ".txt"))
    monkeypatch.setattr(service.sys, "platform", "linux")
    assert "Settings" not in service.failure_reason(path, PermissionError(code, description, path))
