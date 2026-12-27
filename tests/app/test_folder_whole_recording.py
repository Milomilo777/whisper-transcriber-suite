"""A finished clip or an empty export cannot stand in for a full recording."""
import json

import pytest

from app.services.folder_scan import scan
from core.history import HistoryDB
from core.writers.json_writer import write


def finish(db, source, *outputs, options=None):
    row = db.insert_transcription(str(source), run_options=options)
    assert db.finish_transcription(row, "finished", [str(p) for p in outputs])


@pytest.mark.parametrize("bounds", [{"clip_start": 3.0}, {"clip_end": 1.0}])
@pytest.mark.parametrize("template", ["{base}.{ext}", "exports/{base}-fa.{ext}"])
def test_clip_does_not_return_through_json_fallback(tmp_path, bounds, template):
    source = tmp_path / "گفت‌وگو.wav"
    source.touch()
    out = tmp_path / template.format(base=source.stem, ext="json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(write([{"start": 3, "end": 4, "text": "نمی‌خواهم"}]), encoding="utf-8")
    config = {"output_filename_template": template}
    with HistoryDB(tmp_path / "history.db") as db:
        finish(db, source, out, options=bounds)
    with HistoryDB(tmp_path / "history.db") as db:
        result = scan([str(tmp_path)], history=db, config=config)
        assert result.selected() == [str(source)]
        assert not result.history_failed
        full = tmp_path / "مکمل.txt"
        full.write_text("نمی‌خواهم", encoding="utf-8")
        finish(db, source, full, options={"clip_start": 0.0})
        assert scan([str(tmp_path)], history=db, config=config).done == {str(source)}


def test_clip_txt_and_reused_output_name(tmp_path):
    source, out = tmp_path / "中文.wav", tmp_path / "中文.txt"
    source.touch()
    out.write_text("听见了", encoding="utf-8")
    with HistoryDB(tmp_path / "history.db") as db:
        finish(db, source, out)
        assert scan([str(tmp_path)], history=db).done == {str(source)}
        finish(db, source, out, options={"clip_end": 1.0})
        assert scan([str(tmp_path)], history=db).selected() == [str(source)]
        finish(db, source, out)
        assert scan([str(tmp_path)], history=db).done == {str(source)}


@pytest.mark.parametrize(("suffix", "body"), [
    (".txt", ""), (".txt", "\ufeff   \r\n"), (".srt", ""), (".json", "[]"),
    (".json", '{"segments":[]}'), (".json", '{"segments":[{"text":"  "}]}'),
    (".json", '[{"start":0,"end":1,"text":"  "}]'), (".json", "["),
    (".chapters.json", '[{"start":0,"end":1,"title":"المقدمة"}]'),
])
def test_empty_or_auxiliary_output_does_not_count(tmp_path, suffix, body):
    source, out = tmp_path / "صوت.wav", tmp_path / ("صوت" + suffix)
    source.touch()
    out.write_text(body, encoding="utf-8")
    without = scan([str(tmp_path)])
    with HistoryDB(tmp_path / "history.db") as db:
        finish(db, source, out)
        assert scan([str(tmp_path)], history=db).selected() == [str(source)]
        assert without.selected() == [str(source)]
        out.write_text(write([{"start": 0, "end": 1, "text": "كلمات"}])
                       if suffix.endswith(".json") else "1\n00:00:00,000 --> 00:00:01,000\nكلمات\n",
                       encoding="utf-8")
        assert scan([str(tmp_path)], history=db).done == {str(source)}


@pytest.mark.parametrize("wrapper", [True, False])
def test_blank_json_needs_at_least_one_spoken_cue(tmp_path, wrapper):
    source, out = tmp_path / "bài.wav", tmp_path / "bài.json"
    source.touch()
    cues = [{"start": 0, "end": 1, "text": "  "}]
    for expected in ([str(source)], []):
        out.write_text(json.dumps({"segments": cues} if wrapper else cues), encoding="utf-8")
        assert scan([str(tmp_path)]).selected() == expected
        cues.append({"start": 2, "end": 3, "text": "bài học"})


def test_unknown_history_or_another_sources_clip_cannot_hide_recording(tmp_path):
    source = tmp_path / "ไทย.wav"
    other = tmp_path / "ไทย.mp3"
    source.touch()
    other.touch()
    out = source.with_suffix(".json")
    out.write_text(write([{"start": 0, "end": 1, "text": "ทดสอบ"}]), encoding="utf-8")
    with HistoryDB(tmp_path / "history.db") as db:
        finish(db, source, out, options={"clip_end": 1.0})
        assert not scan([str(tmp_path)], history=db).done
    failed = scan([str(tmp_path)], history=db)
    assert failed.history_failed and not failed.done


@pytest.mark.parametrize(("suffix", "body"), [
    (".vtt", "WEBVTT\n"), (".srt", "1\n00:00:00,000 --> 00:00:02,000\n\n"),
    (".tsv", "start\tend\ttext\n"), (".wav", "other"),
])
def test_header_or_nontranscript_alone_is_not_speech(tmp_path, suffix, body):
    source = tmp_path / "中文.wav"
    source.touch()
    out = tmp_path / ("output" + suffix)
    out.write_text(body, encoding="utf-8")
    with HistoryDB(tmp_path / "history.db") as db:
        finish(db, source, out)
        assert not scan([str(tmp_path)], history=db).done


@pytest.mark.parametrize("fmt", ["ass", "lrc", "md", "otr", "elan"])
def test_header_only_writer_needs_evidence_of_speech(tmp_path, fmt):
    from core.writers import extension_for, get_writer

    source = tmp_path / "工房.wav"
    source.touch()
    out = source.with_suffix("." + extension_for(fmt))
    writer = get_writer(fmt)
    with HistoryDB(tmp_path / "history.db") as db:
        out.write_text(writer([], str(source)), encoding="utf-8")
        finish(db, source, out)
        assert not scan([str(tmp_path)], history=db).done
        out.write_text(writer([{"text": "文字", "start": 0, "end": 2}], str(source)), encoding="utf-8")
        row = db.insert_transcription(str(source))
        assert db.finish_transcription(row, "finished", [str(out)], word_count=1)
        assert scan([str(tmp_path)], history=db).done == {str(source)}


def test_unicode_space_is_not_transcribed_speech(tmp_path):
    source = tmp_path / "คำพูด.wav"
    source.touch()
    out = source.with_suffix(".txt")
    out.write_text("\u3000\u00a0", encoding="utf-8")
    with HistoryDB(tmp_path / "history.db") as db:
        finish(db, source, out)
        assert not scan([str(tmp_path)], history=db).done


def test_unclaimed_json_age(tmp_path):
    import os

    source = tmp_path / "درس‌中文.wav"
    source.touch()
    out = source.with_suffix(".json")
    out.write_text('[{"start":0,"end":1,"text":"سلام"}]', encoding="utf-8")
    os.utime(out, (1600000000,) * 2)
    for delta in (-1, 0, 1):
        os.utime(source, (1600000000 + delta,) * 2)
        assert scan([str(tmp_path)]).selected() == ([str(source)] if delta > 0 else [])


def test_docx_body(tmp_path):
    from docx import Document
    from app.services.folder_scan import readable_transcript

    out = tmp_path / "中文.docx"
    doc = Document()
    doc.add_paragraph("  ")
    doc.save(out)
    assert not readable_transcript(str(out))
    doc.add_paragraph("می‌روم")
    doc.save(out)
    assert readable_transcript(str(out))
    out.write_bytes(out.read_bytes()[:128])
    assert not readable_transcript(str(out))
    from core.writers.docx_writer import write_bytes
    out.write_bytes(write_bytes([], "talk.wav"))
    assert not readable_transcript(str(out))


@pytest.mark.parametrize("ext,body,valid", [
    ("srt", b"caf\xe9", True), ("vtt", "سلام".encode("cp1256"), True),
    ("srt", b"\xff\x00", False), ("srt", b"\x01\xe9", False),
    ("srt", b" ", False), ("srt", b"\x01", False),
])
def test_legacy_cue(tmp_path, ext, body, valid):
    from app.domain.last_result import newest_result
    from app.services.folder_scan import readable_transcript

    out = tmp_path / ("درس‌اول." + ext)
    out.write_bytes((b"WEBVTT\n\n" if ext == "vtt" else b"1\n") +
                    b"00:00:00.000 --> 00:00:01.000\n" + body)
    row = dict(file_path="talk.wav", status="finished", output_paths=[str(out)])
    assert readable_transcript(str(out)) is valid
    assert bool(newest_result([row])) is valid
    out.write_bytes(b"garbage --> data\n\xff")
    assert not readable_transcript(str(out))


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
@pytest.mark.parametrize("ext", ["srt", "vtt"])
def test_unicode_subtitle_after_restart(tmp_path, encoding, ext):
    from app.domain.last_result import newest_result

    source = tmp_path / "می‌روم.wav"
    source.touch()
    out = source.with_suffix("." + ext)
    cue = ("WEBVTT\n\n" if ext == "vtt" else "1\n") + "00:00:00.000 --> 00:00:01.000\n"
    out.write_text(cue + "می‌روم 中文", encoding=encoding)
    with HistoryDB(tmp_path / "history.db") as db:
        finish(db, source, out)
    with HistoryDB(tmp_path / "history.db") as db:
        assert newest_result(db.list_transcriptions())
        assert scan([str(tmp_path)], history=db).done == {str(source)}
        out.write_text(cue + "中文\0", encoding=encoding)
        assert not newest_result(db.list_transcriptions())
        assert not scan([str(tmp_path)], history=db).done


def test_handwritten_clock(tmp_path):
    from app.services.folder_scan import readable_transcript

    out = tmp_path / "中文.srt"
    out.write_text("1\n۰۰:۰۰:۰۰ --> ۰۰:۰۰:۰۱\nمی‌روم", encoding="utf-8")
    assert readable_transcript(str(out))


def test_word_history_without_count(tmp_path):
    from core.writers.docx_writer import write_bytes

    source = tmp_path / "درس‌اول.wav"
    source.touch()
    out = source.with_suffix(".docx")
    with HistoryDB(tmp_path / "history.db") as db:
        out.write_bytes(write_bytes([], str(source)))
        finish(db, source, out)
        assert not scan([str(tmp_path)], history=db).done
        out.write_bytes(write_bytes([dict(start=0, end=1, text="字")], str(source)))
        assert scan([str(tmp_path)], history=db).done == {str(source)}
