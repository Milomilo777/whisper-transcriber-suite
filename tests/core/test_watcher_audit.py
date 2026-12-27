import pytest

import core.watcher as watcher

def test_watch_skip_reason_returns_empty_string_for_new_file():
    assert watcher.watch_skip_reason("test.mp4") == ""

def test_watch_skip_reason_returns_reason_for_burn_temp(tmp_path):
    from core import burn_subs
    temp = burn_subs._create_burn_temp(str(tmp_path), ".mp4")
    assert watcher.watch_skip_reason(temp) == "a subtitle burn's temporary file"
    assert not watcher.watch_skip_reason(".burn-temp-file.mp4")

def test_is_inside_handles_unicode():
    assert watcher._is_inside("/folder", b"/folder/unicode_\xe2\x98\x83.mp4")
    assert watcher._is_inside("/folder", "/folder/unicode_\u2603.mp4")

def test_is_inside_handles_outside():
    assert not watcher._is_inside("/folder", "/outside.mp4")

def test_is_inside_handles_parent():
    assert not watcher._is_inside("/folder/sub", "/folder/outside.mp4")

def test_is_inside_handles_nfd_nfc_mismatch():
    import unicodedata
    folder = "/tmp/Café"
    path = "/tmp/Café/video.mp4"
    folder_nfc = unicodedata.normalize('NFC', folder)
    path_nfd = unicodedata.normalize('NFD', path)
    assert watcher._is_inside(folder_nfc, path_nfd)


def test_is_inside_keeps_distinct_unicode_siblings_separate(tmp_path):
    watched = tmp_path / "Caf\u00e9"
    sibling = tmp_path / "Cafe\u0301"
    watched.mkdir()
    sibling.mkdir(exist_ok=True)
    if watched.samefile(sibling):
        pytest.skip("This volume treats the Unicode spellings as one directory")

    assert watcher._is_inside(str(watched), str(watched / "clip.mp4"))
    assert not watcher._is_inside(str(watched), str(sibling / "clip.mp4"))


def test_is_inside_accepts_native_events_from_a_watched_folder_alias(tmp_path, monkeypatch):
    alias = str(tmp_path / "alias" / "inbox")
    target = str(tmp_path / "canonical" / "inbox")
    realpath = watcher.os.path.realpath
    monkeypatch.setattr(watcher.os.path, "realpath", lambda path: target if path == alias else realpath(path))
    assert watcher._is_inside(alias, str(tmp_path / "canonical" / "inbox" / "clip.mp4"))


def test_is_inside_rejects_moves_into_an_archive_subfolder(tmp_path):
    assert not watcher._is_inside(str(tmp_path), str(tmp_path / "done" / "clip.mp4"))


def test_is_inside_matches_directory_identity_on_a_case_insensitive_volume(tmp_path, monkeypatch):
    folder = tmp_path / "Watch"
    variant = tmp_path / "watch"
    monkeypatch.setattr(watcher.os.path, "realpath", lambda path: path)
    monkeypatch.setattr(watcher.os.path, "normcase", lambda path: path)
    monkeypatch.setattr(watcher.os.path, "exists", lambda path: path in (str(folder), str(variant)))
    monkeypatch.setattr(watcher, "same_existing_file", lambda a, b: {a, b} == {str(folder), str(variant)})
    assert watcher._is_inside(str(folder), str(variant / "clip.mp4"))
