"""Source-bound script state, crash recovery and viewer publication."""
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from app.dialogs import script_project as subject
from app.dialogs import viewer_exports as files
from core import media_audio, script_asr


@pytest.fixture
def _isolate_transcriber_globals():
    pass


@pytest.fixture
def inputs(tmp_path):
    folder = tmp_path / "نامه‌ 中文"
    folder.mkdir()
    paths = [folder / name for name in ("speech.txt", "audio.wav", "audio.json")]
    for path, raw in zip(paths, ("Lecture manuscript\nدوست‌های من\n昨天在上海", "abc", "[]")):
        path.write_text(raw, encoding="utf8")
    return tmp_path, *map(str, paths)


def load(inputs):
    return subject.Project(*inputs, None, 8000, Event())


def test_skip_partial_restart(inputs):
    job = load(inputs)
    job.place([])
    job.edit(0, (0, 500))
    job.edit(1, None)
    job.edit(2, (1000, None))
    job.cancel.set()
    with pytest.raises(subject.Changed):
        job.edit(1, (500, 1000))
    for _ in range(2):
        assert load(inputs).marks == [(0, 500), None, (1000, None)]
    job = load(inputs)
    job.edit(2, (1000, 2000))
    target = inputs[0] / "زیرنویس.srt"
    job.publish(str(target))
    assert load(inputs).saved
    data = target.read_text(encoding="utf8")
    assert job.lines[0] in data and job.lines[1] not in data and job.lines[2] in data


@pytest.mark.parametrize("index", [1, 2, 3])
def test_same_size_changed_source(inputs, index):
    import os
    job = load(inputs)
    job.place([])
    job.edit(0, (0, 1000))
    job.edit(1, None)
    job.edit(2, None)
    path = Path(inputs[index])
    st = path.stat()
    path.write_bytes(b"X"+path.read_bytes()[1:])
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    with pytest.raises(subject.Changed):
        job.publish(str(inputs[0] / "out.srt"))
    fresh = load(inputs)
    assert fresh.changed and not fresh.marks
    assert job.state.exists()


def test_wrong_script_no_state(inputs):
    job = load(inputs)
    with pytest.raises(subject.NoMatch):
        job.place([dict(word="Different recording altogether", start=0, end=.3)])
    assert not job.state.exists()


def test_stale_writer_and_disk_full(inputs, monkeypatch):
    a, b = load(inputs), load(inputs)
    a.place([])
    with pytest.raises(files.ChangedWhileBuilding):
        b.place([])
    before = a.marks.copy()

    def fail(*args, **kwargs):
        raise OSError("full")

    monkeypatch.setattr(files, "write_atomically", fail)
    with pytest.raises(OSError):
        a.edit(0, None)
    assert before == a.marks == load(inputs).marks


def test_conflict_and_crash(inputs, monkeypatch):
    job = load(inputs)
    job.place([])
    for i in range(3):
        job.edit(i, (i*1000, i*1000+500))
    out = inputs[0] / "new.srt"
    out.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        job.publish(str(out))
    assert out.read_bytes() == b"old"
    assert not load(inputs).receipt
    target = inputs[0] / "fresh.srt"
    real = files.write_atomically

    def crash(path, *args, **kwargs):
        result = real(path, *args, **kwargs)
        if path == str(target):
            raise InterruptedError
        return result

    monkeypatch.setattr(files, "write_atomically", crash)
    with pytest.raises(InterruptedError):
        job.publish(str(target))
    for _ in range(2):
        recovered = load(inputs)
        assert recovered.receipt == str(target) and not recovered.saved
        with pytest.raises(FileExistsError):
            recovered.publish(str(target))
    assert target.read_text(encoding="utf8").count(" --> ") == 3


def test_reject_corrupt_decision(inputs):
    job = load(inputs)
    job.place([])
    job.state.write_bytes(job.state.read_bytes().replace(b"null", b"1234"))
    with pytest.raises(subject.Changed):
        load(inputs)


def test_untrusted_transcript_uses_actual_audio(inputs, monkeypatch):
    monkeypatch.setattr(media_audio, "_probe", lambda *a: {"streams": [{}], "format": {"duration": 8}})
    rows = [dict(text="Lecture manuscript", start=0, end=.5, words=[
        dict(word="Lecture", start=0, end=.25), dict(word=" manuscript", start=.25, end=.5)])]
    called = []
    monkeypatch.setattr(script_asr, "transcribe", lambda *a: called.append(a[0]) or [])
    history = SimpleNamespace(original_recording=lambda *a: None)
    args = (*inputs, None, rows, files.file_stamp(inputs[3]), None, history, "", Event())
    assert subject.prepare(*args).marks[0] == (None, None)
    assert called == [inputs[2]]
    history.original_recording = lambda *a: 1
    assert subject.prepare(inputs[0]/"trusted", *args[1:]).marks[0] == (0, 500)
    assert len(called) == 1


def test_undo_skip(inputs):
    job = load(inputs)
    job.place([])
    job.edit(1, (200, 730))
    job.edit(1, None)
    assert load(inputs).restore(1) == (200, 730)


def test_stale_receipt(inputs):
    job = load(inputs)
    job.place([])
    for i in range(3):
        job.edit(i, (i*1000, i*1000+500))
    out = inputs[0]/"new.srt"
    job.publish(str(out))
    assert load(inputs).saved
    out.write_bytes(b"truncated")
    assert not load(inputs).saved
    assert out.read_bytes() == b"truncated"


def test_swap_while_staging(inputs, monkeypatch):
    from core import _checkpoint
    job = load(inputs)
    job.place([])
    for i in range(3):
        job.edit(i, (i*1000, i*1000+500))
    flush = _checkpoint._flush_to_disk
    out = inputs[0]/"new.srt"

    def replace(stream):
        flush(stream)
        if Path(stream.name).parent == inputs[0]:
            Path(inputs[2]).write_bytes(b"wrong")

    monkeypatch.setattr(_checkpoint, "_flush_to_disk", replace)
    with pytest.raises(subject.Changed):
        job.publish(str(out))
    assert not out.exists()


def test_ambiguous_track(inputs, monkeypatch):
    monkeypatch.setattr(media_audio, "_probe", lambda *a: {"streams": [{}, {}], "format": {"duration": 8}})
    with pytest.raises(ValueError):
        subject.prepare(*inputs, None, [], files.file_stamp(inputs[3]), None, None, "", Event())


def test_model_retry(inputs, monkeypatch):
    monkeypatch.setattr(media_audio, "_probe", lambda *a: {"streams": [{}], "format": {"duration": 8}})
    args = (*inputs, None, [], files.file_stamp(inputs[3]), None, None, "", Event())
    assert subject.prepare(*args).marks[0] == (None, None)
    monkeypatch.setattr(script_asr, "transcribe", lambda *a: [dict(word="Lecture manuscript", start=0, end=.5)])
    assert subject.prepare(*args).marks[0] == (0, 500)


@pytest.mark.parametrize("done", [1, 5, 9])
def test_cancel_at_each_stage(inputs, done):
    Path(inputs[1]).write_text("\n".join(f"نغمه‌ی {i}" for i in range(10)), encoding="utf8")
    job = load(inputs)
    job.place([])
    for i in range(done):
        job.edit(i, (i*500, i*500+420))
    job.cancel.set()
    with pytest.raises(subject.Changed):
        job.edit(done, None)
    for _ in range(2):
        recovered = load(inputs)
        assert recovered.marks == job.marks
        assert recovered.marks[done] == (None, None)


def test_proposal_survives_restart_without_approval(inputs):
    job = load(inputs)
    words = [dict(word=line, start=i, end=i+.5, probability=.1 if i == 1 else .9)
             for i, line in enumerate(job.lines)]
    job.place(words)
    restored = load(inputs)
    assert restored.marks[1] == (None, None)
    assert restored.proposals[1] == (1000, 1500)
    with pytest.raises(ValueError):
        restored.publish(str(inputs[0]/"unconfirmed.srt"))
    restored.edit(1, restored.proposals[1])
    assert load(inputs).marks[1] == (1000, 1500)


def test_all_proposals_persist(inputs):
    job = load(inputs)
    job.place([dict(word=s, start=i, end=i+.5, probability=.1) for i, s in enumerate(job.lines)])
    assert load(inputs).proposals and not load(inputs).retryable()


def test_wrong_greeting_no_state(inputs):
    Path(inputs[1]).write_text("Good morning", encoding="utf8")
    job = load(inputs)
    with pytest.raises(subject.NoMatch):
        job.place([dict(word="Good evening", start=0, end=.5)])
    assert not job.state.exists()


def test_state_fits_a_store_profile_on_windows(inputs):
    job = load(inputs)
    # A Store profile can take 138 characters before this path.
    assert len(str(job.state.relative_to(inputs[0]))) < 259 - 138 - 30


def test_state_with_the_first_long_names_is_still_found(inputs):
    job = load(inputs)
    job.place([])
    job.edit(0, (0, 500))
    batch = subject._digest(subject.json.dumps([*map(subject.os.path.normcase, inputs[1:]), None]).encode())
    old = job.state.parent.with_name(batch)
    job.state.parent.rename(old)
    (old / job.state.name).rename(old / (job.key + ".json"))
    assert load(inputs).marks[0] == (0, 500)
