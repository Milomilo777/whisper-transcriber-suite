"""Offline process and model checks for TinyASR."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

from core.backends import get_backend


def test_dispatch():
    assert get_backend("tinyasr").name == "tinyasr"


@pytest.fixture
def engine(tmp_path, monkeypatch):
    from core.backends import tinyasr as ta

    target = tmp_path / "فایل تست"
    target.mkdir()
    monkeypatch.setattr(ta, "folder", lambda: target)
    monkeypatch.setattr(ta, "FILES", {"LICENSE": (3, hashlib.sha256(b"abc").hexdigest())})
    (target / "LICENSE").write_bytes(b"abc")
    monkeypatch.setattr(ta, "find_deno", lambda: sys.executable)
    return ta


def test_altered(engine):
    assert engine.verified()
    (engine.folder() / "LICENSE").write_bytes(b"abd")
    assert not engine.verified()
    with pytest.raises(RuntimeError, match="TinyASR"):
        get_backend("tinyasr").load()


@pytest.mark.parametrize("lang", [None, "", "auto", "ar", "en", "fa,en", "zh", "th", "vi"])
def test_requires_persian(engine, lang):
    with pytest.raises(ValueError, match="Persian"):
        get_backend("tinyasr").transcribe_to_segments("unused", language=lang)

@pytest.fixture
def process(engine, monkeypatch):
    import subprocess

    real = subprocess.Popen
    # Distinct decoder and recognizer processes. The latter must be driven
    # one frame at a time, and cannot finish until the parent closes stdin.
    code = """
import json, sys, time
mode = sys.argv[1]
total = 0
while True:
    audio = sys.stdin.buffer.read(320000)
    total += len(audio) // 4
    if mode == 'hang':
        time.sleep(90)
    if mode == 'crash':
        sys.exit(7)
    if mode == 'bad':
        print('bad', flush=True)
        break
    piece = [[dict(text='می‌شود', start=total/16000-1, end=total/16000)]] if audio and mode!='silence' else []
    print(json.dumps([total, piece, len(audio)<320000]), flush=True)
    if len(audio)<320000:sys.exit(8 if mode=="late" else 0)
"""
    mode = ["normal"]
    def launch(cmd, **kwargs):
        if cmd[0] == sys.executable:
            assert "--no-prompt" in cmd and "--allow-read=." in cmd
            assert not any(a.startswith(("--allow-env","--allow-net","--allow-write","--allow-run")) for a in cmd)
            assert kwargs['cwd'] == engine.folder()
            args = [sys.executable, "-c", code, mode[0]]
        else:
            assert cmd[-1]=="-" and "16000" in cmd and "f32le" in cmd and "-ac" in cmd
            args = [sys.executable, "-c", "import sys;sys.stdout.buffer.write(bytes(640000));sys.exit("+str(int(mode[0]=='decode'))+")"]
        return real(args, **kwargs)
    monkeypatch.setattr(engine.subprocess, "Popen", launch)
    return mode


def test_stream(process):
    progress, saved = [], []
    backend = get_backend("tinyasr")
    assert backend.is_ready()
    result, lang = backend.transcribe_to_segments("test", language="fa", duration=10, progress_cb=progress.append,
                                                  checkpoint=lambda r:saved.append(len(r)))
    assert lang.language == "fa" and saved == [1, 2] and progress == [50, 99]
    assert [r["start"] for r in result] == [4, 9]
    assert result[-1] == dict(start=9,end=10,text="می‌شود",words=[dict(start=9,end=10,word=" می‌شود")])
    process[0] = "silence"
    assert backend.transcribe_to_segments("test", language="fa")[0] == []


def test_stop_and_continue(process):
    backend = get_backend("tinyasr")
    progress = []
    pauses = iter([True, False])
    rows, _ = backend.transcribe_to_segments("test", language="fa", duration=10, progress_cb=progress.append,
                                            paused=lambda:next(pauses,False), cancelled=lambda:bool(progress))
    assert len(rows)==1 and rows[0]["end"]==5 and progress==[50]
    more, _ = backend.transcribe_to_segments("test", language="fa", prior=rows)
    assert [r["end"] for r in more]==[5,10,15]


@pytest.mark.parametrize("mode", ["bad","decode","crash","hang"])
def test_failed_process(engine, process, mode, monkeypatch):
    process[0]=mode
    if mode=="hang":
        import types
        ticks=iter([0,121])
        monkeypatch.setattr(engine,"time",types.SimpleNamespace(monotonic=lambda:next(ticks)))
    with pytest.raises(RuntimeError, match="TinyASR|decode"):
        get_backend("tinyasr").transcribe_to_segments("test",language="fa")


def test_model(engine, monkeypatch):
    backend=get_backend("tinyasr")
    assert backend.load()
    with engine._lock(), pytest.raises(RuntimeError,match="in use"):
        engine.remove()
    engine.remove()
    assert not backend.is_ready()
    calls=[]
    monkeypatch.setattr(engine.downloads,"download_verified",lambda *a,**kw:calls.append((a,kw)))
    engine.install()
    assert calls==[(("https://raw.githubusercontent.com/dkaraush/tinyasr/"+engine.PIN+"/LICENSE",engine.folder()/"LICENSE"),
                    dict(size=3,sha256=engine.FILES["LICENSE"][1],what="downloading TinyASR"))]
    monkeypatch.setattr(engine,"find_deno",lambda:None)
    with pytest.raises(RuntimeError,match="Deno"):
        backend.load()


def test_engine_readiness(engine):
    from core.backends import availability as a
    from core import language_models as lm, stats
    assert lm.for_language("fa").name == "Nemotron ASR Persian"
    assert lm.TINY_PERSIAN not in lm.offered_models()
    assert lm.installed_here(lm.TINY_PERSIAN)
    assert a.normalise_engine("tinyasr") == "tinyasr"
    assert a.engine_status("tinyasr", {}).ready
    assert a._PROBES["tinyasr"]({}).ready
    assert not a.engine_status("tinyasr", {}, deep=False).blocked
    assert get_backend("tinyasr").device == "cpu"
    assert stats.public_model_name("tinyasr") == stats.LOCAL_MODEL_LABEL
    engine.remove()
    assert a.engine_status("tinyasr", {}).blocked
    assert not lm.installed_here(lm.TINY_PERSIAN)


def test_model_data_and_clock(engine):
    with pytest.raises(RuntimeError):
        engine._segments([[dict(start=1,end=.1,text="not valid")]],0,5)
    with pytest.raises(RuntimeError):
        engine._segments([[dict(start=1,end=8,text="outside")]],0,5)
    text = " ".join(["می‌شود", "کتاب", "۱", "你好", "ไทย", "Việt", "عربي"] * 4)
    words = [dict(text=w,start=i,end=i+.8) for i,w in enumerate(text.split())]
    rows=engine._segments([words],30,28)
    assert len(rows)>1 and " ".join(r["text"] for r in rows)==text
    assert [w["word"].strip() for r in rows for w in r["words"]]==text.split()
    assert rows[0]["start"]==30 and rows[-1]["end"]==57.8


def test_fixed_download_set(monkeypatch, tmp_path):
    from core.backends import tinyasr as ta
    from core import offline

    monkeypatch.setattr(ta, "user_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(ta, "cache_root", lambda path: path)
    assert ta.PIN == "39021c5372df3d311c9968583c60331e03ab097b"
    assert ta.folder() == tmp_path / "tinyasr" / ta.PIN
    assert set(ta.FILES) == {"web/tinyasr.wasm", "models/fa.tzf.gz", "models/silero_vad.onnx.gz", "LICENSE"}
    assert sum(i[0] for i in ta.FILES.values()) == 38673687
    monkeypatch.setattr(offline, "is_offline", lambda *a, **k: True)
    with pytest.raises(offline.OfflineModeError):
        ta.install()
    assert not ta.verified()


def test_command_and_nonowned_file(engine, monkeypatch):
    import base64
    monkeypatch.setattr(engine, "find_deno", lambda: None)
    with pytest.raises(RuntimeError, match="Deno"):
        engine._command()
    monkeypatch.setattr(engine, "find_deno", lambda: "deno")
    args = engine._command()
    assert args[:-2] == ["deno", "run", "--no-config", "--no-lock", "--no-prompt", "--cached-only",
                         "--no-npm", "--allow-read=."]
    assert base64.b64decode(args[-2].split(",")[1]).decode() == engine._HOST
    assert json.loads(args[-1]) == {"LICENSE": list(engine.FILES["LICENSE"])}
    path = engine.folder() / "LICENSE"
    path.write_bytes(b"new")
    engine.remove()
    assert path.read_bytes() == b"new"


def test_cached_job_rechecks_files(engine, process):
    backend = get_backend("tinyasr")
    backend.load()
    (engine.folder() / "LICENSE").write_bytes(b"bad")
    with pytest.raises(RuntimeError, match="damaged"):
        backend.transcribe_to_segments("test", language="fa")


def test_late_exit_is_failure(engine, process):
    process[0] = "late"
    with pytest.raises(RuntimeError, match="before finishing"):
        get_backend("tinyasr").transcribe_to_segments("test", language="fa")


def test_transfers_have_backpressure(engine, monkeypatch):
    """A pause may allow one buffered frame, never a second one."""
    import io
    import threading
    import time
    import types

    class Stream(io.BytesIO):
        sends = flushes = 0

        def write(self, data):
            self.sends += 1
            return super().write(data)

        def flush(self):
            self.flushes += 1
            return super().flush()

    class Process:
        killed = False

        def __init__(self, data):
            self.stdout = io.BytesIO(data)
            self.stdin = Stream()

        def kill(self):
            self.killed = True

        def wait(self, timeout):
            return 0

    pcm = Process(bytes(3*320000))
    host = Process(b'[80000,[],false]\n[160000,[],false]\n[240000,[],false]\n[240000,[],true]\n')
    times = [0.]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        times[0] += 121
        time.sleep(.03)
        assert host.stdin.sends <= 1

    monkeypatch.setattr(engine, "time", types.SimpleNamespace(monotonic=lambda: times[0], sleep=sleep))
    pauses = iter([True, True, False])
    snapshots = []

    def step(percent):
        snapshots.append((host.stdin.sends, host.stdin.flushes))
        times[0] += 125

    engine.TinyASR._read(pcm, host, [], 0, 15, None, lambda: next(pauses,False), step, None)
    assert sleeps == [.1,.1]
    assert snapshots == [(1,1),(2,2),(3,3)]
    assert host.stdin.closed and host.killed and pcm.killed


def test_io_cleanup_and_reaping(engine, monkeypatch):
    from unittest.mock import MagicMock
    import types

    backend = get_backend("tinyasr")
    for failed in ("start","pipe"):
        decoder = MagicMock()
        decoder.__enter__.return_value = decoder
        child = MagicMock()
        child.__enter__.return_value = child
        child.stdin.close.side_effect = BrokenPipeError()
        launch = MagicMock(side_effect=[decoder, OSError("start") if failed=="start" else child])
        monkeypatch.setattr(engine.subprocess, "Popen", launch)
        monkeypatch.setattr(backend, "_read", MagicMock(side_effect=RuntimeError("pipe")))
        with pytest.raises((RuntimeError,OSError), match=failed):
            backend.transcribe_to_segments("test",language="fa")
        decoder.kill.assert_called_once()
        if failed=="pipe":
            child.kill.assert_called_once()
            child.stdin.close.assert_called_once()

    decoder = MagicMock()
    child = MagicMock()
    decoder.stdout.read.return_value = bytes(320000)
    child.stdout.readline.return_value = b''
    clock = iter([0,121])
    monkeypatch.setattr(engine, "time", types.SimpleNamespace(monotonic=lambda:next(clock)))
    with pytest.raises(RuntimeError, match="SIMD") as failure:
        engine.TinyASR._read(decoder,child,[],0,10,None,None,None,None)
    assert isinstance(failure.value.__cause__, EOFError)


def test_cancel_releases_the_reader(engine, monkeypatch):
    import threading
    import types
    from unittest.mock import MagicMock

    events = []
    threads = []

    def event():
        obj = threading.Event()
        events.append(obj)
        return obj

    def thread(**kwargs):
        obj = threading.Thread(**kwargs)
        threads.append(obj)
        return obj

    monkeypatch.setattr(engine, "threading", types.SimpleNamespace(Thread=thread, Event=event))
    decoder, child = MagicMock(), MagicMock()
    decoder.stdout.read.return_value = bytes(320000)
    child.stdout.readline.return_value = b'[80000,[],false]'
    snapshots = []

    def cancel():
        if snapshots:
            return True
        return False

    try:
        engine.TinyASR._read(decoder,child,[],0,15,cancel,None,snapshots.append,None)
        assert len(events) == 2 and events[1].is_set()
        assert not threads[0].is_alive()
        assert decoder.stdout.read.call_count <= 2
    finally:
        for obj in reversed(events):
            if obj is not None:
                obj.set()


def test_timeout_budget_restarts_after_each_chunk_and_pause(engine, monkeypatch):
    import queue
    import types
    from unittest.mock import MagicMock

    replies = MagicMock()
    replies.get.side_effect = [queue.Empty, (80000, [], False), queue.Empty, (90000, [], True)]
    ticks = iter([0., 121., 122., 245., 246.])
    monkeypatch.setattr(engine, "time", types.SimpleNamespace(sleep=lambda s: None, monotonic=lambda: next(ticks)))
    monkeypatch.setattr(engine, "queue", types.SimpleNamespace(Queue=lambda: replies, Empty=queue.Empty))
    decoder, child = MagicMock(), MagicMock()
    decoder.wait.return_value = child.wait.return_value = 0
    decoder.stdout.read.return_value = b""
    child.stdout.readline.return_value = b'[90000,[],true]'
    pauses = iter([True,False])
    engine.TinyASR._read(decoder,child,[],0,10,None,lambda:next(pauses,False),None,None)
    assert replies.get.call_count==4


def test_final_frame_retires_reader_and_signals_shutdown(engine, monkeypatch):
    import threading
    import types
    from unittest.mock import MagicMock

    advance, stopped = MagicMock(), MagicMock()
    advance.wait.side_effect = [True, False]
    stopped.is_set.return_value = False
    events = MagicMock(side_effect=[advance, stopped])
    monkeypatch.setattr(engine, "threading", types.SimpleNamespace(Thread=threading.Thread, Event=events))
    decoder, child = MagicMock(), MagicMock()
    decoder.stdout.read.return_value = bytes(64000)
    child.stdout.readline.return_value = b'[16000,[],true]'
    decoder.wait.return_value = child.wait.return_value = 0
    engine.TinyASR._read(decoder, child, [], 0, 1, None, None, None, None)
    advance.wait.assert_called_once()
    assert advance.set.call_count == 2
    stopped.set.assert_called_once()

def test_worker_carries_prior_and_checkpoints(engine, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from core import transcriber as tr

    task = SimpleNamespace(file_path=str(tmp_path / "audio.wav"), language="fa", cancelled=False)
    prior = [dict(start=0., end=2., text="می‌شود")]
    save = MagicMock()
    monkeypatch.setattr(tr, "_write_periodic_checkpoint", save)
    monkeypatch.setattr(tr, "_prepare_transcription_audio", lambda *args: 10.)
    monkeypatch.setattr(tr, "_maybe_denoise", lambda path, **kw: (path, None))
    monkeypatch.setattr(tr, "_remember_audio_end", lambda *a, **k: None)
    monkeypatch.setattr(tr, "_check_processed_source", lambda *a: None)
    monkeypatch.setattr(tr, "_source_before_processing", lambda *a: None)
    monkeypatch.setattr(tr, "_stopped_early", lambda *a: False)
    monkeypatch.setattr(tr, "config", {"demucs_enabled": False})
    monkeypatch.setattr(tr.media_audio, "cut_source", lambda path: path)

    class StepComplete(Exception):
        pass

    def recognize(path, **kw):
        assert kw["prior"] == prior and kw["language"] == "fa"
        kw["checkpoint"](prior)
        raise StepComplete

    engine_stub = SimpleNamespace(device="cpu", transcribe_to_segments=recognize)
    with pytest.raises(StepComplete):
        tr._transcribe_via_alt_backend("tinyasr", task, None, None, None, backend=engine_stub, prior=prior)
    save.assert_called_once_with(task, prior, 2., "fa", 0., None, periodic=True)


def test_tinyasr_errors(engine):
    from app import i18n
    from app.services.transcription_service import failure_reason
    from core.backends.availability import engine_status

    previous = i18n.current_language()
    try:
        i18n.set_language("de")
        engine.remove()
        assert "beschädigt" in engine_status("tinyasr", {}).detail
        for msg in (engine._BUSY, engine._RUNTIME, engine._MISSING,
                    "TinyASR needs Persian. Select Persian or switch to another engine.",
                    "TinyASR stopped. Check Deno and CPU SIMD support or use another engine.",
                    "TinyASR stopped responding. Check the recording and try again.",
                    "TinyASR returned invalid word times. Try another engine.",
                    "TinyASR stopped before finishing. Try another engine.",
                    "Could not decode the audio. Check the file and selected track."):
            assert msg not in failure_reason("فایل تست.wav", msg)
        assert "unrelated" in failure_reason("test.wav", "unrelated")
    finally:
        i18n.set_language(previous)


def test_missing_file_refuses_before_decode(engine):
    backend = get_backend("tinyasr")
    assert backend.load()
    (engine.folder() / "LICENSE").unlink()
    with pytest.raises(RuntimeError, match="missing"):
        backend.load()
