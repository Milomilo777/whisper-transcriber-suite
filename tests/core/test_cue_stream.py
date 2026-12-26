"""The worker sends only accepted text, indexed independently of its times."""
import json


def test_idle_decode_delivers_tail_and_close_stops_late_delivery():
    import threading
    from core.cue_stream import CueStream
    from core.task import TranscriptionTask

    job = TranscriptionTask("lecture.wav")
    delivered = threading.Event()
    seen = []

    def receive(first, items):
        seen.append((first, items))
        if first == 1:
            delivered.set()

    job.cue_cb = receive
    stream = CueStream(job)
    row = {"start": 1, "end": 2, "text": "می‌روم"}
    stream.append(0, row)
    stream.append(1, row)
    assert delivered.wait(2)
    stream.append(2, row)
    stream.close()
    stream.append(3, row)
    stream.restart(whole=True)
    stream.close()
    assert [first for first, _ in seen] == [0, 1, 2]


def test_pending_lines_arrive_before_pause_wait(monkeypatch):
    from types import SimpleNamespace
    from core import transcriber
    from core.cue_stream import CueStream
    from core.task import TranscriptionTask

    seen = []
    job = TranscriptionTask("lecture.wav")
    job.cue_cb = lambda i, batch: seen.extend(batch)
    stream = CueStream(job)
    for i in range(3):
        stream.append(i, {"start": i, "end": i + 1, "text": "text"})
    paused = iter([True, False])
    monkeypatch.setattr(transcriber, "_task_paused", lambda task: next(paused))
    counts = []
    meter = SimpleNamespace(pause=lambda: counts.append(len(seen)), resume=lambda: None)
    transcriber._wait_while_paused(job, meter, stream)
    assert counts == [3]


def test_worker_cues_are_batched_indexed_and_flushed_on_retry(monkeypatch):
    from core import worker
    from core.cue_stream import CueStream
    from core.task import TranscriptionTask

    task = TranscriptionTask("sample.wav")
    task.task_id = "test"
    wire = []
    monkeypatch.setattr(worker, "emit", lambda event, **kw: wire.append(json.loads(json.dumps([event, kw]))))
    task.cue_cb = lambda first, items: worker._report_cues(task, first, items)
    stream = CueStream(task)
    first = {"start": 1, "end": 2, "text": "ภาษาไทย", "words": [object()]}
    stream.replay([first] * 405)
    stream.append(405, first)
    stream.append(406, first)
    stream.restart()
    stream.append(407, {"start": 0, "end": 1, "text": "مرحباً"})
    stream.flush()
    assert all(ek == "cues" and e["task_id"] == task.task_id and e["run_id"] == task.run_id
               for ek, e in wire)
    assert [(e["first"], len(e["items"])) for _, e in wire] == [
        (0, 200), (200, 200), (400, 5), (405, 1), (406, 1), (407, 0), (407, 1),
    ]
    assert wire[0][1]["items"][0] == [1., 2., "ภาษาไทย"]
    assert wire[-1][1]["items"] == [[0., 1., "مرحباً"]]
