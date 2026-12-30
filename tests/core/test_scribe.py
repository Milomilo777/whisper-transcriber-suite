"""Offline contract for the optional Scribe engine. Only synthetic credentials."""
import http.client
import json
from io import BytesIO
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
    from core import config
    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)

    source = tmp_path / "صدا‌の音.wav"
    source.write_bytes(b"local")
    encoded = tmp_path / "sample.flac"
    state = SimpleNamespace(status=200, calls=[], data=reply(), seconds=2, stopped=False)

    def encode(path, start, end, *, strip_metadata=False):
        assert (path, start, end) == (str(source), 0, 14401)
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
            self.sock = SimpleNamespace(settimeout=lambda t: setattr(state, "timeout", t))
            assert host == "api.elevenlabs.io" and 0 < timeout <= 600

        def request(self, method, path, body, headers):
            assert not isinstance(body, bytes)
            parts = list(body)
            assert max(map(len, parts)) <= 128 * 1024
            payload = b"".join(parts)
            assert len(payload) == int(headers["Content-Length"])
            state.calls.append((method, path, payload, headers))
            if isinstance(state.status, Exception):
                raise state.status

        def getresponse(self):
            raw = state.data if isinstance(state.data, bytes) else json.dumps(state.data).encode()
            return SimpleNamespace(status=state.status, read=BytesIO(raw).read, length=len(raw))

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
    assert [r["text"] for r in rows] == [text, " خانه"]
    assert info.language == "fa" and info.probability == .91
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
    api.seconds = {"length": 14400.001, "short": .09}.get(fault, 2)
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
                                   "nan", "bool", "huge", "nul"])
def test_bad_response(api, issue):
    data = api.data
    word = data["words"][-1]
    if issue == "empty":
        api.data = b""
    elif issue == "malformed":
        api.data = b"{"
    elif issue == "huge":
        api.data = b"x" * (api.module.MAX_REPLY + 1)
    elif issue == "partial":
        data["text"] += " المزيد"
    elif issue == "missing":
        del word["end"]
    elif issue == "nul":
        data["text"] += "\x00"
    else:
        word.update({"order": {"start": -.1}, "bounds": {"end": 3},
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
    with pytest.raises(RuntimeError, match="4 hours"):
        api.run(consent=True, duration=14401)
    assert len(api.calls) == 1


@pytest.mark.parametrize("answer", ["yes", "no", "changed", "offline", "range", "track", "length"])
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
    from app.app import App
    from app.widgets.tabs import queue_status_cell
    commands, prompts, callbacks, ticks = [], [], [], []
    app.after_idle = callbacks.append
    app.transcription_service = svc
    app._loop_errors = {}
    app._log_loop_error = lambda name, error: pytest.fail(f"{name}: {type(error).__name__}")
    app.download_service = SimpleNamespace(process_queue=lambda: ticks.append("download"))
    app.refresh = lambda: ticks.append("refresh")
    monkeypatch.setattr(svc, "_retire_stale_idle_workers", lambda: None)
    monkeypatch.setattr(svc, "_hold_moved_app", lambda: False)
    monkeypatch.setattr(svc, "idle_workers", lambda: [worker])
    monkeypatch.setattr(svc, "active_workers", lambda: [worker])
    monkeypatch.setattr(svc, "_dispatch_command_async", lambda w, t, cmd: commands.append(cmd))

    def ask(title, message, **kw):
        assert kw["default"] == "no" and str(api.source) in message
        assert "00:00:15" in message
        prompts.append(title)
        assert queue_status_cell(task) == "Waiting for your answer"
        ticks.clear()
        App._loop_once(app)
        assert ticks == ["refresh", "download"] and not callbacks
        if answer == "changed":
            task.file_path = "another.wav"
        if answer == "range":
            task.clip_end = None
        if answer == "length":
            task.media_seconds = 400
        if answer == "track":
            task.audio_track = 1
        return answer != "no"

    monkeypatch.setattr(messagebox, "askyesno", ask)
    api.module.offline.set_offline(answer == "offline")
    App._loop_once(app)
    assert not prompts and ticks[:2] == ["refresh", "download"]
    callbacks.pop()()
    assert not callbacks
    assert len(prompts) == (answer != "offline")
    if answer == "yes":
        assert len(commands) == 1 and commands[0]["scribe_consent"] is True
        assert commands[0]["scribe_seconds"] == 15
        assert "synthetic-only" not in str(commands)
        assert "scribe_consent" not in service.transcribe_command(task)
    else:
        assert not commands


@pytest.mark.parametrize("case", ["swap", "late_stop", "finish", "disk_full", "glyphs"])
def test_worker_result(api, monkeypatch, case):
    from core import transcriber as tr
    from core.task import TranscriptionTask
    task = TranscriptionTask(str(api.source))
    task.scribe_consent = True
    task.scribe_seconds = 2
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

    if case == "glyphs":
        written = tr._WrittenOutputs()
        written.append("only.pdf")
        written.missing_glyphs = True
        monkeypatch.setattr(tr, "_write_task_outputs", lambda *args, **kwargs: written)
        transcribe()
    elif case == "disk_full":
        def fail(*args, **kwargs):
            raise OSError("full")
        monkeypatch.setattr(tr, "_write_task_outputs", fail)
        with pytest.raises(OSError, match="full"):
            transcribe()
    elif case == "swap":
        with pytest.raises(RuntimeError, match="changed|replaced"):
            transcribe()
        assert not api.calls
    else:
        transcribe()
        assert len(api.calls) == 1
        assert any("می‌روم" in path.read_text("utf-8-sig") for path in api.source.parent.glob("*.srt"))
    assert task.scribe_consent is False
    assert len(list(api.source.parent.glob("scribe-*.json"))) == int(case in ("disk_full", "late_stop", "glyphs"))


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
    api.data["words"][-1]["end"] = 3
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

def test_real_zero_words(api):
    from pathlib import Path
    raw = (Path(__file__).parents[1] / "fixtures/scribe/zh.json").read_bytes()
    rows, info = api.module.parse(raw, 100.38)
    words = [w for r in rows for w in r["words"]]
    assert info.language == "zh" and len(words) == 18
    assert "".join(w["word"] for w in words) == json.loads(raw)["text"]
    assert all(w["end"] - w["start"] >= .009 for w in words)
    assert all(a["end"] <= b["start"] for a, b in zip(words, words[1:]))
    assert words[-1]["end"] == 54.24


def test_languages(api):
    for code, target in zip("fas ara heb zho deu fra ces ell yue xyz en".split(),
                            "fa ar he zh de fr cs el yue xyz en".split(), strict=True):
        api.data["language_code"] = code
        assert api.module.parse(json.dumps(api.data).encode(), 2)[1].language == target


def test_four_hours(api):
    api.seconds = 14400
    api.data["words"] = [dict(text="机", start=i / 10, end=(i+1) / 10, type="word")
                         for i in range(144000)]
    api.data["text"] = "机" * 144000
    rows, _ = api.run(consent=True, duration=14400)
    assert "".join(row["text"] for row in rows) == api.data["text"]
    assert rows[-1]["end"] == 14400 and api.timeout >= 1800
    assert len(api.calls) == 1 and not api.encoded.exists()


def test_saved_before_parse(api, tmp_path, monkeypatch):
    from core import config
    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)
    def crash(raw, seconds):
        saved, = tmp_path.glob("scribe-*.json")
        assert saved.read_bytes() == raw
        raise AssertionError("parser crash")
    monkeypatch.setattr(api.module, "parse", crash)
    with pytest.raises(AssertionError, match="parser crash"):
        api.run(consent=True)
    assert len(list(tmp_path.glob("scribe-*.json"))) == len(api.calls) == 1


@pytest.mark.parametrize("script", ["می‌روم", "中文", "ภาษาไทย", "tiếng", "عَرَبِي١"])
def test_metadata(api, script):
    data = reply(script)
    data.pop("language_code")
    data["language_probability"] = 2
    data["words"][1].update(start=9, end=None)
    data["words"][2].update(logprob=float("nan"), speaker_id="bad\nlabel", end=2.001)
    rows, info = api.module.parse(json.dumps(data).encode(), 2)
    assert "".join(r["text"] for r in rows) == data["text"]
    assert rows[-1]["speaker"] is None and rows[-1]["end"] == 2
    assert info.language == "" and info.probability == 0
    assert rows[-1]["words"][0]["probability"] == 1


@pytest.mark.parametrize("script", ["می‌روم", "。", "机", "ภาษาไทย", "tiếng", "عَرَبِي١"])
def test_touching(api, script):
    data = reply(script, script)
    for token in data["words"]:
        token.update(start=2, end=2)
    rows, _ = api.module.parse(json.dumps(data).encode(), 2)
    assert 0 <= rows[0]["start"] < rows[0]["end"] <= rows[1]["start"] < rows[1]["end"] == 2
    assert "".join(r["text"] for r in rows) == data["text"]
    data["words"][-1].update(start=1)
    with pytest.raises(RuntimeError):
        api.module.parse(json.dumps(data).encode(), 2)


def test_token_limit(api, monkeypatch):
    raw = json.dumps(api.data).encode()
    monkeypatch.setattr(api.module, "MAX_TOKENS", 3)
    api.module.parse(raw, 2)
    monkeypatch.setattr(api.module, "MAX_TOKENS", 2)
    with pytest.raises(RuntimeError):
        api.module.parse(raw, 2)


def test_duration_prompt(api, monkeypatch):
    from tkinter import messagebox
    from app.services.transcription_service import TranscriptionService
    svc = TranscriptionService(SimpleNamespace(app_config={}))
    messages = []
    monkeypatch.setattr(messagebox, "askyesno", lambda title, msg, **kw: messages.append(msg))
    for end, duration in [(None, 14400), (70, 40), (None, None)]:
        svc._confirm_scribe(str(api.source), None, 10, end, duration)
    assert "03:59:50" in messages[0] and "00:00:30" in messages[1] and "unknown" in messages[2]


def test_consent_ceiling(api):
    api.seconds = 60.001
    with pytest.raises(RuntimeError, match="approved"):
        api.run(consent=True, approved_seconds=60)
    assert not api.calls and not api.encoded.exists()
    api.seconds = 60
    api.run(consent=True, approved_seconds=60)
    assert len(api.calls) == 1


@pytest.mark.parametrize("change", ["offline", "stop"])
def test_mid_upload(api, monkeypatch, change):
    s = api.module
    def upload(self, method, path, body, headers):
        next(body)
        next(body)
        if change == "offline":
            s.offline.set_offline(True)
        else:
            api.stopped = True
        next(body)
        pytest.fail("Continued upload")
    monkeypatch.setattr(s.http.client.HTTPSConnection, "request", upload)
    monkeypatch.setattr(s, "_BLOCK", 12)
    with pytest.raises((RuntimeError, s.offline.OfflineModeError)):
        api.run(consent=True)
    assert not api.encoded.exists()


def test_raw_replaced(api, tmp_path):
    cleanup = []
    api.run(consent=True, on_saved=cleanup.append)
    saved, = tmp_path.glob("scribe-*.json")
    saved.write_bytes(b"replacement")
    cleanup[0]()
    assert saved.read_bytes() == b"replacement"


def test_truncated_download(api, monkeypatch, tmp_path):
    raw = json.dumps(api.data).encode()
    response = SimpleNamespace(status=200, read=BytesIO(raw).read, length=len(raw)+1)
    monkeypatch.setattr(api.module.http.client.HTTPSConnection, "getresponse", lambda self: response)
    with pytest.raises(RuntimeError, match="connection"):
        api.run(consent=True)
    saved, = tmp_path.glob("scribe-*.json")
    assert saved.read_bytes() == raw and len(api.calls) == 1


def test_cancel_budget(api):
    from app.services.transcription_service import TranscriptionService
    svc = TranscriptionService(SimpleNamespace(app_config={}))
    worker = dict(spawn_backend="scribe", scribe_seconds=14400)
    assert svc._cancel_limit(worker) > 3600
    worker["scribe_seconds"] = 44
    assert svc._cancel_limit(worker) == 900


def test_replaced_during_parse(api, tmp_path, monkeypatch):
    original = api.module.parse
    cleanup = []
    def replace(raw, seconds):
        saved, = tmp_path.glob("scribe-*.json")
        saved.write_bytes(b"replacement")
        return original(raw, seconds)
    monkeypatch.setattr(api.module, "parse", replace)
    api.run(consent=True, on_saved=cleanup.append)
    cleanup[0]()
    assert next(tmp_path.glob("scribe-*.json")).read_bytes() == b"replacement"


def test_reported_duration(api):
    api.data["audio_duration_secs"] = "2"
    raw = json.dumps(api.data).encode()
    api.module.parse(raw, 2)
    with pytest.raises(RuntimeError):
        api.module.parse(raw, 60)


def test_bom_recovery(api, tmp_path):
    api.data["words"][1]["text"] = " "
    api.data["words"][-1]["start"] = -1
    api.data = b"\xef\xbb\xbf" + json.dumps(api.data).encode()
    with pytest.raises(RuntimeError, match="recovered"):
        api.run(consent=True)


def test_empty_replaced(api, monkeypatch, tmp_path):
    import tempfile
    create = tempfile.NamedTemporaryFile
    def swap(*args, **kwargs):
        out = create(*args, **kwargs)
        close = out.close
        def replace():
            close()
            (tmp_path / out.name).write_bytes(b"replacement")
        out.close = replace
        return out
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", swap)
    api.status = 401
    with pytest.raises(RuntimeError, match="key"):
        api.run(consent=True)
    assert next(tmp_path.glob("scribe-*.json")).read_bytes() == b"replacement"


def test_audio_limit(api, monkeypatch):
    monkeypatch.setattr(api.module, "MAX_AUDIO", 25)
    with pytest.raises(RuntimeError, match="4 hours"):
        api.run(consent=True)
    assert not api.calls
    monkeypatch.setattr(api.module, "MAX_AUDIO", 26)
    api.run(consent=True)


@pytest.mark.parametrize("fault", ["different", "reversed", "no_room", "negative"])
def test_untrusted(api, fault):
    data = reply("机", "。")
    if fault == "different":
        data["text"] = "的 。"
    elif fault == "reversed":
        data["words"][-1]["end"] = .1
    elif fault == "negative":
        data["words"][0]["start"] = -1
    else:
        data["words"] = [dict(text="机", start=0, end=0)] * 101
        data["text"] = "机" * 101
    with pytest.raises(RuntimeError):
        api.module.parse(json.dumps(data).encode(), .1 if fault == "no_room" else 2)


def test_sample_limit(api):
    api.seconds = 14400 + 1 / 16000
    with pytest.raises(RuntimeError, match="4 hours"):
        with api.module.prepare(str(api.source), 0, None):
            pytest.fail("Accepted an extra sample")
    assert not api.encoded.exists()
    api.seconds = 14400
    with api.module.prepare(str(api.source), 0, None) as (stream, seconds):
        assert seconds == 14400 and stream.tell() == 0


def test_documented_duration_limit(api):
    from pathlib import Path

    config = (Path(__file__).parents[2] / "docs/CONFIG.md").read_text(encoding="utf-8")
    row, = (line for line in config.splitlines() if line.startswith("| ElevenLabs Scribe |"))
    assert f"0.1 seconds to {api.module.MAX_SECONDS // 3600} hours" in row

def test_probe_padding_is_shown_and_bounded(api, monkeypatch):
    from tkinter import messagebox
    from app.services.transcription_service import TranscriptionService

    prompts = []
    monkeypatch.setattr(messagebox, "askyesno", lambda _, msg, **kw: prompts.append(msg) or True)
    svc = TranscriptionService(SimpleNamespace(app_config={}))
    cap = svc._confirm_scribe(str(api.source), None, None, None, 60)
    assert cap == 61 and "00:01:01" in prompts[0]
    api.seconds = 60.024
    api.run(consent=True, approved_seconds=cap)
    assert len(api.calls) == 1
    assert svc._confirm_scribe(str(api.source), None, None, None, 14400) == 14400


@pytest.mark.parametrize("answer", ["yes", "no", "stale", "cancel"])
def test_measured_consent(api, monkeypatch, answer):
    from queue import Queue
    from tkinter import messagebox
    from app.services import transcription_service as service
    from app.widgets.tabs import queue_status_cell
    from core import worker
    from core.task import TranscriptionTask

    ui = TranscriptionTask(str(api.source))
    ui.status = "running"
    task = TranscriptionTask(ui.file_path)
    task.run_id, task.task_id = ui.run_id, service.task_correlation_id(ui)
    slot = dict(task=ui, spawn_backend="scribe", id=1, token="test", process=None)
    callbacks, prompts = [], []
    app = SimpleNamespace(app_config={"transcribe_backend": "scribe"}, queue=[ui], workers=[slot],
                          worker_events=Queue(), after_idle=callbacks.append)
    svc = service.TranscriptionService(app)
    monkeypatch.setattr(worker, "_current_task", task)
    monkeypatch.setattr(svc, "_send_command_async", lambda w, cmd: worker._scribe_reply(cmd))
    monkeypatch.setattr(svc, "idle_workers", lambda: [])

    def ask(title, message, **kw):
        prompts.append(message)
        assert "00:01:01" in message and kw["default"] == "no"
        assert queue_status_cell(ui) == "Waiting for your answer"
        if answer == "cancel":
            ui.cancelled = task.cancelled = True
        return answer != "no"

    def emit(event, **fields):
        assert not api.calls
        if answer == "stale":
            fields["run_id"] = "previous"
        app.worker_events.put(dict(event=event, _token="test", **fields))
        svc._poll_once()
        svc.dispatch_waiting()
        if answer == "stale":
            assert not callbacks
            task.cancelled = True
        else:
            callbacks.pop()()

    monkeypatch.setattr(messagebox, "askyesno", ask)
    monkeypatch.setattr(worker, "emit", emit)
    api.seconds = 60.024

    def send():
        api.run(consent=True, approved_seconds=24, reconfirm=lambda n: worker._ask_scribe(task, n))

    if answer == "yes":
        send()
    else:
        with pytest.raises(RuntimeError):
            send()
    assert len(prompts) == (answer != "stale")
    assert len(api.calls) == (answer == "yes")
    assert not api.encoded.exists()


def test_length_question_survives_native_output(api, monkeypatch, capsys):
    from core import worker

    monkeypatch.setattr(worker, "_stdout_is_process_fd1", lambda: True)
    print("decoder output", end="")
    worker.emit("scribe_length", seconds=61)
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["seconds"] == 61


def test_lost_answer_retires_only_waiting_worker(api, monkeypatch):
    from app.services.transcription_service import TranscriptionService
    from core.task import TranscriptionTask

    task = TranscriptionTask(str(api.source))
    task.status = "running"
    slot = dict(task=task, process=object(), ready=True)
    retired = []
    svc = TranscriptionService(SimpleNamespace(workers=[slot], log=lambda line: None))
    monkeypatch.setattr(svc, "retire_worker", retired.append)
    monkeypatch.setattr(svc, "_ordered_stdin_write", lambda *a: (_ for _ in ()).throw(BrokenPipeError()))
    monkeypatch.setattr("threading.Thread.start", lambda thread: thread.run())
    svc._send_command_async(slot, dict(action="scribe_answer", seconds=61))
    svc._expire_blocked_cancels(float("inf"))
    assert retired == [slot] and task.cancelled and not api.calls
