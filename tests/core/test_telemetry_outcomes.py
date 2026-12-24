"""Closed usage facts of finished, cancelled and download-failure rows (2.7.0)."""
from __future__ import annotations

import json
import os
import types
from pathlib import Path
from typing import Any

import pytest

from core import failure_clue as clue
from core import stats, transcriber, vad_window
from core._errors import PublicationChanged, classify_source_change
from core.task import TranscriptionTask

FACTS = {
    "device": "cuda", "compute_type": "int8", "progress_pct": 40, "last_stage": "transcribe",
    "input_duration_bucket": "lt1h", "cancel_reason": "user", "model_choice": "advisor",
    "source_change": "folder", "input_origin": "slice", "empty_reason": "silent_audio",
    "download_error": "tls", "recovered": "cuda_compute_reduced", "run_id": "0" * 16, "classifier_version": "2",
}


def _row(status: str, words: int = 0, **clues: Any) -> dict[str, str]:
    return stats.build_stats_payload(
        model="tiny", language="en", audio_duration=1, transcription_time=1, status=status,
        word_count=words, failure_clue={**FACTS, **clues})


def _extra(row: dict[str, str]) -> set[str]:
    return set(row) - clue.BASE_FIELDS


def test_each_status_carries_only_its_own_facts() -> None:
    assert _extra(_row("cancelled")) == {
        "device", "compute_type", "progress_pct", "last_stage", "input_duration_bucket", "cancel_reason",
        "model_choice"}
    assert _extra(_row("finished")) == {
        "device", "compute_type", "model_choice", "source_change", "empty_reason", "recovered", "run_id",
        "classifier_version"}
    error = _extra(_row("error"))
    assert {"device", "input_origin", "source_change", "model_choice", "recovered"} <= error
    assert not {"cancel_reason", "empty_reason", "download_error"} & error


def test_empty_reason_needs_a_run_without_words() -> None:
    assert _row("finished", 0)["empty_reason"] == "silent_audio"
    assert "empty_reason" not in _row("finished", 3)


@pytest.mark.parametrize("field", ["cancel_reason", "model_choice", "source_change", "input_origin", "empty_reason"])
def test_free_text_never_passes(field: str) -> None:
    for status in ("finished", "cancelled", "error"):
        assert "secret" not in json.dumps(_row(status, **{field: "C:/secret.wav"}))


STAMP = (1, 2, 3, 4, 5, 6)


@pytest.mark.parametrize(("expected", "media", "folder", "result"), [
    (STAMP, (1, 2, 3, 4), (5, 6), None),
    (STAMP, (1, 2, 3, 9), (5, 6), "content"),
    (STAMP, (1, 9, 3, 4), (5, 6), "content"),
    (STAMP, FileNotFoundError(), (5, 6), "missing"),
    (STAMP, PermissionError(), (5, 6), "unreadable"),
    (STAMP, (1, 2, 3, 4), (5, 7), "folder"),
    (STAMP, FileNotFoundError(), FileNotFoundError(), "folder"),
    (STAMP, FileNotFoundError(), NotADirectoryError(), "folder"),
    (STAMP, PermissionError(), PermissionError(), "unreadable"),
    ((), (1, 2, 3, 4), (5, 6), "unreadable"),
])
def test_source_change_classes(expected: Any, media: Any, folder: Any, result: str | None) -> None:
    assert classify_source_change(expected, media, folder) == result


def test_publication_check_names_the_change(tmp_path: Path) -> None:
    media = tmp_path / "a.wav"
    media.write_bytes(b"1")
    stamp = transcriber._publication_stamp(str(media))
    transcriber._check_publication(str(media), stamp)
    media.write_bytes(b"other")
    assert transcriber._source_change_kind(str(media), stamp) == "content"
    os.remove(media)
    assert transcriber._source_change_kind(str(media), stamp) == "missing"
    with pytest.raises(PublicationChanged) as changed:
        transcriber._check_publication(str(media), (*stamp[:5], stamp[5] + 1))
    assert changed.value.change == "folder"
    assert clue.worker_clue(changed.value, site="worker.output")["source_change"] == "folder"


def test_input_origin_only_on_decode_failures() -> None:
    task = TranscriptionTask("a.wav")
    transcriber._note_input_origin(task, "a.wav", "a.wav", "vocals")
    assert task._telemetry_input_origin is None
    transcriber._note_input_origin(task, "a.wav", "b.wav", "denoised")
    assert clue.worker_clue(ValueError(), task, site="worker.decode")["input_origin"] == "denoised"
    assert "input_origin" not in clue.worker_clue(ValueError(), task, site="worker.output")


@pytest.mark.parametrize(("after_vad", "peak", "reason"), [
    (0.0, 0.0, "silent_audio"), (0.0, 0.5, "no_speech_detected"), (0.0, None, "no_speech_detected"),
    (3.0, 0.0, "no_text"), (None, None, "no_text"),
])
def test_empty_reason_classes(monkeypatch: pytest.MonkeyPatch, after_vad: Any, peak: Any, reason: str) -> None:
    monkeypatch.setattr(vad_window, "last_peak", lambda: peak)
    task = TranscriptionTask("a.wav")
    transcriber._remember_empty_reason(task, types.SimpleNamespace(duration_after_vad=after_vad))
    assert task._telemetry_empty_reason == reason


def test_vad_peak_is_per_block() -> None:
    np = pytest.importorskip("numpy")
    model = vad_window.WindowedVadModel(lambda audio, *a, **k: audio)
    with vad_window.windowed_vad(0):
        assert vad_window.last_peak() is None
        model(np.array([0.1, -0.7] * 512, dtype="float32"))
        assert vad_window.last_peak() == pytest.approx(0.7)
    with vad_window.windowed_vad(0):
        assert vad_window.last_peak() is None


def test_done_event_carries_the_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    from core import worker

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(worker, "emit", lambda event, **kw: sent.append({"event": event, **kw}))
    monkeypatch.setattr(worker, "_report_gpu_fallback", lambda: None)
    task = TranscriptionTask("C:/secret/a.wav")
    task._failure_device, task._failure_compute_type = "cpu", "int8"  # type: ignore[attr-defined]
    task.no_speech = True  # type: ignore[attr-defined]
    task._telemetry_empty_reason = "no_speech_detected"
    worker._emit_done(task, "C:/secret/a.wav", "t1")
    facts = clue.outcome_clue(sent[0])
    assert (facts["device"], facts["compute_type"], facts["empty_reason"]) == ("cpu", "int8", "no_speech_detected")
    assert sent[0]["word_count"] == 0 and sent[0]["file_path"] == "C:/secret/a.wav"
    assert "secret" not in json.dumps(facts)


@pytest.fixture
def posts(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, str]]:
    sent: list[dict[str, str]] = []
    monkeypatch.setattr(stats, "_DOWNLOAD_ROWS", [])
    monkeypatch.setattr(stats, "post_stats_async", lambda _c, payload, **_k: sent.append(payload) or True)
    return sent


def test_download_row_holds_five_fields(posts: list[dict[str, str]]) -> None:
    assert stats.post_download_failure({"install_id": "x"}, "video_download_error", "tls")
    assert set(posts[0]) == {"form_submitted", "status", "program_version", "platform_system", "download_error"}


def test_download_rows_are_few(posts: list[dict[str, str]]) -> None:
    send = stats.post_download_failure
    assert send({}, "video_download_error", "tls")
    assert not send({}, "video_download_error", "tls")
    assert send({}, "model_download_error", "tls")
    assert send({}, "video_download_error", "network")
    assert not send({}, "video_download_error", "disk_full")
    stats._DOWNLOAD_ROWS[:] = [(at - 3601, kind, name) for at, kind, name in stats._DOWNLOAD_ROWS]
    assert send({}, "video_download_error", "tls")
    assert len(posts) == 4


def test_unregistered_download_class_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stats, "_DOWNLOAD_ROWS", [])
    monkeypatch.setattr(stats, "_post", lambda *_a, **_k: pytest.fail("sent"))
    config = {"telemetry_opt_in": True, "stats_url": "https://example.invalid"}
    assert not stats.post_download_failure(config, "video_download_error", "https://secret.example/watch")
    assert not stats.post_download_failure({**config, "telemetry_opt_in": False}, "video_download_error", "tls")
    assert stats._DOWNLOAD_ROWS == []


@pytest.mark.parametrize(("text", "expected"), [
    ("ERROR: [Errno 28] No space left on device", "disk_full"),
    ("ERROR: unable to open for writing: [Errno 13] Permission denied: 'C:/secret.mp4'", "not_writable"),
    ("ERROR: [Errno 36] File name too long: 'secret'", "path_too_long"),
    ("ERROR: [youtube] abc: Sign in to confirm you're not a bot", "login_required"),
    ("ERROR: Could not copy Chrome cookie database", "cookies_unreadable"),
    ("ERROR: unable to download video data: HTTP Error 403: Forbidden", "extractor_outdated"),
    ("ERROR: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed", "tls"),
    ("ERROR: Unable to download webpage: [Errno 11001] getaddrinfo failed", "network"),
    ("ERROR: [generic] a: Unable to download webpage: Failed to establish a new connection: [WinError 10061] No "
     "connection could be made because the target machine actively refused it", "network"),
    ("ERROR: [site] abc: Video unavailable", "unknown"),
    ("", "unknown"),
])
def test_video_download_classes(text: str, expected: str) -> None:
    from app.services.download_service import classify_download_error

    assert classify_download_error(text) == expected
    assert expected in clue.registry()["fields"]["download_error"]["values"]


def test_model_download_classes_are_registered() -> None:
    from app.dialogs import model_download

    kinds = {value for name, value in vars(model_download).items() if name.startswith("ERROR_KIND_")}
    assert kinds and kinds <= set(clue.registry()["fields"]["download_error"]["values"])


def test_model_choice_follows_the_language_model() -> None:
    from core import language_models as lm

    cfg: dict[str, Any] = {"transcribe_backend": "faster_whisper", "whisper_model": "small", "model_choice": "advisor"}
    row = lm.desktop_models()[0]
    lm.apply_language_model(cfg, row)
    assert cfg["model_choice"] == "language_offer"
    lm.restore_previous(cfg)
    assert cfg["model_choice"] == "advisor"


def test_model_choice_never_comes_from_the_online_config() -> None:
    from core.config import DEFAULT_CONFIG, LOCAL_ONLY_KEYS

    assert DEFAULT_CONFIG["model_choice"] == "" and "model_choice" in LOCAL_ONLY_KEYS


def _download_event(monkeypatch: pytest.MonkeyPatch, payload: str, **state: Any) -> list[tuple[str, str]]:
    from app.services import download_service as ds

    rows: list[tuple[str, str]] = []
    monkeypatch.setattr(stats, "post_download_failure", lambda _c, kind, name: rows.append((kind, name)))
    task = types.SimpleNamespace(**{
        "status": "running", "cancelled": False, "paused": False, "caption_only": False, "end_time": None,
        "url": "https://secret.example", "saved_path": None, "history_id": 0, **state})
    app = types.SimpleNamespace(log=lambda _m: None, download_current=None, app_config={}, history=None)
    service = ds.DownloadService(app)  # type: ignore[arg-type]
    monkeypatch.setattr(service, "process_queue", lambda: None)
    service._dispatch_event(app, "error", task, payload)  # type: ignore[arg-type]
    return rows


def test_a_failed_video_download_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _download_event(monkeypatch, "HTTP Error 403: Forbidden") == [
        ("video_download_error", "extractor_outdated")]


@pytest.mark.parametrize("state", [
    {"cancelled": True}, {"paused": True}, {"caption_only": True}, {"_download_refused": True}])
def test_stopped_or_refused_downloads_are_not_failures(monkeypatch: pytest.MonkeyPatch, state: Any) -> None:
    assert _download_event(monkeypatch, "HTTP Error 403: Forbidden", **state) == []


@pytest.mark.parametrize(("state", "expected"), [
    ({"error": "x", "error_kind": "tls"}, [("model_download_error", "tls")]),
    ({"not_writable_dir": "C:/secret"}, [("model_download_error", "not_writable")]),
    ({"error": "x", "cancelled": True}, []),
    ({"success": True}, []),
])
def test_a_failed_model_download_is_reported(monkeypatch: pytest.MonkeyPatch, state: Any, expected: Any) -> None:
    import threading
    from queue import Queue

    from app.dialogs import model_download as md

    rows: list[tuple[str, str]] = []
    monkeypatch.setattr(stats, "post_download_failure", lambda _c, kind, name: rows.append((kind, name)))
    monkeypatch.setattr(md.messagebox, "showerror", lambda *_a, **_k: None)
    cancel = threading.Event()
    if state.pop("cancelled", False):
        cancel.set()
    dialog = types.SimpleNamespace(**{
        "events": Queue(), "cancel_event": cancel, "success": False, "error": None, "error_kind": "unknown",
        "not_writable_dir": None, "master": types.SimpleNamespace(app_config={}), "destroy": lambda: None,
        "_handle_not_writable": lambda _d: False, **state})
    dialog.events.put(("done", None))
    md.ModelDownloadDialog._poll(dialog)  # type: ignore[arg-type]
    assert rows == expected
