"""Caption-only downloads must preserve existing transcripts in the destination."""
from pathlib import Path
from queue import Queue
from types import SimpleNamespace

from app.domain.tasks import VideoDownloadTask
from app.services.download_service import DownloadService


def test_caption_shortcut_keeps_manual_transcript(monkeypatch, tmp_path):
    edited = tmp_path / "Lecture.en.txt"
    edited.write_text("Hand corrected transcript", encoding="utf-8")
    caption = tmp_path / "Lecture.en.vtt"
    caption.write_text(
        "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nNew captions\n", encoding="utf-8"
    )
    events = Queue()
    app = SimpleNamespace(app_config={"output_formats": ["txt"]}, download_events=events)
    task = VideoDownloadTask(
        "https://example.org/lecture", str(tmp_path), "Captions only (English)",
        {"mode": "Captions"}, subtitle_lang="en", subtitles_enabled=True,
        caption_only=True, caption_kind="manual",
    )
    service = DownloadService(app)
    monkeypatch.setattr(service, "_fetch_subtitles", lambda *_: ([str(caption)], False, 0))

    service._run_caption_only_task(task)

    result, = [payload for kind, _, payload in events.queue if kind == "done_full"]
    assert edited.read_text(encoding="utf-8") == "Hand corrected transcript"
    assert "New captions" in Path(result["saved_path"]).read_text(encoding="utf-8")


def test_caption_shortcut_reserves_both_text_formats(monkeypatch, tmp_path):
    source = tmp_path / "Talk.en.vtt"
    source.write_text("WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nSpeech\n", encoding="utf-8")
    for name in ("Talk.en.txt", "Talk.en.express_scribe.txt"):
        (tmp_path / name).write_text("Edited", encoding="utf-8")
    events = Queue()
    service = DownloadService(SimpleNamespace(
        app_config={"output_formats": ["express_scribe", "txt"]}, download_events=events,
    ))
    task = VideoDownloadTask("https://example.org/talk", str(tmp_path), "Captions", {},
                             subtitle_lang="en", caption_only=True)
    monkeypatch.setattr(service, "_fetch_subtitles", lambda *_: ([str(source)], False, 0))
    service._run_caption_only_task(task)
    for stem in ("Talk.en", "Talk.en.express_scribe"):
        assert (tmp_path / f"{stem}.txt").read_text(encoding="utf-8") == "Edited"
        assert "Speech" in (tmp_path / f"{stem} (1).txt").read_text(encoding="utf-8")


def test_cancel_does_not_remove_replaced_subtitles(tmp_path):
    task = VideoDownloadTask("url", str(tmp_path), "Captions", {})
    path = tmp_path / "Talk.en.vtt"
    path.write_bytes(b"original")
    task.subtitle_files[str(path)] = path.stat()
    replacement = tmp_path / "corrected.vtt"
    replacement.write_bytes(b"restored")
    replacement.replace(path)
    DownloadService._remove_owned_subtitles(task, [str(path)])
    assert path.read_bytes() == b"restored"


def test_automatic_captions_keep_a_second_answer_after_a_long_gap(monkeypatch, tmp_path):
    caption = tmp_path / "Interview.en.vtt"
    caption.write_text(
        "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nNo.\n\n"
        "00:01:10.000 --> 00:01:11.000\nNo.\n", encoding="utf-8",
    )
    events = Queue()
    app = SimpleNamespace(app_config={"output_formats": ["srt"]}, download_events=events)
    task = VideoDownloadTask(
        "https://example.org/interview", str(tmp_path), "Captions only (English)",
        {"mode": "Captions"}, subtitle_lang="en", subtitles_enabled=True,
        caption_only=True, caption_kind="auto",
    )
    service = DownloadService(app)
    monkeypatch.setattr(service, "_fetch_subtitles", lambda *_: ([str(caption)], False, 0))

    service._run_caption_only_task(task)

    result, = [payload for kind, _, payload in events.queue if kind == "done_full"]
    transcript = Path(result["saved_path"]).read_text(encoding="utf-8")
    assert transcript.count("No.") == 2
    assert "00:01:10,000" in transcript


def test_mixed_track_companions_keep_each_tracks_kind_and_language(monkeypatch, tmp_path):
    tracks = {"en": "auto", "en-US": "manual"}
    task = VideoDownloadTask("url", str(tmp_path), "Video", {}, subtitle_lang="en",
                             caption_kind="auto", caption_langs=tracks)
    tracks.clear()
    service = DownloadService(SimpleNamespace(download_events=Queue()))
    monkeypatch.setattr(service, "_reserve_name", lambda *_: None)
    files = ["Talk.en-US (1).vtt", "Talk.en.vtt", "Talk.en-GB.vtt"]
    monkeypatch.setattr(service, "_fetch_subtitles", lambda *_: (files, False, 0))
    seen = []

    def extras(path, *, language, dedupe, **kwargs):
        seen.append((language, dedupe))
        return []

    monkeypatch.setattr("app.services.download_service.write_subtitle_extra_formats", extras)
    service._subtitle_phase(task)
    assert seen == [("en-US", False), ("en", True), ("en-GB", False)]


def test_manual_region_is_distinct_from_lowercase_translation(monkeypatch, tmp_path):
    from app.services.format_service import caption_lang_map

    tracks = caption_lang_map({"automatic_captions": {"en-ca": []}, "subtitles": {"en-CA": []}})
    source = tmp_path / "Talk.en-CA (1).vtt"
    source.write_text(
        "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nYes.\n\n"
        "00:00:00.900 --> 00:00:02.000\nYes.\n", encoding="utf-8",
    )
    task = VideoDownloadTask("url", str(tmp_path), "Captions", {}, subtitle_lang="en",
                             caption_only=True, caption_langs=tracks)
    events = Queue()
    service = DownloadService(SimpleNamespace(app_config={"output_formats": ["srt"]}, download_events=events))
    monkeypatch.setattr(service, "_fetch_subtitles", lambda *_: ([str(source)], False, 0))
    service._run_caption_only_task(task)
    result, = [p for kind, _, p in events.queue if kind == "done_full"]
    assert Path(result["saved_path"]).read_text(encoding="utf-8").count("Yes.") == 2


def test_unknown_region_does_not_borrow_automatic_translation_kind(tmp_path):
    from app.services.download_service import _caption_track

    task = VideoDownloadTask("url", str(tmp_path), "Captions", {}, caption_langs={"en-ca": "auto"})
    assert _caption_track(task, "Talk.en-CA.vtt", "en") == ("en-CA", "")
    assert _caption_track(task, "Talk.en-ca.vtt", "en") == ("en-ca", "auto")


def test_cleanup_tracks_identity_of_an_exclusively_copied_caption(tmp_path, monkeypatch):
    import errno
    from core import convert

    def no_links(*args):
        raise OSError(errno.ENOTSUP, "no hard links")

    monkeypatch.setattr(convert, "_IS_WINDOWS", False)
    monkeypatch.setattr(convert.os, "link", no_links)
    service = DownloadService(SimpleNamespace())
    task = VideoDownloadTask("url", str(tmp_path), "Captions", {})
    monkeypatch.setattr(service, "build_subtitle_command", lambda *a, **kw: ["-o", "Talk.%(ext)s"])

    def collect(task, command, generation):
        staged = Path(command[1]).with_name("Talk.en.vtt")
        staged.write_bytes(b"new captions")
        return [str(staged)], False, 0, ""

    monkeypatch.setattr(service, "_collect_subtitles", collect)
    paths, *_ = service._run_subtitle_process(task, "en")
    assert len(paths) == 1 and Path(paths[0]).read_bytes() == b"new captions"
    service._remove_owned_subtitles(task, paths)
    assert not list(tmp_path.iterdir())


def test_failed_caption_retry_does_not_roll_back_an_earlier_track(tmp_path, monkeypatch):
    import pytest
    from core import convert

    service = DownloadService(SimpleNamespace())
    task = VideoDownloadTask("url", str(tmp_path), "Captions", {})
    kept = tmp_path / "Talk.en.vtt"
    kept.write_bytes(b"complete track")
    task.subtitle_files[str(kept)] = kept.stat()
    monkeypatch.setattr(service, "build_subtitle_command", lambda *a, **kw: ["-o", "Talk.%(ext)s"])

    def collect(task, command, generation):
        files = [Path(command[1]).with_name(name) for name in (kept.name, "Talk.en-US.vtt")]
        for file in files:
            file.write_bytes(kept.read_bytes())
        return [str(file) for file in files], False, 0, ""

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(service, "_collect_subtitles", collect)
    monkeypatch.setattr(convert, "_publish_staged_output", fail)
    with pytest.raises(OSError, match="disk full"):
        service._run_subtitle_process(task, "en")
    assert kept.read_bytes() == b"complete track"
    assert str(kept) in task.subtitle_files


def test_cancel_after_refetch_keeps_identical_captions(tmp_path, monkeypatch):
    service = DownloadService(SimpleNamespace(download_events=Queue()))
    task = VideoDownloadTask("url", str(tmp_path), "Captions", {}, subtitle_lang="en", caption_only=True)
    old, new = tmp_path / "Talk.en.vtt", tmp_path / "Talk.fr.vtt"
    old.write_bytes(b"from first run")
    task.subtitle_files[str(old)] = old.stat()

    def fetch(*args):
        new.write_bytes(b"from retry")
        task.subtitle_files[str(new)] = new.stat()
        task.cancelled = True
        return [str(old), str(new)], False, 0

    monkeypatch.setattr(service, "_fetch_subtitles", fetch)
    service._run_caption_only_task(task)
    assert old.read_bytes() == b"from first run"
    assert not new.exists()
    assert list(task.subtitle_files) == [str(old)]
