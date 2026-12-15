"""The other recording in the folder has a shared prefix and a different title."""
from app.domain.tasks import VideoDownloadTask
from app.services.download_service import DownloadService
from tests.core.test_auto_transcribe_wiring import _FakeApp


def test_missing_lecture_two_does_not_submit_lecture_twenty_three(tmp_path):
    app = _FakeApp(auto=True)
    task = VideoDownloadTask("https://example.invalid/2", str(tmp_path), "MP4", {},
                             title="Lecture 2")
    task.status = "running"
    app.download_current = task
    original = tmp_path / "Lecture 2.mp4"
    original.write_bytes(b"download")
    task.start_time = original.stat().st_mtime
    moved = tmp_path / "archive"
    moved.mkdir()
    original.rename(moved / original.name)
    (tmp_path / "Lecture 23.mp4").write_bytes(b"another recording")

    DownloadService(app)._finish(task, "finished", str(original))

    assert app.enqueued == []
    assert task.saved_path is None
    assert task.status == "error"


def test_recovery_keeps_the_planned_number_separate_from_title_digits(tmp_path):
    service = DownloadService(_FakeApp(auto=True))
    task = VideoDownloadTask("https://example.invalid/2", str(tmp_path), "MP4", {},
                             title="Lecture 2")
    task.name_number = 3
    parsed = str(tmp_path / "Lecture 2 (3).webm")
    for name in ("Lecture 23.mp4", "Lecture 2.mp4", "Lecture 2 (1).mp4"):
        (tmp_path / name).write_bytes(b"another recording")
    assert service._recover_saved_path(task, parsed) is None
    actual = tmp_path / "Lecture 2 (3).mp4"
    actual.write_bytes(b"video")
    assert service._recover_saved_path(task, parsed) == str(actual)


def test_plain_download_cannot_claim_a_different_numbered_copy(tmp_path):
    service = DownloadService(_FakeApp(auto=True))
    task = VideoDownloadTask("https://example.invalid/2", str(tmp_path), "MP4", {},
                             title="Lecture 2")
    parsed = str(tmp_path / "Lecture 2.webm")
    (tmp_path / "Lecture 2 (1).mp4").write_bytes(b"another recording")
    assert service._recover_saved_path(task, parsed) is None
    actual = tmp_path / "Lecture 2.mp4"
    actual.write_bytes(b"video")
    assert service._recover_saved_path(task, parsed) == str(actual)
