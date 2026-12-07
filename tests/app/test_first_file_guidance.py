"""Pure-logic tests for first-file guidance and model download error next steps (no Tk)."""
from __future__ import annotations

import errno
import socket
import ssl
import urllib.error
from pathlib import Path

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
