"""The Download tab's Start/End fields must refuse mistyped timecodes.

A garbage bound ("0:00;60") used to parse to None and the submission went
ahead with ``any_range`` False: the WHOLE video downloaded (a multi-GB
transfer) although the user asked for a slice, without any message. The
Transcribe tab refuses the same input (``_apply_task_options``), and
``_parse_timecode``'s own docstring says submission must validate nonblank
input separately.

Hermetic: the real ``enqueue_from_form`` runs unbound against a fake app,
like tests/core/test_fixpack_Ia.py does.
"""
from __future__ import annotations

import os
import tkinter.messagebox  # noqa: F401 - imported so the monkeypatch target resolves
import types

import pytest

pytest.importorskip("tkinter")

from app.services.download_service import DownloadService


class _Var:
    def __init__(self, value: str = "") -> None:
        self._v = value

    def get(self) -> str:
        return self._v

    def set(self, v) -> None:  # noqa: ANN001
        self._v = str(v)


def _enqueue_app(start: str, end: str):
    warnings: list[str] = []
    app = types.SimpleNamespace(
        download_url_var=_Var("https://youtube.example/v"),
        download_folder_var=_Var(os.path.abspath("/dl")),
        download_mode_var=_Var("Audio and video"),
        audio_format_var=_Var("Best audio"),
        video_format_var=_Var("Best video"),
        output_format_var=_Var("mp4"),
        audio_format_map={"Best audio": {"kind": "best_audio"}},
        video_format_map={"Best video": {"kind": "best_video"}},
        app_config={},
        current_video_title="v",
        current_video_language="",
        download_subtitles_var=_Var(""),
        subtitle_lang_var=_Var(""),
        download_start_time_var=_Var(start),
        download_end_time_var=_Var(end),
        smtv_download_all_parts_var=None,
        _smtv_episode=None,
        download_queue=[],
        refresh_download_queue=lambda: None,
        process_queue=lambda: None,
        _download_duration=0.0,
    )
    return app, warnings


@pytest.fixture()
def warnings(monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(
        "tkinter.messagebox.showwarning",
        lambda title, *_a, **_k: seen.append(title),
    )
    monkeypatch.setattr(
        "app.services.download_service.os.makedirs", lambda *_a, **_k: None
    )
    monkeypatch.setattr("app.services.download_service.save_config", lambda _c: None)
    return seen


def _submit(app) -> None:
    svc = DownloadService.__new__(DownloadService)
    svc.app = app  # type: ignore[attr-defined]
    svc.process_queue = lambda: None  # type: ignore[attr-defined]
    DownloadService.enqueue_from_form(svc)


@pytest.mark.parametrize("start,end", [("0:00;60", ""), ("", "1;30")])
def test_a_mistyped_bound_refuses_the_submission(warnings, start, end):
    app, _ = _enqueue_app(start, end)
    _submit(app)
    assert warnings == ["Invalid time range"]
    assert app.download_queue == []


@pytest.mark.parametrize("end", ["1:00", "2:00"])
def test_reversed_or_empty_range_is_refused_before_duration_clamping(warnings, end):
    app, _ = _enqueue_app("2:00", end)
    app._download_duration = 90.0
    _submit(app)
    assert warnings == ["Invalid time range"]
    assert app.download_queue == []


def test_blank_and_zero_bounds_still_mean_the_whole_video(warnings):
    app, _ = _enqueue_app("0:00:00", "0:00:00")
    _submit(app)
    assert warnings == []
    assert len(app.download_queue) == 1
    assert app.download_queue[0].section_start is None
    assert app.download_queue[0].section_end is None


def test_a_valid_range_still_downloads_the_slice(warnings):
    app, _ = _enqueue_app("0:00:51", "0:01:25")
    _submit(app)
    assert warnings == []
    assert len(app.download_queue) == 1
    assert app.download_queue[0].section_start == 51.0
    assert app.download_queue[0].section_end == 85.0
