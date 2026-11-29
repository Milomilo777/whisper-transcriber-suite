"""A failed yt-dlp-update thread start must not wedge the updater.

``RuntimeError: can't start new thread`` raises into the caller (safe_thread
only guards the target). _yt_dlp_update_now had already set _yt_dlp_updating
and put the bar into progress mode, whose only exit was its own worker's
done-callback: the flag then blocks offer_yt_dlp_update for the whole session
and the bar never leaves "Updating...". Same guard as the server start/stop,
Deno-install and optional-dependency paths.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.app import App


def _cant_start(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(self: object) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr("threading.Thread.start", _raise)


class _Bar:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def show_progress(self, *a: object, **kw: object) -> None:
        self.calls.append(("show_progress", kw))

    def show_result(self, *a: object, **kw: object) -> None:
        self.calls.append(("show_result", {"text": a[0] if a else "", **kw}))

    def hide(self) -> None:
        self.calls.append(("hide", {}))


def _fake(monkeypatch: pytest.MonkeyPatch, bar: _Bar) -> SimpleNamespace:
    monkeypatch.setattr("core.yt_dlp_update.downloads_running", lambda: False)
    fake = SimpleNamespace(
        app_config={}, _yt_dlp_updating=False, _yt_dlp_offer_open=True,
        _yt_dlp_bar_dismissed=False, _yt_dlp_bar=bar, _closing=False,
        nb=object(), log=lambda *_a, **_k: None,
        ensure_online=lambda *_a: True,
    )
    fake._ensure_yt_dlp_bar = App._ensure_yt_dlp_bar.__get__(fake, App)
    fake._yt_dlp_update_now = App._yt_dlp_update_now.__get__(fake, App)
    return fake


def test_update_thread_failure_leaves_progress_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cant_start(monkeypatch)
    bar = _Bar()
    fake = _fake(monkeypatch, bar)
    logs: list[str] = []
    fake.log = logs.append

    fake._yt_dlp_update_now()

    assert fake._yt_dlp_updating is False
    assert [c[0] for c in bar.calls] == ["show_progress", "show_result"]
    assert logs, "the failure must be reported in the console"


def test_a_fresh_offer_can_be_made_after_a_failed_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cant_start(monkeypatch)
    bar = _Bar()
    fake = _fake(monkeypatch, bar)
    fake._yt_dlp_update_now()  # failed start; the flag must be released
    assert fake._yt_dlp_updating is False

    offers: list[str] = []
    bar.show_offer = lambda *a, **kw: offers.append(a[0] if a else "")  # type: ignore[attr-defined]
    fake.offer_yt_dlp_update = App.offer_yt_dlp_update.__get__(fake, App)
    monkeypatch.setattr("core.yt_dlp_update.update_mode", lambda cfg: "ask")
    monkeypatch.setattr("core.yt_dlp_update.can_self_update", lambda: True)
    monkeypatch.setattr("core.yt_dlp_update.download_mb", lambda: 5)

    fake.offer_yt_dlp_update("after a failed download")

    assert offers, "the offer must be reachable again once the flag is released"
