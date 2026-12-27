"""Recording-derived suggestions fit the native Save panel."""
import unicodedata
from types import SimpleNamespace

import pytest

from app.dialogs import share_page, short_subtitles


@pytest.mark.parametrize("suffix", [".short.srt", ".html"])
@pytest.mark.parametrize("stem", ["é" * 120 + "xxxxxx", "می‌روم", "你好" * 60, "e\u0301" * 120])
def test_save_suggestion(monkeypatch, suffix, stem):
    names = []
    monkeypatch.setattr(share_page.filedialog, "asksaveasfilename",
                        lambda **kw: names.append(kw["initialfile"]))
    path = stem + ".json"
    if suffix == ".html":
        monkeypatch.setattr(share_page, "ask_options", lambda *a, **k: ("save", False))
        share_page.save_shareable_page(None, segments=[{"text": "hello"}], json_path=path, media_path=None)
    else:
        short_subtitles.run(SimpleNamespace(_closing=False, json_path=path), None, export=True)
    name, = names
    assert len(unicodedata.normalize("NFD", name).encode()) <= 240
    assert name.endswith(suffix)
    prefix = name[:-len(suffix)]
    assert prefix and stem.startswith(prefix)
    assert prefix == stem or len(prefix) >= 70
    assert not prefix.endswith("e")


def test_other_save_dialogs(monkeypatch):
    from app import app
    from app.dialogs import transcript_viewer as viewer, translate_subtitles
    from app.services.integrations_service import IntegrationsService

    names = []
    stem = "é" * 120 + "xxxxxx"
    obj = SimpleNamespace(json_path=stem + ".json", segments=[dict(text="Hi", start=0, end=1)],
                          _closing=False, _clip_cancel=None, _clip_row=SimpleNamespace(grid_remove=lambda: None))
    monkeypatch.setattr(viewer.filedialog, "asksaveasfilename", lambda **kw: names.append(kw["initialfile"]))
    monkeypatch.setattr(viewer.tk, "StringVar", lambda *a: None)
    monkeypatch.setattr(viewer.filedialog, "askopenfilename", lambda **kw: stem + ".otr")
    monkeypatch.setattr(app, "task_srt_output", lambda task: "a.srt")
    app.App._burn_subs_for(obj, SimpleNamespace(file_path=stem + ".wav"))
    IntegrationsService.import_otr_to_srt(SimpleNamespace(app=None))
    draft = SimpleNamespace(suggested_name=stem + ".zh-Hans.vtt")
    translate_subtitles.Editor._save_as(SimpleNamespace(draft=draft), False, snapshot=True)
    viewer.TranscriptViewer._export_paragraphs(obj, "txt")
    viewer.TranscriptViewer._export_document(obj, "srt")
    viewer.TranscriptViewer._choose_clip_file(obj, "", 0, 1, ["mp4"])
    assert len(names) == 6
    assert names[2].startswith("snapshot-")
    for name, ending in zip(names, ["-subbed.mp4", ".srt", ".zh-Hans.vtt", ".paragraphs.txt", ".srt", " 00.00.00-00.00.01"]):
        assert name.endswith(ending)
        assert len(unicodedata.normalize("NFD", name).encode()) <= 240
