"""A short output fits in these directories even on Windows with MAX_PATH."""
import os
from pathlib import Path

import pytest

from app.domain.task_outputs import check_output_folder_writable
from core import convert, transcriber
from core.paths import windows_io_path
from core.task import TranscriptionTask


@pytest.mark.skipif(os.name != "nt", reason="Windows path lengths")
@pytest.mark.parametrize("length", [215, 230])
def test_short_transcript_fits_in_writable_deep_folder(tmp_path, length):
    remaining = length - len(str(tmp_path).encode("utf-16-le")) // 2 - 1
    if remaining < 1:
        pytest.skip("Temporary root is already deeper than this test case")
    folder = tmp_path / ("d" * remaining)
    folder.mkdir()
    media = folder / "a.wav"
    media.touch()
    target = folder / "a.srt"
    marker = transcriber._output_claim_path(str(target))
    assert marker.startswith("\\\\?\\")
    assert marker.endswith(".claim")
    target.write_bytes(b"write check")
    target.unlink()

    ok, detail = check_output_folder_writable(folder)
    assert ok, detail
    written = transcriber._write_task_outputs(
        TranscriptionTask(str(media)), str(media.with_suffix("")),
        [{"start": 0.0, "end": 1.0, "text": "hello"}], str(media),
        formats=["srt"], template="{base}.{ext}",
    )
    assert [Path(path) for path in written] == [target]
    assert "hello" in target.read_text(encoding="utf-8")
    assert {p.name for p in folder.iterdir()} == {"a.wav", "a.srt"}


@pytest.mark.skipif(os.name != "nt", reason="Windows path lengths")
def test_viewer_extends_its_temp_name_and_cleans_up_after_failure(tmp_path, monkeypatch):
    from app.dialogs import viewer_exports

    count = 230 - len(str(tmp_path).encode("utf-16-le")) // 2 - 1
    if count < 1:
        pytest.skip("Temporary root is already deeper than this test case")
    folder = tmp_path / ("d" * count)
    folder.mkdir()
    target = folder / "a.json"
    target.write_bytes(b"[]")
    old = viewer_exports.file_stamp(str(target))
    stamp = viewer_exports.write_atomically(str(target), b"[{}]", old)
    sibling = folder / "a.srt"
    viewer_exports.write_atomically(str(sibling), b"updated", create_only=True)
    assert sibling.read_bytes() == b"updated"

    def fail(part, final):
        assert str(part).startswith("\\\\?\\")
        assert Path(final) == target
        raise PermissionError("cannot publish")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(PermissionError, match="cannot publish"):
        viewer_exports.write_atomically(str(target), b"[]", stamp)
    assert target.read_bytes() == b"[{}]"
    assert set(folder.iterdir()) == {target, sibling}


@pytest.mark.skipif(os.name != "nt", reason="Windows path lengths")
def test_long_model_probe_and_staging_cleanup(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.dialogs.hub_setup import HubSetupDialog

    count = 230 - len(str(tmp_path).encode("utf-16-le")) // 2 - 1
    if count < 1:
        pytest.skip("Temporary root is already deeper than this test case")
    folder = tmp_path / ("d" * count)
    dialog = SimpleNamespace(_config={}, _warn_unwritable=pytest.fail)
    assert HubSetupDialog._probe_writable(dialog, str(folder))
    target = folder / "b.txt"
    assert convert._publish_new_output(str(target), b"first") == str(target)
    assert target.read_bytes() == b"first"

    def fail(*args):
        raise OSError("failed publication")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="failed publication"):
        convert._replace_atomically(str(target), b"second")
    assert target.read_bytes() == b"first"
    assert list(folder.iterdir()) == [target]


@pytest.mark.skipif(os.name != "nt", reason="Windows path syntax")
def test_extended_path_handles_unicode_unc_and_relative_segments(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    leaf = "\U0001f3a7" * 130
    prefixed = "\\\\?\\" + str(tmp_path / leaf)
    assert windows_io_path(os.path.join("child", "..", leaf)) == prefixed
    assert windows_io_path(prefixed) == prefixed
    unc = "\\\\server\\share\\" + leaf
    extended_unc = "\\\\?\\UNC\\server\\share\\" + leaf
    assert windows_io_path(unc) == extended_unc
    assert windows_io_path(extended_unc) == extended_unc


@pytest.mark.skipif(os.name != "nt", reason="Windows path syntax")
def test_probe_failure_does_not_display_an_extended_temporary_path(tmp_path, monkeypatch):
    def denied(path, *args):
        assert path.startswith("\\\\?\\")
        raise PermissionError(13, "Access denied", path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", denied)
        patch.setattr(os, "makedirs", lambda *args, **kwargs: None)
        ok, detail = check_output_folder_writable(tmp_path / ("x" * 230))
    assert not ok and "Access denied" in detail
    assert ".wts-write-check" not in detail and "\\\\?\\" not in detail
