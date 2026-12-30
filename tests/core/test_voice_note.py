"""A note outlives the job that made it."""
import errno
from pathlib import Path
from threading import Event
import wave

import pytest

from core import voice_note as vn


@pytest.fixture
def recording(tmp_path):
    source = tmp_path / ("می‌روم録音" * 10 + ".wav")
    with wave.open(str(source), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        audio.writeframes(b"ab" * 16000)
    return source


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "یادداشت‌" / "中文"
    path.mkdir(parents=True)
    return path


@pytest.mark.parametrize("text", ["می‌روم", "خانه", "中文", "您好", "عَرَبِيّ١", "ไทย", "tiếng Việt"])
def test_move_and_retry(recording, folder, text):
    note = vn.create(recording, folder, Event())
    assert note.audio.read_bytes() == recording.read_bytes()
    before = note.path.read_bytes()
    assert (b'./' + note.audio.name.encode()) in before
    assert (b'./' + note.transcript.name.encode()) in before
    with pytest.raises(InterruptedError):
        note.fill(lambda: (_ for _ in ()).throw(InterruptedError()), Event())
    moved = folder.rename(folder.with_name("نقل"))
    path = moved / note.path.name
    edited = before + text.encode()
    path.write_bytes(edited)
    reopened = vn.open_note(path, Event())
    for _ in range(2):
        reopened.fill(lambda: text if not reopened.transcript.exists() else pytest.fail(), Event())
    assert path.read_bytes() == edited
    assert reopened.transcript.read_text(encoding="utf-8").count(text) == 1


@pytest.mark.parametrize("step", [1, 2, 3, 4])
def test_restart_after_publish(recording, folder, step, monkeypatch):
    publish = vn.publish_new_file
    calls = []

    def crash(part, path):
        publish(part, path)
        calls.append(path)
        if len(calls) == step:
            raise SystemExit

    monkeypatch.setattr(vn, "publish_new_file", crash)
    with pytest.raises(SystemExit):
        vn.create(recording, folder, Event()).fill(lambda: "中文", Event())
    for _ in range(2):
        note = vn.create(recording, folder, Event())
        note.fill(lambda: "中文", Event())
    assert len(calls) == 4
    assert note.audio.read_bytes() == recording.read_bytes()
    assert note.transcript.read_bytes().count("中文".encode()) == 1


def test_concurrent_edits_and_revision(recording, folder):
    note = vn.create(recording, folder, Event())
    manual = "می‌نویسم".encode()

    def edit():
        note.path.write_bytes(note.path.read_bytes() + manual)
        note.transcript.write_bytes(manual)
        return "中文"

    with pytest.raises(vn.Occupied):
        note.fill(edit, Event())
    with pytest.raises(vn.Occupied):
        note.fill(lambda: pytest.fail(), Event())
    revision = note.fill(lambda: "中文", Event(), revision=True)
    assert note.path.read_bytes().endswith(manual)
    assert note.transcript.read_bytes() == manual
    assert "中文" in revision.read_text(encoding="utf-8")


@pytest.mark.parametrize("damage", ["audio", "receipt", "link", "replacement", "empty"])
def test_wrong_target(recording, folder, damage):
    note = vn.create(recording, folder, Event())

    def read():
        if damage == "replacement":
            note.audio.write_bytes(b"wrong")
        return "" if damage == "empty" else "ไทย"

    if damage == "audio":
        note.audio.write_bytes(b"wrong")
    elif damage == "receipt":
        note.receipt.write_bytes(b"../../other")
    elif damage == "link":
        note.path.write_bytes(note.path.read_bytes().replace(b"./Recording", b"../Recording"))
    with pytest.raises(ValueError):
        note.fill(read, Event())
    assert not note.transcript.exists()


@pytest.mark.parametrize("percent", [10, 50, 90])
def test_cancel_copy(recording, folder, monkeypatch, percent):
    before = recording.read_bytes()
    cancel = Event()
    blocks = vn._blocks
    monkeypatch.setattr(vn, "_BLOCK", 256)

    def stop(path, stamp, event):
        total = 0
        for block in blocks(path, stamp, event):
            total += len(block)
            if list(folder.glob(".voice-*")) and total >= len(before) * percent / 100:
                cancel.set()
            yield block

    monkeypatch.setattr(vn, "_blocks", stop)
    with pytest.raises(InterruptedError):
        vn.create(recording, folder, cancel)
    assert recording.read_bytes() == before
    assert not list(folder.glob("*.wav"))
    monkeypatch.setattr(vn, "_blocks", blocks)
    assert vn.create(recording, folder, Event()).audio.read_bytes() == before


def test_full_after_save(recording, folder, monkeypatch):
    note = vn.create(recording, folder, Event())
    def fail(*args):
        raise OSError(errno.ENOSPC, "full")

    with monkeypatch.context() as patch:
        patch.setattr(vn, "_stage_output_chunks", fail)
        with pytest.raises(OSError):
            note.fill(lambda: "عربي", Event())
    assert note.audio.read_bytes() == recording.read_bytes()
    assert not note.transcript.exists()
    assert note.fill(lambda: "عربي", Event()).exists()


def test_wrong_source_or_destination(recording, folder, monkeypatch):
    stamp = recording.stat()
    recording.write_bytes(recording.read_bytes() + b"extra")
    with pytest.raises(ValueError):
        vn.create(recording, folder, Event(), expected=stamp)
    with pytest.raises(ValueError):
        vn.create(recording, folder, Event(), watched=[str(folder)])
    with pytest.raises(ValueError):
        vn.create(recording, Path("//remote.invalid/share"), Event())
    with monkeypatch.context() as patch:
        patch.setattr(vn.shutil, "disk_usage", lambda p: type("Disk", (), {"free": 1}))
        with pytest.raises(OSError):
            vn.create(recording, folder, Event())
    assert not list(folder.iterdir())


def test_long_and_renamed(recording, folder):
    deep = folder / ("w" * 92) / ("中" * 52)
    deep.mkdir(parents=True)
    note = vn.create(recording, deep, Event())
    renamed = note.path.rename(deep / "یک‌یادداشت.md")
    assert vn.open_note(renamed, Event()).audio == note.audio
    assert vn.create(recording, deep, Event()).path == renamed


def test_damaged_part_and_changed_source(recording, folder, monkeypatch):
    original = vn._stage_output_chunks
    def damaged(path, chunks):
        part = original(path, chunks)
        if path.endswith(".wav"):
            Path(part).write_bytes(b"wrong")
        return part
    monkeypatch.setattr(vn, "_stage_output_chunks", damaged)
    with pytest.raises(ValueError):
        vn.create(recording, folder, Event())
    assert not list(folder.glob("*.wav"))


def test_hooks_stay_out(recording, folder, monkeypatch):
    from core import finish_hooks, live_model, reread

    def forbid(*a, **kw):
        pytest.fail("unexpected finish hook")

    for name in ("deliver", "deliver_async", "send_webhook", "write_obsidian_note"):
        monkeypatch.setattr(finish_hooks, name, forbid)
    config = dict(live_model="main", model_path="local", transcribe_backend="faster_whisper",
                  obsidian_vault_dir=str(folder), finish_webhook_url="https://example.invalid")
    monkeypatch.setattr(live_model, "is_downloaded", lambda cfg: True)
    monkeypatch.setattr(reread, "fits", lambda slug: True)
    monkeypatch.setattr(reread, "_run", lambda request, cancel: [(0, 1, "中文")])
    note = vn.create(recording, folder, Event())
    for _ in range(2):
        note.fill(lambda: vn.transcribe(note.audio, config, "zh", Event()), Event())
    assert len(list(folder.glob("*.md"))) == 2
    config["transcribe_backend"] = "gemini"
    with pytest.raises(ValueError):
        vn.transcribe(note.audio, config, "zh", Event())


def test_changed_destination(recording, folder, monkeypatch):
    publish = vn.publish_new_file

    def swap(part, path):
        publish(part, path)
        if path.suffix == ".txt":
            data = path.read_bytes()
            folder.rename(folder.with_name("سبق"))
            folder.mkdir()
            path.write_bytes(data)

    monkeypatch.setattr(vn, "publish_new_file", swap)
    with pytest.raises((ValueError, OSError)):
        vn.create(recording, folder, Event())
    assert not list(folder.glob("*.wav"))


def test_recover_in_busy_vault(recording, folder):
    note = vn.create(recording, folder, Event())
    renamed = note.path.rename(folder / "Voice-یادداشت.md")
    (folder / "Notes.md").mkdir()
    (folder / "book.md").write_bytes(b"z" * (17 << 20))
    (folder / "mention.md").write_text(note.audio.name)
    assert vn.open_note(renamed, Event()).path == renamed
    assert vn.create(recording, folder, Event()).path == renamed


def test_english_only(recording, monkeypatch):
    from core import live_model, reread

    monkeypatch.setattr(live_model, "is_downloaded", lambda cfg: True)
    monkeypatch.setattr(reread, "fits", lambda slug: True)
    monkeypatch.setattr(reread, "_run", lambda request, cancel: [(0, 1, "hello")])
    cfg = dict(live_model="main", model_path="local", whisper_model="tiny.en")
    assert "hello" in vn.transcribe(recording, cfg, "en", Event())
    for lang in ("fa", None):
        with pytest.raises(ValueError):
            vn.transcribe(recording, cfg, lang, Event())


def test_macos_mount(recording, monkeypatch):
    from core import embedded_subtitles as local
    from types import SimpleNamespace

    monkeypatch.setattr(local.sys, "platform", "darwin")
    for flags in (0, 4096):
        monkeypatch.setattr(local.os, "statvfs", lambda p: SimpleNamespace(f_flag=flags), raising=False)
        assert local.local_video_or_subtitle(recording) == bool(flags)


def test_invalid_audio_and_unowned_target(recording, folder):
    damaged = recording.with_name("坏.wav")
    damaged.write_bytes(recording.read_bytes()[:100])
    with pytest.raises(ValueError):
        vn.create(damaged, folder, Event())
    assert not list(folder.iterdir())
    note = vn.Note(folder, vn._digest(recording, Event()), ".wav", folder.stat())
    note.path.write_bytes("می‌ماند".encode())
    with pytest.raises(FileExistsError):
        vn.create(recording, folder, Event())
    assert note.path.read_bytes() == "می‌ماند".encode()
    assert not note.audio.exists()


def test_damage_after_rename(recording, folder, monkeypatch):
    publish = vn.publish_new_file

    def swap(part, path):
        publish(part, path)
        if path.suffix == ".wav":
            path.write_bytes(b"bad")
    monkeypatch.setattr(vn, "publish_new_file", swap)
    with pytest.raises(FileExistsError):
        vn.create(recording, folder, Event())
    assert not list(folder.glob("Voice-*.md"))
