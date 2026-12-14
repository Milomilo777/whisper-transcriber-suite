"""An exit autosave that never acquired a file must not unlink a peer's save."""
import errno
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from app.widgets import live_tab


def test_failed_sync_keeps_peer_and_unsaved_text(tmp_path, monkeypatch):
    from core import _checkpoint

    app = SimpleNamespace(live_lines=["local"], log=Mock(), app_config={"download_folder": str(tmp_path)})
    target = tmp_path / "live-transcript-20261212-101010.txt"
    monkeypatch.setattr(live_tab, "time", SimpleNamespace(strftime=lambda fmt: "20261212-101010"))

    def fail(stream):
        target.write_text("peer", encoding="utf-8")
        raise OSError("disk full")

    monkeypatch.setattr(_checkpoint, "_strict_sync", fail)
    assert not live_tab.autosave_unsaved_transcript(app)
    assert live_tab.has_unsaved_transcript(app)
    assert target.read_text(encoding="utf-8") == "peer"


def test_exit_autosave_publishes_the_synced_file_even_without_hard_links(tmp_path, monkeypatch):
    from core import _checkpoint

    app = SimpleNamespace(
        live_lines=["spoken text"], log=Mock(), app_config={"download_folder": str(tmp_path)},
    )
    sync = _checkpoint._strict_sync
    names = []

    def observe(stream):
        names.append(stream.name)
        sync(stream)

    def no_link(*args):
        raise OSError(errno.EOPNOTSUPP, "no hard links")

    monkeypatch.setattr(_checkpoint, "_strict_sync", observe)
    monkeypatch.setattr(os, "link", no_link)
    published = live_tab.autosave_unsaved_transcript(app)
    assert published and Path(published).read_text(encoding="utf-8") == "spoken text\n"
    assert len(names) == 1 and names[0].endswith(".part")


def test_failed_sync_never_exposes_a_partial_or_unlinks_the_public_name(tmp_path, monkeypatch):
    from core import _checkpoint

    app = SimpleNamespace(
        live_lines=["my text"], log=Mock(), app_config={"download_folder": str(tmp_path)},
    )
    monkeypatch.setattr(live_tab, "time", SimpleNamespace(strftime=lambda fmt: "20261212-101010"))
    target = tmp_path / "live-transcript-20261212-101010.txt"
    public_during_sync = []

    def fail(stream):
        public_during_sync.append(target.exists())
        with target.open("x", encoding="utf-8") as peer:
            peer.write("peer text")
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(_checkpoint, "_strict_sync", fail)
    assert not live_tab.autosave_unsaved_transcript(app)
    assert public_during_sync == [False]
    assert live_tab.has_unsaved_transcript(app)
    assert target.read_text(encoding="utf-8") == "peer text"
    assert list(tmp_path.iterdir()) == [target]


def test_failed_exclusive_open_does_not_delete_peer_autosave(tmp_path, monkeypatch):
    def window(text):
        return SimpleNamespace(
            live_lines=[text], log=Mock(), app_config={"download_folder": str(tmp_path)},
        )

    first = window("first window")
    second = window("second window")
    peer_saves = []
    monkeypatch.setattr(live_tab, "time", SimpleNamespace(strftime=lambda fmt: "20261212-101010"))

    def first_open(path, mode, **kwargs):
        # The first process cannot open another file. The other process
        # finishes saving the same name before the exception is handled.
        with monkeypatch.context() as peer:
            peer.setattr(live_tab, "open", open)
            peer_saves.append(live_tab.autosave_unsaved_transcript(second))
        raise OSError(errno.EMFILE, "too many open files", path)

    monkeypatch.setattr(live_tab, "open", first_open, raising=False)
    live_tab.autosave_unsaved_transcript(first)
    assert len(peer_saves) == 1 and peer_saves[0]
    assert not live_tab.has_unsaved_transcript(second)
    saved = Path(peer_saves[0])
    assert saved.is_file() and saved.read_text(encoding="utf-8") == "second window\n"
