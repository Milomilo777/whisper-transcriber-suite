from types import SimpleNamespace
import hashlib

import pytest

from core import _checkpoint, output_receipt


@pytest.mark.parametrize("nested", [True, False])
def test_recovery_receipt(tmp_path, monkeypatch, nested):
    root = tmp_path / "transcript-recovery"
    monkeypatch.setattr(_checkpoint, "user_data_dir", lambda: tmp_path)
    folder = root / "exports-می‌روم-123"
    folder.mkdir(parents=True)
    source = (tmp_path if nested else tmp_path / "中文") / "file.wav"
    output = folder / "transcript.srt"
    output.write_bytes(b"saved")
    run = "abc"
    proof = {str(output): hashlib.sha256(b"saved").hexdigest()}
    task = SimpleNamespace(file_path=str(source), run_id=run, output_paths=list(proof), _export_proof=(run, proof))
    row = dict(file_path=str(source), run_options=dict(checkpoint_dispatch=dict(owner=run)))
    receipt = output_receipt.retain(task)
    assert receipt and receipt.parent == root
    is_file = type(source).is_file

    def unavailable(path):
        if path.parent == source.parent:
            raise PermissionError
        return is_file(path)

    monkeypatch.setattr(type(source), "is_file", unavailable)
    assert output_receipt.retained(row) == list(proof)
    output.write_bytes(b"edited")
    assert not output_receipt.retained(row)
    output_receipt.discard(output_receipt.receipt_of(row))
    assert not receipt.exists()
