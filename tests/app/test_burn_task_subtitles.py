"""The Queue's burn action must use the audio and subtitles of the chosen run."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from app.app import App
from core import burn_subs


def _burn(tmp_path, monkeypatch, task):
    finished = []
    errors = []
    app = SimpleNamespace(
        log=lambda message: None,
        post_to_main=lambda callback: callback(),
        _burn_subs_done=finished.append,
        _burn_subs_failed=errors.append,
    )
    monkeypatch.setattr("core._threads.safe_thread", lambda fn, **kw: fn())
    monkeypatch.setattr("tkinter.messagebox.showwarning", Mock())
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *args, **kw: False)
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **kw: str(tmp_path / "out.mp4"))
    App._burn_subs_for(app, task)
    assert not errors
    return finished


def test_manual_burn_does_not_substitute_an_older_runs_subtitles(tmp_path, monkeypatch):
    media = tmp_path / "talk.mp4"
    media.touch()
    media.with_suffix(".srt").write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nOld run\n\n", encoding="utf-8",
    )
    rerun = tmp_path / "talk (1).srt"
    rerun.write_text("1\n00:00:00,000 --> 00:00:01,000\nNew run\n\n", encoding="utf-8")
    task = SimpleNamespace(file_path=str(media), output_paths=[str(rerun)], audio_track=None)
    rerun.rename(tmp_path / "moved.srt")
    burned = []

    def encode(video, subtitles, output, **kwargs):
        burned.append(Path(subtitles).read_text(encoding="utf-8"))
        return output

    monkeypatch.setattr(burn_subs, "burn", encode)
    _burn(tmp_path, monkeypatch, task)
    assert not burned
