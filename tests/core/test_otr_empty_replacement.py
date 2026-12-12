"""Manual oTranscribe conversions must have cues before replacing edits."""

from app.services import integrations_service as service
from tests.core.test_otranscribe_save_safety import integration  # noqa: F401


def test_no_otr_cues_preserves_subtitles(integration, monkeypatch):
    api, _, srt, _, status, errors = integration
    original = srt.read_bytes()
    otr = srt.with_suffix(".otr")
    otr.write_text('{"text":"<p><br></p>"}', encoding="utf-8")
    monkeypatch.setattr(service.messagebox, "showwarning", lambda *a, **kw: None)
    monkeypatch.setattr(service.filedialog, "askopenfilename", lambda **kw: str(otr))
    monkeypatch.setattr(service.filedialog, "asksaveasfilename", lambda **kw: str(srt))
    api.import_otr_to_srt()
    assert srt.read_bytes() == original
    assert len(errors) == 1
    assert not any("Saved" in message for message in status)


def test_no_srt_cues_preserves_otr_edits(integration, monkeypatch):
    api, task, srt, _, status, errors = integration
    otr = srt.with_suffix(".otr")
    original = b'{"text":"<p>Only copy of corrections</p>"}'
    otr.write_bytes(original)
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\n", encoding="utf-8")
    monkeypatch.setattr(service.messagebox, "showwarning", lambda *a, **kw: None)
    monkeypatch.setattr(service.messagebox, "askyesnocancel", lambda *a, **kw: True)
    api.export_task_to_otr(task)
    assert otr.read_bytes() == original
    assert len(errors) == 1
    assert not any("Saved" in message for message in status)
