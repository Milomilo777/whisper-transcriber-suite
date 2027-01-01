"""Synthetic, local-only tests for the private speech queue."""
from __future__ import annotations

import io
import threading
import wave
from types import SimpleNamespace

import pytest


class _Model(SimpleNamespace):
    """Like a WhisperModel, this can be observed by weak reference."""


def audio(frames=16000, rate=16000):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", ""))
        wav.writeframes(b"\x00\x40" * frames)
    return stream


@pytest.fixture
def engine(monkeypatch, tmp_path):
    def deny(*args, **kwargs):
        pytest.fail("Unexpected external access")

    for target in ("socket.socket.connect", "socket.create_connection", "urllib.request.urlopen",
                   "subprocess.Popen", "secrets.token_urlsafe", "secrets.token_hex"):
        monkeypatch.setattr(target, deny)
    from core import offline, server, transcriber
    from core.server import lan_decoder as decoder

    calls = []
    word = SimpleNamespace(start=0.0, end=1.0, word="\u4f60", probability=0.9)
    segment = SimpleNamespace(start=0.0, end=1.0, text=word.word, words=[word])

    def transcribe(samples, **kwargs):
        assert samples.dtype.name == "float32" and samples[0] == 0.5
        calls.append(kwargs)
        return iter([segment]), SimpleNamespace(language="zh")

    model = _Model(
        model=SimpleNamespace(device="cpu", compute_type="int8"),
        hf_tokenizer=SimpleNamespace(token_to_id=lambda value: 1),
        supported_languages=["zh", "en"], transcribe=transcribe,
    )
    cfg = dict(transcribe_backend="faster_whisper", whisper_model="tiny",
               model_path="models/faster-whisper-tiny",
               model=dict(name="faster-whisper-tiny", hf_repo="Systran/faster-whisper-tiny"))
    for key, value in dict(config=cfg, MODEL=model, MODEL_READY=True, _ALT_BACKEND=None).items():
        monkeypatch.setattr(transcriber, key, value)
    monkeypatch.setattr(offline, "is_offline", lambda: False)
    manager = server.JobManager(server._real_transcribe, jobs_root=str(tmp_path / "jobs"),
                                webhook_url="https://example.invalid", webhook_sender=pytest.fail)
    opts = dict(model="tiny", language="", translate=False, words=True)
    return SimpleNamespace(**locals())


def test_private_decode_uses_only_loaded_model(engine, monkeypatch):
    e = engine
    monkeypatch.setattr(e.decoder, "_CHUNK_SECONDS", 1)
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped:
        assert e.manager.prepare_stop() == e.manager.queue_counts()["running"] == 1
        result = e.decoder.decode(e.manager, audio(32000), e.opts, rev, stopped)
    assert result["model"] == "tiny" and result["language"] == "zh"
    assert result["duration"] == 2.0
    assert result["segments"][1] == dict(start=1, end=2, text=e.word.word, words=[
        dict(start=1, end=2, word=e.word.word, probability=0.9)])
    assert e.calls == [dict(task="transcribe", language=code, temperature=0.0, word_timestamps=True)
                       for code in (None, "zh")]
    assert e.manager.list() == [] and not (e.tmp_path / "jobs").exists()
    assert not e.manager.lan_active() and e.manager.prepare_stop() == 0
    with pytest.raises(RuntimeError):
        e.decoder.capabilities(e.manager, e.opts)


@pytest.mark.parametrize("change", ["model", "backend", "path", "compute", "language", "words"])
def test_settings_race_refused_before_decode(engine, change):
    e = engine
    rev = e.decoder.capabilities(e.manager, e.opts)
    if change == "model":
        import copy
        e.transcriber.MODEL = copy.copy(e.model)
        e.transcriber.MODEL.model = copy.copy(e.model.model)
    elif change == "backend":
        e.cfg["transcribe_backend"] = "other"
    elif change == "path":
        e.cfg["model_path"] = "elsewhere/faster-whisper-tiny"
    elif change == "compute":
        e.model.model.compute_type = "float32"
    else:
        e.opts[change] = "zh" if change == "language" else False
    with e.manager.lan_job() as stopped, pytest.raises(ValueError):
        e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)
    assert not e.calls


@pytest.mark.parametrize("patch", [dict(words=1), dict(model="small"), dict(language="xx"),
                                   dict(task="ignore"), dict(translate="no")])
def test_invalid_request(engine, patch):
    with pytest.raises(ValueError):
        engine.decoder.capabilities(engine.manager, engine.opts | patch)


@pytest.mark.parametrize("stop", ["offline", "cancel", "shutdown"])
def test_interrupted_work(engine, stop, monkeypatch):
    e = engine
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped:
        if stop == "offline":
            monkeypatch.setattr(e.offline, "is_offline", lambda: True)
        elif stop == "cancel":
            assert e.manager.cancel_lan()
        else:
            e.manager.stop()
        assert stopped()
        with pytest.raises(RuntimeError):
            e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)
    assert not e.calls and not e.manager.cancel_lan()


def test_busy(engine):
    e = engine
    with e.server._ENGINE_LOCK, pytest.raises(RuntimeError):
        e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job():
        errors = []

        def compete():
            try:
                e.decoder.capabilities(e.manager, e.opts)
            except RuntimeError:
                errors.append("busy")

        t = threading.Thread(target=compete)
        t.start()
        t.join(3)
        assert errors == ["busy"]


@pytest.mark.parametrize("stream", [io.BytesIO(b"not audio"), audio(rate=8000),
                                    io.BytesIO(audio().getvalue()[:-1]), audio(0)])
def test_bad_audio(engine, stream):
    e = engine
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped, pytest.raises(ValueError):
        e.decoder.decode(e.manager, stream, e.opts, rev, stopped)
    assert not e.calls


def test_hub_model_translation(engine):
    e = engine
    e.cfg["model_path"] = "models/models--Systran--faster-whisper-tiny"
    e.opts.update(translate=True, words=False, language="zh")
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped:
        result = e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)
    assert e.calls == [dict(task="translate", language="zh", temperature=0.0, word_timestamps=False)]
    assert "words" not in result["segments"][0]


def test_regular_queue_shares_slot(engine):
    from core.server.jobs import Job
    e = engine
    with e.manager.lan_job():
        e.manager._jobs["test"] = Job("test", "upload", ["txt"])
        e.manager._queue.append("test")
        assert e.manager._next_queued() is None
    assert e.manager._next_queued() == "test"
    with pytest.raises(RuntimeError):
        e.decoder.capabilities(e.manager, e.opts)
    with pytest.raises(RuntimeError), e.manager.lan_job():
        pytest.fail("a queued job has priority")


@pytest.mark.parametrize("limit", ["_MAX_WORDS", "_MAX_SEGMENTS", "_MAX_SECONDS"])
def test_limits(engine, limit, monkeypatch):
    e = engine
    monkeypatch.setattr(e.decoder, limit, 0)
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped, pytest.raises(ValueError):
        e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)
    assert not e.manager.lan_active()


def test_cancel_during_decode(engine):
    e = engine
    rev = e.decoder.capabilities(e.manager, e.opts)

    def cancel():
        e.manager.cancel_lan()
        yield e.segment
        pytest.fail("read beyond cancellation")

    e.model.transcribe = lambda *a, **kw: (cancel(), SimpleNamespace(language="zh"))
    with e.manager.lan_job() as stopped, pytest.raises(RuntimeError):
        e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)
    assert e.decoder.capabilities(e.manager, e.opts) == rev


@pytest.mark.parametrize("fault", ["not_ready", "alternate", "wrong_repo", "custom_path", "missing_token"])
def test_unavailable_engine(engine, fault):
    e = engine
    if fault == "not_ready":
        e.transcriber.MODEL_READY = False
    elif fault == "alternate":
        e.transcriber._ALT_BACKEND = object()
    elif fault == "wrong_repo":
        e.cfg["model"]["hf_repo"] = "other/custom"
    elif fault == "custom_path":
        e.cfg["model_path"] = "models/custom"
    elif fault == "missing_token":
        e.opts["language"] = "zh"
        e.model.hf_tokenizer.token_to_id = lambda value: None
    with pytest.raises(ValueError):
        e.decoder.capabilities(e.manager, e.opts)
    assert not e.calls


@pytest.mark.parametrize("slug,language,translate", [
    ("tiny.en", "zh", False), ("tiny.en", "", True), ("large-v3-turbo", "zh", True),
])
def test_catalog_restrictions(engine, slug, language, translate):
    from core.model_manager import resolve_model_entry

    e = engine
    model = resolve_model_entry(slug)
    e.cfg.update(whisper_model=slug, model=model, model_path="models/" + model["name"])
    e.opts.update(model=slug, language=language, translate=translate)
    with pytest.raises(ValueError):
        e.decoder.capabilities(e.manager, e.opts)
    assert e.decoder.capabilities(e.manager, e.opts | dict(language="en", translate=False))


def test_reserved_upload_required(engine):
    e = engine
    rev = e.decoder.capabilities(e.manager, e.opts)
    with pytest.raises(RuntimeError):
        e.decoder.decode(e.manager, audio(), e.opts, rev, lambda: False)
    assert not e.calls


def test_line_only(engine):
    e = engine
    e.segment.words = []
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped:
        rows = e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)["segments"]
    assert rows == [dict(start=0, end=1, text=e.word.word, words=None)]


@pytest.mark.parametrize("fault", ["missing_clock", "nan", "mismatch", "backwards"])
def test_incomplete_result(engine, fault):
    e = engine
    if fault == "missing_clock":
        e.word.end = float("inf")
    elif fault == "nan":
        e.word.start = float("nan")
    elif fault == "backwards":
        e.word.start = 1.1
    else:
        e.opts["language"] = "en"
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped:
        if fault == "mismatch":
            with pytest.raises(ValueError):
                e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)
        else:
            rows = e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)["segments"]
            assert rows == [dict(start=0, end=1, text=e.word.word, words=None)]


def test_padding_is_not_next_block(engine):
    e = engine
    e.opts["words"] = False
    e.segment.start, e.segment.end = 1.5, 2.0
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped:
        assert e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)["segments"] == []


def test_word_past_own_line(engine):
    e = engine
    e.word.end = 1.06
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped:
        rows = e.decoder.decode(e.manager, audio(frames=32000), e.opts, rev, stopped)["segments"]
    assert rows == [dict(start=0, end=1, text=e.word.word, words=None)]


def test_english_only_requires_explicit_english(engine):
    from core.model_manager import resolve_model_entry
    e = engine
    model = resolve_model_entry("tiny.en")
    e.cfg.update(whisper_model="tiny.en", model=model, model_path="models/" + model["name"])
    e.opts.update(model="tiny.en")
    with pytest.raises(ValueError):
        e.decoder.capabilities(e.manager, e.opts)
    assert e.decoder.capabilities(e.manager, e.opts | dict(language="en"))


def test_full_result_size_limit(engine):
    e = engine
    e.segment.text = "x" * (16 << 20)
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped, pytest.raises(ValueError):
        e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)


def test_cold_load_requires_matching_local_model(engine, monkeypatch):
    from core import lan_pair
    e = engine
    loaded = []
    monkeypatch.setattr(lan_pair, "selected_model", lambda: "tiny")
    monkeypatch.setattr(e.server, "_ensure_model_loaded", lambda **kw: loaded.append(kw))
    e.decoder.prepare(e.manager, e.opts)
    assert not loaded
    monkeypatch.setattr(e.transcriber, "MODEL_READY", False)
    with pytest.raises(ValueError):
        e.decoder.prepare(e.manager, e.opts | dict(model="small"))
    assert not loaded
    assert not e.decoder.prepare(e.manager, e.opts)
    assert e.server._ENGINE_LOCK.acquire(timeout=2)
    e.server._ENGINE_LOCK.release()
    assert loaded == [dict(allow_download=False, speech_only=True)]
    with e.server._ENGINE_LOCK, pytest.raises(RuntimeError):
        e.decoder.prepare(e.manager, e.opts)


def test_one_cold_loader(engine, monkeypatch):
    from core import lan_pair
    e = engine
    started, finish = threading.Event(), threading.Event()
    loads = []
    def load(**kwargs):
        loads.append(kwargs)
        started.set()
        finish.wait(3)
        e.transcriber.MODEL_READY = True

    monkeypatch.setattr(lan_pair, "selected_model", lambda: "tiny")
    monkeypatch.setattr(e.transcriber, "MODEL_READY", False)
    monkeypatch.setattr(e.server, "_ensure_model_loaded", load)
    try:
        assert e.decoder.prepare(e.manager, e.opts) is False
        assert started.wait(1)
        with pytest.raises(RuntimeError):
            e.decoder.prepare(e.manager, e.opts, False)
        assert e.decoder.prepare(e.manager, e.opts) is False
        assert loads == [dict(allow_download=False, speech_only=True)]
    finally:
        finish.set()
        assert e.server._ENGINE_LOCK.acquire(timeout=4)
        e.server._ENGINE_LOCK.release()
    assert e.decoder.prepare(e.manager, e.opts) is True


def test_failed_load_is_reported_then_recoverable(engine, monkeypatch):
    from core import lan_pair
    e = engine
    monkeypatch.setattr(lan_pair, "selected_model", lambda: "tiny")
    monkeypatch.setattr(e.transcriber, "MODEL_READY", False)
    monkeypatch.setattr(e.server, "_ensure_model_loaded", lambda **kw: None)
    assert not e.decoder.prepare(e.manager, e.opts)
    assert e.server._ENGINE_LOCK.acquire(timeout=3)
    e.server._ENGINE_LOCK.release()
    with pytest.raises(ValueError):
        e.decoder.prepare(e.manager, e.opts)
    e.transcriber.MODEL_READY = True
    assert e.decoder.prepare(e.manager, e.opts)


def test_previous_client_gets_a_revision_on_cold_start(engine, monkeypatch):
    from core import lan_pair
    e = engine
    monkeypatch.setattr(lan_pair, "selected_model", lambda: "tiny")
    monkeypatch.setattr(e.transcriber, "MODEL_READY", False)
    monkeypatch.setattr(e.server, "_ensure_model_loaded",
                        lambda **kw: setattr(e.transcriber, "MODEL_READY", True))
    assert e.decoder.prepare(e.manager, e.opts, False)
    assert e.decoder.capabilities(e.manager, e.opts)


@pytest.mark.parametrize("fault", ["reverse", "nan", "probability", "ok"])
def test_bad_alignment_not_bad_text(engine, fault):
    e = engine
    if fault == "reverse":
        e.word.end = -1.
    elif fault == "nan":
        e.word.start = float("nan")
    elif fault == "probability":
        e.word.probability = float("nan")
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped:
        row, = e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)["segments"]
    assert row["text"] == e.word.word and bool(row["words"]) == (fault == "ok")


def test_final_partial_block_exact_clock(engine):
    from core.backends.lan_speech import validate
    e = engine
    e.segment.end = 9.
    rev = e.decoder.capabilities(e.manager, e.opts)
    frames = 4928038
    with e.manager.lan_job() as stopped:
        reply = e.decoder.decode(e.manager, audio(frames), e.opts, rev, stopped)
    assert reply["segments"][-1]["end"] == frames/16000
    assert len(validate(reply, e.opts, frames/16000)["segments"]) == 2


@pytest.mark.parametrize("label", ["wrong", "hello"])
def test_disagreeing_labels_cannot_replace_text_at_end(engine, label):
    e = engine
    e.segment.end = 1.4
    e.segment.text = "hello world"
    e.word.end, e.word.word = .5, label
    e.segment.words.append(SimpleNamespace(start=1.1, end=1.2, word=" world", probability=.9))
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped:
        row, = e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)["segments"]
    assert row["text"] == ("hello" if label == "hello" else "hello world")
    assert bool(row["words"]) == (label == "hello")


@pytest.mark.parametrize("ratio, again", [(2.4, False), (2.5, True)])
def test_only_a_looping_block_is_read_again(engine, monkeypatch, ratio, again):
    e = engine
    e.opts["words"] = False
    monkeypatch.setattr(e.decoder, "_CHUNK_SECONDS", 2)
    calls = []

    def line(start, text, ratio=1.0):
        return SimpleNamespace(start=start, end=start + 1, text=text, words=None, compression_ratio=ratio)

    def transcribe(samples, **kw):
        calls.append(kw)
        if "temperature" not in kw:
            return iter([line(0., "one"), line(1., "two")]), SimpleNamespace(language="zh")
        second = [line(0., "one"), line(1., "no " * 9, ratio)] if len(calls) == 2 else [line(0., "same")]
        return iter(second), SimpleNamespace(language="zh")

    e.model.transcribe = transcribe
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped:
        rows = e.decoder.decode(e.manager, audio(6 * 16000), e.opts, rev, stopped)["segments"]
    assert [(r["start"], r["text"]) for r in rows] == [
        (0, "same"), (2, "one"), (3, "two" if again else "no " * 9), (4, "same")]
    first = dict(task="transcribe", language="zh", temperature=0.0, word_timestamps=False)
    retry = {k: v for k, v in first.items() if k != "temperature"}
    assert calls == [first | {"language": None}, first, *([retry] if again else []), first]


def test_cancel_stops_the_second_reading(engine):
    e = engine
    row = SimpleNamespace(start=0., end=1., text="no", words=None, compression_ratio=9.)
    read = []

    def transcribe(samples, **kw):
        def rows():
            for n in range(3):
                if "temperature" not in kw:
                    read.append(n)
                    e.manager.cancel_lan()
                yield row
        return rows(), SimpleNamespace(language="zh")

    e.model.transcribe = transcribe
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped, pytest.raises(RuntimeError):
        e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)
    assert read == [0]


def test_cancel_between_two_tries_of_one_window(engine, monkeypatch):
    """The second reading may try one window six times. Each try asks first."""
    e = engine
    tries = []

    class Library(_Model):
        def transcribe(self, samples, **kw):
            def rows():
                for _ in range(1 if "temperature" in kw else 6):
                    tries.append(self.model.generate("features", beam_size=5))
                yield SimpleNamespace(start=0., end=1., text="no", words=None, compression_ratio=9.)
            return rows(), SimpleNamespace(language="zh")

    def generate(features, *, beam_size):
        if len(tries) == 2:
            e.manager.cancel_lan()
        return features, beam_size

    fields = dict(vars(e.model))
    del fields["transcribe"]
    fields["model"].generate = generate
    monkeypatch.setattr(e.transcriber, "MODEL", Library(**fields))
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped, pytest.raises(RuntimeError):
        e.decoder.decode(e.manager, audio(), e.opts, rev, stopped)
    assert tries == [("features", 5)] * 3
    assert e.transcriber.MODEL.model.generate is generate  # The shared model is untouched.


@pytest.mark.parametrize("edge", [0, 1])
def test_digital_silence_keeps_original_clocks(engine, monkeypatch, edge):
    e = engine
    e.segment.end = e.word.end = 3.0
    monkeypatch.setattr(e.decoder, "_CHUNK_SECONDS", 4)
    stream = audio(8 * 16000)
    stream.seek(44)
    stream.write(bytes(4 * 32000))
    stream.write(edge.to_bytes(2, "little") * 16000)
    stream.seek(44 + 6 * 32000)
    stream.write(bytes(2 * 32000))
    lengths = []

    def transcribe(samples, **kw):
        lengths.append(len(samples))
        return iter([e.segment]), SimpleNamespace(language="zh")

    e.model.transcribe = transcribe
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped:
        result = e.decoder.decode(e.manager, stream, e.opts, rev, stopped)
    assert lengths == [16000 * (1 + edge)]
    row, = result["segments"]
    assert row["start"] == row["words"][0]["start"] == 5 - edge
    assert row["end"] == row["words"][0]["end"] == 6
    assert result["duration"] == 8


@pytest.mark.parametrize("language", ["", "zh"])
def test_silent_recording_cannot_generate_text(engine, language):
    from core.backends.lan_speech import validate
    e = engine
    e.opts["language"] = language
    stream = audio(32000)
    stream.seek(44)
    stream.write(bytes(64000))
    e.model.transcribe = lambda samples, **kw: (iter([e.segment]), SimpleNamespace(language="zh"))
    rev = e.decoder.capabilities(e.manager, e.opts)
    with e.manager.lan_job() as stopped:
        reply = e.decoder.decode(e.manager, stream, e.opts, rev, stopped)
    assert not validate(reply, e.opts, 2.0)["segments"]
