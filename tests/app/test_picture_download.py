"""Exercise the subtitle picker without Tk windows or a real OCR installation."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def picker(tmp_path, monkeypatch):
    import core
    from app.dialogs import media_audio as ui
    from core import embedded_subtitles as sub, picture_subtitles as pic
    from core.task import TranscriptionTask

    controls = []

    class Control(dict):
        def __init__(self, parent, **options):
            super().__init__(options)
            self.index = -1
            self.pack = self.pack_forget = self.focus_set = Mock()
            self.events = {}
            self.bind = self.events.__setitem__
            controls.append(self)

        configure = dict.update

        def current(self, index=None):
            if index is not None:
                self.index = index
            return self.index

        def invoke(self):
            assert self.get("state") != "disabled"
            self["command"]()

    path = tmp_path / "فیلم.mkv"
    path.touch()
    task = TranscriptionTask(str(path))
    task.source_identity = sub.repair_identity(path)
    app = SimpleNamespace(tk=True, _closing=False, after=Mock(), post_to_main=lambda f: f())
    dialog = Mock()
    forced = SimpleNamespace()
    forced.set = lambda value: setattr(forced, "value", value)
    forced.get = lambda: forced.value
    monkeypatch.setattr(ui.tk, "Toplevel", Mock(return_value=dialog))
    monkeypatch.setattr(ui.tk, "BooleanVar", Mock(return_value=forced))
    for widget in ("Frame", "Label", "Checkbutton", "Combobox", "Button"):
        monkeypatch.setattr(ui.ttk, widget, Control)
    monkeypatch.setattr(ui, "place_over", Mock())
    monkeypatch.setattr("app.rtl_layout.mirror_window", Mock())
    monkeypatch.setattr("tkinter.messagebox.showinfo", Mock())
    jobs = Mock(side_effect=lambda f, **kw: f())
    monkeypatch.setattr("core._threads.safe_thread", jobs)
    monkeypatch.setattr("core.distribution.is_store_build", lambda: False)
    offline = Mock(return_value=False)
    monkeypatch.setattr("core.offline.is_offline", offline)
    streams = [{"codec_type": "video"}, {"codec_type": "subtitle", "index": 2,
                "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "eng"}},
               {"codec_type": "subtitle", "index": 3, "codec_name": "hdmv_pgs_subtitle"}]
    monkeypatch.setattr(sub, "probe", Mock(return_value={"streams": streams}))
    monkeypatch.setattr(sub, "local_video_or_subtitle", lambda path: True)
    monkeypatch.setattr(sub, "siblings", Mock(return_value=[]))
    reader = Mock()
    reader.download_mb.return_value = 39
    reader.model_dir.return_value = tmp_path / "reader"
    monkeypatch.setattr(core, "picture_reader", reader, raising=False)
    extract = Mock(side_effect=pic.MissingOCR)
    monkeypatch.setattr(pic, "extract", extract)
    ui.offer_subtitles(app, task, Mock(), lambda: True)
    forced.set(True)
    track = next(c for c in controls if c.get("width") == 42)
    language = next(c for c in controls if c.get("width") == 21)
    language.current(language["values"].index("Persian"))
    save = next(c for c in controls if c.get("text") == "Save subtitles")
    note = next(c for c in controls if "wraplength" in c)
    return SimpleNamespace(save=save, track=track, language=language, note=note, reader=reader,
                           jobs=jobs, offline=offline, extract=extract, dialog=dialog)


def test_click_downloads_once_then_reads_same_selection(picker):
    p = picker
    p.save.invoke()
    assert p.save["text"] == "Download reader (39 MB)"
    assert "Apache" in p.note["text"] and "reader" in p.note["text"]
    p.reader.install.assert_not_called()
    p.extract.side_effect = None
    p.extract.return_value = "saved.srt"
    assert p.save.events["<Return>"](None) == "break"
    assert p.reader.install.call_count == 1 and p.reader.install.call_args.args[0] == "fas"
    assert [call.args[-2:] for call in p.extract.call_args_list] == [(True, "fas")] * 2
    p.dialog.destroy.assert_called_once()


@pytest.mark.parametrize("change", ["offline", "unsupported", "switch", "track", "offline_after_offer"])
def test_no_download_without_current_consent(picker, change):
    p = picker
    p.offline.return_value = change == "offline"
    if change == "unsupported":
        p.reader.download_mb.return_value = 0
    p.save.invoke()
    if change == "switch":
        p.language.current(p.language["values"].index("German"))
        p.language.events["<<ComboboxSelected>>"](None)
    if change == "track":
        p.track.current(1)
        p.track.events["<<ComboboxSelected>>"](None)
    if change in ("switch", "track"):
        assert p.save["text"] == "Save subtitles"
        p.save.invoke()
        assert p.extract.call_count == 2 and p.save["text"] == "Download reader (39 MB)"
    if change == "offline_after_offer":
        p.offline.return_value = True
        p.save.invoke()
    if change.startswith("offline"):
        assert "Work offline is on" in p.note["text"]
    if change not in ("switch", "track"):
        assert p.save["text"] == "Save subtitles"
    p.reader.install.assert_not_called()


def test_failed_download_can_retry_and_close_cancels(picker):
    p = picker
    p.save.invoke()
    p.reader.install.side_effect = OSError()
    p.save.invoke()
    assert "Download failed" in p.note["text"] and p.save["text"] == "Download reader (39 MB)"

    def cancel(lang, stop, progress):
        progress(5, 10)
        p.dialog.protocol.call_args.args[1]()

    p.reader.install.side_effect = cancel
    p.save.invoke()
    assert p.reader.install.call_count == 2 and p.reader.install.call_args.args[1].is_set()
    assert p.note["text"] == "50% done"
    p.extract.assert_called_once()
    p.dialog.destroy.assert_called_once()


def test_cannot_start_download_keeps_retry_available(picker):
    p = picker
    p.save.invoke()
    p.jobs.side_effect = RuntimeError
    p.save.invoke()
    assert p.save["state"] == "normal" and p.save["text"] == "Download reader (39 MB)"
    p.reader.install.assert_not_called()
