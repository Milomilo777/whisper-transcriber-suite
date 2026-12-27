"""OpenAI-compatible /v1 routes: pure helpers + real HTTP round-trips.

By default a stub transcribe writes a JSON segment sidecar (no model), and
the server binds an ephemeral loopback port. Nothing leaves the machine.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import threading
import time

import pytest

from core.server.httpd import (
    JobHTTPServer,
    JobRequestHandler,
    _MULTIPART_HEADER_WINDOW,
    extract_upload,
    scan_multipart_file,
    OPENAI_RESPONSE_FORMATS,
    build_openai_verbose_json,
    openai_error_payload,
    openai_full_text,
    parse_route,
)
from core.server.jobs import JobManager

from tests.timing import HANG_TIMEOUT


def _json_transcribe(task, progress_cb=None, log_cb=None, language_cb=None):
    """Write a JSON segment sidecar (the engine's real output shape)."""
    base, _ = os.path.splitext(task.file_path)
    path = f"{base}.json"
    segments = [{
        "start": 0.0,
        "end": 1.5,
        "text": "Hello world",
        "words": [
            {"start": 0.0, "end": 0.7, "word": "Hello", "probability": 0.9},
            {"start": 0.7, "end": 1.5, "word": "world", "probability": 0.8},
        ],
    }]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(segments, f)
    task.output_paths = [path]
    task.detected_language = "en"
    if progress_cb:
        progress_cb(100)


class _RunningServer:
    def __init__(self, tmp_path, token="", transcribe_fn=_json_transcribe,
                 max_upload_mb=512):
        self.tmp_path = tmp_path
        self.token = token
        self.transcribe_fn = transcribe_fn
        self.max_upload_mb = max_upload_mb

    def __enter__(self):
        self.manager = JobManager(
            self.transcribe_fn,
            jobs_root=str(self.tmp_path / "server_jobs"),
            record_history=False,
        )
        self.manager.start()
        self.server = JobHTTPServer(
            ("127.0.0.1", 0), self.manager,
            token=self.token, max_upload_mb=self.max_upload_mb,
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.manager.stop()


def _multipart_body(boundary, fields, filename="clip.mp4",
                    file_bytes=b"RAWMEDIA"):
    parts = []
    parts.append(f"--{boundary}\r\n".encode())
    parts.append(
        f'Content-Disposition: form-data; name="file"; '
        f'filename="{filename}"\r\n'.encode())
    parts.append(b"Content-Type: audio/mpeg\r\n\r\n")
    parts.append(file_bytes + b"\r\n")
    for name, value in (fields.items() if isinstance(fields, dict) else fields):
        parts.append(f"--{boundary}\r\n".encode())
        parts.append(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        parts.append(str(value).encode() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts)


def _post_transcription(srv, fields, headers=None, filename="clip.mp4",
                        file_bytes=b"RAWMEDIA", timeout=10):
    boundary = "----openai-boundary"
    body = _multipart_body(boundary, fields, filename, file_bytes)
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=timeout)
    try:
        conn.request("POST", "/v1/audio/transcriptions", body=body, headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            **(headers or {}),
        })
        resp = conn.getresponse()
        return resp.status, resp.getheader("Content-Type", ""), resp.read()
    finally:
        conn.close()


def _get_json(srv, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    try:
        conn.request("GET", path, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


# --- route parsing -----------------------------------------------------------

def test_parse_route_openai_paths():
    r = parse_route("POST", "/v1/audio/transcriptions")
    assert r.name == "openai_transcriptions"
    assert parse_route("POST", "/v1/audio/transcriptions/").name == \
        "openai_transcriptions"
    assert parse_route("GET", "/v1/models").name == "openai_models"


# --- pure helpers ------------------------------------------------------------

def test_openai_error_payload_shape():
    payload = openai_error_payload("bad thing", param="model")
    assert payload == {"error": {
        "message": "bad thing", "type": "invalid_request_error",
        "param": "model", "code": None,
    }}


def test_openai_full_text_joins_segments():
    segments = [{"text": " Hello "}, {"text": ""}, {"text": "world"}]
    assert openai_full_text(segments) == "Hello world"
    assert openai_full_text([]) == ""


def test_build_openai_verbose_json_shape():
    segments = [{
        "start": 0.0, "end": 2.0, "text": "Hi",
        "words": [{"word": "Hi", "start": 0.0, "end": 2.0}],
    }]
    out = build_openai_verbose_json(segments, language="en")
    assert out["task"] == "transcribe"
    assert out["language"] == "en"
    assert out["duration"] == 2.0
    assert out["text"] == "Hi"
    assert out["usage"] == {"type": "duration", "seconds": 2}
    seg = out["segments"][0]
    assert set(seg) == {
        "id", "seek", "start", "end", "text", "tokens", "temperature",
        "avg_logprob", "compression_ratio", "no_speech_prob",
    }
    assert seg["id"] == 0
    assert out["words"] == [{"word": "Hi", "start": 0.0, "end": 2.0}]


def test_build_openai_verbose_json_omits_words_when_absent():
    out = build_openai_verbose_json([{"start": 0, "end": 1, "text": "x"}])
    assert "words" not in out


# --- HTTP round-trips --------------------------------------------------------

def test_json_response(tmp_path):
    with _RunningServer(tmp_path) as srv:
        status, ctype, body = _post_transcription(
            srv, {"model": "whisper-1", "language": "en"})
        assert status == 200
        assert ctype.startswith("application/json")
        assert json.loads(body.decode("utf-8")) == {"text": "Hello world"}


def test_text_response(tmp_path):
    with _RunningServer(tmp_path) as srv:
        status, ctype, body = _post_transcription(
            srv, {"model": "whisper-1", "response_format": "text"})
        assert status == 200
        assert ctype.startswith("text/plain")
        assert body.decode("utf-8") == "Hello world"


def test_srt_response(tmp_path):
    with _RunningServer(tmp_path) as srv:
        status, ctype, body = _post_transcription(
            srv, {"model": "whisper-1", "response_format": "srt"})
        assert status == 200
        assert ctype.startswith("text/plain")
        text = body.decode("utf-8")
        assert "Hello world" in text
        assert "-->" in text


def test_vtt_response(tmp_path):
    with _RunningServer(tmp_path) as srv:
        status, _ctype, body = _post_transcription(
            srv, {"model": "whisper-1", "response_format": "vtt"})
        assert status == 200
        assert body.decode("utf-8").startswith("WEBVTT")


def test_verbose_json_response(tmp_path):
    with _RunningServer(tmp_path) as srv:
        status, ctype, body = _post_transcription(
            srv, {"model": "whisper-1", "response_format": "verbose_json"})
        assert status == 200
        assert ctype.startswith("application/json")
        out = json.loads(body.decode("utf-8"))
        assert out["task"] == "transcribe"
        # The stub's detected language is what the response reports.
        assert out["language"] == "en"
        assert out["text"] == "Hello world"
        assert out["duration"] == 1.5
        assert len(out["segments"]) == 1
        assert out["segments"][0]["text"] == "Hello world"
        assert len(out["words"]) == 2


def test_missing_model_is_400(tmp_path):
    with _RunningServer(tmp_path) as srv:
        status, _ctype, body = _post_transcription(srv, {})
        assert status == 400
        err = json.loads(body.decode("utf-8"))["error"]
        assert "model" in err["message"]
        assert err["param"] == "model"


def test_bad_response_format_is_400(tmp_path):
    with _RunningServer(tmp_path) as srv:
        status, _ctype, body = _post_transcription(
            srv, {"model": "whisper-1", "response_format": "diarized_json"})
        assert status == 400
        err = json.loads(body.decode("utf-8"))["error"]
        assert err["param"] == "response_format"
        for fmt in OPENAI_RESPONSE_FORMATS:
            assert fmt in err["message"]


def test_missing_file_part_is_400(tmp_path):
    with _RunningServer(tmp_path) as srv:
        boundary = "----openai-boundary"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="model"\r\n\r\n'
            "whisper-1\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        try:
            conn.request("POST", "/v1/audio/transcriptions", body=body, headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            })
            resp = conn.getresponse()
            assert resp.status == 400
            assert "file" in json.loads(
                resp.read().decode("utf-8"))["error"]["message"].lower()
        finally:
            conn.close()


def test_non_multipart_body_is_400(tmp_path):
    with _RunningServer(tmp_path) as srv:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        try:
            conn.request(
                "POST", "/v1/audio/transcriptions",
                body=json.dumps({"model": "whisper-1"}).encode(),
                headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            assert resp.status == 400
            assert "error" in json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()


def test_bearer_token_is_accepted(tmp_path):
    with _RunningServer(tmp_path, token="s3cret") as srv:
        # No credentials -> 401 in the OpenAI error envelope.
        status, _ctype, body = _post_transcription(
            srv, {"model": "whisper-1"})
        assert status == 401
        err = json.loads(body.decode("utf-8"))["error"]
        assert err["code"] == "invalid_api_key"
        # Authorization: Bearer <token> -> accepted.
        status, _ctype, body = _post_transcription(
            srv, {"model": "whisper-1"},
            headers={"Authorization": "Bearer s3cret"})
        assert status == 200
        assert json.loads(body.decode("utf-8"))["text"] == "Hello world"
        # A wrong bearer token is rejected.
        status, _ctype, _body = _post_transcription(
            srv, {"model": "whisper-1"},
            headers={"Authorization": "Bearer nope"})
        assert status == 401


def test_transcribe_failure_is_500(tmp_path):
    def boom(task, progress_cb=None, log_cb=None, language_cb=None):
        raise RuntimeError("engine exploded")

    with _RunningServer(tmp_path, transcribe_fn=boom) as srv:
        status, _ctype, body = _post_transcription(
            srv, {"model": "whisper-1"})
        assert status == 500
        err = json.loads(body.decode("utf-8"))["error"]
        assert err["type"] == "server_error"
        assert "engine exploded" in err["message"]


def test_models_endpoint(tmp_path):
    with _RunningServer(tmp_path) as srv:
        status, body = _get_json(srv, "/v1/models")
        assert status == 200
        assert body["object"] == "list"
        assert body["data"][0]["id"] == "whisper-1"


def test_openai_job_appears_in_job_list(tmp_path):
    """The synchronous route still goes through the normal job queue."""
    with _RunningServer(tmp_path) as srv:
        _post_transcription(srv, {"model": "whisper-1"})
        deadline = time.monotonic() + HANG_TIMEOUT
        jobs = []
        while time.monotonic() < deadline:
            _status, body = _get_json(srv, "/api/jobs")
            jobs = body["jobs"]
            if jobs and jobs[0]["status"] == "finished":
                break
            time.sleep(0.05)
        assert jobs and jobs[0]["status"] == "finished"


_SELECTOR = "timestamp_granularities[]"
_VERBOSE = [("model", "whisper-1"), ("response_format", "verbose_json")]


def test_timestamp_selection(tmp_path):
    with _RunningServer(tmp_path) as srv:
        def request(values):
            status, _, body = _post_transcription(srv, _VERBOSE + [(_SELECTOR, v) for v in values])
            assert status == 200
            return json.loads(body)

        baseline = request([])
        assert {"segments", "words"} <= baseline.keys()
        cases = [["word"], ["segment"], ["word", "word"], ["segment", "word"]]
        with ThreadPoolExecutor(2) as pool:
            for values, result in zip(cases, pool.map(request, cases)):
                assert result == {k: v for k, v in baseline.items()
                                  if k not in ("words", "segments") or k[:-1] in values}


def _assert_uploads_removed(tmp_path):
    # The client can receive an error before the handler's finally block runs.
    deadline = time.monotonic() + HANG_TIMEOUT
    while list(tmp_path.glob("upload-*.part")) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not list(tmp_path.glob("upload-*.part"))


def test_timestamp_invalid(tmp_path, monkeypatch):
    monkeypatch.setattr("core.storage.temp_dir", lambda: str(tmp_path))
    with _RunningServer(tmp_path) as srv:
        for value in ("", "word,segment", "کلمه", "word "):
            status, _, body = _post_transcription(
                srv, _VERBOSE + [(_SELECTOR, value), (_SELECTOR, "word")])
            assert status == 400
            assert json.loads(body)["error"]["param"] == _SELECTOR
        assert not srv.manager.list()
        _assert_uploads_removed(tmp_path)
        assert _post_transcription(srv, [("model", "x"), (_SELECTOR, "")])[0] == 200

        def fail(*args):
            raise OSError("write failed")

        monkeypatch.setattr(JobRequestHandler, "_copy_range", fail)
        assert _post_transcription(srv, _VERBOSE + [(_SELECTOR, "word")])[0] == 500
        assert len(srv.manager.list()) == 1
        _assert_uploads_removed(tmp_path)


def test_timestamp_split(tmp_path):
    boundary = "split"
    body = (b'--split\r\nContent-Disposition: form-data; name="timestamp_granularities[]"\r\n\r\nword\r\n'
            + _multipart_body(boundary, _VERBOSE + [(_SELECTOR, "segment")],
                              file_bytes=b"x" * (_MULTIPART_HEADER_WINDOW + 1)))
    for fields in (extract_upload(body, boundary)[2], scan_multipart_file(body, boundary).fields):
        assert fields.timestamps == {"word", "segment"}
    with _RunningServer(tmp_path) as srv:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
        try:
            conn.request("POST", "/v1/audio/transcriptions", body, {
                "Content-Type": "multipart/form-data; boundary=split"})
            result = json.loads(conn.getresponse().read())
            assert result["words"] and result["segments"]
            invalid = body.replace(b"\r\nword\r\n", b"\r\nbad\r\n")
            conn.request("POST", "/v1/audio/transcriptions", invalid, {
                "Content-Type": "multipart/form-data; boundary=split"})
            response = conn.getresponse()
            assert response.status == 400 and json.loads(response.read())["error"]["param"] == _SELECTOR
        finally:
            conn.close()


def test_timestamp_missing_words():
    for text in ("Hello", "می‌روم", "中文"):
        result = build_openai_verbose_json([{"text": text}], timestamps={"word"})
        assert result["text"] == text and result["words"] == [] and "segments" not in result


def test_timestamp_after_large_file_before_long_prompt(tmp_path):
    fields = [(_SELECTOR, "bad"), ("prompt", "x" * 71680), (_SELECTOR, "word")] + _VERBOSE
    with _RunningServer(tmp_path) as srv:
        status, _, body = _post_transcription(srv, fields, file_bytes=b"x" * (2 << 20))
        assert status == 400 and json.loads(body)["error"]["param"] == _SELECTOR
        assert not srv.manager.list()


def test_upload_accuracy():
    for lang, phrase in [("en", "one two three"), ("fa", "او می‌گوید سلام"),
                         ("ar", "واحد اثنان ثلاثة"), ("vi", "một hai ba"),
                         ("zh", "一 二 三"), ("th", "หนึ่ง สอง สาม")]:
        rows = [dict(start=i + .5, end=i + 1, text=w) for i, w in enumerate(phrase.split())]
        payload = dict(text=phrase, segments=rows, language=lang)
        _check_upload(payload, phrase, phrase, lang, 3)
        if lang == "zh":
            _check_upload(dict(payload, text="一二三"), phrase, phrase, lang, 3)
        for change in [dict(language="de"), dict(segments=rows[::2]), dict(text=""), dict(text=phrase.split()[0]),
                       dict(segments=[dict(rows[0], end=float("inf")), *rows[1:]]),
                       dict(segments=[*rows[:2], dict(rows[2], end=4)])]:
            with pytest.raises(ValueError):
                _check_upload(dict(payload, **change), phrase, phrase, lang, 3)


def _check_upload(payload, direct, reference, lang, duration):
    from types import SimpleNamespace
    from tests.core.upload_accuracy import checked_text
    from tools.benchmark_multilingual import normalize, score

    joined = checked_text((SimpleNamespace(**row) for row in payload["segments"]), duration, lang)
    metric = "cer" if lang in ("th", "zh", "ja") else "wer"
    baseline = score(reference, direct, metric, lang)
    if payload["language"] != lang:
        raise ValueError("Upload language changed")

    def units(text):
        value = normalize(text, lang)
        return value.replace(" ", "") if metric == "cer" else value

    for text in (payload["text"], joined):
        if (not baseline.ref_len or units(text) != units(direct)
                or score(reference, text, metric, lang).errors > baseline.errors):
            raise ValueError("Upload differs from direct speech")
    return baseline


@pytest.mark.skipif(not os.getenv("WTS_UPLOAD_CORPUS"), reason="Needs local FLEURS and tiny")
@pytest.mark.timeout(0)
def test_upload_accuracy_local(tmp_path, monkeypatch):
    """Set WTS_UPLOAD_CORPUS to a directory of <language>/test.tsv and WTS_TINY to tiny."""
    from pathlib import Path
    from core.writers import json_writer
    from tests.core import upload_accuracy as gate

    import socket
    import wave

    connect = socket.socket.connect

    def local_only(sock, address):
        if address[0] != "127.0.0.1":
            raise AssertionError("Unexpected network request")
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local_only)
    folder = Path(os.environ["WTS_TINY"])
    assert "tiny" in str(folder).lower()
    model = gate.decoder(folder)
    assert model._model.model.is_multilingual and model._model.model.num_languages == 99

    def transcribe(task, *_):
        segments = gate.decode(model, task.file_path, task.language)
        path = Path(task.file_path).with_suffix(".json")
        path.write_text(json_writer.write([vars(s) for s in segments]), encoding="utf8")
        task.output_paths = [str(path)]
        task.detected_language = task.language

    manifests = sorted(Path(os.environ["WTS_UPLOAD_CORPUS"]).glob("*/test.tsv"))
    assert manifests
    with _RunningServer(tmp_path, token="local-test", transcribe_fn=transcribe) as srv:
        def upload(wav, lang):
            start = time.monotonic()
            status, _, body = _post_transcription(
                srv, {"model": "tiny", "language": lang, "response_format": "verbose_json"},
                headers={"Authorization": "Bearer local-test"}, filename="صدا.wav",
                file_bytes=wav.read_bytes(), timeout=180)
            assert status == 200 and time.monotonic() - start <= 180
            return json.loads(body)

        silence = tmp_path / "silent.wav"
        with wave.open(str(silence), "wb") as f:
            f.setparams((1, 2, 16000, 0, "NONE", ""))
            f.writeframes(bytes(32000))
        empty = upload(silence, "en")
        assert not empty["text"].strip() and not empty["segments"]

        for manifest in manifests:
            lang = manifest.parent.name
            errors = units = 0
            for wav, reference in gate.inputs(manifest):
                duration = gate.bm.audio_seconds(wav)
                direct = gate.checked_text(gate.decode(model, wav, lang), duration, lang)
                payload = upload(wav, lang)
                result = _check_upload(payload, direct, reference, lang, duration)
                errors += result.errors
                units += result.ref_len
                with pytest.raises(ValueError):
                    _check_upload(dict(payload, segments=[]), direct, reference, lang, duration)
            print(lang, errors, units, flush=True)
