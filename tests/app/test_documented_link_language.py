"""The link-to-subtitled-video guide promises the Transcribe language and translation."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.services.download_service import DownloadService
from app.services.transcription_service import transcribe_command
from core.task import TranscriptionTask


@pytest.mark.parametrize("language,site,model", [
    ("French", "", "large-v3"),
    ("French", "de", "large-v3"),
    ("Auto", "de", "large-v3"),
    ("French", "de", "large-v3-turbo"),
])
@pytest.mark.parametrize("make_subbed_video", [True, False])
def test_download_handoff_honours_language_and_english_translation(
    tmp_path, monkeypatch, make_subbed_video, language, site, model,
):
    media = tmp_path / "interview.mp4"
    media.touch()

    def field(value):
        return SimpleNamespace(get=lambda: value)

    ready_callbacks = []
    host = SimpleNamespace(
        app_config={"transcribe_backend": "faster_whisper", "whisper_model": model,
                    "translate_to_english": True, "auto_transcribe_after_download": not make_subbed_video},
        queue=[], download_queue=[], transcribe_lang_var=field(language),
        transcribe_start_time_var=field("0:01:00"), transcribe_end_time_var=field("0:02:00"),
        download_url_var=field("https://example.invalid/interview"), download_folder_var=field(str(tmp_path)),
        download_mode_var=field("Audio and video"), output_format_var=field("mp4"),
        audio_format_map={"Audio": "140"}, video_format_map={"Video": "137"},
        audio_format_var=field("Audio"), video_format_var=field("Video"),
        current_video_title="interview", current_video_language=site, current_video_caption_langs={},
        subtitle_lang_var=field(""), download_subtitles_var=field(False),
        make_subbed_video_var=field(make_subbed_video), auto_transcribe_var=field(not make_subbed_video),
        log=Mock(), refresh=Mock(), refresh_download_queue=Mock(), _warn_english_only=Mock(),
        _when_worker_ready=lambda ready, **kwargs: ready_callbacks.append(ready),
    )
    for method in (App._selected_transcribe_language, App._translate_unsupported_reason, App._apply_task_options,
                   App.enqueue_transcription_from_download):
        setattr(host, method.__name__, method.__get__(host))

    # Control: the same settings and file via the Transcribe tab support both options.
    local = TranscriptionTask(str(media))
    assert App._apply_task_options(host, local)
    assert (local.language, local.whisper_task) == (
        "fr" if language == "French" else None,
        "translate" if model == "large-v3" else "transcribe",
    )
    assert (local.clip_start, local.clip_end) == (60, 120)

    service = DownloadService(host)
    monkeypatch.setattr("app.services.download_service.save_config", lambda cfg: None)
    monkeypatch.setattr("app.services.download_service.offline.is_offline", lambda: False)
    monkeypatch.setattr(service, "_subbed_without_video", lambda task, path: "")
    monkeypatch.setattr(service, "process_queue", lambda: None)
    service.enqueue_from_form()
    (download,) = host.download_queue
    assert download.make_subbed_video is make_subbed_video
    assert download.detected_language == site
    # A second download can change the controls before this one finishes.
    host.transcribe_lang_var = field("Italian")
    host.app_config["translate_to_english"] = False
    host.download_current = download
    download.status = "running"
    service._finish(download, "finished", str(media))
    assert download.status == "transcribing"
    assert not host.queue
    host.transcribe_lang_var = field("Spanish")
    host.app_config["whisper_model"] = "large-v3-turbo"
    ready_callbacks.pop()()
    (linked,) = host.queue
    command = transcribe_command(linked)
    assert (command["language"], command["whisper_task"]) == (local.language or site, local.whisper_task)
    assert (linked.clip_start, linked.clip_end) == (None, None)
    host._warn_english_only.assert_called_once_with(local.language or site, media.name)

    host.download_service = service
    App._rerun_download(host, download)
    rerun = host.download_queue[-1]
    assert rerun.transcribe_language == local.language
    assert rerun.translate_to_english == (local.whisper_task == "translate")
