"""An independently saved page appears before the staged page is ready."""
import json

import pytest

from app.dialogs import share_page
from core.writers import html_transcript


@pytest.mark.parametrize("when", ["render", "alias_check"])
def test_share_page_cannot_overwrite_a_file_created_after_the_picker(tmp_path, monkeypatch, when):
    transcript = tmp_path / "report.json"
    segments = [{"start": 0, "end": 1, "text": "Minutes"}]
    transcript.write_text(json.dumps(segments), encoding="utf-8")
    page = tmp_path / "report.html"
    other = b"<p>Another editor's report</p>"
    build = html_transcript.build_page

    def choose(**kwargs):
        assert not page.exists()
        return str(page)

    def build_while_someone_else_saves(*args, **kwargs):
        with page.open("xb") as f:
            f.write(other)
        return build(*args, **kwargs)

    monkeypatch.setattr(share_page, "ask_options", lambda *a, **kw: (share_page.ACTION_SAVE, False))
    monkeypatch.setattr(share_page.filedialog, "asksaveasfilename", choose)
    monkeypatch.setattr(share_page.messagebox, "showerror", lambda *a, **kw: None)
    if when == "render":
        monkeypatch.setattr(html_transcript, "build_page", build_while_someone_else_saves)
    else:
        def arrive(*args, **kwargs):
            page.write_bytes(other)
            return False

        monkeypatch.setattr(share_page, "same_file", arrive)
    assert share_page.save_shareable_page(
        None, segments=segments, media_path=None, json_path=str(transcript),
    ) is None

    assert page.read_bytes() == other
    assert set(tmp_path.iterdir()) == {transcript, page}
