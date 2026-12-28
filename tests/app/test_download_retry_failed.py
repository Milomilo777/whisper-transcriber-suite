from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as ui
from app.domain.tasks import VideoDownloadTask


@pytest.mark.parametrize("gate", ["mixed", "all", "offline", "removed", "stale", "duplicate", "reject", "edition", "deselect", "changed", "languages", "translate", "creator"])
def test_failed_selection(monkeypatch, tmp_path, gate):
    menu = Mock()
    monkeypatch.setattr(ui, "_context_menu", lambda app: menu)
    monkeypatch.setattr(ui.offline, "is_offline", lambda: gate == "offline")
    if gate == "edition":
        monkeypatch.setattr(ui.distribution, "require_link_download",
                            Mock(side_effect=ui.distribution.StoreFeatureUnavailable("disabled")))
    rows = [VideoDownloadTask(str(i), str(tmp_path), "Audio", {}, "درس‌中文", section_end=5,
                              download_rate_limit_kib=123) for i in range(6)]
    a, b, *rest = rows
    for t, state in zip(rows, ("error", "error", "finished", "running", "cancelled", "error")):
        t.status = state
    partial = tmp_path / "درس‌اول.part"
    partial.write_bytes(b"keep")
    a.partial_paths = [str(partial)]
    a.partial_stamps = {"stamp": 1}
    a.video_key, a.transcribe_language = ("youtube", "1"), "fa"
    app = SimpleNamespace(download_queue=rows.copy(), refresh_download_queue=Mock(), download_service=Mock())
    app._bulk_apply = ui.App._bulk_apply.__get__(app)
    app._rerun_download = ui.App._rerun_download.__get__(app)
    selection = [a, a, b] if gate == "all" else [a, a, b, *rest[:-1]]
    app._selected_downloads = lambda: selection
    ui.App._bulk_download_menu(app, selection, SimpleNamespace(x_root=0, y_root=0))
    commands = {c.kwargs["label"]: c.kwargs["command"] for c in menu.add_command.call_args_list}
    retry = commands["Retry failed downloads (2)"]
    assert any(k.startswith("Re-run selected") for k in commands) == (gate != "all")
    if gate == "removed":
        app.download_queue.remove(a)
    if gate == "stale":
        a._run_generation = 2
    if gate == "translate":
        b.url = a.url
        a.auto_transcribe = b.auto_transcribe = True
        b.transcribe_language = a.transcribe_language
        b.translate_to_english = True
    if gate == "languages":
        b.url = a.url
        a.caption_only = b.caption_only = True
        a.subtitle_lang, b.subtitle_lang = "fa", "en"
    if gate == "creator":
        b.url = a.url
        a.captions_first = b.captions_first = True
        a.auto_transcribe = b.auto_transcribe = False
        b.transcribe_language = "zh"
    if gate == "duplicate":
        rest[1].url = a.url
        rest[1].folder += "/."
    if gate == "all":
        app.download_service.process_queue.side_effect = selection.clear

    def offer(task):
        retry()
        if task is a and gate == "deselect":
            selection.clear()
            selection.append(b)
        if task is a and gate == "changed":
            a.status = "finished"
        return task is a and gate == "reject"
    app.download_service.offer_saved.side_effect = offer
    retry()
    retry()
    added = [t for t in app.download_queue if t not in rows]
    expected = [] if gate in ("offline", "edition") else [a, b] if gate in ("mixed", "all", "languages", "translate", "creator") else [b]
    assert [t.url for t in added] == [t.url for t in expected]
    assert partial.read_bytes() == b"keep"
    if a in expected:
        t = added[0]
        assert (t.video_key, t.transcribe_language, t.section_end, t.download_rate_limit_kib) == (
            a.video_key, "fa", 5, 123)
        assert t.partial_paths and t.partial_stamps == {"stamp": 1}
    else:
        assert a.partial_paths and a.partial_stamps
