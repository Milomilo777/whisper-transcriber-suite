"""Offline contract for the optional Scribe engine. Only synthetic credentials."""
import http.client
import json
import secrets
import socket
import subprocess
import urllib.request
from email.parser import BytesParser
from email.policy import default
from types import SimpleNamespace

import pytest


@pytest.fixture
def api(monkeypatch, tmp_path):
    def blocked(*args, **kwargs):
        pytest.fail("External access")

    for owner, names in (
        (socket, ("socket", "getaddrinfo", "create_connection")),
        (subprocess, ("Popen", "run")),
        (urllib.request, ("urlopen",)),
        (secrets, ("token_bytes", "token_hex", "token_urlsafe")),
        (http.client.HTTPConnection, ("request",)),
    ):
        for name in names:
            monkeypatch.setattr(owner, name, blocked)
    from core.backends import scribe as s

    source = tmp_path / "صدا‌の音.wav"
    source.write_bytes(b"local")
    encoded = tmp_path / "sample.flac"
    state = SimpleNamespace(status=200, calls=[], data=reply(), seconds=2, stopped=False)

    def encode(path, start, end, *, strip_metadata=False):
        assert (path, start, end) == (str(source), 0, 601)
        encoded.write_bytes(b"fLaC" + bytes(14) +
                            ((16000 << 44) + int(state.seconds * 16000)).to_bytes(8, "big"))
        return str(encoded)

    class Connection:
        def connect(self):
            if state.status == "cancel":
                state.stopped = True
            if state.status == "offline":
                s.offline.set_offline(True)

        def __init__(self, host, timeout):
            assert host == "api.elevenlabs.io" and 0 < timeout <= 600

        def request(self, method, path, body, headers):
            state.calls.append((method, path, body, headers))
            if isinstance(state.status, Exception):
                raise state.status

        def getresponse(self):
            raw = state.data if isinstance(state.data, bytes) else json.dumps(state.data).encode()
            return SimpleNamespace(status=state.status, read=lambda n: raw[:n])

        def close(self):
            pass

    monkeypatch.setattr(s.http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(s.cloud, "_encode_chunk_flac", encode)
    monkeypatch.setattr(s.offline, "_override", False)
    monkeypatch.setattr(s, "load_config", lambda **kw: {"scribe_api_key": "synthetic-only"})
    state.run = lambda **kw: s.ScribeBackend().transcribe_to_segments(
        str(source), cancelled=lambda: state.stopped, **kw)
    state.module, state.source, state.encoded = s, source, encoded
    return state


def reply(first="می‌روم", last="خانه"):
    return dict(language_code="fas", language_probability=.91, text=first + " " + last, words=[
        dict(text=first, start=0, end=.8, type="word", speaker_id="speaker_0"),
        dict(text=" ", start=.8, end=1, type="spacing"),
        dict(text=last, start=1, end=2, type="word", speaker_id="speaker_1"),
    ])


@pytest.mark.parametrize("text", ["می‌روم", "میروم", "عَرَبِي١", "中文", "ภาษาไทย", "tiếng", "hello"])
def test_mapping(api, text):
    api.data = reply(text)
    rows, info = api.run(consent=True, language="fa", want_words=True)
    assert [r["text"] for r in rows] == [text, "خانه"]
    assert info.language == "fas" and info.probability == .91
    assert [r["speaker"] for r in rows] == ["speaker_0", "speaker_1"]
    assert rows[1]["words"][0]["start"] == 1 and rows[1]["end"] == 2
    assert not api.encoded.exists() and api.source.read_bytes() == b"local"
    (method, path, body, headers), = api.calls
    assert (method, path) == ("POST", "/v1/speech-to-text")
    assert headers["xi-api-key"] == "synthetic-only"
    mime = BytesParser(policy=default).parsebytes(
        b"Content-Type: " + headers["Content-Type"].encode() + b"\r\n\r\n" + body)
    parts = list(mime.iter_parts())
    assert len(parts) == 5 and parts[-1].get_filename() == "audio.flac"
    assert {p.get_param("name", header="content-disposition"): p.get_payload(decode=True)
            for p in parts} == dict(model_id=b"scribe_v2", language_code=b"fa", diarize=b"true",
                                   tag_audio_events=b"false", file=b"fLaC" + bytes(14) +
                                   ((16000 << 44) + 32000).to_bytes(8, "big"))


@pytest.mark.parametrize("fault", ["consent", "store", "offline", "cancel", "length", "short", "key"])
def test_refusal(api, monkeypatch, fault):
    s = api.module
    if fault == "store":
        monkeypatch.setattr(s.distribution, "is_store_build", lambda: True)
    if fault == "offline":
        s.offline.set_offline(True)
    if fault == "key":
        monkeypatch.setattr(s, "load_config", lambda **kw: {})
    api.stopped = fault == "cancel"
    if api.stopped:
        monkeypatch.setattr(s, "load_config", lambda **kw: pytest.fail("Key lookup after Stop"))
    api.seconds = {"length": 600.001, "short": .09}.get(fault, 2)
    with pytest.raises((RuntimeError, s.offline.OfflineModeError)):
        api.run(**({} if fault == "consent" else {"consent": True}))
    assert not api.calls and not api.encoded.exists()


@pytest.mark.parametrize("status,match", [(401, "key"), (429, "limit"), (307, "307"), (500, "500"),
                                          (TimeoutError("synthetic-only"), "timed out"),
                                          (OSError("synthetic-only"), "connection")])
def test_once(api, status, match):
    api.status = status
    with pytest.raises(RuntimeError, match=match) as error:
        api.run(consent=True)
    assert len(api.calls) == 1
    assert "synthetic-only" not in str(error.value) and not error.value.__context__


@pytest.mark.parametrize("issue", ["empty", "malformed", "partial", "missing", "order", "bounds",
                                   "nan", "bool", "speaker", "probability", "language", "huge", "logprob"])
def test_bad_response(api, issue):
    data = api.data
    word = data["words"][-1]
    if issue == "empty":
        api.data = b""
    elif issue == "malformed":
        api.data = b"{"
    elif issue == "huge":
        api.data = b" " * api.module.MAX_REPLY + b"x"
    elif issue == "partial":
        data["text"] += " المزيد"
    elif issue == "missing":
        del word["end"]
    elif issue == "language":
        del data["language_code"]
    elif issue == "probability":
        data["language_probability"] = 2
    elif issue == "speaker":
        word["speaker_id"] = "synthetic-only"
    elif issue == "logprob":
        word["logprob"] = float("nan")
    else:
        word.update({"order": {"start": .1}, "bounds": {"end": 3},
                     "nan": {"end": float("nan")}, "bool": {"start": True}}[issue])
    with pytest.raises(RuntimeError, match="Scribe") as error:
        api.run(consent=True)
    assert "synthetic-only" not in str(error.value) and len(api.calls) == 1


def test_selector(api, monkeypatch):
    from core import task_settings
    from core.backends import availability as engines, get_backend
    cfg = {"scribe_api_key": "synthetic-only"}
    assert engines.normalise_engine("scribe") == "scribe"
    assert engines.default_engine(cfg) != "scribe"
    assert get_backend("unknown").name != "scribe"
    assert "scribe_api_key" not in task_settings.snapshot(cfg)
    assert engines.isolated_engine_status("scribe", cfg).ready
    assert engines.engine_status("scribe", {}, deep=False).blocked
    assert get_backend("scribe").load() and not api.calls
    monkeypatch.setattr(api.module.distribution, "is_store_build", lambda: True)
    assert all(value != "scribe" for _, value in engines.engine_choices(False))
    with pytest.raises(api.module.distribution.StoreFeatureUnavailable):
        get_backend("scribe")


@pytest.mark.parametrize("fault", ["offline", "cancel", "changed", "metadata", "store"])
def test_while_encoding(api, monkeypatch, fault):
    s = api.module
    original = s.cloud._encode_chunk_flac

    def encode(*args, **kwargs):
        path = original(*args)
        if fault == "offline":
            s.offline.set_offline(True)
        if fault == "cancel":
            api.stopped = True
        if fault == "changed":
            api.source.write_bytes(b"replacement")
        if fault == "store":
            monkeypatch.setattr(s.distribution, "is_store_build", lambda: True)
        if fault == "metadata":
            assert kwargs.get("strip_metadata") is True
        return path

    monkeypatch.setattr(s.cloud, "_encode_chunk_flac", encode)
    if fault == "metadata":
        api.run(consent=True)
        assert len(api.calls) == 1
    else:
        with pytest.raises((RuntimeError, s.offline.OfflineModeError)):
            api.run(consent=True)
        assert not api.calls and not api.encoded.exists()


def test_boundary(api):
    api.seconds = 600
    api.data = reply("中文", "測試")
    del api.data["words"][1]
    api.data["text"] = "中文測試"
    api.data["words"][1]["speaker_id"] = "speaker_0"
    rows, _ = api.run(consent=True, duration=600)
    assert rows[0]["text"] == "中文測試"
    assert b"language_code" not in api.calls[0][2]
    with pytest.raises(RuntimeError, match="10 minutes"):
        api.run(consent=True, duration=601)
    assert len(api.calls) == 1


@pytest.mark.parametrize("answer", ["yes", "no", "changed", "offline", "range", "track"])
def test_dispatch(api, monkeypatch, answer):
    from tkinter import messagebox
    from app.services import transcription_service as service
    from core.task import TranscriptionTask
    task = TranscriptionTask(str(api.source))
    task.clip_end, task.audio_track = 15, 2
    task.status = "waiting"
    worker = {"spawn_backend": "scribe", "task": None}
    app = SimpleNamespace(app_config={"transcribe_backend": "scribe", "scribe_api_key": "synthetic-only"},
                          queue=[task], workers=[worker], history=None, log=lambda x: None,
                          refresh=lambda: None, update_overall_progress=lambda: None)
    svc = service.TranscriptionService(app)
    commands, prompts = [], []
    monkeypatch.setattr(svc, "_retire_stale_idle_workers", lambda: None)
    monkeypatch.setattr(svc, "_hold_moved_app", lambda: False)
    monkeypatch.setattr(svc, "idle_workers", lambda: [worker])
    monkeypatch.setattr(svc, "active_workers", lambda: [worker])
    monkeypatch.setattr(svc, "_dispatch_command_async", lambda w, t, cmd: commands.append(cmd))

    def ask(title, message, **kw):
        assert kw["default"] == "no" and str(api.source) in message
        prompts.append(title)
        svc.dispatch_waiting()
        if answer == "changed":
            task.file_path = "another.wav"
        if answer == "range":
            task.clip_end = None
        if answer == "track":
            task.audio_track = 1
        return answer != "no"

    monkeypatch.setattr(messagebox, "askyesno", ask)
    api.module.offline.set_offline(answer == "offline")
    svc.dispatch_waiting()
    assert len(prompts) == (answer != "offline")
    if answer == "yes":
        assert len(commands) == 1 and commands[0]["scribe_consent"] is True
        assert "synthetic-only" not in str(commands)
        assert "scribe_consent" not in service.transcribe_command(task)
    else:
        assert not commands


@pytest.mark.parametrize("case", ["swap", "late_stop", "finish"])
def test_worker_result(api, monkeypatch, case):
    from core import transcriber as tr
    from core.task import TranscriptionTask
    task = TranscriptionTask(str(api.source))
    task.scribe_consent = True
    monkeypatch.setattr(tr, "config", {"transcribe_backend": "scribe", "output_formats": ["srt"]})
    monkeypatch.setattr(tr, "_prepare_transcription_audio", lambda *args: 2.)
    original = api.module.request

    def load(**kwargs):
        if case == "swap":
            api.source.write_bytes(b"replaced")
        return {"scribe_api_key": "synthetic-only"}

    def send(*args, **kwargs):
        raw = original(*args, **kwargs)
        if case == "late_stop":
            task.cancelled = True
        return raw

    monkeypatch.setattr(api.module, "load_config", load)
    monkeypatch.setattr(api.module, "request", send)

    def transcribe():
        tr._transcribe_via_alt_backend("scribe", task, None, None, None, backend=api.module.ScribeBackend())

    if case == "swap":
        with pytest.raises(RuntimeError, match="changed|replaced"):
            transcribe()
        assert not api.calls
    else:
        transcribe()
        assert len(api.calls) == 1
        assert any("می‌روم" in path.read_text("utf-8-sig") for path in api.source.parent.glob("*.srt"))
    assert task.scribe_consent is False


@pytest.mark.parametrize("gate", ["cancel", "offline"])
def test_connect(api, gate):
    api.status = gate
    with pytest.raises((RuntimeError, api.module.offline.OfflineModeError)):
        api.run(consent=True)
    assert not api.calls


def test_history(api):
    from app.services.transcription_service import TranscriptionService
    app = SimpleNamespace(app_config={"transcribe_backend": "scribe", "whisper_model": "small"})
    assert TranscriptionService(app)._engine_snapshot()["model_name"] == "scribe_v2"


def test_recovery(api, tmp_path, monkeypatch):
    from core import config
    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)
    api.data["words"][-1]["end"] = 2.001
    with pytest.raises(RuntimeError) as caught:
        api.run(consent=True)
    saved, = tmp_path.glob("scribe-*.txt")
    assert saved.read_text("utf8") == api.data["text"] and str(saved) in str(caught.value)


def test_postprocess_origin(api, monkeypatch):
    from core import transcriber as tr
    from core.task import TranscriptionTask
    monkeypatch.setattr(tr, "config", {"transcribe_backend": "faster_whisper", "diarization_enabled": True})
    task = TranscriptionTask(str(api.source))
    rows, _ = api.run(consent=True)
    assert tr._run_post_pipeline(task, rows, "fas", None, native_speakers=True) == 2


def test_nullable_metadata(api):
    for word in api.data["words"]:
        word["speaker_id"] = None
        if word["type"] == "spacing":
            word["start"] = word["end"] = None
    rows, _ = api.run(consent=True)
    assert rows[0]["text"] == api.data["text"] and not rows[0].get("speaker")


def test_short_response(api):
    api.data["audio_duration_secs"] = 2
    api.run(consent=True)
    api.seconds = 60
    with pytest.raises(RuntimeError, match="Scribe"):
        api.run(consent=True)


def test_invalid_language(api):
    with pytest.raises(RuntimeError, match="language"):
        api.run(consent=True, language="fa\r\n")
    assert not api.calls


def test_reply_bound(api):
    api.data = json.dumps(api.data).encode().ljust(api.module.MAX_REPLY + 1)
    with pytest.raises(RuntimeError, match="Scribe"):
        api.run(consent=True)
    assert len(api.calls) == 1


def test_saved_selection(api, tmp_path, monkeypatch):
    from app.dialogs import advanced
    from core import config
    from tests.core.test_advanced_simplified import _base_cfg, _fake_app, _fake_dialog, _V
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    monkeypatch.setattr(advanced, "save_config", config.save_config)
    dialog = _fake_dialog(_fake_app(_base_cfg()), _backend_display=_V("ElevenLabs Scribe"),
                          _scribe_key=_V("  synthetic-only  "))
    advanced.AdvancedDialog._save_and_close(dialog)
    stored = config.load_config(fetch_online=False)
    assert stored["transcribe_backend"] == "scribe"
    assert stored["scribe_api_key"] == "synthetic-only"
    assert "scribe_api_key" not in config.ONLINE_ALLOWED_KEYS
    assert not api.calls
