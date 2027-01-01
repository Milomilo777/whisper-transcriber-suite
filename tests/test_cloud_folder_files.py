"""Files in a OneDrive folder are ordinary files; links and junctions are still refused."""
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import embedded_subtitles as sub


@pytest.mark.parametrize("tag, allowed", [(0, True), (0x9000601A, True), (0xA0000003, False), (0xA000000C, False)])
def test_only_links_are_refused(monkeypatch, tag, allowed):
    info = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400 if tag else 0, st_reparse_tag=tag)
    monkeypatch.setattr(Path, "lstat", lambda self: info)
    if allowed:
        assert sub._plain(Path("Documents")) is info
    else:
        with pytest.raises(ValueError):
            sub._plain(Path("Documents"))


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")
def test_a_real_junction_is_refused(tmp_path):
    import _winapi
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "film.mp4").write_bytes(b"x")
    _winapi.CreateJunction(str(tmp_path / "real"), str(tmp_path / "link"))
    assert sub.local_video_or_subtitle(tmp_path / "real" / "film.mp4")
    with pytest.raises(ValueError):
        sub.local_video_or_subtitle(tmp_path / "link" / "film.mp4")
