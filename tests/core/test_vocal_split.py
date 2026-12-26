"""The built-in voice/music separation (core.vocal_split) and how core.separator uses it."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import types
import wave
from pathlib import Path

import numpy as np
import pytest

from core import distribution, offline, separator, vocal_split as vs
from core.media_audio import AudioPreparationCancelled, job_cancelled

ROOT = Path(__file__).resolve().parents[2]


def _wav(path: Path, seconds: float = 1.0, rate: int = 44100, level: float = 0.3) -> Path:
    t = np.arange(int(seconds * rate)) / rate
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((np.sin(2 * np.pi * 440 * t) * level * 32767).astype("<i2").tobytes())
    return path


@pytest.fixture
def no_demucs(tmp_path, monkeypatch):
    monkeypatch.setattr(separator, "is_available", lambda: False)
    monkeypatch.setattr(separator, "cache_dir", lambda: tmp_path / "stems")


# ---------------------------------------------------------------- core.separator


def test_an_install_without_demucs_separates(tmp_path, monkeypatch, no_demucs):
    source = _wav(tmp_path / "بابا و من.wav")
    calls = []
    monkeypatch.setattr(vs, "split", lambda src, target, *, log=None: calls.append(src) or _wav(target, rate=16000))
    logs: list[str] = []
    stem = separator.separate_vocals(str(source), log=logs.append)
    assert stem != str(source) and Path(stem).is_file()
    assert separator.separate_vocals(str(source)) == stem
    assert calls == [str(source)]
    assert not [line for line in logs if line.startswith("WARN")]


def test_demucs_that_fails_leaves_the_work_to_the_built_in_model(tmp_path, monkeypatch, no_demucs):
    def broken(*_a, **_kw):
        raise RuntimeError("torchcodec is missing")

    monkeypatch.setattr(separator, "is_available", lambda: True)
    monkeypatch.setattr(separator, "_run_demucs_cli", broken)
    monkeypatch.setattr(vs, "split", lambda src, target, *, log=None: _wav(target, rate=16000))
    source = _wav(tmp_path / "talk.wav")
    logs: list[str] = []
    assert separator.separate_vocals(str(source), log=logs.append) != str(source)
    assert not [line for line in logs if line.startswith("WARN")]


def test_a_failure_is_said_once_and_the_recording_is_used(tmp_path, monkeypatch, no_demucs):
    def failed(*_a, **_kw):
        raise RuntimeError("no room")

    monkeypatch.setattr(vs, "split", failed)
    source = _wav(tmp_path / "talk.wav")
    logs: list[str] = []
    assert separator.separate_vocals(str(source), log=logs.append) == str(source)
    warnings = [line for line in logs if line.startswith("WARN: ")]
    assert len(warnings) == 1 and "no room" in warnings[0] and "pip install" not in warnings[0]
    assert not list((tmp_path / "stems").iterdir())


def test_a_cancelled_job_gets_no_warning(tmp_path, monkeypatch, no_demucs):
    token = job_cancelled.set(lambda: True)
    try:
        source = _wav(tmp_path / "talk.wav")
        logs: list[str] = []
        assert separator.separate_vocals(str(source), log=logs.append) == str(source)
        assert not [line for line in logs if line.startswith("WARN")]
    finally:
        job_cancelled.reset(token)


# ---------------------------------------------------------------- pieces


@pytest.mark.parametrize("piece, context", [(10, 0), (10, 3), (7, 7)])
def test_the_pieces_join_to_the_stream(piece, context):
    rng = np.random.default_rng(piece + context)
    for total in (0, 1, 9, 10, 13, 14, 20, 23, 97, 200):
        stream = np.arange(2 * total, dtype=np.float32).reshape(2, total)
        cuts = np.sort(rng.integers(0, total + 1, size=5))
        blocks = np.split(stream, cuts, axis=1)
        out, at = [], 0
        for window, first, end in vs._pieces(iter(blocks), piece, context):
            assert window.shape[1] <= piece + 2 * context
            out.append(window[:, first:end])
            assert first == min(at, context)  # what came before is heard
            at += end - first
        joined = np.concatenate(out, axis=1) if out else stream[:, :0]
        assert np.array_equal(joined, stream), total


# ---------------------------------------------------------------- the worker


class _Session:
    """An onnxruntime session whose network gives the spectrum back; ``gain`` 0 = no voice found."""

    gain = 1.0
    calls = 0
    #: The numbers of a real model, smaller.
    meta = {"n_fft": "512", "hop_length": "256", "dim_f": "512", "dim_t": "256"}

    def __init__(self, path, options, providers):
        assert providers == ["CPUExecutionProvider"] and not options.enable_cpu_mem_arena

    def get_modelmeta(self):
        return types.SimpleNamespace(custom_metadata_map=self.meta)

    def run(self, _outputs, inputs):
        type(self).calls += 1
        layers = inputs["input"]
        assert layers.dtype == np.float32 and layers.shape == (1, 4, 512, 256)
        return [layers * self.gain]


@pytest.fixture
def engine(monkeypatch):
    onnxruntime = pytest.importorskip("onnxruntime")
    monkeypatch.setattr(onnxruntime, "InferenceSession", _Session)
    monkeypatch.setattr(vs, "CONTEXT", 4096)
    monkeypatch.setattr(vs, "MODEL_FFT", 1024)
    monkeypatch.setattr(_Session, "gain", 1.0)
    monkeypatch.setattr(_Session, "calls", 0)
    return _Session


@pytest.mark.parametrize("length", [1, 700, 40000, 65280])
def test_the_transforms_give_the_sound_back(engine, length):
    model = vs._Model("model")
    t = np.arange(length) / vs.MODEL_RATE
    sound = np.stack([np.sin(2 * np.pi * 440 * t), np.sin(2 * np.pi * 3000 * t)]).astype(np.float32) * 0.4
    voice = model.voice(sound)
    assert voice.shape == sound.shape
    if length > 5000:  # the lowest bins and the cut end of a short piece are not the same
        assert np.abs(voice - sound)[:, 2048:-2048].max() < 0.01


def test_the_voice_keeps_the_length_and_has_no_joints(tmp_path, engine):
    source = _wav(tmp_path / "long.wav", seconds=61.3, rate=22050)
    heard: list[float] = []
    level = vs._separate(str(source), str(tmp_path / "voice.wav"), "model", heard.append)
    with wave.open(str(tmp_path / "voice.wav")) as out:
        assert (out.getframerate(), out.getnchannels()) == (16000, 1)
        assert out.getnframes() / 16000 == pytest.approx(61.3, abs=0.01)
        sound = np.frombuffer(out.readframes(out.getnframes()), "<i2") / 32768
    # No hole and no click at the joints: the tone goes on.
    blocks = np.abs(sound[1600:-1600][: len(sound) // 1600 * 1600 - 3200]).reshape(-1, 160).max(axis=1)
    assert blocks.min() > 0.2 and np.abs(np.diff(sound[1600:-1600])).max() < 0.1
    assert engine.calls == -(-int(61.3 * 44100) // (256 * 255 - 2 * 4096))
    assert level == pytest.approx(0, abs=0.5)
    assert heard == sorted(heard) and heard[-1] == pytest.approx(1, abs=0.01)


@pytest.mark.parametrize("rate, channels", [(44100, 2), (22050, 1), (8000, 1)])
def test_a_sound_stays_at_its_time(tmp_path, engine, rate, channels):
    times = np.arange(0.7, 30, 1.3)  # in every piece, some of them right at a joint
    sound = np.zeros(int(31.7 * rate))
    for at in times:
        start = int(at * rate)
        sound[start:start + rate // 20] = 0.5 * np.sin(2 * np.pi * 1000 * np.arange(rate // 20) / rate)
    source = tmp_path / "beeps.wav"
    with wave.open(str(source), "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((np.repeat(sound, channels) * 32767).astype("<i2").tobytes())
    vs._separate(str(source), str(tmp_path / "voice.wav"), "model", lambda _f: None)
    with wave.open(str(tmp_path / "voice.wav")) as out:
        voice = np.abs(np.frombuffer(out.readframes(out.getnframes()), "<i2") / 32768)
    loud = np.flatnonzero(voice > 0.15) / 16000
    starts = loud[np.insert(np.diff(loud) > 0.5, 0, True)]
    assert starts == pytest.approx(times, abs=0.005)


def test_music_without_a_voice_is_reported(tmp_path, engine, monkeypatch):
    monkeypatch.setattr(engine, "gain", 0.001)
    level = vs._separate(str(_wav(tmp_path / "a.wav")), str(tmp_path / "b.wav"), "model", lambda _f: None)
    assert level < vs.SILENT_DB


def test_silence_is_not_called_music(tmp_path, engine):
    source = _wav(tmp_path / "a.wav", level=0)
    assert vs._separate(str(source), str(tmp_path / "b.wav"), "model", lambda _f: None) == 0


# ---------------------------------------------------------------- the caller


def _worker(monkeypatch, code: str) -> None:
    monkeypatch.setattr(vs, "ensure_model", lambda log=None: Path("model"))
    monkeypatch.setattr(vs, "_worker_command", lambda: [sys.executable, "-u", "-c", "import json,sys,time\n" + code])


def test_the_caller_reports_progress(tmp_path, monkeypatch):
    _worker(monkeypatch, "r=json.loads(sys.stdin.readline())\nprint('native noise')\n"
                         "for f in (.05,.35,.38,.9): print(json.dumps({'progress': f}))\n"
                         "open(r['target'],'w',encoding='utf-8').write(json.dumps(r,ensure_ascii=False))\nprint(json.dumps({'level_db': -3.0}))")
    logs: list[str] = []
    vs.split("بابا.m4a", tmp_path / "voice.wav", log=logs.append)
    request = json.loads((tmp_path / "voice.wav").read_text(encoding="utf-8"))
    assert request["source"] == str(Path("بابا.m4a").absolute())
    assert request == {"watch": True, "source": str(Path("بابا.m4a").absolute()), "target": str(tmp_path / "voice.wav"),
                       "model": str(Path("model").absolute())}
    assert [line.rsplit(" ", 1)[1] for line in logs] == ["(30%)", "(90%)"]


@pytest.mark.parametrize("code, error, text", [
    ("sys.stderr.write('bad model\\n'); sys.exit(3)", RuntimeError, r"code 3\)\. .*bad model"),
    ("print(json.dumps({'error': 'cannot read it'}))", RuntimeError, "cannot read it"),
    ("print(json.dumps({'level_db': -70.0}))", vs.NoVoiceFound, "no voice"),
])
def test_a_worker_that_fails_raises_a_reason(tmp_path, monkeypatch, code, error, text):
    _worker(monkeypatch, code)
    with pytest.raises(error, match=text):
        vs.split("a.wav", tmp_path / "voice.wav")


def test_cancel_stops_the_worker(tmp_path, monkeypatch):
    _worker(monkeypatch, "time.sleep(60)")
    started: list = []
    popen = vs.subprocess.Popen

    def spy(*args, **kw):
        started.append(popen(*args, **kw))
        return started[-1]

    monkeypatch.setattr(vs.subprocess, "Popen", spy)
    stop = threading.Event()
    token = job_cancelled.set(stop.is_set)
    threading.Timer(0.5, stop.set).start()
    begin = time.monotonic()
    try:
        with pytest.raises(AudioPreparationCancelled):
            vs.split("a.wav", tmp_path / "voice.wav")
    finally:
        job_cancelled.reset(token)
    assert time.monotonic() - begin < 20
    assert started[0].poll() is not None


# ---------------------------------------------------------------- the model


@pytest.fixture
def release(tmp_path, monkeypatch):
    """A small file in the place of the published model; ``release.sent`` counts the downloads."""
    from core import verified_download

    data = b"model" * 50
    state = types.SimpleNamespace(sent=0, data=data, path=tmp_path / "separation" / "model.onnx")

    def fetch(url, part, *, size, **_kw):
        state.sent += 1
        time.sleep(0.3)
        part.write_bytes(data)
        return True

    monkeypatch.setattr(verified_download, "_fetch", fetch)
    monkeypatch.setattr(vs, "model_path", lambda: state.path)
    monkeypatch.setattr(vs, "MODEL_SIZE", len(data))
    monkeypatch.setattr(vs, "MODEL_SHA256", hashlib.sha256(data).hexdigest())
    return state


def test_two_jobs_of_a_queue_fetch_the_model_once(release):
    found, errors = [], []

    def job():
        try:
            found.append(vs.ensure_model())
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    jobs = [threading.Thread(target=job) for _ in range(3)]
    for thread in jobs:
        thread.start()
    for thread in jobs:
        thread.join(30)
    assert (errors, found, release.sent) == ([], [release.path] * 3, 1)
    assert release.path.read_bytes() == release.data


def test_a_damaged_model_is_fetched_again(release):
    vs.ensure_model()
    release.path.write_bytes(b"x" * len(release.data))
    vs.ensure_model()
    assert release.sent == 2 and release.path.read_bytes() == release.data


def test_work_offline_uses_the_model_on_disk_and_fetches_none(release, monkeypatch):
    monkeypatch.setattr(offline, "is_offline", lambda: True)
    with pytest.raises(offline.OfflineModeError):
        vs.ensure_model()
    monkeypatch.setattr(offline, "is_offline", lambda: False)
    vs.ensure_model()
    monkeypatch.setattr(offline, "is_offline", lambda: True)
    assert vs.ensure_model() == release.path and release.sent == 1


# ---------------------------------------------------------------- every build


def test_every_build_can_start_the_worker(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert vs._worker_command() == [sys.executable, "--vocal-split-worker"]
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert vs._worker_command()[-2:] == ["-m", "core.vocal_split"]
    import gui
    monkeypatch.setattr(sys, "argv", ["app", "--vocal-split-worker"])
    monkeypatch.setattr(vs, "main", lambda: 73)
    assert gui.main() == 73
    for spec in ("whisper_project_onedir.spec", "whisper_project_onefile.spec",
                 "platform/macos/pyinstaller/whisper_project_mac.spec"):
        assert "'core.vocal_split'" in (ROOT / spec).read_text(encoding="utf-8"), spec
    monkeypatch.setattr(distribution, "is_store_build", lambda: True)
    assert not distribution.launch_allowed(["--vocal-split-worker"])


def test_linux_inherits_worker_import(monkeypatch):
    import runpy

    hooks = types.ModuleType("PyInstaller.utils.hooks")
    hooks.collect_all = lambda name: ([], [], [])
    hooks.copy_metadata = hooks.collect_submodules = lambda name: []
    monkeypatch.setitem(sys.modules, hooks.__name__, hooks)
    spec = ROOT / "platform/linux/whisper_project_linux.spec"

    class ReachedAnalysis(Exception):
        pass

    def analysis(*args, **kwargs):
        assert "core.vocal_split" in kwargs["hiddenimports"]
        raise ReachedAnalysis

    with pytest.raises(ReachedAnalysis):
        runpy.run_path(str(spec), init_globals={"SPECPATH": str(spec.parent), "Analysis": analysis})


def _timed(path, gap=0, delay=0, live=False):
    """PCM with a picture at zero. Only the last two packets hold sound."""
    from fractions import Fraction
    import av

    with av.open(str(path), "w", options={"live": "1"} if live else {}) as out:
        video = out.add_stream("ffv1", rate=10)
        video.width = video.height = 16
        audio = out.add_stream("flac" if live else "pcm_s16le", rate=16000)
        audio.layout = "mono"
        pic = av.VideoFrame.from_ndarray(np.zeros((16, 16, 3), np.uint8), format="rgb24")
        pic.pts = 0
        out.mux(video.encode(pic))
        out.mux(video.encode(None))
        tone = (10000 * np.sin(np.arange(1600) * np.pi / 8)).astype(np.int16)
        for n in range(70):
            frame = av.AudioFrame.from_ndarray((tone * int(n >= 68))[None], format="s16", layout="mono")
            frame.sample_rate = 16000
            frame.time_base = Fraction(1, 16000)
            frame.pts = delay + n * (1600 + gap)
            out.mux(audio.encode(frame))
        out.mux(audio.encode(None))
    return str(path)


def _damaged(path):
    import av

    with av.open(str(path), "w") as out:
        audio = out.add_stream("aac", rate=44100)
        audio.layout = "stereo"
        for n in range(300):
            tone = np.sin(np.arange(1024) * (0.15 if n < 200 else 0.32)) * 0.2
            frame = av.AudioFrame.from_ndarray(np.stack([tone, tone]).astype("f"), format="fltp", layout="stereo")
            frame.sample_rate = 44100
            out.mux(audio.encode(frame))
        out.mux(audio.encode(None))
    with av.open(str(path)) as src:
        packet = next(p for p in src.demux(audio=0) if p.pts * p.time_base > 4)
    with path.open("r+b") as stream:
        stream.seek(packet.pos)
        stream.write(bytes(packet.size))
    return str(path)


@pytest.mark.parametrize("case", ["aac", "gaps", "delay", "live"])
def test_speech_clock(tmp_path, engine, case, no_demucs, monkeypatch):
    from core import speech_collect

    if case == "aac":
        src = _damaged(tmp_path / "broken.m4a")
    else:
        src = _timed(tmp_path / "音声.mkv", 800 if case == "gaps" else 0,
                     48000 if case == "delay" else 0, case == "live")
    if case == "live":
        import av
        with av.open(src) as container:
            assert container.duration is None
    normal = speech_collect.decode_audio(src)
    if case == "aac":
        assert speech_collect.decoding_of(src).damaged and len(normal) > 6 * 16000
    progress = []

    def render(source, target, **kw):
        vs._separate(source, str(target), "model", progress.append)

    monkeypatch.setattr(vs, "split", render)
    result = separator.separate_vocals(src)
    assert result != src
    again = separator.separate_vocals(src)
    assert result == again
    voice = speech_collect.decode_audio(again)
    assert len(voice) == len(normal)
    assert np.corrcoef(normal[-3000:], voice[-3000:])[0, 1] > 0.98
    assert len(progress) >= 2


@pytest.mark.parametrize("sign", [-1, 1])
def test_channel_rescue(tmp_path, engine, sign):
    source = tmp_path / "دو‌صدا.wav"
    tone = np.sin(np.arange(44100) * 0.1) * 10000
    with wave.open(str(source), "wb") as out:
        out.setparams((2, 2, 44100, 0, "NONE", ""))
        out.writeframes(np.stack([tone, sign * tone], axis=1).astype("<i2").tobytes())
    target = str(tmp_path / "voice.wav")
    level = vs._separate(str(source), target, "model", lambda f: None)
    with wave.open(target) as sound:
        assert np.max(np.frombuffer(sound.readframes(16000), "<i2")) > 8000
    assert level > -1


def test_parent_eof_stops_blocked_worker(tmp_path):
    code = ("from core import vocal_split as v\nimport time\n"
            "def block(*a): print('started',flush=True); time.sleep(6); return 0\n"
            "v._separate=block\nraise SystemExit(v.main())")
    with subprocess.Popen([sys.executable, "-u", "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        proc.stdin.write(b'{"source":"s","target":"t","model":"m","watch":true}\n')
        proc.stdin.flush()
        assert proc.stdout.readline().strip() == b"started"
        proc.stdin.close()
        assert proc.wait(timeout=3) != 0


@pytest.mark.parametrize("bad", ["missing", "junk"])
def test_demucs_bad_result_then_success(tmp_path, monkeypatch, no_demucs, bad):
    monkeypatch.setattr(separator, "is_available", lambda: True)

    def demucs(src, directory, **kwargs):
        if bad == "junk":
            (directory / "vocals.wav").write_bytes(bytes(4096))

    monkeypatch.setattr(separator, "_run_demucs_cli", demucs)
    monkeypatch.setattr(vs, "split", lambda src, target, **kw: _wav(target, rate=16000))
    logs = []
    source = str(_wav(tmp_path / "talk.wav"))
    stem = separator.separate_vocals(source, log=logs.append)
    assert stem != source and Path(stem).read_bytes().startswith(b"RIFF")
    assert not any("Used the original recording" in line for line in logs)


def test_failure_detail_is_private(tmp_path, monkeypatch, no_demucs, caplog):
    def fail(*args, **kwargs):
        raise FileNotFoundError(2, "not found", "پدر‌من-ภาษาไทย.wav")

    monkeypatch.setattr(vs, "split", fail)
    logs = []
    src = str(_wav(tmp_path / "talk.wav"))
    assert separator.separate_vocals(src, log=logs.append) == src
    import logging
    from core.logging_setup import RedactingFormatter

    assert "not found" in logs[-1] and "پدر" not in caplog.text
    record = logging.makeLogRecord({"msg": "[file=پدر.wav] " + logs[-1]})
    assert "پدر" not in RedactingFormatter().format(record)
    assert "not found" in record.getMessage()


def test_cache_revision_and_bad_hits(tmp_path, monkeypatch, no_demucs):
    from core.paths import audio_cache_key

    src = str(_wav(tmp_path / "talk.wav"))
    old = separator.cache_dir() / (audio_cache_key(src, vs.MODEL_NAME) + "_vocals.wav")
    old.parent.mkdir()
    _wav(old, rate=16000)
    monkeypatch.setattr(vs, "split", lambda src, target, **kw: _wav(target, rate=16000))
    stem = Path(separator.separate_vocals(src))
    assert stem != old and stem != Path(src)
    for corrupt in (bytes(4096), stem.read_bytes()[:-2], _wav(tmp_path / "wrong.wav").read_bytes()):
        stem.write_bytes(corrupt)
        assert Path(separator.separate_vocals(src)) == stem
        assert len(stem.read_bytes()) == 32044


def test_two_publishers_keep_pinned_winner(tmp_path, monkeypatch, no_demucs):
    from contextlib import ExitStack
    from concurrent.futures import ThreadPoolExecutor
    from core import paths

    src = str(_wav(tmp_path / "song.wav"))
    barrier = threading.Barrier(2)
    release = threading.Event()

    def render(source, target, **kw):
        _wav(target, rate=16000)
        if threading.current_thread() is not threading.main_thread():
            barrier.wait(10)
            assert release.wait(10)
        else:
            barrier.wait(10)

    monkeypatch.setattr(vs, "split", render)
    with ExitStack() as stack, ThreadPoolExecutor(1) as pool:
        paths.track_audio_readers(stack)
        peer = pool.submit(separator.separate_vocals, src)
        winner = separator.separate_vocals(src)
        check = paths.audio_input_guard(winner)
        release.set()
        assert peer.result() == winner != src
        check()


def test_only_abandoned_stages_removed(tmp_path, monkeypatch, no_demucs):
    from core.optional_deps import _extras_file_lock

    src = str(_wav(tmp_path / "song.wav"))
    abandoned, busy, other = [separator.cache_dir() / d for d in ("split_dead", "split_busy", "split_other")]
    for directory in (abandoned, busy, other):
        directory.mkdir(parents=True)
        _wav(directory / "vocals.wav")
    (abandoned / ".separation").touch()
    (busy / ".separation").touch()
    monkeypatch.setattr(vs, "split", lambda src, target, **kw: _wav(target, rate=16000))
    with _extras_file_lock(str(busy), None, 2, None, strict=True) as held:
        assert held
        assert separator.separate_vocals(src) != src
        assert not abandoned.exists() and (busy / "vocals.wav").exists() and other.exists()


def test_busy_file_can_be_reaped_later(tmp_path, monkeypatch):
    stage = tmp_path / "split_busy"
    stage.mkdir()
    (stage / ".separation").touch()
    _wav(stage / "vocals.wav")
    with monkeypatch.context() as patch:
        patch.setattr(separator.shutil, "rmtree", lambda path, **kw: (path / ".separation").unlink(missing_ok=True))
        separator._reap_stages(tmp_path)
    separator._reap_stages(tmp_path)
    assert not stage.exists()


def test_known_progress_keeps_the_watchdog_quiet(monkeypatch):
    import queue

    events = queue.Queue()
    clock = [0]
    monkeypatch.setattr(vs, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    for pct in (10, 20, 30):
        events.put({"progress": pct / 100})
    events.put({"level_db": -2})
    logs = []

    def advancing():
        clock[0] += 31
        return False

    assert vs._follow(events, threading.current_thread(), logs.append, advancing) == -2
    assert len(logs) == 3 and all(line.endswith("%)") for line in logs)


def test_relative_symlink_parent_keeps_the_input(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("POSIX symlink and dot-dot semantics")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "other/sub").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "other/sub")
    _wav(tmp_path / "speech.wav", level=0)
    wanted = _wav(tmp_path / "other/speech.wav")
    _worker(monkeypatch, "r=json.loads(sys.stdin.readline())\n"
                         "open(r['target'],'wb').write(open(r['source'],'rb').read())\n"
                         "print(json.dumps({'level_db': -1}))")
    vs.split("link/../speech.wav", tmp_path / "result.wav")
    assert (tmp_path / "result.wav").read_bytes() == wanted.read_bytes()


def test_declared_tail_missing_is_not_cached(tmp_path, engine):
    source = _wav(tmp_path / "short.wav", seconds=10)
    with source.open("r+b") as stream:
        stream.truncate(44100 * 2)
    with pytest.raises(RuntimeError, match="ends"):
        vs._separate(str(source), str(tmp_path / "v.wav"), "model", lambda f: None)


def test_faint_mix_boundary_is_left_to_the_decoder(tmp_path, engine):
    source = tmp_path / "border.wav"
    tile = np.array([[1010, -808]] * 3 + [[1000, -800]] * 125, dtype="<i2")
    with wave.open(str(source), "wb") as out:
        out.setparams((2, 2, 16000, 0, "NONE", ""))
        out.writeframes(tile.tobytes() * 128)
    with pytest.raises(RuntimeError, match="channels"):
        vs._separate(str(source), str(tmp_path / "v.wav"), "model", lambda f: None)


def test_truncated_container_keeps_original_warning(tmp_path, engine):
    path = tmp_path / "cut.mkv"
    _timed(path)
    with path.open("r+b") as stream:
        stream.truncate(32000)
    with pytest.raises(RuntimeError, match="ends"):
        vs._separate(str(path), str(tmp_path / "v.wav"), "model", lambda f: None)


def test_fast_unknown_pieces_heartbeat_even_if_the_queue_never_empties(monkeypatch):
    import queue

    events = queue.Queue()
    clock = [0]
    monkeypatch.setattr(vs, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    for _ in range(4):
        events.put({"progress": 0})
    events.put({"level_db": -2})
    logs = []

    def advancing():
        clock[0] += 20
        return False

    assert vs._follow(events, threading.current_thread(), logs.append, advancing) == -2
    assert len(logs) == 1 and "Separating voices from music…" in logs[0]


def test_bad_worker_output_never_published(tmp_path, monkeypatch, no_demucs):
    monkeypatch.setattr(vs, "split", lambda src, target, **kwargs: target.write_bytes(bytes(4096)))
    source = str(_wav(tmp_path / "âm thanh.wav"))
    logs = []
    assert separator.separate_vocals(source, log=logs.append) == source
    assert "the new audio file was damaged" in logs[-1] and not list(separator.cache_dir().glob("*.wav"))


# Selective music reduction
def _marked(rows, median=-20):
    return list(vs._coverage(iter(rows), median))


def test_ratio_and_hysteresis():
    def spans(db, active=False):
        return vs._covered(db, -20, -20, -20, -20, 3, active)

    assert not spans(-3.1) and spans(-2.9)
    assert spans(-5.9, True) and not spans(-6.1, True)
    assert not spans(-4) and spans(-4, True)


def test_keep_music_in_a_pause_but_not_silence():
    assert vs._covered(-10, -56, -20, -20, -20, 3, False)
    assert not vs._covered(-10, -54, -20, -20, -20, 3, False)
    assert not vs._covered(0, -80, -80, -80, -20, 3, False)


def test_reject_steady_noise_and_quiet_gaps():
    assert not vs._covered(10, -30, -20, -20, -20, 1.6, False)
    assert not vs._covered(10, -30, -20, -20, -20, 1.1, True)
    assert vs._covered(10, -30, -20, -20, -20, 1.3, True)
    assert not vs._covered(10, -40, -24, -20, -20, 3, False)
    assert vs._covered(10, -40, -24, -20, -20, 3, True)


def test_smoothed_power_uses_two_neighbours_each_side():
    rows = [(0.08, 0.001, 3)] * 5
    rows[2] = (0.01, 0.13, 3)
    assert not _marked(rows)[2]
    rows[0] = rows[4] = rows[2]
    assert _marked(rows)[2]


@pytest.mark.parametrize("bits,expected", [
    ("0110", "0000"), ("01110", "01110"), ("1110111", "1111111"),
    ("11100111", "11100111"), ("111", "111"), ("11", "00"),
])
def test_duration_and_gaps(bits, expected):
    flags = (c == "1" for c in bits)
    assert list(vs._sustained(flags, len(bits) * 16000)) == [c == "1" for c in expected]


def test_short_tail_does_not_round_up():
    assert list(vs._sustained(iter([True] * 3), 47999)) == [False] * 3
    assert list(vs._sustained(iter([False, True, True, True]), 63999)) == [False] * 4
    assert list(vs._sustained(iter([True] * 4), 48001)) == [True] * 4


def test_same_clock_fades_preserve_common_signal():
    a = np.sin(np.arange(16000) * 0.12).astype("f")
    assert np.allclose(vs._blend(a, a, True, True), a)
    out = vs._blend(np.ones(16000), np.zeros(16000), True, True)
    assert out[0] == 0 and out[-1] < 1e-5 and out[4000] == 1
    assert out[2000] == pytest.approx(.5)
    assert np.max(np.abs(np.diff(out))) < 0.0004
    assert vs._blend(np.ones(7), np.zeros(7), True, False)[0] == 0


def test_selective_worker_keeps_exact_samples(tmp_path):
    src, stem, out = [tmp_path / (name + ".wav") for name in ("صدا‌中文", "เสียง", "Việt")]
    n = 12 * 16000 + 23
    t = np.arange(n) / 16000
    v = 0.05 * np.sin(2 * np.pi * 250 * t)
    x = v.copy()
    music = 0.2 * np.sin(2 * np.pi * 440 * t) * (1 + 0.8 * np.sin(2 * np.pi * 4 * t))
    x[64000:128000] += music[64000:128000]
    for path, a in ((src, x), (stem, v)):
        with wave.open(str(path), "wb") as w:
            w.setparams((1, 2, 16000, 0, "NONE", ""))
            w.writeframes((a * 32767).astype("<i2").tobytes())
    assert vs._select(str(src), stem, out) == (64000, n)
    with wave.open(str(out)) as w:
        assert w.getnframes() == n
        y = np.frombuffer(w.readframes(n), "<i2")
    assert np.array_equal(y[:60000], (x[:60000] * 32767).astype("<i2"))
    assert np.array_equal(y[64000:128000], (v[64000:128000] * 32767).astype("<i2"))
    assert vs._select(str(src), src, out) == (0, n)


def test_no_coverage_returns_source_without_cache(tmp_path, monkeypatch, no_demucs):
    source = str(_wav(tmp_path / "plain.wav"))
    _worker(monkeypatch, 'print(json.dumps({"level_db":-1,"cleaned":0,"total":16000}))')
    logs = []
    assert separator.separate_vocals(source, log=logs.append) == source
    assert any("0.0 of 1.0" in line for line in logs)
    assert not any("WARN" in line for line in logs)
    assert not list(separator.cache_dir().rglob("*.wav"))


def test_supersede_full_stem_revision():
    assert separator.RENDER_REVISION != "speech-clock-1"


@pytest.mark.parametrize("gap", [1, 2, 3, 4])
def test_clear_gap_inside_loud_music(gap):
    loud = [(.01, .1, 4)] * 6
    rows = loud + [(.01, .00001, 2)] * gap + loud
    assert list(vs._sustained(iter(_marked(rows)), len(rows) * 16000)) == [True] * 6 + [gap == 1] * gap + [True] * 6


def test_silent_stem_cannot_replace_speech(tmp_path):
    source = _wav(tmp_path / "voice.wav", seconds=5, rate=16000)
    silent = _wav(tmp_path / "silent.wav", seconds=5, rate=16000, level=0)
    with pytest.raises(vs.NoVoiceFound):
        vs._select(str(source), silent, tmp_path / "result.wav")


def test_cancel_while_selecting(tmp_path, monkeypatch):
    source = _wav(tmp_path / "voice.wav", seconds=5, rate=16000)
    monkeypatch.setattr(vs, "_job_cancelled", lambda: lambda: True)
    with pytest.raises(AudioPreparationCancelled):
        vs._select(str(source), source, tmp_path / "result.wav")


def test_stationary_fan_gap_between_music():
    loud = [(.01, .1, 4)] * 6
    rows = loud + [(.01, .001, 1)] * 3 + loud
    assert _marked(rows) == [True] * 6 + [False] * 3 + [True] * 6


def test_demucs_clear_recording_needs_no_second_model(tmp_path, monkeypatch, no_demucs):
    source = str(_wav(tmp_path / "clear.wav", seconds=4, rate=16000))
    monkeypatch.setattr(separator, "is_available", lambda: True)
    monkeypatch.setattr(vs, "split", lambda *a, **kw: pytest.fail("unexpected second model"))

    def run(cmd, **kwargs):
        directory = Path(cmd[cmd.index("-o") + 1])
        (directory / "vocals.wav").write_bytes(Path(source).read_bytes())

    monkeypatch.setattr(separator.subprocess, "run", run)
    logs = []
    assert separator.separate_vocals(source, log=logs.append) == source
    assert any("0.0 of 4.0" in line for line in logs)


def test_short_stem_cannot_cut_the_recording(tmp_path):
    src = _wav(tmp_path / "full.wav", seconds=4.1, rate=16000)
    stem = _wav(tmp_path / "short.wav", seconds=4, rate=16000)
    with pytest.raises(RuntimeError, match="length"):
        vs._select(str(src), stem, tmp_path / "result.wav")
