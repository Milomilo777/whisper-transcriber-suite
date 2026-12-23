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
