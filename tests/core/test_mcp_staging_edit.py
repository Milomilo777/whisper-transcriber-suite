"""Do not queue an audio file spliced from two same-length revisions."""

import os

import pytest

from core.server import jobs


def test_local_staging_refuses_same_size_edit_between_chunks(tmp_path, monkeypatch):
    path = tmp_path / "recording.wav"
    path.write_bytes(b"a" * (2 * jobs._MIB))
    os.utime(path, (1_600_000_000, 1_600_000_000))
    real_copy = jobs.copy_local_media
    monkeypatch.setattr(jobs, "require_staging_space", lambda *args: None)

    def interleave(src, dest, size):
        class EditingReader:
            edited = False

            def read(self, count):
                chunk = src.read(count)
                if not self.edited:
                    self.edited = True
                    with path.open("r+b") as editor:
                        editor.write(b"b" * size)
                return chunk

            def __getattr__(self, key):
                return getattr(src, key)

        real_copy(EditingReader(), dest, size)

    monkeypatch.setattr(jobs, "copy_local_media", interleave)
    root = tmp_path / "jobs"
    manager = jobs.JobManager(lambda *_: None, jobs_root=str(root), record_history=False)
    with pytest.raises(ValueError, match="changed"):
        manager.submit_local(str(path), str(tmp_path), ["txt"])
    assert manager.list() == []
    assert not list(root.iterdir())
