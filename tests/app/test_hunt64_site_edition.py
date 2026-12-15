"""The website's edition describes the page, not the soundtrack."""
from dataclasses import replace

from app.services.format_service import FormatService
from core.integrations import smtv, smtv_browse
from core.language_prior import normalize_whisper_language
from tests.core.test_smtv_audio_from_video import _episode, _format_app


def test_two_editions_of_the_same_audio_do_not_force_different_languages():
    recording = _episode("audio")
    hints = []
    for code in ("en", "fr"):
        url = smtv_browse.page_url(code, "v/123456.html")
        prefix, vid = smtv.parse_episode_id(url)
        page = replace(recording, page_url=url, vid=vid, lang_prefix=prefix)
        app = _format_app()
        FormatService(app)._apply_smtv_formats(page)
        assert app.audio_format_map["MP3 (audio only)"]["url"] == recording.files[0].download_url
        hints.append(normalize_whisper_language(app.current_video_language))

    assert hints[0] == hints[1]
