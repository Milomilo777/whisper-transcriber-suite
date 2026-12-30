"""Per-file stereo results and recovery on a shared sample clock."""
import io
import json
from pathlib import Path
import struct
import wave
import zipfile

import pytest

from core.task import TranscriptionTask, apply_run_options, task_run_options


def test_channel_choice():
    from app.services.transcription_service import transcribe_command

    job = TranscriptionTask("call.wav")
    assert not job.separate_channels and "separate_channels" not in task_run_options(job)
    job.audio_track, job.separate_channels = 2, True
    restored = TranscriptionTask(job.file_path)
    apply_run_options(restored, task_run_options(job, dispatched=True))
    command = transcribe_command(restored)
    assert command["audio_track"] == 2 and command["separate_channels"] is True
    apply_run_options(restored, {"separate_channels": "false"})
    assert not restored.separate_channels


def recording(path, left=901, right=-542):
    with wave.open(str(path), "wb") as f:
        f.setparams((2, 2, 16000, 0, "NONE", ""))
        f.writeframes(struct.pack("<hh", left, right) * 32000)


@pytest.fixture
def call(tmp_path, monkeypatch):
    from core import transcriber as t
    path = tmp_path / "中文 تماس‌دو.wav"
    recording(path)
    monkeypatch.setattr(t._checkpoint, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(t._checkpoint, "scratch_dir", lambda: tmp_path)
    monkeypatch.setattr(t, "config", {"transcribe_backend": "faster_whisper", "diarization_enabled": True,
                                      "auto_chapters_enabled": False})
    monkeypatch.setattr(t, "load_config", lambda: {})
    monkeypatch.setattr(t, "_current_backend_and_model", lambda: ("faster_whisper", "tiny"))
    monkeypatch.setattr(t, "_write_periodic_checkpoint", lambda *a, **k: pytest.fail("mono checkpoint"))
    monkeypatch.setattr(t, "_clear_finished_checkpoint", lambda *a, **k: pytest.fail("mono cleanup"))
    seen = []
    def decode(task, *args, side, **kwargs):
        with wave.open(task._prepared_audio, "rb") as wav:
            assert wav.getparams()[:4] == (1, 2, 16000, 32000)
            v, = struct.unpack("<h", wav.readframes(1))
            seen.append(v)
        if v == -542 and failure:
            failure.pop()(task)
            return
        text = "می‌روم" if v == 901 else "你好"
        side.save([dict(start=0.25, end=1.75, text=text,
                        words=[dict(start=0.31, end=1.67, word=text, probability=0.9)])],
                  "fa" if v == 901 else "zh", 0.95)

    failure = []
    monkeypatch.setattr(t, "_whisper_pass", decode)
    def run():
        task = TranscriptionTask(str(path))
        task.audio_track, task.separate_channels = 0, True
        task.output_formats = ["json", "txt", "srt"]
        t.transcribe(task)
        return task
    return run, seen, failure, path


@pytest.mark.parametrize("cause", ["cancel", "crash", "disk"])
def test_resume(call, cause):
    run, seen, failure, path = call
    def stop(task):
        if cause == "cancel":
            task.cancelled = True
        elif cause == "disk":
            raise OSError(28, "full")
        else:
            raise SystemExit
    failure.append(stop)
    if cause == "cancel":
        assert not run().output_paths
    else:
        with pytest.raises(SystemExit if cause == "crash" else OSError):
            run()
    assert not path.with_suffix(".srt").exists()
    done = run()
    assert seen == [901, -542, -542]
    assert done.has_speaker_labels
    def output(job, ext):
        return next(Path(p).read_text(encoding="utf-8") for p in job.output_paths if p.endswith(ext))
    assert output(done, ".txt").splitlines() == ["Left: می‌روم", "Right: 你好"]
    assert output(done, ".srt").count("00:00:00,250 --> 00:00:01,750") == 2
    rows = json.loads(output(done, ".json"))
    assert [s["speaker"] for s in rows] == ["Left", "Right"]
    assert [s["words"][0]["start"] for s in rows] == [0.31, 0.31]
    assert output(run(), ".json") == output(done, ".json")
    assert seen[-2:] == [901, -542]


def test_changed_recording(call):
    run, seen, failure, path = call
    failure.append(lambda task: setattr(task, "cancelled", True))
    run()
    recording(path, 123)
    run()
    assert seen == [901, -542, 123, -542]


def test_wrong_engine(call, monkeypatch):
    from core import transcriber as t
    run, seen, _, _ = call
    monkeypatch.setitem(t.config, "transcribe_backend", "whisper_cpp")
    monkeypatch.setattr(t, "_transcribe_via_alt_backend", lambda *a: pytest.fail("wrong engine"))
    with pytest.raises(ValueError, match="faster-whisper"):
        run()
    assert not seen


def test_verify_before_right(call, monkeypatch):
    from core import channel_transcription as ct
    run, seen, _, _ = call
    original = ct.Side.read
    def damaged(side):
        if side.path.exists():
            side.path.write_bytes(b"{}")
        return original(side)
    monkeypatch.setattr(ct.Side, "read", damaged)
    with pytest.raises(OSError):
        run()
    assert seen == [901]


def test_second_save_full(call, monkeypatch):
    from core import _checkpoint
    run, seen, _, path = call
    sync = _checkpoint._strict_sync
    def fail(stream):
        if seen == [901, -542]:
            raise OSError(28, "full")
        sync(stream)
    monkeypatch.setattr(_checkpoint, "_strict_sync", fail)
    with pytest.raises(OSError):
        run()
    assert not path.with_suffix(".txt").exists()
    assert run().has_speaker_labels and seen == [901, -542, -542]


def test_publication_restart(call, monkeypatch):
    from app.app import _interrupted_checkpoint
    from core import transcriber as t
    run, _, _, _ = call
    history = {}
    def crash(task, *a, **kw):
        history["run_options"] = task_run_options(task, dispatched=True)
        raise SystemExit
    monkeypatch.setattr(t, "_write_task_outputs", crash)
    with pytest.raises(SystemExit):
        run()
    for _ in range(2):
        with pytest.raises(OSError):
            _interrupted_checkpoint(history)


def test_side_integrity(call, monkeypatch):
    from core import transcriber as t
    run, seen, failure, path = call
    failure.append(lambda task: setattr(task, "cancelled", True))
    run()
    left, = (path.parent / "channels").glob("*/side-0.json")
    left.with_name("side-1.json").write_bytes(left.read_bytes())
    with pytest.raises(OSError):
        run()
    assert seen == [901, -542]


def test_same_words_and_formats():
    import xml.etree.ElementTree as ET
    from core import writers
    rows = [dict(text="می‌روم", speaker=label, start=0, end=1, _channel=i)
            for i, label in enumerate(("Left", "Right"))]
    for fmt, render in writers.WRITERS.items():
        data = render(rows, "")
        assert all(label in data for label in ("Left", "Right")), fmt
        if fmt == "elan":
            assert len(ET.fromstring(data).findall("TIER")) == 2
        if fmt == "ass":
            assert "Left: " in data and "Right: " in data
    for data in (writers.docx_writer.write_bytes(rows, ""),
                 writers.smtv_docx_writer.write_bytes(rows, "", language="fa", work_title="Test")):
        with zipfile.ZipFile(io.BytesIO(data)) as doc:
            xml = doc.read("word/document.xml")
            assert b"Left" in xml and b"Right" in xml


def test_only_stereo(call):
    run, seen, _, path = call
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", ""))
        f.writeframes(bytes(64000))
    with pytest.raises(ValueError, match="stereo"):
        run()
    assert not seen


def test_source_replaced_mid_call(call, monkeypatch):
    from core import transcriber as t
    from core.paths import AudioInputChanged
    run, seen, _, path = call
    decode = t._whisper_pass

    def replace(task, *args, **kw):
        decode(task, *args, **kw)
        if len(seen) == 2:
            path.write_bytes(b"changed recording")

    monkeypatch.setattr(t, "_whisper_pass", replace)
    with pytest.raises(AudioInputChanged):
        run()
    assert seen == [901, -542]
    assert not path.with_suffix(".json").exists()


def test_receipts_and_labels(call):
    from core import channel_transcription as ct
    run, _, _, _ = call
    task = run()
    assert not task.speaker_labels_missing
    receipt = ct._receipt(task.run_id)
    parts = [json.loads(line) for line in receipt.read_bytes().splitlines()[1:]]
    assert len(parts) == 3 and {p for p, digest in parts} == set(task.output_paths)
    ct.history_saved(task.run_id)
    ct.require_unpublished(task.run_id)


def test_partial_is_never_complete(tmp_path):
    from core.channel_transcription import Side
    side = Side(tmp_path, 0)
    side.prefix([{"text": "خوب‌ام"}], 1.2)
    assert not side.path.exists()
    assert json.loads(side.partial.read_bytes())["cursor"] == 1.2
    side.save([], "", 0)
    assert side.read()["rows"] == []
    side.retire()
    assert not side.partial.exists()


def test_temp_replacement(call, monkeypatch):
    from core import transcriber as t
    run, seen, _, path = call
    decode = t._whisper_pass
    swapped = []
    def replace(task, *args, **kwargs):
        decode(task, *args, **kwargs)
        if len(seen) == 1:
            other, = [p for p in path.parent.glob("audio-copy-*.wav") if str(p) != task._prepared_audio]
            # Linux can hand a freed inode straight back, so make the new file first.
            new = path.parent / "new"
            new.write_bytes(b"replacement")
            new.replace(other)
            swapped.append(other)
    monkeypatch.setattr(t, "_whisper_pass", replace)
    with pytest.raises(OSError):
        run()
    assert swapped[0].read_bytes() == b"replacement"
    assert seen == [901]

def test_second_track_and_sample_clock(tmp_path, monkeypatch):
    from contextlib import ExitStack
    import av
    import numpy as np
    from core import _checkpoint, channel_transcription as ct

    monkeypatch.setattr(_checkpoint, "scratch_dir", lambda: tmp_path)
    source = tmp_path / "สอง‌录音.mka"
    with av.open(str(source), "w", format="matroska") as output:
        tracks = [output.add_stream("pcm_s16le", rate=16000) for _ in range(2)]
        for stream in tracks:
            stream.layout = "stereo"
        for i, stream in enumerate(tracks):
            data = np.zeros((1, 32000), dtype=np.int16)
            data[0, 2 * 123] = i + 1
            data[0, 2 * 1234 + 1] = -i - 1
            frame = av.AudioFrame.from_ndarray(data, format="s16", layout="stereo")
            frame.sample_rate = 16000
            for packet in stream.encode(frame):
                output.mux(packet)
            for packet in stream.encode(None):
                output.mux(packet)
    task = TranscriptionTask(str(source))
    task.audio_track = 1
    with ExitStack() as stack:
        paths, _, frames = ct._split(task, stack)
        assert frames == 16000
        for path, index, value in zip(paths, (123, 1234), (2, -2)):
            with wave.open(str(path), "rb") as wav:
                samples = np.frombuffer(wav.readframes(frames), dtype="<i2")
                assert np.flatnonzero(samples).tolist() == [index] and samples[index] == value
    assert all(not p.exists() for p in paths)
    task.audio_track = 2
    with ExitStack() as stack, pytest.raises(ValueError):
        ct._split(task, stack)


@pytest.mark.parametrize("text", ["می‌روم", "میروم", "中文", "中文中文", "نَعم٢", "نعم", "ไทย", "Việt"])
def test_distinct_and_simultaneous_lines(call, monkeypatch, text):
    from core import transcriber as t
    run, _, _, _ = call
    def decode(task, *args, side, **kw):
        start = 1 if side.path.name == "side-0.json" else 0
        # The normal per-side echo filter needs word evidence for a short reply.
        word = dict(word=text, start=start, end=1.2)
        side.save([dict(text=text, start=start, end=1.2, words=[word]),
                   dict(text=text, start=1.3, end=1.9)], "", 0)
    monkeypatch.setattr(t, "_whisper_pass", decode)
    job = run()
    rows = json.loads(next(Path(p).read_bytes() for p in job.output_paths if p.endswith(".json")))
    assert [(r["speaker"], r["text"]) for r in rows] == [
        (label, text) for label in ("Right", "Left", "Left", "Right")
    ]


def test_active_replacement_retry(call, monkeypatch):
    from core import transcriber as t
    run, seen, _, path = call
    decode = t._whisper_pass
    def replace(task, *args, **kwargs):
        recording(Path(task._prepared_audio), 333, 444)
        kwargs["side"].save([dict(start=0, end=1, text="wrong")], "en", 1)
    monkeypatch.setattr(t, "_whisper_pass", replace)
    with pytest.raises(OSError):
        run()
    monkeypatch.setattr(t, "_whisper_pass", decode)
    assert run().has_speaker_labels
    assert seen == [901, -542]


def test_queue_resume_only_verified(call):
    from app.widgets.tabs import can_resume
    run, _, failure, _ = call
    failure.append(lambda task: setattr(task, "cancelled", True))
    cancelled = run()
    cancelled.status = "cancelled"
    assert can_resume(cancelled)
    cancelled.status = "error"
    assert can_resume(cancelled)
    cancelled.status = "finished"
    assert not can_resume(cancelled)
    fresh = TranscriptionTask(cancelled.file_path)
    fresh.status = "error"
    fresh.separate_channels = True
    assert not can_resume(fresh)



def test_private_word_order_and_totals(monkeypatch):
    from core import transcriber as t
    from core.writers import pdf_writer as pdf
    rows = [dict(start=0, end=6, text="start", speaker="Left", _channel=0,
                 _subtitle_words=[dict(word="start", start=4, end=5)]),
            dict(start=1, end=3, text="stop", speaker="Right", _channel=1,
                 _subtitle_words=[dict(word="stop", start=1, end=2)])]
    task = TranscriptionTask("a")
    task.separate_channels = True
    t._record_transcript_stats(task, rows)
    assert task.audio_duration == 6
    assert [r["start"] for r in t._display_cues(rows, "en")] == [1, 4]
    times = []
    fmt = pdf._fmt_pdf_time
    monkeypatch.setattr(pdf, "_fmt_pdf_time", lambda s: times.append(s) or fmt(s))
    assert pdf.write_bytes(rows, "").startswith(b"%PDF")
    assert times[0] == 6


@pytest.mark.parametrize("history", [True, False])
def test_comparison_preserves_split(call, monkeypatch, history):
    from types import SimpleNamespace
    from app import app as ui
    run, _, _, path = call
    first = run()
    first.status = "finished"
    captured = []
    saved = task_run_options(first) if history else None
    app = SimpleNamespace(queue=[first], app_config={},
                          history=SimpleNamespace(run_options_for_transcript=lambda *a: saved),
                          _same_job_active=lambda t: captured.append(t) or True)
    monkeypatch.setattr(ui, "show_error", lambda *a, **kw: None)
    ui.App.queue_transcript_comparison(app, str(path), str(path.with_suffix(".json")), {}, audio_track=0)
    assert captured[0].separate_channels


def test_corrupt_retry(call):
    run, seen, failure, path = call
    failure.append(lambda task: setattr(task, "cancelled", True))
    run()
    left, = (path.parent / "channels").glob("*/side-0.json")
    left.write_bytes(b"{}")
    with pytest.raises(OSError):
        run()
    assert run().has_speaker_labels
    assert seen == [901, -542, 901, -542]
    assert any(p.read_bytes() == b"{}" for p in left.parent.iterdir() if p.is_file())


def test_rescue_never_writes_mono(tmp_path, monkeypatch):
    from core import transcriber as t
    path = tmp_path / "voice.wav"
    recording(path)
    task = TranscriptionTask(str(path))
    task.separate_channels = True
    monkeypatch.setattr(t._checkpoint, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(t._checkpoint, "write_checkpoint", lambda *a, **kw: pytest.fail("mono write"))
    t._write_periodic_checkpoint(task, [dict(text="no", start=0, end=1)], 1, "en", 1, None,
                                 transcription_completed=True)
    assert not t.resume_transcription(task)


def test_verified_side_event(monkeypatch):
    from app.services.transcription_service import TranscriptionService
    from core import worker
    task = TranscriptionTask("voice.wav")
    task.task_id = "task"
    task.separate_channels = True
    service = TranscriptionService.__new__(TranscriptionService)
    slot = dict(task=task, model_name="tiny")
    def send(event, **kw):
        service._accept_worker_text(slot, event, kw)
    monkeypatch.setattr(worker, "emit", send)
    worker._report_saved_channel(task, True)
    assert task.channel_saved and task.partial_model == "tiny"
    send("text_kept", channel_saved=False, task_id="task", run_id="previous")
    assert task.channel_saved
    worker._report_saved_channel(task, False)
    assert not task.channel_saved


def test_damaged_text(call):
    run, seen, failure, path = call
    failure.append(lambda task: setattr(task, "cancelled", True))
    run()
    left, = (path.parent / "channels").glob("*/side-0.json")
    data = json.loads(left.read_bytes())
    data["result"]["rows"][0]["text"] = "متن دیگر"
    left.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(OSError, match="verify"):
        run()
    assert seen == [901, -542]


def test_low_space(call, monkeypatch):
    from core import media_audio
    run, seen, _, path = call
    new_copy = media_audio._new_copy
    def limited(folder):
        p, limit = new_copy(folder)
        return p, limit if len(list(folder.glob("audio-copy*"))) == 1 else 64000
    monkeypatch.setattr(media_audio, "_new_copy", limited)
    with pytest.raises(media_audio.RepairSpaceError):
        run()
    assert not seen and not list(path.parent.glob("audio-copy*"))


@pytest.mark.parametrize("cause", ["cancel", "error"])
def test_first_side_prefix_is_openable_but_not_resumable(call, cause, monkeypatch):
    from core import transcriber as t, convert
    run, _, _, path = call
    reported = []
    monkeypatch.setattr(t._checkpoint, "user_data_dir", lambda: path.parent)

    def interrupt(task, *args, side, **kwargs):
        task.kept_text_cb = reported.append
        side.prefix([dict(start=0, end=1, text="می‌روم")], 1)
        if cause == "error":
            raise RuntimeError("decoder")
        task.cancelled = True

    monkeypatch.setattr(t, "_whisper_pass", interrupt)
    if cause == "error":
        with pytest.raises(RuntimeError, match="decoder"):
            run()
    else:
        task = run()
        assert not task.channel_saved and not task.output_paths
    kept, = reported
    row, = convert.parse_to_segments(kept)
    assert row["speaker"] == "Left" and row["text"] == "می‌روم"
    assert list((path.parent / "channels").glob("*/side-0.partial"))


def test_first_side_save_check_failure_keeps_decoded_rows(call, monkeypatch):
    from core import transcriber as t, convert

    run, _, _, path = call
    monkeypatch.setattr(t._checkpoint, "user_data_dir", lambda: path.parent)
    reported = []

    def stop():
        raise OSError("input unavailable")

    def interrupt(task, *args, side, **kwargs):
        task.kept_text_cb = reported.append
        side.check = stop
        side.save([dict(start=0, end=1, text="保留")], "zh", .9)

    monkeypatch.setattr(t, "_whisper_pass", interrupt)
    with pytest.raises(OSError, match="input unavailable"):
        run()
    kept, = reported
    assert convert.parse_to_segments(kept)[0]["text"] == "保留"
