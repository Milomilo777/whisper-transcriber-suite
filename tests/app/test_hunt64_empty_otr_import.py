"""Empty parser output must not silently replace a corrected subtitle file."""
from app.services import integrations_service as service
from tests.core.test_otranscribe_save_safety import integration  # noqa: F401


def test_invalid_otr_body_preserves_selected_srt(integration, monkeypatch):
    api, _, srt, logs, status, errors = integration
    before = srt.read_bytes()
    damaged = srt.with_suffix(".otr")
    damaged.write_text('{"text": ["damaged"], "media-time": 2}', encoding="utf-8")
    monkeypatch.setattr(service.filedialog, "askopenfilename", lambda **kw: str(damaged))
    monkeypatch.setattr(service.filedialog, "asksaveasfilename", lambda **kw: str(srt))

    api.import_otr_to_srt()

    assert srt.read_bytes() == before
    assert not logs and not status
    assert errors
