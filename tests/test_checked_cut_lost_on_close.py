"""Closing the transcript window throws away a running "Save a copy" and says nothing.

Real code: app/dialogs/viewer_cut.py CutView._make, _run, _stop, _destroyed.
Stand-ins: the widgets, the folder question, the viewer's file-job runner (same order as the real
_run_file_job: work in a thread, then done() even when the window has closed) and the encoder.
"""
import threading
from types import MethodType, SimpleNamespace

from app.dialogs import viewer_cut


class Widget:
    def __getattr__(self, name):
        return lambda *a, **k: None


def test_closing_the_window_does_not_silently_drop_the_copy(tmp_path, monkeypatch):
    notices, finish = [], []
    monkeypatch.setattr(viewer_cut, "notify", lambda where, text, *kind: notices.append(text))
    monkeypatch.setattr(viewer_cut.filedialog, "askdirectory", lambda **k: str(tmp_path))
    encoding = threading.Event()
    window_closed = threading.Event()
    saved = tmp_path / "talk-cut" / "talk-cut.mp4"

    def make(root, preview, progress):  # rough_files.Job.make: stops when cancel is set, else publishes
        encoding.set()
        assert window_closed.wait(10)
        if view.cancel.is_set():
            raise InterruptedError
        saved.parent.mkdir()
        saved.write_bytes(b"cut")
        return saved, None, None

    def run_file_job(work, name, done, path=""):
        thread = threading.Thread(target=work)
        thread.start()
        finish.append((thread, done))

    rows = []
    viewer = SimpleNamespace(media_path="talk.mp4", segments=rows, master=object(), _run_file_job=run_file_job)
    view = SimpleNamespace(
        viewer=viewer, media="talk.mp4", rows=rows, busy=False, closed=False, player=None, cleanup=None,
        cancel=threading.Event(), position=0.0, fraction=0.0, controls=[], bar=Widget(), stop=Widget(),
        status=Widget(), play=Widget(), after=lambda *a: None, _ids=lambda: set(), _refresh=lambda: None,
        job=SimpleNamespace(source=tmp_path / "talk.mp4", script=SimpleNamespace(items=[]), make=make))
    for name in ("_make", "_run", "_stop", "_destroyed"):
        setattr(view, name, MethodType(getattr(viewer_cut.CutView, name), view))

    view._make(False)  # Save a copy
    assert encoding.wait(10)
    view._destroyed(None)  # the user closes the transcript window
    window_closed.set()
    thread, done = finish[0]
    thread.join(10)
    done()

    assert saved.exists() or notices, "the copy was dropped and the user was not told"
