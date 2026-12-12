"""A target that appears during the conversion was never approved for replacement."""
from app.services import integrations_service as service
from tests.core.test_otranscribe_save_safety import integration  # noqa: F401


def test_import_preserves_srt_appearing_after_the_dialog(integration, monkeypatch):
    api, _, source, logs, status, errors = integration
    original = source.with_suffix(".otr")
    original.write_text(service.srt_to_otr(str(source)), encoding="utf-8")
    target = source.with_name("review.srt")
    assert not target.exists()
    monkeypatch.setattr(service.filedialog, "askopenfilename", lambda **kw: str(original))
    monkeypatch.setattr(service.filedialog, "asksaveasfilename", lambda **kw: str(target))
    render = service.otr_to_srt
    edited = b"1\n00:00:00,000 --> 00:00:02,000\nHand-corrected words\n"

    def save_in_another_window(path):
        text = render(path)
        target.write_bytes(edited)
        return text

    monkeypatch.setattr(service, "otr_to_srt", save_in_another_window)
    api.import_otr_to_srt()
    assert target.read_bytes() == edited
    saved = target.with_name("review (1).srt")
    assert "COMPLETE SPOKEN WORDS" in saved.read_text(encoding="utf-8")
    assert logs[-1] == f"Wrote {saved}" and saved.name in status[-1] and not errors
