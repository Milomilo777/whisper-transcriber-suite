"""Offline process and model checks for TinyASR."""
import hashlib
import json
import os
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
    pin = (3, hashlib.sha256(b"abc").hexdigest())
    monkeypatch.setattr(ta, "SHARED", {"LICENSE": pin})
    monkeypatch.setattr(ta, "MODELS", dict.fromkeys(ta.MODELS, pin))
    for name in ("LICENSE", "fa.tzf.gz"):
        (target / name).write_bytes(b"abc")
    monkeypatch.setattr(ta, "find_deno", lambda: sys.executable)
    return ta


def test_altered(engine):
    assert engine.verified("fa")
    (engine.folder() / "LICENSE").write_bytes(b"abd")
    assert not engine.verified("fa")
    with pytest.raises(RuntimeError, match="TinyASR"):
        get_backend("tinyasr").load()


@pytest.mark.parametrize("lang", [None, "", "auto", "eu", "ku", "yi", "xx", "zh-Hant,zh-TW", "zh-TW"])
def test_requires_a_language_it_writes(engine, lang):
    with pytest.raises(ValueError, match="Select a language TinyASR supports"):
        get_backend("tinyasr").transcribe_to_segments("unused", language=lang)


@pytest.mark.parametrize("lang", ["ar", "en", "zh-Hans,zh-CN", "th", "vi", "iw", "ky"])
def test_a_language_without_its_files_is_refused(engine, lang):
    """The Persian model being there never lets another language run on it."""
    with pytest.raises(RuntimeError, match="missing or damaged"):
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
        engine.remove("fa")
    engine.remove("fa")
    assert not backend.is_ready()
    calls=[]
    monkeypatch.setattr(engine.downloads,"download_verified",lambda *a,**kw:calls.append((a,kw)))
    engine.install("fa")
    assert calls==[(("https://raw.githubusercontent.com/dkaraush/tinyasr/"+engine.PIN+"/"+name,engine.folder()/Path(name).name),
                    dict(size=3,sha256=engine.SHARED["LICENSE"][1],what="TinyASR"))
                   for name in ("LICENSE", "models/fa.tzf.gz")]
    monkeypatch.setattr(engine,"find_deno",lambda:None)
    with pytest.raises(RuntimeError,match="Deno"):
        backend.load()


def test_engine_readiness(engine):
    from core.backends import availability as a
    from core import language_models as lm, stats
    assert lm.for_language("fa").name == "Nemotron ASR Persian"
    assert lm.TINY_MODELS["fa"] not in lm.offered_models()
    assert lm.installed_here(lm.TINY_MODELS["fa"])
    assert a.normalise_engine("tinyasr") == "tinyasr"
    assert a.engine_status("tinyasr", {}).ready
    assert a._PROBES["tinyasr"]({}).ready
    assert not a.engine_status("tinyasr", {}, deep=False).blocked
    assert get_backend("tinyasr").device == "cpu"
    assert stats.public_model_name("tinyasr") == stats.LOCAL_MODEL_LABEL
    assert a.engine_status("tinyasr", {"tinyasr_language": "de"}).blocked
    engine.remove("fa")
    assert a.engine_status("tinyasr", {}).blocked
    assert not lm.installed_here(lm.TINY_MODELS["fa"])


def test_a_japanese_phrase_becomes_short_lines(engine):
    """The Japanese model times whole phrases, not words, and ends each one with two full stops."""
    first, second = "約半数がカタルーニャ語を好み、大多数が理解しています。", "ほぼ全員がスペイン語を知っています。"
    rows = engine._segments([[dict(text=first + second + ".", start=2.0, end=10.4)]], 100, 12, "ja")
    assert "".join(r["text"] for r in rows) == first + second
    assert len(rows) > 1 and all(r["end"] - r["start"] < 7 and "words" not in r for r in rows)
    assert (rows[0]["start"], rows[-1]["end"]) == (102.0, 110.4)
    assert all(a["end"] <= b["start"] for a, b in zip(rows, rows[1:]))


def test_model_data_and_clock(engine):
    with pytest.raises(RuntimeError):
        engine._segments([[dict(start=1,end=.1,text="not valid")]],0,5,"fa")
    with pytest.raises(RuntimeError):
        engine._segments([[dict(start=1,end=8,text="outside")]],0,5,"fa")
    text = " ".join(["می‌شود", "کتاب", "۱", "你好", "ไทย", "Việt", "عربي"] * 4)
    words = [dict(text=w,start=i,end=i+.8) for i,w in enumerate(text.split())]
    rows=engine._segments([words],30,28,"fa")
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
    assert set(ta.files("fa")) == {"web/tinyasr.wasm", "models/fa.tzf.gz", "models/silero_vad.onnx.gz", "LICENSE"}
    assert sum(i[0] for i in ta.files("fa").values()) == 38673687
    monkeypatch.setattr(offline, "is_offline", lambda *a, **k: True)
    with pytest.raises(offline.OfflineModeError):
        ta.install("fa")
    assert not ta.verified("fa")


def test_command_and_nonowned_file(engine, monkeypatch):
    monkeypatch.setattr(engine, "find_deno", lambda: None)
    with pytest.raises(RuntimeError, match="Deno"):
        engine._command("no")
    monkeypatch.setattr(engine, "find_deno", lambda: "deno")
    args = engine._command("no")
    assert args[:-4] == ["deno", "run", "--no-config", "--no-lock", "--no-prompt", "--cached-only",
                         "--no-npm", "--allow-read=."]
    assert Path(args[-4]).parent == engine.folder() and Path(args[-4]).read_bytes().decode() == engine._HOST
    pin = list(engine.SHARED["LICENSE"])
    assert json.loads(args[-3]) == {"LICENSE": pin, "nl-sv-no-da-is-af.tzf.gz": pin}
    assert args[-2:] == ["nl-sv-no-da-is-af.tzf.gz", "no-Bokmål"]
    path = engine.folder() / "LICENSE"
    path.write_bytes(b"new")
    engine.remove("fa")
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

    engine.TinyASR._read(pcm, host, [], 0, 15, None, lambda: next(pauses,False), step, None, "fa")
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
        engine.TinyASR._read(decoder,child,[],0,10,None,None,None,None,"fa")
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
        engine.TinyASR._read(decoder,child,[],0,15,cancel,None,snapshots.append,None,"fa")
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
    engine.TinyASR._read(decoder,child,[],0,10,None,lambda:next(pauses,False),None,None,"fa")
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
    engine.TinyASR._read(decoder, child, [], 0, 1, None, None, None, None, "fa")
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
        engine.remove("fa")
        assert "beschädigt" in engine_status("tinyasr", {}).detail
        for msg in (engine._BUSY, engine._RUNTIME, engine._MISSING,
                    "Select a language TinyASR supports, or switch to another engine.",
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


def test_every_language_has_one_pinned_model():
    from app.domain.languages import SUBTITLE_LANGUAGES
    from core import language_models as lm
    from core.backends import tinyasr as ta

    assert {row.model for row in lm.TINY_LANGUAGES.values()} == set(ta.MODELS)
    # The file names its languages, so a row can never point at a model that does not write it.
    for code, row in lm.TINY_LANGUAGES.items():
        assert code in row.model.split("-"), code
        assert 0 < row.errors < 40, code
        assert row.whisper is not None or code == "ky"
        assert lm.TINY_MODELS[code].model == "tinyasr-" + code
        assert [tag for _name, tag in SUBTITLE_LANGUAGES if tag and lm.tiny_language(tag) == code]
    assert all(size > 30_000_000 and len(digest) == 64 for size, digest in ta.MODELS.values())
    assert len(set(ta.MODELS.values())) == len(ta.MODELS)


def test_shared_files_leave_with_the_last_model(engine):
    (engine.folder() / "fr-de.tzf.gz").write_bytes(b"abc")
    assert engine.same_model("de") == ["de", "fr"]
    engine.remove("de")
    assert sorted(p.name for p in engine.folder().glob("*[!k]")) == ["LICENSE", "fa.tzf.gz"]
    assert engine.verified("fa") and get_backend("tinyasr").is_ready()
    engine.remove("fa")
    assert not list(engine.folder().glob("*[!k]"))


def test_a_job_runs_on_the_model_of_its_language(engine, process, monkeypatch):
    seen = []
    real = engine._command
    monkeypatch.setattr(engine, "_command", lambda code: seen.append(real(code)) or seen[-1])
    (engine.folder() / "fr-de.tzf.gz").write_bytes(b"abc")
    rows, info = get_backend("tinyasr").transcribe_to_segments("test", language="de")
    assert rows and info.language == "de"
    assert seen[0][-2:] == ["fr-de.tzf.gz", "de"]


def test_joined_units_get_no_space(engine):
    words = [dict(text=t, start=i, end=i + .5, join=j) for i, (t, j) in enumerate(
        [("你", False), ("好", True), ("TinyASR", False), ("。", True)])]
    row, = engine._segments([words], 0, 5, "zh")
    assert row["text"] == "你好 TinyASR。"
    assert "".join(w["word"] for w in row["words"]).strip() == row["text"]


def test_server_takes_tinyasr_languages(monkeypatch):
    from core.server import httpd

    with httpd.submission_engine({"transcribe_backend": "tinyasr"}):
        assert [httpd.normalize_language(x) for x in ("ky", "zh-TW", "zh-Hant", "zh-CN", "fa-IR", "", None)] \
            == ["ky", "", "", "zh", "fa", "", ""]
    with httpd.submission_engine({"transcribe_backend": "faster_whisper"}):
        assert [httpd.normalize_language(x) for x in ("ky", "zh-TW")] == ["", "zh"]


@pytest.mark.parametrize(("engine", "language", "refused"), [
    ("kirinki", "ja", False), ("kirinki", "fa", True),
    ("tinyasr", "ky", False), ("tinyasr", "zh-TW", True), ("tinyasr", "persian", False),
    ("faster_whisper", "ky", True), ("faster_whisper", "zh-TW", False), ("faster_whisper", "xx", True),
])
def test_cli_checks_the_language_against_the_engine(monkeypatch, tmp_path, capsys, engine, language, refused):
    import gui
    from core import config, transcriber

    class Reached(Exception):
        pass

    def load(*_args):
        raise Reached

    source = tmp_path / "a.wav"
    source.write_bytes(b"RIFF")
    monkeypatch.setattr(gui, "_wait_for_cli_turn", lambda: None)
    monkeypatch.setattr(config, "load_config", lambda **_kw: {"transcribe_backend": engine})
    monkeypatch.setattr(transcriber, "config", {})
    monkeypatch.setattr(transcriber, "load_existing_model", load)
    args = gui._build_argparser().parse_args(["transcribe", str(source), "-l", language])
    if refused:
        assert gui._cli_transcribe(args) == 2 and "error:" in capsys.readouterr().err
    else:
        with pytest.raises(Reached):
            gui._cli_transcribe(args)


def test_deno_leaves_no_copy_of_itself_in_the_profile(tmp_path):
    """Without Node on PATH, Deno copies itself to DENO_DIR/node_compat_bin unless it is told not to."""
    import subprocess

    from core.js_runtime import find_deno

    deno = find_deno()
    if not deno:
        pytest.skip("Deno is not here")
    keep = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "DENO_DISABLE_NODE_SHIM")}
    done = subprocess.run([deno, "eval", "console.log(1)"], capture_output=True, timeout=60,
                          env={**keep, "PATH": str(tmp_path), "DENO_DIR": str(tmp_path / "cache"),
                               "HOME": str(tmp_path), "DENO_NO_UPDATE_CHECK": "1"})
    assert done.stdout.strip() == b"1"
    assert not (tmp_path / "cache" / "node_compat_bin").exists()


def test_reader_is_a_file_not_a_long_command(engine, monkeypatch):
    """Windows protection refused to start a command line that carried the encoded program."""
    monkeypatch.setattr(engine, "find_deno", lambda: "deno")
    path = Path(engine._command("no")[-4])
    assert "base64" not in " ".join(engine._command("no")) and path.suffix == ".mjs"
    stamp = path.stat().st_mtime_ns
    assert engine._command("no")[-4] == str(path) and path.stat().st_mtime_ns == stamp
    path.write_bytes(b"changed")
    engine._command("no")
    assert path.read_bytes().decode() == engine._HOST
    assert not list(path.parent.glob(".host-*"))


def test_reader_written_by_another_job(tmp_path, monkeypatch):
    from core import js_runtime

    def other(staged, path):
        Path(path).write_bytes(b"code")
        raise PermissionError(5, "busy")

    monkeypatch.setattr(js_runtime.os, "replace", other)
    assert Path(js_runtime.script_file(tmp_path, "code")).read_bytes() == b"code"
    assert len(list(tmp_path.iterdir())) == 1
    monkeypatch.setattr(js_runtime.os, "replace", lambda *_: (_ for _ in ()).throw(PermissionError(5, "busy")))
    with pytest.raises(PermissionError):
        js_runtime.script_file(tmp_path, "new")
    assert len(list(tmp_path.iterdir())) == 1
