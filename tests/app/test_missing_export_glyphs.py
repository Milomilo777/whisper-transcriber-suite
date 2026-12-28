"""Only a missing glyph in a saved file needs a warning."""
import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import app as gui
from app.domain.status_line import problem_line
from app.services import subbed_video
from core import burn_subs, transcriber
from core.writers import pdf_fonts


def test_pdf_checks_the_actual_truetype_face(monkeypatch):
    import reportlab
    from core.writers import pdf_writer

    vera = Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"
    chain = pdf_fonts.FontChain([pdf_fonts.SystemFont(str(vera), None)])
    monkeypatch.setattr(pdf_fonts, "default_chain", lambda: chain)
    assert chain.base and not getattr(pdf_writer.write_bytes([{"text": "Café"}]), "missing_glyphs", False)
    assert getattr(pdf_writer.write_bytes([{"text": "가"}]), "missing_glyphs", False)


@pytest.mark.parametrize("word,missing", [("Cafe\u0301 γ → \u200d\ufe0f", False), ("字字", True), ("ಕ", True)])
def test_pdf_warns_once_after_save(tmp_path, monkeypatch, word, missing):
    monkeypatch.setattr(pdf_fonts, "default_chain", lambda: pdf_fonts.FontChain([]))
    logs = []
    task = SimpleNamespace(file_path="talk.mp4")
    paths = transcriber._write_task_outputs(task, str(tmp_path / "talk"), [{"text": word}] * 2,
                                            task.file_path, ["pdf"], log_cb=logs.append)
    assert Path(paths[0]).read_bytes().startswith(b"%PDF")
    assert sum("boxes" in (problem_line(line) or "") for line in logs) == int(missing)


def test_pdf_warns_even_if_another_format_fails(tmp_path, monkeypatch):
    from core.writers import BINARY_WRITERS
    monkeypatch.setattr(pdf_fonts, "default_chain", lambda: pdf_fonts.FontChain([]))
    monkeypatch.setitem(BINARY_WRITERS, "docx", lambda *_: int("broken"))
    logs = []
    task = SimpleNamespace(file_path="talk.mp4")
    with pytest.raises(RuntimeError, match="docx"):
        transcriber._write_task_outputs(task, str(tmp_path / "talk"), [{"text": "字"}],
                                        task.file_path, ["pdf", "docx"], log_cb=logs.append)
    assert (tmp_path / "talk.pdf").exists() and sum("PDF" in line for line in logs) == 1


@pytest.mark.parametrize("failed", [True, False])
def test_video_warns_only_after_exhausting_fallback(tmp_path, monkeypatch, failed):
    media, srt, output = (tmp_path / name for name in ("talk.mp4", "talk.srt", "out.mp4"))
    media.write_bytes(b"original")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\n字\n", encoding="utf-8")
    monkeypatch.setattr(burn_subs, "probe_media", lambda _: burn_subs.MediaInfo(1, True, "aac"))
    monkeypatch.setattr(burn_subs, "bundled_binary", lambda name: name)
    monkeypatch.setattr(burn_subs, "_journal_dir", lambda: str(tmp_path / "journal"))

    def encode(cmd, **kw):
        Path(cmd[-1]).write_bytes(b"encoded")
        log = b"Glyph 0x5B57 not found, selecting one more font\n"
        if failed:
            log += b"[Parsed_subtitles_1 @ 0000] fontselect: failed to find any fallback with glyph 0x5B57 for font: (Arial, 400, 0)\n"
        err = b" " * 4000 + b"\n" + log + b" " * 9000
        return SimpleNamespace(stdout=io.BytesIO(), stderr=io.BytesIO(err), poll=lambda: 0, returncode=0)

    monkeypatch.setattr(burn_subs.subprocess, "Popen", encode)
    monkeypatch.setattr(gui.desktop_alert, "burn_done", lambda *args: None)
    path = burn_subs.burn(str(media), str(srt), str(output))
    assert output.read_bytes() == b"encoded"
    logs = []
    app = SimpleNamespace(log=logs.append, _open_folder=lambda *a, **kw: None, refresh_download_queue=lambda: None)
    gui.App._burn_subs_done(app, path)
    assert sum("boxes" in line.person for line in logs) == int(failed)
    logs.clear()
    subbed_video.end_chain(app, SimpleNamespace(), "finished", burned=path)
    assert sum("boxes" in line.person for line in logs) == int(failed)
