"""Drafts have one volatile slot. They can never displace or become a final."""
from pathlib import Path
import queue

import pytest

from core.live import LiveSession
from core.live_dual import DualSession

VOICE = b"AB" * 40000


def session(tmp_path, **kwargs):
    return LiveSession(lambda _: {"text": "done"}, str(tmp_path), **kwargs)


@pytest.mark.parametrize("words", ["می‌روم", "میروم", "السَّلَام", "你好", "ภาษาไทย", "tiếng Việt"])
def test_replace_then_finalize(tmp_path, words):
    accepted = []
    s = session(tmp_path, on_result=accepted.append, events=queue.Queue(1))
    s._on_frames(VOICE, 16000)
    one, audio = s.take_draft()
    assert audio == VOICE and isinstance(audio, bytes)
    s.publish_draft(one, words + "?")
    assert s.take_draft() is None
    s._on_frames(VOICE * 2, 16000)
    two, audio = s.take_draft()
    assert audio == VOICE * 3
    s.publish_draft(two, words)
    s.publish_draft(one, "late")
    assert not accepted and not s.unsaved_text and not Path(s.journal_path).exists()
    draft, = s.drain_events()
    assert draft.kind == "draft" and draft.text == words and not draft.journal_line
    assert draft.revision > one.revision and draft.generation and draft.source == "mic"
    assert (draft.start_sample, draft.end_sample) == (0, 120000)
    assert not s.drain_events()
    s._on_frames(bytes(16000), 16000)
    s._consume_one(s._chunks.get_nowait())
    s.publish_draft(two, "late")
    final, = [e for e in s.drain_events() if e.text]
    assert final.kind == "text" and final.text == "done" and final.durable
    assert final.end_sample == 128000 and final.revision > draft.revision
    assert final.turn == draft.turn and final.generation == draft.generation
    assert accepted == [{"text": "done"}]
    assert Path(s.journal_path).read_text(encoding="utf8") == "done\n"


@pytest.mark.parametrize("end", ["stop", "discard", "pause", "cancel", "failure", "idle"])
def test_withdraw_and_reject_inflight(tmp_path, end):
    s = session(tmp_path, mode="loopback")
    s._on_frames(VOICE, 16000)
    first, _ = s.take_draft()
    s.publish_draft(first, "你好")
    assert s.drain_events()[0].text == "你好"
    s._on_frames(VOICE * 2, 16000)
    later, _ = s.take_draft()
    if end == "stop":
        s.stop_capture()
    elif end == "discard":
        s.discard_pending()
    elif end == "pause":
        s._on_loopback_idle(1.)
    elif end == "cancel":
        s.startup_cancel.set()
    elif end == "failure":
        s._fatal_emitted = True
    else:
        s._last_frames_at -= 1
    s.publish_draft(later, "stale")
    assert s.take_draft() is None
    events = s.drain_events()
    assert not any(e.text for e in events)
    assert any(e.kind == "draft" and not e.text for e in events)
    assert not s.drain_events()
    assert not s.unsaved_text


def test_shed_under_load_and_reject_previous_session(tmp_path):
    s = session(tmp_path)
    s._on_frames(bytes(len(VOICE)), 16000)
    assert s.take_draft() is None
    s._on_frames(VOICE, 16000)
    s._busy = True
    assert s.take_draft() is None
    s._busy = False
    ticket, _ = s.take_draft()
    s._submit(VOICE)
    assert s.take_draft() is None
    s.publish_draft(ticket, "stale")
    other = session(tmp_path)
    other._on_frames(bytes(len(VOICE)), 16000)
    other._on_frames(VOICE, 16000)
    peer, _ = other.take_draft()
    assert peer.turn == ticket.turn and peer.generation != ticket.generation
    other.publish_draft(ticket, "wrong session")
    assert not s.drain_events() and not other.drain_events()


def test_dual_identity_survives_delayed_display(tmp_path):
    s = DualSession(str, str(tmp_path), labels=("Same", "Same"))
    s._later.append((s._journal_speech("Same: 播放", 1., 32000), ({}, "播放", "zh", 1., 32000)))
    s._source = 0
    s._publish_text({}, "می‌روم", "fa", .5, 32000)
    s._publish_later()
    mic, computer = s.drain_events()
    assert (mic.source, computer.source) == ("mic", "loopback")
    assert (mic.journal_line, computer.journal_line) == (2, 1)
    assert mic.start_sample == 8000 and computer.start_sample == 16000


def test_gap_describes_evicted_chunk(tmp_path):
    s = session(tmp_path, max_pending_chunks=1)
    s._submit(VOICE)
    assert not s.drain_events()
    s._submit(VOICE)
    gap, = s.drain_events()
    assert gap.kind == "warning" and gap.source == "mic" and gap.gap
    assert (gap.start_sample, gap.end_sample) == (0, 40000)


def test_journal_number_is_not_a_receipt(tmp_path, monkeypatch):
    s = session(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(s, "_append_journal", lambda: (_ for _ in ()).throw(OSError()))
        s._publish_text({}, "你好", "zh", 1., 32000)
    line, = s.drain_events()
    assert line.journal_line and not line.durable
    assert s.retry_journal() and s.journal_durable(line.journal_line)
    assert not s.journal_durable(line.journal_line + 1)


def test_space_revisions_and_skip_trailing_silence(tmp_path):
    s = session(tmp_path)
    s._on_frames(VOICE, 16000)
    first, _ = s.take_draft()
    s._on_frames(VOICE, 16000)
    assert s.take_draft() is None
    s._on_frames(VOICE[:-6400], 16000)
    s._on_frames(bytes(6400), 16000)
    assert s.take_draft() is None
    s._on_frames(VOICE, 16000)
    later, pcm = s.take_draft()
    assert later.revision > first.revision and len(pcm) == 240000
    assert s.take_draft() is None


def test_late_result_after_mic_gap_rejected_even_after_new_frames(tmp_path):
    s = session(tmp_path)
    s._on_frames(VOICE, 16000)
    ticket, _ = s.take_draft()
    s._last_frames_at -= 1
    s._on_frames(VOICE, 16000)
    s.publish_draft(ticket, "late")
    assert not s.drain_events() and s.take_draft() is None


def test_stale_journal_replacement_is_not_durable(tmp_path):
    s = session(tmp_path)
    s._publish_text({}, "می‌روم", "fa", 1., 32000)
    line, = s.drain_events()
    assert line.durable
    other = Path(s.journal_path)
    other.write_text("other", encoding="utf8")
    assert not s.journal_durable(line.journal_line)
    assert s.retry_journal() and s.journal_durable(line.journal_line)
    assert other.read_text(encoding="utf8") == "other"


def test_only_supported_local_models_can_start(tmp_path, monkeypatch):
    from core import live_draft

    started = []
    monkeypatch.setattr(live_draft, "_run", lambda s, path, language, running: started.append(path))
    monkeypatch.setattr(live_draft.threading.Thread, "start", lambda thread: thread.run())
    s = session(tmp_path)
    config = {"transcribe_backend": "faster_whisper", "model_path": str(tmp_path), "whisper_model": "base"}

    def begin(device="cuda", **changes):
        live_draft.start(s, {**config, **changes}, device, lambda: "fa", lambda: True)

    config["model"] = {"name": "faster-whisper-base", "hf_repo": "Systran/faster-whisper-base"}
    (tmp_path / "model.bin").write_bytes(b"\x07\0\0\0model")
    begin()
    (tmp_path / "tokenizer.json").write_text("{}")
    begin("cpu")
    begin(whisper_model="large")
    begin(transcribe_backend="other")
    begin(model_path="relative")
    assert not started
    begin()
    begin(whisper_model="tiny", model={"name": "faster-whisper-tiny", "hf_repo": "Systran/faster-whisper-tiny"})
    assert started == [str(tmp_path)] * 2


def test_room_for_finals(monkeypatch):
    import psutil
    from types import SimpleNamespace
    from core import live_draft

    def check(cores=8, ram=3, usage=50):
        monkeypatch.setattr(live_draft.os, "cpu_count", lambda: cores)
        monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=ram * 1024**3))
        monkeypatch.setattr(psutil, "cpu_percent", lambda interval: usage)
        return live_draft.spare_capacity()

    assert check()
    assert not check(cores=4)
    assert not check(ram=2)
    assert not check(usage=90)
    assert not check(cores=None)


@pytest.mark.parametrize("cancel", [True, False])
def test_hung_preview_is_interruptible(cancel):
    import io
    import threading
    from types import SimpleNamespace
    from core import live_draft

    release = threading.Event()
    child = SimpleNamespace(stdin=io.StringIO(), stdout=SimpleNamespace(
        readline=lambda n: '"hello"' if release.wait(2) else ""))
    try:
        with pytest.raises(InterruptedError if cancel else TimeoutError):
            live_draft._request(child, {}, lambda: not cancel, .05)
    finally:
        release.set()
    assert live_draft._request(child, {}, lambda: True, 1) == "hello"
    child.stdout = io.StringIO("")
    with pytest.raises(EOFError):
        live_draft._request(child, {}, lambda: True, 1)


def test_foreground_cut_interrupts_only_the_preview(tmp_path, monkeypatch):
    import io
    import threading
    from unittest.mock import MagicMock
    from core import live_draft

    s = session(tmp_path)
    s._on_frames(VOICE, 16000)
    writing, release = threading.Event(), threading.Event()
    import time
    limit = time.monotonic() + 5
    child = MagicMock()
    child.__enter__.return_value = child
    child.poll.return_value = None
    child.stdin = io.StringIO()

    def read(limit):
        if not writing.is_set():
            writing.set()
            return '"ready"'
        s._on_frames(bytes(16000), 16000)
        release.wait(3)
        return '"stale"'

    child.stdout.readline = read
    child.kill.side_effect = release.set
    monkeypatch.setattr(live_draft.subprocess, "Popen", lambda *a, **kw: child)
    monkeypatch.setattr(live_draft, "spare_capacity", lambda: True)
    live_draft._run(s, "model", lambda: "fa", lambda: not release.is_set() and time.monotonic() < limit)
    child.kill.assert_called_once()
    assert s.pending_chunks() == 1
    s._consume_one(s._chunks.get_nowait())
    assert [e.text for e in s.drain_events()] == ["done"]


def test_no_revisions_after_final_or_in_another_source(tmp_path):
    s = session(tmp_path)
    s._on_frames(VOICE, 16000)
    request, _ = s.take_draft()
    s._on_frames(bytes(16000), 16000)
    s._consume_one(s._chunks.get_nowait())
    s._queued = 0
    s._on_frames(VOICE, 16000)
    assert not s.draft_current(request)
    s.publish_draft(request, "stale")
    assert [e.kind for e in s.drain_events()] == ["text"]
    assert s.take_draft()[0].turn > request.turn
    assert not DualSession(str, str(tmp_path)).draft_active()



def test_bookmark_cannot_acknowledge_unwritten_speech(tmp_path, monkeypatch):
    s = session(tmp_path)
    s.marks.append(1.)
    s._write_marks()
    mark, = s.drain_events()
    with monkeypatch.context() as patch:
        patch.setattr(s, "_append_journal", lambda: (_ for _ in ()).throw(OSError()))
        s._publish_text({}, "مرحبا", "ar", 0., 64000)
    line, = s.drain_events()
    assert not line.durable and not s.journal_durable(line.journal_line)
    assert mark.generation == s.generation and mark.source == "mic"
    assert not s.journal_durable(2)
    assert s.retry_journal() and s.journal_durable(1)
    assert not s.journal_durable(2)


def test_rejected_after_unverified_journal_append(tmp_path, monkeypatch):
    from core import _checkpoint

    s = session(tmp_path)
    original = _checkpoint._strict_sync

    def truncate(fp):
        original(fp)
        fp.truncate(0)

    with monkeypatch.context() as patch:
        patch.setattr(_checkpoint, "_strict_sync", truncate)
        s._publish_text({}, "你好", "zh", 1., 32000)
    event, = s.drain_events()
    assert not event.durable
    assert s.retry_journal() and s.journal_durable(1)
    assert Path(s.journal_path).read_text(encoding="utf8") == "你好\n"


def test_no_new_ticket_for_old_audio_after_clear(tmp_path):
    s = session(tmp_path)
    s._on_frames(VOICE, 16000)
    ticket, _ = s.take_draft()
    s.clear_draft()
    s._on_frames(VOICE * 2, 16000)
    assert s.take_draft() is None
    s._on_frames(bytes(16000), 16000)
    s._consume_one(s._chunks.get_nowait())
    s._queued = 0
    s._on_frames(VOICE, 16000)
    assert s.take_draft()[0].turn != ticket.turn


def test_remapped_and_oversized_weights_stay_off(tmp_path, monkeypatch):
    from core import live_draft

    calls = []
    monkeypatch.setattr(live_draft, "_run", lambda *args: calls.append(True))
    monkeypatch.setattr(live_draft.threading.Thread, "start", lambda thread: thread.run())
    (tmp_path / "tokenizer.json").write_text("{}")
    weights = tmp_path / "model.bin"
    weights.write_bytes(b"\x07\0\0\0model")

    def start(name):
        config = {"whisper_model": "base", "model_path": str(tmp_path),
                  "model": {"name": name, "hf_repo": "Systran/" + name}}
        live_draft.start(session(tmp_path), config, "cuda", lambda: "fa", lambda: True)

    start("faster-whisper-large-v3")
    assert not calls
    start("faster-whisper-base")
    assert calls == [True]
    with weights.open("r+b") as f:
        f.truncate(250_000_000)
    start("faster-whisper-base")
    assert calls == [True]


def test_cut_during_load_releases_worker(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    from core import live_draft

    s = session(tmp_path)
    child = MagicMock()
    child.__enter__.return_value = child
    child.poll.return_value = None
    monkeypatch.setattr(live_draft.subprocess, "Popen", lambda *a, **kw: child)
    monkeypatch.setattr(live_draft, "spare_capacity", lambda: True)

    def load(child, message, current, timeout):
        assert current()
        s._submit(VOICE)
        assert not current()
        raise InterruptedError

    monkeypatch.setattr(live_draft, "_request", load)
    live_draft._run(s, "model", lambda: "fa", lambda: not child.kill.called)
    child.kill.assert_called_once()


def test_clear_revision_and_final_order(tmp_path):
    s = session(tmp_path)
    s._on_frames(VOICE, 16000)
    first, _ = s.take_draft()
    s.publish_draft(first, "你好")
    assert s.drain_events()[0].text
    s._on_frames(VOICE * 2, 16000)
    second, _ = s.take_draft()
    s.publish_draft(second, "")
    clear, = s.drain_events()
    assert not clear.text and clear.revision > first.revision
    s.publish_draft(second, "duplicate")
    assert not s.drain_events()


@pytest.mark.parametrize("name", ["می‌روم", "میروم", "你好", "السَّلَام", "ภาษาไทย", "tiếng Việt"])
def test_draft_weights_independent_of_finals(tmp_path, monkeypatch, name):
    from core import live_draft, live_model

    cfg = {"hub_folder": str(tmp_path / name), "whisper_model": "large-v3-turbo"}
    folders = [Path(live_model.live_model_config(cfg, k)["model_path"]) for k in ("base", "tiny")]
    started = []
    monkeypatch.setattr(live_draft, "_run", lambda s, path, *args: started.append(Path(path)))
    monkeypatch.setattr(live_draft.threading.Thread, "start", lambda thread: thread.run())
    s = session(tmp_path)
    def begin():
        live_draft.start(s, cfg, "cuda", lambda: "fa", lambda: True)

    begin()
    assert s.draft_status == "missing" and not started
    for folder in reversed(folders):
        folder.mkdir(parents=True)
        (folder / "model.bin").write_bytes(b"\x07\0\0\0weights")
        (folder / "tokenizer.json").write_text("{}")
        begin()
        assert started and started[-1] == folder
    (folders[0] / "tokenizer.json").write_text("{")
    begin()
    assert started == [folders[1], folders[0], folders[1]]
    assert cfg["whisper_model"] == "large-v3-turbo" and "model_path" not in cfg


def test_draft_status_when_busy_and_after_crash(tmp_path, monkeypatch):
    from core import live_draft
    s = session(tmp_path)
    monkeypatch.setattr(live_draft, "spare_capacity", lambda: False)
    seen = []
    monkeypatch.setattr(live_draft.time, "sleep", lambda _: seen.append(s.draft_status))
    live_draft._run(s, "unused", lambda: "en", lambda: not seen)
    assert seen == ["busy"]
    monkeypatch.setattr(live_draft, "installed_model", lambda cfg: "valid")
    monkeypatch.setattr(live_draft.threading.Thread, "start", lambda thread: thread.run())
    def timeout(*args):
        raise TimeoutError
    monkeypatch.setattr(live_draft, "_run", timeout)
    s.draft_status = ""
    live_draft.start(s, {}, "cuda", lambda: None, lambda: True)
    assert s.draft_status == "busy"


@pytest.mark.parametrize("cancel", [False, True])
def test_draft_download_from_fake_server(tmp_path, monkeypatch, cancel):
    import io
    import threading
    from types import SimpleNamespace
    from app.dialogs import model_download as modal
    from core import live_draft, model_download, offline
    from tests.core.test_model_download import entry

    config = {"whisper_model": "large-v3-turbo", "hub_folder": str(tmp_path / "می‌روم")}
    repo = "Systran/faster-whisper-tiny"
    files = {"model.bin": b"\x07\0\0\0weights", "tokenizer.json": b"{}", "config.json": b"{}"}
    manifest = entry(files["model.bin"], **{k: v for k, v in files.items() if k != "model.bin"})
    monkeypatch.setattr(model_download, "load_manifest", lambda: {repo: manifest})
    monkeypatch.setattr(modal, "load_config", lambda: config)
    monkeypatch.setattr(offline, "is_offline", lambda: False)
    seen = []
    dialog = SimpleNamespace(_draft=True, events=queue.Queue(), cancel_event=threading.Event(), success=False)

    def server(self, url, headers, event, *, probe=False):
        assert event is dialog.cancel_event
        assert f"/{repo}/resolve/{manifest.commit}/" in url
        name = url.split("/")[-1]
        if not probe:
            seen.append(name)
            if cancel:
                event.set()
        response = io.BytesIO(files[name])
        response.status = 200
        response.headers = {}
        response.download_reader = SimpleNamespace(poll=lambda _: None)
        return response

    monkeypatch.setattr(model_download.ModelDownloader, "_open", server)
    modal.ModelDownloadDialog._worker(dialog)
    assert seen and dialog.success is not cancel, getattr(dialog, "error", None)
    assert config["whisper_model"] == "large-v3-turbo" and "model_path" not in config
    if cancel:
        assert not live_draft.installed_model(config) and not getattr(dialog, "error", None)
    else:
        assert set(seen) == set(files)
        assert Path(live_draft.installed_model(config)).name.endswith("whisper-tiny")


def test_draft_catalog_replacement_is_not_offered(tmp_path):
    from core import live_draft
    cfg = {"hub_folder": str(tmp_path), "model_catalog": {
        "tiny": {"name": "faster-whisper-tiny", "hf_repo": "another/repo"}}}
    assert live_draft.draft_config(cfg, "tiny") is None
    assert live_draft.draft_config(cfg, "base") is not None


def test_incomplete_legacy_path_does_not_hide_installed_model(tmp_path):
    from core import live_draft
    cfg = live_draft.draft_config({"hub_folder": str(tmp_path)}, "base")
    folder = Path(cfg["model_path"])
    folder.mkdir()
    (folder / "model.bin").write_bytes(b"\x07\0\0\0weights")
    (folder / "tokenizer.json").write_text("{}")
    cfg["model_path"] = str(tmp_path / "旧")
    assert live_draft.installed_model(cfg) == str(folder)
    (folder / "model.bin").write_bytes(b"\x01\0\0\0")
    assert not live_draft.installed_model(cfg)


def test_missing_tokenizer_cannot_count_as_draft_download(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.dialogs import model_download as modal
    from core import live_draft
    cfg = {"hub_folder": str(tmp_path)}
    target = Path(live_draft.draft_config(cfg, "tiny")["model_path"])
    target.mkdir()
    (target / "model.bin").write_bytes(b"\x07\0\0\0weights")
    monkeypatch.setattr(modal, "load_config", lambda: cfg)
    monkeypatch.setattr(modal, "ensure_model", lambda *a: str(target))
    dialog = SimpleNamespace(_draft=True, events=queue.Queue(), cancel_event=None)
    modal.ModelDownloadDialog._worker(dialog)
    assert not dialog.success and dialog.error


def test_draft_rejects_stock_english_swap(tmp_path, monkeypatch):
    from core import live_draft, model_download
    from tests.core.test_model_download import entry

    cfg = {"hub_folder": str(tmp_path)}
    wrong = b"\x07\0\0\0english"
    pins = {"Systran/faster-whisper-base": entry(b"multilingual"),
            "Systran/faster-whisper-base.en": entry(wrong)}
    monkeypatch.setattr(model_download, "load_manifest", lambda: pins)
    for slug in ("base", "tiny"):
        folder = Path(live_draft.draft_config(cfg, slug)["model_path"])
        folder.mkdir()
        (folder / "model.bin").write_bytes(wrong if slug == "base" else b"\x07\0\0\0tiny")
        (folder / "tokenizer.json").write_text("{}")
    assert live_draft.installed_model(cfg) == str(folder)
