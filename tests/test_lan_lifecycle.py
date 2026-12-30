"""Windowless, isolated checks for speech listener and engine lifetimes."""
from contextlib import contextmanager
import errno
import threading
import time
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest


class Model(NS):
    pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("Unexpected external operation")

    for target in ("socket.socket.connect", "socket.socket.bind", "socket.create_connection",
                   "urllib.request.urlopen", "subprocess.Popen", "secrets.token_urlsafe",
                   "secrets.token_hex", "secrets.token_bytes"):
        monkeypatch.setattr(target, deny)
    from core import server, transcriber as tr, lan_pair as pair, phone_link, keep_awake
    from core.server import lan_decoder as decoder, tls
    from app.widgets import tabs

    monkeypatch.setattr(pair, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(pair, "selected_model", lambda: "tiny")
    monkeypatch.setattr(pair.distribution, "is_store_build", lambda: False)
    monkeypatch.setattr(pair.offline, "is_offline", lambda: False)
    monkeypatch.setattr(phone_link, "primary_lan_ip", lambda: "192.168.1.3")
    cfg = dict(transcribe_backend="faster_whisper", whisper_model="tiny",
               model_path="models/faster-whisper-tiny",
               model=dict(name="faster-whisper-tiny", hf_repo="Systran/faster-whisper-tiny"))
    model = Model(model=NS(device="cpu", compute_type="int8"), supported_languages=["en"])
    for k, v in dict(config=cfg, MODEL=None, MODEL_READY=True, _ALT_BACKEND=None).items():
        monkeypatch.setattr(tr, k, v)
    opts = dict(model="tiny", language="", translate=False, words=False)
    manager = server.JobManager(server._real_transcribe, jobs_root=str(tmp_path / "jobs"))
    state = NS(local=False, web=False, awake=False)
    manager.lan_access = NS(busy=lambda: state.local, web_running=lambda: state.web)

    @contextmanager
    def awake():
        state.awake = True
        try:
            yield
        finally:
            state.awake = False

    monkeypatch.setattr(keep_awake, "keep_awake", awake)
    loaded, freed = threading.Event(), threading.Event()

    def load(**kw):
        assert kw == dict(allow_download=False, speech_only=True)
        assert state.awake
        tr.MODEL = model
        loaded.set()

    def release():
        tr.MODEL = None
        freed.set()

    monkeypatch.setattr(server, "_ensure_model_loaded", load)
    monkeypatch.setattr(tr, "release_default_model", release)
    monkeypatch.setattr(decoder, "_IDLE_CHECK", .02, raising=False)
    try:
        yield NS(**locals())
    finally:
        manager._stop.set()
        if loaded.is_set() and tr.MODEL is model and not state.web:
            freed.wait(.3)


def test_language_job_eviction_reloads_in_background(env):
    e = env
    assert not e.decoder.prepare(e.manager, e.opts)
    assert e.loaded.wait(2)
    assert e.server._ENGINE_LOCK.acquire(timeout=2)
    e.server._ENGINE_LOCK.release()
    assert not e.state.awake and e.decoder.prepare(e.manager, e.opts)
    assert e.decoder.capabilities(e.manager, e.opts)


def test_web_start_racing_decode(env, monkeypatch):
    e = env
    owner = Mock()
    lock = Mock()
    def acquire(**kw):
        if kw.get("blocking") is False:
            monkeypatch.setattr(e.server, "_LAN_OWNER", owner)
            return False
        return owner.cancel_lan.called and 0 < kw["timeout"] <= 3
    lock.acquire.side_effect = acquire
    monkeypatch.setattr(e.server, "_ENGINE_LOCK", lock)
    monkeypatch.setattr(e.server, "_ensure_model_loaded", Mock(side_effect=RuntimeError("before bind")))
    with pytest.raises(RuntimeError, match="before bind"):
        e.server.ServerHandle().start(auto_port=False)


def test_web_start_interrupts_decode(env, monkeypatch):
    e = env
    e.tr.MODEL = e.model
    started = threading.Event()
    def decode():
        with e.manager.lan_job(), e.decoder._engine(e.manager, e.opts, decoding=True):
            started.set()
            assert e.manager._lan[1].wait(3)
    worker = threading.Thread(target=decode)
    worker.start()
    assert started.wait(2)
    load = Mock(side_effect=RuntimeError("stop before bind"))
    monkeypatch.setattr(e.server, "_ensure_model_loaded", load)
    try:
        with pytest.raises(RuntimeError, match="stop before bind"):
            e.server.ServerHandle(load_model=True).start(auto_port=False)
    finally:
        e.manager.cancel_lan()
        worker.join(4)
    load.assert_called_once()
    assert not worker.is_alive()


def test_web_worker_interrupts_decode_before_waiting(env, monkeypatch):
    e = env
    e.tr.MODEL = e.model
    started = threading.Event()
    monkeypatch.setattr(e.server, "_transcribe_locked", lambda *args: started.set())
    with e.manager.lan_job(), e.decoder._engine(e.manager, e.opts, decoding=True):
        web = threading.Thread(target=e.server._real_transcribe, args=(NS(),), daemon=True)
        web.start()
        assert e.manager._lan[1].wait(1) and not started.is_set()
    web.join(2)
    assert started.is_set()


def test_waiting_web_worker_has_priority_before_decode_or_load(env):
    e = env
    with e.server._WEB_PRIORITY:
        with pytest.raises(RuntimeError):
            e.decoder.prepare(e.manager, e.opts, polling=False)
        assert not e.loaded.is_set()
        e.tr.MODEL = e.model
        with e.manager.lan_job(), pytest.raises(RuntimeError):
            with e.decoder._engine(e.manager, e.opts, decoding=True):
                pytest.fail("decode admitted")
    assert e.server._LAN_OWNER is None


@pytest.mark.parametrize("speech", [True, False])
def test_listener_certificate_and_model_ownership(env, monkeypatch, speech):
    e = env
    access = e.manager.lan_access if speech else None
    e.manager.lan_access = None
    tls = Mock()
    monkeypatch.setattr(e.tls, "build_server_ssl_context", tls)
    monkeypatch.setattr(e.server, "JobManager", lambda *a, **kw: e.manager)
    monkeypatch.setattr(e.manager, "start", Mock(side_effect=RuntimeError("stop before bind")))
    with pytest.raises(RuntimeError, match="stop before bind"):
        e.server.ServerHandle(load_model=False).start(https=True, speech_access=access, auto_port=False)
    tls.assert_called_once_with(**({"speech": True} if speech else {}))
    assert e.manager.lan_access is access


@pytest.mark.parametrize("case", ["stop", "local", "idle", "replacement", "web", "upload"])
def test_speech_weights_lifetime(env, case):
    e = env
    assert e.decoder.prepare(e.manager, e.opts, polling=False)
    assert e.loaded.is_set()
    if case == "replacement":
        e.tr.MODEL = Model()
    if case == "web":
        e.state.web = True
    if case == "local":
        e.state.local = True
    elif case == "idle":
        e.manager.lan_last_use = time.monotonic() - 301
    elif case == "upload":
        with e.manager.lan_job():
            e.manager.lan_last_use = time.monotonic() - 301
            assert not e.freed.wait(.15)
        e.manager._stop.set()
    else:
        e.manager.stop()
    if case in ("web", "replacement"):
        assert not e.freed.wait(.15)
    else:
        assert e.freed.wait(2)


def test_paired_listener_never_changes_ports(env, monkeypatch):
    e = env
    sharing = e.pair.Sharing(lambda: False)
    sharing.name, sharing.enabled = "Laptop", True
    handle = Mock()
    handle.start.side_effect = OSError(errno.EADDRINUSE, "busy")
    monkeypatch.setattr(e.server, "ServerHandle", lambda **kw: handle)
    monkeypatch.setattr(e.pair.secrets, "token_hex", lambda n: "synthetic")
    with pytest.raises(OSError):
        sharing.start()
    assert handle.start.call_args.kwargs["auto_port"] is False
    assert sharing.port == 8766 and sharing.enabled and sharing.handle is None


@pytest.mark.parametrize("winerror", [None, 10013, 5])
def test_startup_recovers_quietly_and_prioritizes_owner(env, monkeypatch, winerror):
    e = env
    app = NS(queue=[])
    saved = e.pair.Sharing(lambda: False)
    saved.enabled, saved.name, saved.pin, saved.verifier = True, "Laptop", "a"*64, "b"*64
    saved._persist()
    callbacks, notices, attempts = [], [], []
    tabs = e.tabs
    for name in ("Label", "Frame", "Button"):
        widget = Mock()
        widget.after.side_effect = lambda delay, fn: callbacks.append(fn)
        widget.configure.side_effect = lambda **kw: notices.append(kw.get("text", ""))
        monkeypatch.setattr(tabs.ttk, name, lambda *a, w=widget, **kw: w)
    monkeypatch.setattr(tabs.tk, "StringVar", Mock())
    monkeypatch.setattr(tabs.fonts, "font", Mock())
    monkeypatch.setattr(tabs, "px", int)
    monkeypatch.setattr(tabs, "_", lambda text: text)
    monkeypatch.setattr(tabs.messagebox, "showerror", lambda *a, **kw: pytest.fail("modal"))
    clock = NS(now=1100)
    monkeypatch.setattr(tabs, "time", NS(monotonic=lambda: clock.now), raising=False)

    def work(app, fn, done, fail):
        attempts.append(fn)
        if len(attempts) == 1:
            return fail(ValueError())
        if len(attempts) == 2:
            error = OSError(errno.EADDRINUSE if winerror is None else errno.EACCES, "busy")
            error.winerror = winerror
            return fail(error)
        app._lan_sharing.server = NS(manager=e.manager)
        done(None)

    monkeypatch.setattr(tabs, "_pair_work", work)
    tabs._build_sharing(app, Mock())
    sharing = app._lan_sharing
    assert len(attempts) == 1
    app._server_handle = NS(active_jobs=lambda: 1, is_running=lambda: True)
    assert sharing.busy()
    app._server_handle.active_jobs = lambda: 0
    assert not sharing.busy() and sharing.web_running()
    app.queue = [NS(status="running", lan_host="Laptop")]
    assert not sharing.busy()
    app.queue = [NS(status="waiting")]
    assert sharing.busy()
    callbacks.pop()()
    assert len(attempts) == 1
    monkeypatch.setattr(e.pair.offline, "is_offline", lambda: True)
    clock.now += 60
    callbacks.pop()()
    assert len(attempts) == 1
    monkeypatch.setattr(e.pair.offline, "is_offline", lambda: False)
    for _ in range(2):
        clock.now += 60
        callbacks.pop()()
        if len(attempts) == 2:
            callbacks.pop()()
            assert any("port" in line for line in notices[-3:]) == (winerror != 5)
    assert len(attempts) == 3 and sharing.server is not None
    app._closing = True
    sharing.server = None
    clock.now += 60
    callbacks.pop()()
    assert len(attempts) == 3 and not callbacks
