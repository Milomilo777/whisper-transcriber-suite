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
    assert (b'./' + note.transcript.name.replace(" ", "%20").encode()) in before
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
        with note.receipt.open("r+b") as stream:
            stream.write(b"../../other")
            stream.truncate()
    elif damage == "link":
        note.path.write_bytes(note.path.read_bytes().replace(b'src="./', b'src="../'))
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
    (folder / "mention.md").write_text(note.audio.name, encoding="utf-8")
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
    from core import embedded_subtitles as local, paths

    monkeypatch.setattr(local.sys, "platform", "darwin")
    for flags in (0, 4096, 0x8000, 0x9000):
        monkeypatch.setattr(paths, "_darwin_mount_flags", lambda p: flags)
        assert local.local_video_or_subtitle(recording) == bool(flags & 4096)

    def unavailable(path):
        raise OSError

    monkeypatch.setattr(paths, "_darwin_mount_flags", unavailable)
    assert not local.local_video_or_subtitle(recording)


def test_invalid_audio_and_unowned_target(recording, folder):
    damaged = recording.with_name("坏.wav")
    damaged.write_bytes(recording.read_bytes()[:100])
    with pytest.raises(ValueError):
        vn.create(damaged, folder, Event())
    assert not list(folder.iterdir())
    note = vn.Note(folder, vn._digest(recording, Event()), ".wav", folder.stat(), "Taken")
    note.path.write_bytes("می‌ماند".encode())
    other = vn.create(recording, folder, Event(), title="Taken")
    assert other.path.name == "Taken (2).md"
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
    assert not list(folder.glob("*.md"))

def test_names_and_minute(recording, folder):
    first = vn.create(recording, folder, Event())
    assert first.path.stem == first.audio.stem == recording.stem
    assert first.transcript.stem == recording.stem + " transcript"
    assert first.path.read_bytes().startswith(("# " + recording.stem + "\n").encode())
    title = "2026-12-30 18.55 Voice note"
    for n in (1, 2):
        recording.write_bytes(recording.read_bytes() + bytes([n]))
        note = vn.create(recording, folder, Event(), title=title)
        assert note.path.stem == title + (" (2)" if n == 2 else "")
        assert note.path.stem == note.audio.stem
        assert vn.create(recording, folder, Event(), title="Other").path == note.path
        assert vn.open_note(note.path, Event()).audio == note.audio
        assert b"%20" in note.path.read_bytes()


def test_edit_title_and_links(recording, folder):
    note = vn.create(recording, folder, Event(), title='A # [a] " <b> %20 !')
    renamed = note.path.rename(folder / "یادداشت.md")
    data = renamed.read_bytes()
    assert b"<b>" not in data and b"%2520" not in data
    renamed.write_bytes(b"# New\n" + data.partition(b"\n")[2])
    assert vn.create(recording, folder, Event()).path == renamed
    assert vn.open_note(renamed, Event()).path == renamed
    with note.receipt.open("r+b") as stream:
        stream.write(note.receipt.read_bytes().replace(b"A", b"/"))
    with pytest.raises(ValueError):
        vn.open_note(renamed, Event())


@pytest.mark.parametrize("name", ["OneDrive - Work", "Dropbox", "iCloud Drive", "Google Drive",
                                  "GoogleDrive-me", "com~apple~CloudDocs", "syncthing", "local"])
def test_sync(folder, name, monkeypatch):
    place = folder / name / "ไทย"
    place.mkdir(parents=True)
    if name == "syncthing":
        (place.parent / ".stfolder").mkdir()
    assert vn.sync_risk(place) == (name != "local")
    if name == "local":
        monkeypatch.setenv("OneDriveCommercial", str(folder))
        assert vn.sync_risk(place)


def test_unsafe_markup():
    result = vn.render([dict(start=2, text="![عَرَبِيّ](https://example.invalid) <img>", speaker="**")])
    assert "**00:00:02**" in result and "![" not in result and "<img>" not in result


def test_reserved_before_audio(recording, folder, monkeypatch):
    original = recording.read_bytes()
    publish = vn.publish_new_file

    def crash(part, path):
        publish(part, path)
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(vn, "publish_new_file", crash)
        with pytest.raises(SystemExit):
            vn.create(recording, folder, Event(), title="A)")
    recording.write_bytes(original + b"new")
    second = vn.create(recording, folder, Event(), title="A)")
    assert second.path.stem == "A) (2)"
    assert b"%29" in second.path.read_bytes()
    recording.write_bytes(original)
    assert vn.create(recording, folder, Event()).audio.read_bytes() == original


def test_renamed_broken_embed(recording, folder):
    note = vn.create(recording, folder, Event())
    other = note.path.rename(folder / "新.md")
    other.write_bytes(other.read_bytes().replace(b"![[", b"[["))
    with pytest.raises(ValueError):
        vn.create(recording, folder, Event())
    assert not note.path.exists()


def test_legacy(recording, folder):
    note = vn.Note(folder, vn._digest(recording, Event()), ".wav", folder.stat())
    note.receipt.write_bytes(note._intent())
    note.audio.write_bytes(recording.read_bytes())
    note.path.write_bytes(note._markdown())
    assert vn.open_note(note.path, Event()).audio == note.audio
    assert vn.create(recording, folder, Event()).path == note.path


def test_receipt_and_unknown_sync(recording, folder, monkeypatch):
    import stat
    import sys

    note = vn.create(recording, folder, Event())
    if sys.platform == "win32":
        assert note.receipt.stat().st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN
    assert vn.sync_risk(Path("relative"))
    old = Path.lstat

    def unknown(self, *args, **kw):
        if self.name == ".stfolder":
            raise PermissionError
        return old(self, *args, **kw)

    monkeypatch.setattr(Path, "lstat", unknown)
    assert vn.sync_risk(folder)


def test_very_long_name(recording, folder):
    title = "می‌روم 錄音 " * 30
    for number in range(2):
        recording.write_bytes(recording.read_bytes() + bytes([number]))
        note = vn.create(recording, folder, Event(), title=title)
        assert vn.open_note(note.path, Event()).audio == note.audio
        assert note.path.stem.startswith("می‌روم 錄音")
        assert note.path.stem.endswith(" (2)") == bool(number)


def test_other_corrupt_receipt(recording, folder):
    (folder / (".voice-" + "0" * 24 + ".txt")).write_bytes(b"broken")
    note = vn.create(recording, folder, Event())
    renamed = note.path.rename(folder / "حرف.MD")
    assert vn.create(recording, folder, Event()).path == renamed
    assert not note.path.exists()
