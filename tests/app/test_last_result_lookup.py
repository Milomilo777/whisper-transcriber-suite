"""Which earlier transcription the result card shows after a restart. No Tk."""
from __future__ import annotations

import inspect

from app.app import App
from app.domain.last_result import newest_result
from app.domain.task_outputs import task_transcript_language


def _row(tmp_path, name: str, *, text: str = "hello", kind: str = "srt", **fields):
    out = tmp_path / f"{name}.{kind}"
    if text is not None:
        out.write_text(text, encoding="utf-8")
    return {"file_path": str(tmp_path / f"{name}.mp3"), "status": "finished", "task": "transcribe",
            "language": "fa", "output_paths": [str(out)], "run_options": {}} | fields


def test_the_newest_finished_row_with_its_files(tmp_path):
    rows = [_row(tmp_path, "failed", status="error"), _row(tmp_path, "گفتار"), _row(tmp_path, "older")]
    task, files = newest_result(rows)
    assert task.file_path == str(tmp_path / "گفتار.mp3") and task.status == "finished"
    assert files == task.output_paths == [str(tmp_path / "گفتار.srt")]
    assert task_transcript_language(task) == "fa"


def test_a_row_without_a_transcript_on_disk_gives_way_to_an_older_one(tmp_path):
    gone = _row(tmp_path, "gone", text=None)
    silent = _row(tmp_path, "silent", text="[]", kind="json")
    sidecar = _row(tmp_path, "sidecar.chapters", kind="json")
    unknown = _row(tmp_path, "unknown", output_paths=None)
    task, _files = newest_result([gone, silent, sidecar, unknown, _row(tmp_path, "older")])
    assert task.file_path.endswith("older.mp3")
    assert newest_result([gone, silent, sidecar, unknown]) is None
    assert newest_result([]) is None


def test_a_file_deleted_later_is_not_listed(tmp_path):
    row = _row(tmp_path, "talk")
    row["output_paths"].append(str(tmp_path / "talk.vtt"))
    _task, files = newest_result([row])
    assert files == [str(tmp_path / "talk.srt")]


def test_a_job_from_a_phone_is_not_shown(tmp_path):
    assert newest_result([_row(tmp_path, "phone", run_options={"server_job_kind": "upload"})]) is None


def test_a_translation_is_opened_as_english(tmp_path):
    task, _files = newest_result([_row(tmp_path, "talk", task="translate")])
    assert task_transcript_language(task) == "en"


def test_the_look_at_start_is_off_the_window_thread():
    assert "self._look_for_last_result" in inspect.getsource(App.__init__)
    assert "safe_thread(self._load_last_result" in inspect.getsource(App._look_for_last_result)


def test_short_and_blank_exports(tmp_path):
    from core.writers import WRITERS, BINARY_WRITERS
    for kind in (*WRITERS, *BINARY_WRITERS, "html"):
        assert newest_result([_row(tmp_path, "blank", kind=kind, text="")]) is None
        assert newest_result([_row(tmp_path, "spaces", kind=kind, text=" \n\t   ")]) is None
    for text in ("I", "Hi\n", "字", "م", "می‌روم", "[]"):
        assert newest_result([_row(tmp_path, "短", kind="txt", text=text)])
    assert newest_result([_row(tmp_path, "silent", kind="JSON", text="\ufeff[ \n ]\n")]) is None
    assert newest_result([_row(tmp_path, "ok", kind="json", text='[{"text":"字"}]')])


def test_empty_text_writer_headers_are_not_transcripts(tmp_path):
    from core.writers import WRITERS, extension_for

    for name, write in WRITERS.items():
        kind = extension_for(name)
        assert newest_result([_row(tmp_path, "talk", kind=kind, text=write([], "talk.mp3"))]) is None, name
        body = write([dict(start=0, end=1, text="字")], "talk.mp3")
        assert newest_result([_row(tmp_path, "talk", kind=kind, text=body)]), name


def test_content_crossing_read_boundary(tmp_path):
    assert newest_result([_row(tmp_path, "long", kind="ass", text=" " * 4093 + "Dialogue: 字")])
    assert newest_result([_row(tmp_path, "long", kind="txt", text=" " * 4096 + "字")])
    assert newest_result([_row(tmp_path, "long", kind="json", text="[" + " " * 8192 + "]")]) is None
    assert newest_result([_row(tmp_path, "long", kind="md", text="# " + "字" * 4096 + "\n\nHi")])


def test_empty_rows_and_word_headers(tmp_path):
    from core.writers.docx_writer import write_bytes

    older = _row(tmp_path, "中文")
    for kind, blank, spoken in [
        ("json", b'[{"text":" "}]', '[{"text":"می‌روم"}]'.encode()),
        ("docx", write_bytes([], "talk.wav"),
         write_bytes([dict(start=0, end=1, text="字")], "talk.wav")),
    ]:
        row = _row(tmp_path, "latest", kind=kind, text=None)
        path = tmp_path / ("latest." + kind)
        path.write_bytes(blank)
        assert newest_result([row, older])[1] == older["output_paths"]
        path.write_bytes(spoken)
        assert newest_result([row, older])[1] == row["output_paths"]
