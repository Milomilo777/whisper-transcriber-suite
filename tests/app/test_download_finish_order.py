"""Save-first orderings in DownloadService (AGENTS.md: history before reports)."""
from types import SimpleNamespace

from app.domain.tasks import VideoDownloadTask
from app.services.download_service import DownloadService


def _app(order):
    class History:
        def finish_download(self, *args, **kwargs):
            order.append("history")
            return True

    return SimpleNamespace(
        history=History(),
        app_config={},
        download_queue=[],
        download_current=None,
        log=lambda line: order.append(f"log:{line}"),
    )


def test_history_row_closes_before_the_downloaded_line(tmp_path):
    """The ✓ Downloaded line (and any success cue) must not run before the
    durable history row is written: a locked history.db must not leave the
    user celebrating a download whose record then reads "interrupted"."""
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"x" * 2048)
    order: list[str] = []
    app = _app(order)
    svc = DownloadService(app)
    task = VideoDownloadTask("https://example.com/c", str(tmp_path), "Audio and video -> mp4", {})
    task.status = "running"
    task.history_id = 1

    svc._finish(task, "finished", str(media))

    assert order[0] == "history", order
    assert any("Downloaded" in entry for entry in order[1:]), order


def test_history_row_closes_before_the_transcribing_line(tmp_path):
    """The "-> Now transcribing" report also follows the history write (the
    enqueue attempt itself must come first: its failure decides the row's
    recorded status)."""
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"x" * 2048)
    order: list[str] = []
    app = _app(order)
    app.app_config["auto_transcribe_after_download"] = True

    def enqueue(file_path, language, source_download=None):
        order.append("enqueue")

    app.enqueue_transcription_from_download = enqueue
    svc = DownloadService(app)
    task = VideoDownloadTask("https://example.com/c", str(tmp_path), "Audio and video -> mp4", {})
    task.status = "running"
    task.history_id = 1

    svc._finish(task, "finished", str(media))

    assert order[:2] == ["enqueue", "history"], order
    assert any(entry.startswith("log:✓ Downloaded") for entry in order), order
    assert order[-1] == "log:-> Now transcribing: clip.mp4", order


def test_a_failed_transcription_start_is_still_reported(tmp_path):
    """The reorder must not swallow the reason: when the transcription
    hand-off raises, the row ends as an error AND the log says why (after
    the history row is durable)."""
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"x" * 2048)
    order: list[str] = []
    app = _app(order)
    app.app_config["auto_transcribe_after_download"] = True

    def enqueue(*_a, **_k):
        raise RuntimeError("no worker")

    app.enqueue_transcription_from_download = enqueue
    svc = DownloadService(app)
    task = VideoDownloadTask("https://example.com/c", str(tmp_path), "Audio and video -> mp4", {})
    task.status = "running"
    task.history_id = 1

    svc._finish(task, "finished", str(media))

    assert task.status == "error"
    assert order[0] == "history", order
    assert any("could not be started" in entry for entry in order), order


def test_a_missing_history_row_is_reported_and_the_saved_file_still_announced(tmp_path):
    """The history failure is logged first; the file is on disk, so the person
    still gets the Downloaded line instead of only an error."""
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"saved")
    order = []
    app = _app(order)
    app.history.finish_download = lambda *a, **k: False
    task = VideoDownloadTask("https://example.com/c", str(tmp_path), "Audio and video -> mp4", {})
    task.status = "running"
    task.history_id = 1

    DownloadService(app)._finish(task, "finished", str(media))

    assert media.read_bytes() == b"saved"
    failed = [i for i, entry in enumerate(order) if "history record update failed" in entry]
    announced = [i for i, entry in enumerate(order) if "Downloaded" in entry]
    assert failed and announced, order
    assert failed[0] < announced[0], order
