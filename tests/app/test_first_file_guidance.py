"""Pure-logic tests for first-file guidance and model download error next steps (no Tk)."""
from __future__ import annotations

import errno
import socket
import sqlite3
import ssl
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs.model_download import (
    ERROR_KIND_DISK_FULL,
    ERROR_KIND_NETWORK,
    ERROR_KIND_NOT_WRITABLE,
    ERROR_KIND_TLS,
    ERROR_KIND_UNKNOWN,
    classify_model_download_error,
    model_download_next_step,
)
from app.dialogs.quick_start import should_show_first_file_guidance
from core.history import HistoryDB
from core.model_manager import InsufficientDiskSpace, ModelDestinationNotWritable
from core.offline import OfflineModeError
from tests.timing import HANG_TIMEOUT


# ---------- first-file guidance decision -----------------------------------


def test_first_file_guidance_shows_for_new_user() -> None:
    assert should_show_first_file_guidance(
        {"first_file_guidance_done": False},
        has_finished_history=False,
        already_shown=False,
    ) is True


def test_first_file_guidance_shows_when_key_absent_for_new_user() -> None:
    assert should_show_first_file_guidance(
        {},
        has_finished_history=False,
        already_shown=False,
    ) is True


def test_first_file_guidance_hidden_when_user_has_finished_history() -> None:
    assert should_show_first_file_guidance(
        {"first_file_guidance_done": False},
        has_finished_history=True,
        already_shown=False,
    ) is False


def test_first_file_guidance_shown_at_most_once_in_session() -> None:
    assert should_show_first_file_guidance(
        {"first_file_guidance_done": False},
        has_finished_history=False,
        already_shown=True,
    ) is False


def test_first_file_guidance_never_repeats_after_persisted() -> None:
    assert should_show_first_file_guidance(
        {"first_file_guidance_done": True},
        has_finished_history=False,
        already_shown=False,
    ) is False


def test_history_has_finished_transcription(tmp_path: Path) -> None:
    with HistoryDB(tmp_path / "history.db") as db:
        assert db.has_finished_transcription() is False
        row_err = db.insert_transcription(file_path="failed.mp3")
        db.finish_transcription(row_err, status="error")
        row_cancel = db.insert_transcription(file_path="cancelled.mp3")
        db.finish_transcription(row_cancel, status="cancelled")
        assert db.has_finished_transcription() is False

        row_ok = db.insert_transcription(file_path="first.mp3")
        db.finish_transcription(row_ok, status="finished", output_paths=["first.srt"])
        assert db.has_finished_transcription() is True


def test_history_onboarding_check_does_not_wait_for_a_writer(tmp_path: Path) -> None:
    with HistoryDB(tmp_path / "history.db") as db, ThreadPoolExecutor() as pool:
        with db._write_lock:
            check = pool.submit(db.has_finished_transcription)
            assert check.result(timeout=HANG_TIMEOUT) is False


def test_history_onboarding_check_fails_fast_under_an_external_lock(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        db._conn.execute("PRAGMA journal_mode=DELETE").fetchone()
        with closing(sqlite3.connect(path)) as writer, ThreadPoolExecutor() as pool:
            writer.execute("BEGIN EXCLUSIVE")
            connect = sqlite3.connect
            timeouts = []

            def record_timeout(*args, **kwargs):
                timeouts.append(kwargs.get("timeout"))
                return connect(*args, **kwargs)

            monkeypatch.setattr(sqlite3, "connect", record_timeout)
            try:
                check = pool.submit(db.has_finished_transcription)
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    check.result(timeout=HANG_TIMEOUT)
                assert timeouts == [0.2]
            finally:
                writer.rollback()


def test_history_onboarding_waits_for_a_brief_external_lock(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        db._conn.execute("PRAGMA journal_mode=DELETE").fetchone()
        with closing(sqlite3.connect(path)) as writer, ThreadPoolExecutor() as pool:
            writer.execute("BEGIN EXCLUSIVE")
            reading = Event()
            connect = sqlite3.connect

            class Reader(sqlite3.Connection):
                def execute(self, *args, **kwargs):
                    reading.set()
                    return super().execute(*args, **kwargs)

            def patient_reader(*args, **kwargs):
                # The adjacent locked case exercises the real busy deadline.
                assert kwargs["timeout"] == 0.2
                kwargs.update(timeout=HANG_TIMEOUT, factory=Reader)
                return connect(*args, **kwargs)

            monkeypatch.setattr(sqlite3, "connect", patient_reader)
            check = pool.submit(db.has_finished_transcription)
            try:
                assert reading.wait(HANG_TIMEOUT)
                assert not check.done()
            finally:
                writer.rollback()
            assert check.result(timeout=HANG_TIMEOUT) is False


# ---------- model download error -> next step mapping ----------------------


@pytest.mark.parametrize(
    "kind",
    [
        ERROR_KIND_TLS,
        ERROR_KIND_NETWORK,
        ERROR_KIND_DISK_FULL,
        ERROR_KIND_NOT_WRITABLE,
        ERROR_KIND_UNKNOWN,
    ],
)
def test_every_error_kind_has_a_non_empty_next_step_sentence(kind: str) -> None:
    sentence = model_download_next_step(kind)
    assert isinstance(sentence, str) and sentence.strip()
    assert sentence.endswith(".")


def test_known_error_kinds_produce_distinct_next_steps() -> None:
    known = [
        ERROR_KIND_TLS,
        ERROR_KIND_NETWORK,
        ERROR_KIND_DISK_FULL,
        ERROR_KIND_NOT_WRITABLE,
        ERROR_KIND_UNKNOWN,
    ]
    sentences = [model_download_next_step(kind) for kind in known]
    assert len(set(sentences)) == len(known)


def test_model_permission_error_explains_where_to_change_folder():
    assert model_download_next_step(ERROR_KIND_NOT_WRITABLE) == "Choose a writable Model folder in Advanced settings."


def test_model_folder_prompt_labels_the_failed_folder(monkeypatch):
    from app.dialogs import model_download

    shown = []
    monkeypatch.setattr(model_download.messagebox, "askyesno", lambda title, msg, **kw: shown.append(msg) or False)
    assert not model_download.ModelDownloadDialog._handle_not_writable(SimpleNamespace(), "X:/test folder")
    assert shown == ["Could not write to:\n{folder}\n\nPick a different folder now?".format(folder="X:/test folder")]


@pytest.mark.parametrize("kind", ["", "something_else", "HTTP_999"])
def test_unknown_error_kind_falls_back_to_generic_sentence(kind: str) -> None:
    assert model_download_next_step(kind) == model_download_next_step(ERROR_KIND_UNKNOWN)


# ---------- model download error classification ----------------------------


def test_classify_tls_errors() -> None:
    cert_err = ssl.SSLCertVerificationError(1, "certificate verify failed")
    assert classify_model_download_error(cert_err) == ERROR_KIND_TLS
    assert classify_model_download_error(urllib.error.URLError(cert_err)) == ERROR_KIND_TLS
    assert classify_model_download_error(
        urllib.error.URLError("CERTIFICATE_VERIFY_FAILED")
    ) == ERROR_KIND_TLS
    wrapped = RuntimeError(
        "Model download (large-v3) failed: [SSL: CERTIFICATE_VERIFY_FAILED] "
        "unable to get local issuer certificate. Tried: huggingface.co."
    )
    assert classify_model_download_error(wrapped) == ERROR_KIND_TLS


def test_classify_network_errors() -> None:
    assert classify_model_download_error(OfflineModeError("offline")) == ERROR_KIND_NETWORK
    assert classify_model_download_error(ConnectionResetError("reset")) == ERROR_KIND_NETWORK
    assert classify_model_download_error(TimeoutError("timed out")) == ERROR_KIND_NETWORK
    assert classify_model_download_error(socket.gaierror(-2, "name not known")) == ERROR_KIND_NETWORK
    assert classify_model_download_error(
        RuntimeError("Could not reach huggingface.co: this computer is offline or blocked on this network.")
    ) == ERROR_KIND_NETWORK


def test_classify_disk_full_errors() -> None:
    assert classify_model_download_error(InsufficientDiskSpace("not enough space")) == ERROR_KIND_DISK_FULL
    assert classify_model_download_error(OSError(errno.ENOSPC, "No space left on device")) == ERROR_KIND_DISK_FULL
    assert classify_model_download_error(
        "Not enough free disk space for the model download"
    ) == ERROR_KIND_DISK_FULL


def test_classify_not_writable_errors() -> None:
    assert classify_model_download_error(ModelDestinationNotWritable("/opt/hub")) == ERROR_KIND_NOT_WRITABLE
    assert classify_model_download_error(PermissionError(errno.EACCES, "Access is denied")) == ERROR_KIND_NOT_WRITABLE
    assert classify_model_download_error("Model folder not writable") == ERROR_KIND_NOT_WRITABLE


def test_classify_file_in_use_is_not_not_writable() -> None:
    exc = PermissionError(errno.EACCES, "Sharing violation")
    setattr(exc, "winerror", 32)
    assert classify_model_download_error(exc) == ERROR_KIND_UNKNOWN


def test_classify_unknown_errors() -> None:
    assert classify_model_download_error(None) == ERROR_KIND_UNKNOWN
    assert classify_model_download_error("") == ERROR_KIND_UNKNOWN
    assert classify_model_download_error(OSError("generic os failure")) == ERROR_KIND_UNKNOWN
    assert classify_model_download_error(RuntimeError("unexpected failure")) == ERROR_KIND_UNKNOWN


@pytest.mark.parametrize("chosen", [(), ("C:/音声 files/گفتار.wav",)])
def test_guided_picker_starts_the_chosen_file_and_allows_cancel(monkeypatch, chosen) -> None:
    from app.app import App

    app = SimpleNamespace(nb=Mock(), t1=object(), fv=Mock(), add=Mock(),
                          _hide_first_file_bar=Mock())
    app.browse = lambda **kwargs: App.browse(app, **kwargs)
    monkeypatch.setattr("app.app.filedialog.askopenfilenames", lambda **kwargs: chosen)

    App._first_file_pick(app)

    app.nb.select.assert_called_once_with(app.t1)
    app._hide_first_file_bar.assert_not_called()
    if chosen:
        app.fv.set.assert_called_once_with(chosen[0])
        app.add.assert_called_once_with()
    else:
        app.fv.set.assert_not_called()
        app.add.assert_not_called()


def test_guided_picker_ignores_a_selection_after_shutdown(monkeypatch) -> None:
    from app.app import App

    app = SimpleNamespace(nb=Mock(), t1=object(), fv=Mock(), add=Mock(),
                          _hide_first_file_bar=Mock(), _closing=False)
    app.browse = lambda **kwargs: App.browse(app, **kwargs)

    def pick(**kwargs):
        app._closing = True
        return ("C:/audio.wav",)

    monkeypatch.setattr("app.app.filedialog.askopenfilenames", pick)
    App._first_file_pick(app)
    app.fv.set.assert_not_called()
    app.add.assert_not_called()


def test_regular_browse_only_fills_the_input(monkeypatch) -> None:
    from app.app import App

    app = SimpleNamespace(fv=Mock(), add=Mock())
    monkeypatch.setattr("app.app.filedialog.askopenfilenames", lambda **kwargs: ("C:/audio.wav",))
    App.browse(app)
    app.fv.set.assert_called_once_with("C:/audio.wav")
    app.add.assert_not_called()


@pytest.mark.parametrize("output", ["C:/音声 files/گفتار (1).srt", "C:/音声 files/گفتار.chapters.json"])
def test_only_the_first_saved_transcript_gets_a_result_action(monkeypatch, output) -> None:
    from app.app import App

    bar = Mock()
    app = SimpleNamespace(nb=object(), _closing=False, _awaiting_first_result=True,
                          _first_file_bar=bar, _ensure_first_file_bar=lambda: bar,
                          _hide_first_file_bar=bar.hide,
                          _task_json_output=App._task_json_output)
    app._show_first_file_guidance = lambda has_history: App._show_first_file_guidance(app, has_history)

    def unexpected_probe(path):
        pytest.fail(f"Result offer probed {path!r} on the UI thread")

    monkeypatch.setattr("app.app.os.path.isfile", unexpected_probe)
    App.offer_first_file_result(app, SimpleNamespace(file_path="audio.wav", output_paths=[]))
    App.offer_first_file_result(app, SimpleNamespace(file_path="audio.wav", output_paths=["audio.chapters.json"]))
    assert app._awaiting_first_result
    bar.hide.assert_not_called()
    bar.show_result.assert_not_called()
    saved = SimpleNamespace(file_path="C:/音声 files/گفتار.chapters.wav", output_paths=[output])
    App.offer_first_file_result(app, saved)
    assert app._first_file_result_task is saved
    bar.show_result.assert_called_once()
    # The next finished job ends the offer: it stood there after several more transcripts.
    App.offer_first_file_result(app, SimpleNamespace(output_paths=["other.srt"]))
    assert app._first_file_result_task is None
    bar.show_result.assert_called_once()
    bar.hide.assert_called_once()


def test_history_failure_does_not_show_onboarding_to_a_returning_user() -> None:
    from app.app import App

    history = Mock()
    history.has_finished_transcription.side_effect = OSError("History unavailable")
    assert App._has_finished_transcript(SimpleNamespace(queue=[], history=history))


@pytest.mark.parametrize("has_history", [False, True])
def test_result_finishing_before_onboarding_history_callback_is_settled(has_history) -> None:
    from app.app import App, TranscriptionTask

    bar = Mock()
    app = SimpleNamespace(nb=object(), _closing=False, _awaiting_first_result=True,
                          _first_file_bar=None, _first_file_result_task=None,
                          _ensure_first_file_bar=lambda: bar, _task_json_output=App._task_json_output)
    task = TranscriptionTask("audio.wav")
    task.status = "finished"
    task.output_paths = ["audio.srt"]
    app.queue = [task]
    App.offer_first_file_result(app, task)
    bar.show_result.assert_not_called()

    App._show_first_file_guidance(app, has_history)

    bar.show_pick.assert_not_called()
    assert bar.show_result.call_count == int(not has_history)
    assert app._first_file_result_task is (None if has_history else task)


@pytest.mark.parametrize("earlier_transcript", [False, True])
def test_first_file_history_read_distinguishes_earlier_history_from_current_result(
    tmp_path, monkeypatch, earlier_transcript,
) -> None:
    from app.app import App
    from core import history as history_module
    from core.task import TranscriptionTask

    bar = Mock()
    history = history_module.HistoryDB(tmp_path / "history.db")
    try:
        if earlier_transcript:
            monkeypatch.setattr(history_module.time, "time", lambda: 99)
            old = history.insert_transcription("previous.wav")
            history.finish_transcription(old, "finished", ["previous.srt"])

        # Persistence can finish in the same clock tick as the eligibility
        # cutoff, before the background read actually runs.
        monkeypatch.setattr(history_module.time, "time", lambda: 100)
        task = TranscriptionTask("first.wav")
        task.history_id = history.insert_transcription(task.file_path)
        task.output_paths = ["first.srt"]
        history.finish_transcription(task.history_id, "finished", task.output_paths)
        app = SimpleNamespace(history=history, nb=object(), _closing=False,
                              _awaiting_first_result=False, _first_file_result_task=task,
                              _first_file_history_before=100,
                              _ensure_first_file_bar=lambda: bar,
                              post_to_main=lambda callback: callback())
        app._has_finished_transcript = lambda: App._has_finished_transcript(app)
        app._show_first_file_guidance = lambda has_history: App._show_first_file_guidance(app, has_history)

        App._check_first_file_history(app)

        assert bar.show_result.call_count == int(not earlier_transcript)
        assert app._first_file_result_task is (None if earlier_transcript else task)
    finally:
        history.close()


@pytest.mark.parametrize("persisted", [False, True])
def test_first_result_offer_requires_the_finished_history_row(persisted) -> None:
    from app.app import TranscriptionTask
    from app.services.transcription_service import TranscriptionService

    task = TranscriptionTask("audio.wav")
    task.history_id = 1
    task.output_paths = ["audio.srt"]
    app = Mock()
    app.app_config = {}
    app.queue = []
    app.history.finish_transcription.return_value = persisted
    service = TranscriptionService(app)
    service._derive_transcript_stats = Mock(return_value=(0, 0.0))
    service._post_usage_stats = Mock()
    service.finish_task({"task": task})
    assert app.offer_first_file_result.call_count == int(persisted)
    if persisted:
        call_names = [call[0] for call in app.mock_calls]
        assert call_names.index("history.finish_transcription") < call_names.index("offer_first_file_result")


@pytest.mark.parametrize("resume_style", [None, "single", "bulk"])
def test_quick_start_sample_retry_does_not_consume_first_file_guidance(resume_style) -> None:
    from app.app import App, TranscriptionTask
    from app.services.transcription_service import (
        SmallerModelRetryPlan, TranscriptionService, prepare_smaller_model_retry_task,
    )

    sample = TranscriptionTask("sample.wav")
    sample.open_when_done = True
    plan = SmallerModelRetryPlan("faster_whisper", "small", "small")
    retry = prepare_smaller_model_retry_task(sample, plan)
    if resume_style is not None:
        retry.status = "error"
        queue = SimpleNamespace(queue=[], transcription_service=SimpleNamespace(ensure_worker_ready=lambda _: True),
                                _task_has_checkpoint=lambda _: True, _active_dup_in_queue=lambda _: False,
                                refresh=lambda: None)
        if resume_style == "single":
            App.resume_task(queue, retry)
        else:
            App._bulk_resume(queue, [retry])
        retry, = queue.queue
    retry.history_id = 1
    retry.output_paths = ["sample.retry.srt"]
    app = Mock()
    app.app_config = {}
    app.queue = []
    app.history.finish_transcription.return_value = True
    service = TranscriptionService(app)
    service._derive_transcript_stats = Mock(return_value=(0, 0.0))
    service._post_usage_stats = Mock()

    service.finish_task({"task": retry})

    app.open_sample_result.assert_called_once_with(retry, automatic=True)
    app.offer_first_file_result.assert_not_called()
    app.note_job_success.assert_not_called()


def test_pinned_host_block_and_legacy_gated_model_get_different_advice() -> None:
    assert classify_model_download_error(
        RuntimeError("Model download failed: HTTP 403. Tried: huggingface.co.")
    ) == ERROR_KIND_NETWORK
    assert classify_model_download_error(
        RuntimeError("Access denied (403): Hugging Face requires authentication or this is a gated model.")
    ) == ERROR_KIND_UNKNOWN


def test_windows_socket_denial_is_network_not_folder_permissions() -> None:
    error = PermissionError(errno.EACCES, "An attempt was made to access a socket in a way forbidden by its access permissions")
    error.winerror = 10013
    assert classify_model_download_error(error) == ERROR_KIND_NETWORK
    assert classify_model_download_error(
        RuntimeError(f"Model download failed: [WinError 10013] {error.strerror}. Tried: huggingface.co.")
    ) == ERROR_KIND_NETWORK


def test_posix_socket_denial_is_network_not_folder_permissions() -> None:
    error = urllib.error.URLError(PermissionError(errno.EACCES, "Permission denied"))
    assert classify_model_download_error(error) == ERROR_KIND_NETWORK
    assert classify_model_download_error(
        RuntimeError("Model download failed: [Errno 13] Permission denied. Tried: huggingface.co.")
    ) == ERROR_KIND_NETWORK


def test_explicit_download_error_outranks_unrelated_exception_context() -> None:
    try:
        raise ssl.SSLCertVerificationError(1, "certificate verify failed")
    except ssl.SSLCertVerificationError:
        try:
            raise InsufficientDiskSpace("Not enough space") from None
        except InsufficientDiskSpace as error:
            assert classify_model_download_error(error) == ERROR_KIND_DISK_FULL


def test_worker_routes_a_busy_model_file_away_from_folder_picker(monkeypatch) -> None:
    from app.dialogs import model_download

    error = PermissionError(errno.EACCES, "Access is denied", "model.bin")
    error.winerror = 32

    def busy(*args):
        raise error

    monkeypatch.setattr(model_download, "load_config", lambda: {})
    monkeypatch.setattr(model_download, "ensure_model", busy)
    dialog = SimpleNamespace(events=Queue(), cancel_event=None, not_writable_dir=None)
    model_download.ModelDownloadDialog._worker(dialog)
    assert dialog.not_writable_dir is None
    assert dialog.error
    assert dialog.events.get_nowait() == ("done", None)


def test_download_error_shows_one_step_and_redacts_the_details(monkeypatch) -> None:
    from app.dialogs import model_download

    def fail(*args):
        raise ssl.SSLCertVerificationError("certificate verify failed https://example.org/model?token=fixture")

    monkeypatch.setattr(model_download, "load_config", lambda: {})
    monkeypatch.setattr(model_download, "ensure_model", fail)
    showerror = Mock()
    monkeypatch.setattr(model_download.messagebox, "showerror", showerror)
    dialog = SimpleNamespace(events=Queue(), cancel_event=Event(), not_writable_dir=None, destroy=Mock())
    model_download.ModelDownloadDialog._worker(dialog)
    model_download.ModelDownloadDialog._poll(dialog)

    showerror.assert_called_once()
    args, kwargs = showerror.call_args
    assert args == ("Model setup failed", model_download_next_step(ERROR_KIND_TLS))
    assert kwargs["parent"] is dialog
    assert "https://example.org/model?<redacted>" in kwargs["detail"]
    assert "token=fixture" not in kwargs["detail"]
    dialog.destroy.assert_called_once_with()


def test_network_help_explains_manual_copy():
    text = model_download_next_step(ERROR_KIND_NETWORK)
    assert "another network" in text and "complete model folder" in text
