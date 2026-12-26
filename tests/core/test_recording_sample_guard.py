"""A sample can show that two recordings differ, not that a rewrite is harmless."""
import os
import subprocess
import threading
from contextlib import ExitStack
from pathlib import Path

import pytest

from app.services.transcription_service import transcribe_command
from core import media_audio, transcriber
from core.task import TranscriptionTask, restore_input_identities, source_unchanged


def _selection(path, size, sampled=True):
    with path.open("wb") as stream:
        stream.truncate(size)
    task = TranscriptionTask(str(path))
    task.source_identity = media_audio.repair_identity(path)
    if sampled:
        media_audio.sample_recordings([task])
        assert task.source_digest
    return task


def _edit(path):
    before = path.stat()
    # 12 seconds at 45 s on a 200 s, 16 kHz mono file, between the samples.
    with path.open("r+b") as stream:
        stream.seek(45 * 32000)
        stream.write(b"x" * (12 * 32000))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 4_000_000_000))


@pytest.mark.parametrize("name", ["recording", "می‌روم", "صوت", "中文", "ไทย", "bài nói"])
@pytest.mark.parametrize("sampled", [True, False])
def test_refuse_a_short_edit_between_samples_after_dispatch(tmp_path, name, sampled):
    path = tmp_path / (name + " % #.wav")
    task = _selection(path, 200 * 32000, sampled)
    command = transcribe_command(task)
    worker = TranscriptionTask(str(path))
    restore_input_identities(worker, command, strict=True)
    assert source_unchanged(task, quick=True)
    assert source_unchanged(worker, refresh=True)
    _edit(path)
    if sampled:
        assert media_audio.recording_digest(path) == worker.source_digest
    assert not source_unchanged(worker, refresh=True)
    assert worker.source_identity == task.source_identity
    assert not source_unchanged(task, quick=True)


@pytest.mark.parametrize("size, accepted", [(3 * 1024**2, True), (3 * 1024**2 + 1, False)])
def test_only_a_full_match_can_clear_a_changed_timestamp(tmp_path, size, accepted):
    path = tmp_path / "گفت‌وگو.wav"
    task = _selection(path, size)
    stamp = path.stat()
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 4_000_000_000))
    assert source_unchanged(task, quick=True) is accepted
    assert source_unchanged(task, refresh=True) is accepted


def test_unreadable_content_cannot_clear_a_changed_timestamp(tmp_path, monkeypatch):
    path = tmp_path / "صوت.wav"
    task = _selection(path, 1024)
    os.utime(path, (1600000000, 1600000000))
    monkeypatch.setattr(media_audio, "recording_digest", lambda path: "")
    assert not source_unchanged(task, refresh=True)


def test_sample_cannot_approve_a_timestamp_change_but_can_follow_a_move(tmp_path, monkeypatch):
    path = tmp_path / "bài nói.wav"
    task = _selection(path, 7 * 1024**2)
    size, mtime, inode = task.source_identity
    task.source_identity = size, mtime, inode + 1
    assert source_unchanged(task, quick=True)
    assert source_unchanged(task, refresh=True)
    assert task.source_identity == (size, mtime, inode)
    _edit(path)
    reads = []
    monkeypatch.setattr(media_audio, "recording_digest", lambda p: reads.append(p) or task.source_digest)
    assert not source_unchanged(task, refresh=True)
    assert not reads


def test_changed_repair_requires_more_than_matching_samples(tmp_path):
    path = tmp_path / "repaired-audio-123-abcd1234.wav"
    saved = _selection(path, 200 * 32000)
    task = _selection(tmp_path / "درس‌ها.wav", 1234)
    task.repair_name = path.name
    task.repair_identity = saved.source_identity
    task.repair_digest = saved.source_digest
    task._prepared_audio = str(path)

    def check():
        if media_audio.repair_identity(path) != task.repair_identity:
            raise OSError("repair changed")

    task._check_post_audio = check
    before = transcriber._source_before_processing(task)
    transcriber._check_processed_source(task, before)
    _edit(path)
    assert media_audio.recording_digest(path) == saved.source_digest
    with pytest.raises(RuntimeError, match="repaired audio changed"):
        transcriber._check_processed_source(task, before)


@pytest.mark.parametrize("name", ["درس‌ها", "short", "短"])
def test_dispatch_while_a_small_recording_is_still_being_sampled(tmp_path, name, monkeypatch):
    path = tmp_path / (name + ".wav")
    task = _selection(path, 1024**2, sampled=False)
    started, release, finished = (threading.Event() for _ in range(3))
    digest = media_audio.recording_digest

    def blocked(source):
        started.set()
        try:
            assert release.wait(10)
            return digest(source)
        finally:
            finished.set()

    monkeypatch.setattr(media_audio, "recording_digest", blocked)
    media_audio.start_recording_samples([task])
    try:
        assert started.wait(5)
        worker = TranscriptionTask(str(path))
        restore_input_identities(worker, transcribe_command(task), strict=True)
        assert worker.source_identity and not worker.source_digest
        assert source_unchanged(worker, refresh=True)
        original = path.stat()
        with path.open("r+b") as stream:
            stream.write(b"changed")
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns + 4_000_000_000))
        assert not source_unchanged(task, quick=True)
        assert not source_unchanged(worker, refresh=True)
        assert worker.source_identity == task.source_identity
    finally:
        release.set()
        assert finished.wait(5)


@pytest.mark.parametrize("when", ["source", "repair", "neither"])
def test_rewrite_between_stat_and_sampling_is_never_adopted(tmp_path, monkeypatch, when):
    source = tmp_path / "ไทย.wav"
    task = _selection(source, 200 * 32000)
    path = tmp_path / "repaired-audio-123-abcd1234.wav"
    repaired = _selection(path, 200 * 32000)
    task.repair_name = path.name
    task.repair_identity = repaired.source_identity
    task.repair_digest = repaired.source_digest
    monkeypatch.setattr(transcriber._checkpoint, "partials_dir", lambda: tmp_path)
    digest = media_audio.recording_digest
    changed = []

    def race(p):
        if p == {"source": source, "repair": path}.get(when) and not changed:
            _edit(p)
            changed.append(p)
        return digest(p)

    monkeypatch.setattr(media_audio, "recording_digest", race)
    if when == "source":
        assert not source_unchanged(task, refresh=True)
    else:
        with ExitStack() as stack:
            if when == "repair":
                with pytest.raises(RuntimeError, match="repaired audio changed"):
                    transcriber._prepare_task_input(task, stack)
            else:
                assert transcriber._prepare_task_input(task, stack)
                path_stat = source.stat()
                transcriber._check_processed_source(task, path_stat)
                stamp = path.stat()
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 4_000_000_000))
                with pytest.raises(RuntimeError, match="repaired audio changed"):
                    transcriber._check_processed_source(task, path_stat)
    assert bool(changed) is (when != "neither")


@pytest.mark.parametrize("during", [True, False])
def test_a_complete_small_repair_can_only_be_revalidated_before_use(tmp_path, monkeypatch, during):
    task = _selection(tmp_path / "عربي.wav", 1000)
    path = tmp_path / "repaired-audio-123-abcd1234.wav"
    saved = _selection(path, 1024)
    task.repair_name = path.name
    task.repair_identity = saved.source_identity
    task.repair_digest = saved.source_digest
    monkeypatch.setattr(transcriber._checkpoint, "partials_dir", lambda: tmp_path)
    if not during:
        os.utime(path, (1600000000, 1600000000))
    with ExitStack() as stack:
        assert transcriber._prepare_task_input(task, stack)
        before = transcriber._source_before_processing(task)
        transcriber._check_processed_source(task, before)
        if during:
            os.utime(path, (1600000000, 1600000000))
            with pytest.raises(RuntimeError, match="repaired audio changed"):
                transcriber._check_processed_source(task, before)


@pytest.mark.parametrize("operation", ["same", "rewrite", "busy"])
def test_retry_uses_the_selected_recording_before_moving_a_checkpoint(tmp_path, monkeypatch, operation):
    from app.services.transcription_service import SmallerModelRetryPlan, prepare_smaller_model_retry_task
    from core import worker

    path = tmp_path / "دیروز‌ها.mp3"
    task = _selection(path, 1024, sampled=False)
    plan = SmallerModelRetryPlan("faster_whisper", "tiny", "tiny")
    retry = prepare_smaller_model_retry_task(task, plan)
    command = transcribe_command(retry)
    moved = []
    monkeypatch.setattr(transcriber, "_current_backend_and_model", lambda: ("faster_whisper", "tiny"))
    monkeypatch.setattr(transcriber._checkpoint, "quarantine_checkpoint", lambda *a, **kw: moved.append(a[0]))
    if operation == "same":
        worker._guard_smaller_model_retry(retry, command)
        assert moved == [str(path)]
        return
    if operation == "busy":
        def busy(_):
            raise PermissionError("temporarily inaccessible")
        monkeypatch.setattr(media_audio, "repair_identity", busy)
    else:
        path.write_bytes(b"x" * 1024)
        os.utime(path, (1600000000, 1600000000))
    with pytest.raises(RuntimeError, match="selected file changed"):
        worker._guard_smaller_model_retry(retry, command)
    assert not moved


@pytest.mark.parametrize("when", ["before", "awaiting-burn", "unchanged", "no-stamp"])
def test_downloaded_video_is_still_the_transcribed_recording(tmp_path, monkeypatch, when):
    from app.services import subbed_video
    from tests.app.test_subbed_video import _App, _dl

    media = tmp_path / "bài nói.mp4"
    task = _selection(media, 1024, sampled=when != "before")
    srt = tmp_path / "صوت.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nنمی‌روم\n", encoding="utf-8")
    task.output_paths = [str(srt)]
    task.audio_track = 0
    dl = _dl(str(media))
    app = _App()
    called, pending = [], []
    monkeypatch.setattr("core._threads.safe_thread", lambda fn, **kw: pending.append(fn))

    def burn(video, subtitle, target, **kw):
        called.append(video)
        return target

    monkeypatch.setattr(subbed_video.burn_subs, "burn", burn)
    if when == "before":
        media.write_bytes(b"x" * 1024)
        os.utime(media, (1600000000, 1600000000))
    elif when == "no-stamp":
        def busy(_):
            raise PermissionError("temporarily inaccessible")
        monkeypatch.setattr(media_audio, "repair_identity", busy)
    subbed_video.after_transcription(app, dl, task, True)
    if when == "awaiting-burn":
        assert pending
        previous = media.stat()
        media.write_bytes(b"y" * 1024)
        os.utime(media, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    for callback in pending:
        callback()
    if when == "unchanged":
        assert called == [str(media)]
    else:
        assert not called
        assert dl.status == "error"
        assert set(tmp_path.iterdir()) == {media, srt}


@pytest.mark.parametrize("when", ["probe", "retry", "encoded", "same"])
def test_download_source_cannot_change_in_the_encoder(tmp_path, monkeypatch, when):
    from app.services import subbed_video
    from core import burn_subs
    from tests.app.test_subbed_video import _App, _dl
    from tests.core.test_burn_subs import _CONTAINER_ERR

    video = tmp_path / "می‌شنوم.mp4"
    task = _selection(video, 1024)
    task.audio_track = 0
    srt = tmp_path / "한국어.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\n中文\n", encoding="utf-8")
    task.output_paths = [str(srt)]
    dl = _dl(str(video))
    launches = []

    def swap():
        before = video.stat()
        video.write_bytes(b"y" * 1024)
        os.utime(video, ns=(before.st_atime_ns, before.st_mtime_ns))

    def probe(*args, **kwargs):
        if when == "probe":
            swap()
        return burn_subs.MediaInfo(2.0, True, "aac")

    def run(cmd, **kwargs):
        launches.append(cmd[-1])
        if len(launches) == 1 and when in ("retry", "same"):
            if when == "retry":
                swap()
            raise subprocess.CalledProcessError(1, cmd, b"", _CONTAINER_ERR)
        Path(cmd[-1]).write_bytes(b"encoded")
        if when == "encoded":
            swap()
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr("core._threads.safe_thread", lambda fn, **kw: fn())
    monkeypatch.setattr(burn_subs, "bundled_binary", lambda name: "ffmpeg")
    monkeypatch.setattr(burn_subs, "probe_media", probe)
    monkeypatch.setattr(burn_subs, "_run_ffmpeg", run)
    subbed_video.after_transcription(_App(), dl, task, True)
    assert len(launches) == {"probe": 0, "retry": 1, "encoded": 1, "same": 2}[when]
    if when == "same":
        assert dl.status == "finished"
        assert Path(dl.burned_path).read_bytes() == b"encoded"
    else:
        assert dl.status == "error"
        assert set(tmp_path.iterdir()) == {video, srt}
        assert video.read_bytes() == b"y" * 1024


@pytest.mark.parametrize("change", ["repair", "missing", "source-during-check", "none"])
def test_retry_validates_repair_before_quarantining_a_checkpoint(tmp_path, monkeypatch, change):
    from app.services.transcription_service import SmallerModelRetryPlan, prepare_smaller_model_retry_task
    from core import worker

    path = tmp_path / "repaired-audio-123-abcd1234.wav"
    saved = _selection(path, 200 * 32000)
    original = _selection(tmp_path / "بخش‌ها.wav", 1024)
    original.repair_name = path.name
    original.repair_identity = saved.source_identity
    original.repair_digest = saved.source_digest
    retry = prepare_smaller_model_retry_task(original, SmallerModelRetryPlan("faster_whisper", "tiny", "tiny"))
    command = transcribe_command(retry)
    moved = []
    monkeypatch.setattr(transcriber._checkpoint, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(transcriber, "_current_backend_and_model", lambda: ("faster_whisper", "tiny"))
    monkeypatch.setattr(transcriber._checkpoint, "quarantine_checkpoint", lambda *a, **kw: moved.append(a[0]))
    if change == "none":
        worker._guard_smaller_model_retry(retry, command)
        assert moved == [original.file_path]
        return
    if change == "repair":
        _edit(path)
    elif change == "source-during-check":
        digest = media_audio.recording_digest

        def edit_source(p):
            if p == path:
                source = Path(retry.file_path)
                source.write_bytes(b"x" * 1024)
                os.utime(source, (1600000000, 1600000000))
            return digest(p)

        monkeypatch.setattr(media_audio, "recording_digest", edit_source)
    else:
        path.rename(tmp_path / "elsewhere.wav")
    message = "selected file changed" if change == "source-during-check" else "repaired audio changed"
    with pytest.raises(RuntimeError, match=message):
        worker._guard_smaller_model_retry(retry, command)
    assert not moved
