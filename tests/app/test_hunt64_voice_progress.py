"""The failure notice can only promise pieces that Generate will recover."""
import errno
from types import SimpleNamespace

import pytest

from app.widgets import voice_clone_tab as tab
from core import tts_job
from tests.core.test_tts_job import FakeEngine, _open


def test_kept_count_after_progress_save_runs_out_of_space(tmp_path, monkeypatch):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    job = _open(tmp_path)
    write = tts_job._write_json_atomic

    def full_disk(path, data):
        if path == job.progress_path and len(data["done"]) == 2:
            raise OSError(errno.ENOSPC, "No space for progress")
        write(path, data)

    with monkeypatch.context() as disk:
        disk.setattr(tts_job, "_write_json_atomic", full_disk)
        with pytest.raises(OSError, match="No space for progress"):
            tts_job.run(job, FakeEngine())
    promised = tab._kept(SimpleNamespace(job=job))
    recovered = _open(tmp_path)
    assert 0 in recovered.done
    assert job.done == recovered.done
    assert job.piece_path(1).is_file()
    assert promised == (len(recovered.done), len(recovered.spoken()))
