"""A sound track picked by hand decides the transcription language, not the page it came from."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.domain.tasks import VideoDownloadTask
from app.services import download_service as ds
from app.services import transcription_service as ts
from app.services.format_service import FormatService
from tests.app.test_link_handoff import _Var
from tests.core.test_download_timecode_submission import _enqueue_app

PAYLOAD = {
    "title": "Interview", "language": "en", "formats": [
        {"format_id": "140", "ext": "m4a", "acodec": "mp4a", "vcodec": "none", "language": "en"},
        {"format_id": "140-1", "ext": "m4a", "acodec": "mp4a", "vcodec": "none", "language": "es"},
        {"format_id": "251", "ext": "webm", "acodec": "opus", "vcodec": "none", "language": None},
        {"format_id": "252", "ext": "webm", "acodec": "opus", "vcodec": "none", "language": "und"},
        {"format_id": "137", "ext": "mp4", "acodec": "none", "vcodec": "avc1", "language": "fr"},
        {"format_id": "18-es", "ext": "mp4", "acodec": "mp4a", "vcodec": "avc1", "language": "es"},
        {"format_id": "18", "ext": "mp4", "acodec": "mp4a", "vcodec": "avc1"},
    ],
}


def _formats():
    app = SimpleNamespace(
        download_url_var=_Var("https://x.test/v"), audio_format_combo={}, video_format_combo={},
        audio_format_var=_Var(""), video_format_var=_Var(""), format_status_var=_Var(""),
        update_download_mode=Mock(), update_caption_shortcut_state=Mock(), set_download_duration=Mock(),
        after=Mock(), pending_link_start="",
    )
    FormatService(app)._handle_event("formats", "https://x.test/v", PAYLOAD)  # type: ignore[arg-type]
    return app


def _pick(table, format_id):
    return next(v for v in table.values() if v.get("format_id", v["kind"]) == format_id)


@pytest.mark.parametrize("mode, audio, video, chosen, spoken", [
    ("Audio", "140-1", "best_video", None, "es"),
    ("Audio", "140", "best_video", None, "en"),
    ("Audio", "251", "best_video", None, None),            # the detector decides
    ("Audio", "252", "best_video", None, None),
    ("Audio", "140-1", "best_video", "fr", "fr"),          # the person's choice always wins
    ("Audio", "best_audio", "18-es", None, "en"),          # audio only: the picture was not used
    ("Audio and video", "140-1", "137", None, "es"),
    ("Audio and video", "best_audio", "best_video", None, "en"),
    ("Audio and video", "best_audio", "137", None, "en"),  # a silent picture says nothing
    ("Audio and video", "best_audio", "18-es", None, "es"),
    ("Audio and video", "best_audio", "18", None, "en"),
    ("Audio and video", "140", "18-es", None, "en"),
])
@pytest.mark.parametrize("reopened", [False, True])
def test_the_chosen_track_decides_the_language(tmp_path, mode, audio, video, chosen, spoken, reopened):
    found = _formats()
    info = {"mode": mode, "output": "mp4", "audio": _pick(found.audio_format_map, audio),
            "video": _pick(found.video_format_map, video)}
    media = tmp_path / "Interview.mp4"
    media.write_bytes(b"media")
    row = VideoDownloadTask("https://x.test/v", str(tmp_path), "x", info, "Interview", detected_language="en")
    row.audio_language = ds._chosen_audio_language(info)
    row.transcribe_language = chosen
    if reopened:
        saved = dict(id=1, url=row.url, folder=row.folder, format_label="x", title="Interview", status="finished",
                     detected_language="en", output_paths=[str(media)],
                     media_info=json.loads(json.dumps(ds._media_info(row, str(media)))))
        restored = ds.DownloadService._saved_row(saved)
        assert restored is not None
        row = restored
    row.status = "transcribing"
    ready = []
    app = SimpleNamespace(
        queue=[], download_queue=[row], log=Mock(), refresh=Mock(), refresh_download_queue=Mock(),
        _warn_english_only=Mock(), _when_worker_ready=lambda cb, **_k: ready.append(cb), app_config={},
    )
    App.enqueue_transcription_from_download(app, str(media), row.detected_language, row)  # type: ignore[arg-type]
    ready.pop()()
    (task,) = app.queue
    assert (ts.transcribe_command(task)["language"] or None) == spoken


def test_the_form_hands_the_track_language_to_the_download(tmp_path, monkeypatch):
    app, _ = _enqueue_app("", "")
    app.download_folder_var.set(str(tmp_path))
    app.current_video_language = "en"
    app.audio_format_map = {app.audio_format_var.get(): {"kind": "format_id", "format_id": "140-1", "language": "es"}}
    monkeypatch.setattr(ds, "save_config", Mock())
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    service = ds.DownloadService(app)
    service.process_queue = Mock()
    service.enqueue_from_form(interactive=False)
    (row,) = app.download_queue
    assert (row.audio_language, row.detected_language) == ("es", "en")   # captions keep the page's language


def test_the_track_language_does_not_disown_an_older_partial(tmp_path):
    def key(audio):
        return ds._job_key(VideoDownloadTask("u", str(tmp_path), "x", {"mode": "Audio", "audio": audio}))

    plain = {"kind": "format_id", "format_id": "140-1"}
    assert key({**plain, "language": "es"}) == key(plain)
    assert key({**plain, "format_id": "140"}) != key(plain)
