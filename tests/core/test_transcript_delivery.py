import hashlib
import json
from pathlib import Path

import pytest

from app.services import integrations_service as service
from core import burn_subs, convert, finish_hooks
from core.transcriber import _write_outputs
from core.writers import docx_writer, json_writer
from tests.core.test_otranscribe_save_safety import integration


@pytest.mark.parametrize("export", [True, False])
@pytest.mark.parametrize("edit", [True, False])
def test_approved_target(integration, monkeypatch, export, edit):
    api, task, source, _, status, errors = integration
    otr = source.with_suffix(".otr")
    otr.write_text(service.srt_to_otr(str(source)), encoding="utf8")
    target = otr if export else source
    target.write_bytes(b"before")
    monkeypatch.setattr(service.messagebox, "askyesnocancel", lambda *a, **kw: True)
    monkeypatch.setattr(service.filedialog, "askopenfilename", lambda **kw: str(otr))
    monkeypatch.setattr(service.filedialog, "asksaveasfilename", lambda **kw: str(source))
    stage = convert._stage_output

    def concurrent_save(*args):
        staged = stage(*args)
        if edit:
            target.write_bytes("می‌روم".encode())
        return staged

    monkeypatch.setattr(convert, "_stage_output", concurrent_save)
    if export:
        api.export_task_to_otr(task)
    else:
        api.import_otr_to_srt()
    assert not errors
    saved = target
    if edit:
        assert target.read_bytes() == "می‌روم".encode()
        saved = target.with_stem(target.stem + " (1)")
    assert saved.name in status[-1] and b"COMPLETE" in saved.read_bytes()


def test_moved_target(tmp_path):
    path = tmp_path / "a.otr"
    path.write_bytes(b"first")
    approved = path.stat()
    path.rename(tmp_path / "old.otr")
    convert._replace_atomically(str(path), b"second", approved=approved)
    assert path.read_bytes() == b"second"
