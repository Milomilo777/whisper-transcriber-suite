"""A model that does not fit is a memory failure in every engine, never a reason to download it again."""
from __future__ import annotations

import errno
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import output_receipt, transcriber as tr
from core._errors import OUT_OF_MEMORY_NOTE
from core.backends import mlx_whisper_be, nvidia_asr, whisper_cpp


def _paging_file() -> OSError:
    error = OSError("The paging file is too small for this operation to complete")
    error.winerror = 1455  # type: ignore[attr-defined]
    return error


FULL = [MemoryError(), OSError(errno.ENOMEM, "Cannot allocate memory"), _paging_file(), RuntimeError("bad allocation")]


@pytest.mark.parametrize("error", FULL + [RuntimeError("Unable to open file 'model.bin'")])
def test_whisper_that_does_not_fit(monkeypatch, tmp_path, error):
    def load(*args):
        raise error

    monkeypatch.setitem(tr.config, "model_path", str(tmp_path))
    monkeypatch.setitem(tr.config, "backend", "faster_whisper")
    monkeypatch.setattr("core.hub.model_weights_present", lambda path: True)
    monkeypatch.setattr(tr, "_load_selected_whisper_model", load)
    for name in ("MODEL", "MODEL_READY", "MODEL_ERROR"):
        monkeypatch.setattr(tr, name, None)
    assert not tr.load_existing_model()
    assert (tr.get_model_error() == OUT_OF_MEMORY_NOTE) is (error in FULL)


@pytest.mark.parametrize("module", [whisper_cpp, nvidia_asr])
@pytest.mark.parametrize("error", FULL)
def test_other_engines_use_the_same_words(module, error):
    assert module.load_error_text(error, "load failed") == OUT_OF_MEMORY_NOTE
    assert module.load_error_text(RuntimeError("bad magic"), "load failed") == "load failed"


def test_every_engine_reports_through_the_shared_words():
    for module in (whisper_cpp, nvidia_asr, mlx_whisper_be):
        source = Path(str(module.__file__)).read_text(encoding="utf-8")
        assert "self._error = load_error_text(e, " in source


def test_half_a_receipt_is_removed_on_a_full_disk(monkeypatch, tmp_path):
    media, out = tmp_path / "talk.wav", tmp_path / "talk.srt"
    media.write_bytes(b"audio")
    out.write_text("text", encoding="utf-8")
    task = SimpleNamespace(run_id="run", file_path=str(media), output_paths=[str(out)],
                           _export_proof=("run", {str(out): "0" * 64}))
    real = Path.open

    def full(self, mode="r", *args, **kwargs):
        stream = real(self, mode, *args, **kwargs)
        if mode != "xb":
            return stream
        stream.close()
        raise_full = SimpleNamespace(write=lambda data: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))

        class Full:
            def __enter__(self):
                return raise_full

            def __exit__(self, *exc):
                return None

        return Full()

    monkeypatch.setattr(Path, "open", full)
    assert output_receipt.retain(task) is None
    assert not list(tmp_path.glob(".wts-*"))


def test_receipt_edges(tmp_path, monkeypatch):
    import hashlib
    r, file, marker = output_receipt, tmp_path / "می‌روم.txt", tmp_path / "exit"
    file.write_bytes(b"ok")
    paths, digest = [str(file)], hashlib.sha256(b"ok").digest()
    monkeypatch.setenv(r.EXIT_FILE_ENV, str(marker))
    r.record("", "a", paths, {str(file): digest})
    r.record("", "a", [], {})
    assert r.verified(marker, "run", "a") == paths
    assert r.verified(marker, "", "a") == r.verified(marker, "run", "b") == []
    assert r.retained({}) == [] and r.receipt_of(dict(run_options=dict(queued_only=True, checkpoint_dispatch=dict(owner="a")))) is None
    task = SimpleNamespace(run_id="run", file_path=str(tmp_path / "x"), output_paths=paths)
    for task._export_proof in (None, ("old", {})):
        assert r.retain(task) is None
    task._export_proof = ("run", {str(file): digest.hex()})
    row = dict(file_path=task.file_path, run_options=dict(checkpoint_dispatch=dict(owner="run")))
    receipt = r.retain(task)
    assert receipt and r.retained(row) == paths
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == receipt and p.exists())
    assert not r.retained(row)
    r.discard(receipt)
    monkeypatch.setattr(Path, "is_file", lambda p: p == receipt)  # disappears between stat and open
    assert not receipt.exists() and r.retained(row) == []
    file.write_bytes(b"changed")
    assert r.verified(marker, "run", "a") == []
    file.unlink()
    assert r.verified(marker, "run", "a") == [] and not r.available(paths, False)
    marker.with_name("publication.json").write_bytes(b"?")
    assert r.verified(marker, "run", "a") == []
