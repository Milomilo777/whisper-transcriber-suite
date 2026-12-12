"""The shortcut and the media download should agree on the original language."""
from app.domain.languages import real_caption_langs, resolve_caption_kind
from app.domain.tasks import VideoDownloadTask
from app.services.download_service import DownloadService
from app.services.format_service import FormatService
from core.language_prior import normalize_whisper_language
from tests.app.test_link_handoff import URL, _download_tab_app


def test_automatic_does_not_force_a_translation_target_on_english_speech():
    app = _download_tab_app(URL, pending="")
    tracks = {code: [{"ext": "vtt"}] for code in ("fr", "en-orig", "en")}
    FormatService(app)._handle_event("formats", URL, {
        "title": "Talk", "formats": [], "automatic_captions": tracks,
    })

    assert set(real_caption_langs(app.current_video_caption_langs)) == {"en-orig", "en"}
    # The decoder can also auto-detect if the spoken language is uncertain.
    assert normalize_whisper_language(app.current_video_language) in (None, "", "en")


def test_automatic_fetches_the_original_track_when_the_alias_is_missing(tmp_path):
    app = _download_tab_app(URL, pending="")
    FormatService(app)._handle_event("formats", URL, {
        "title": "Talk", "formats": [],
        "automatic_captions": {code: [{"ext": "vtt"}] for code in ("fr", "en-orig")},
    })
    tracks = app.current_video_caption_langs
    assert app.current_video_language == "en"
    assert resolve_caption_kind(tracks, "", app.current_video_language) == "auto"
    task = VideoDownloadTask(URL, str(tmp_path), "Captions", {},
                             detected_language=app.current_video_language, caption_langs=tracks)
    service = DownloadService(app)
    assert service.resolve_subtitle_lang(task) == "en-orig"
    task.subtitle_lang = "fr"
    assert service.resolve_subtitle_lang(task) == "fr"
