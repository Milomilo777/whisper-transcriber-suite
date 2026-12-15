"""Tcl can quote a dropped filename without surrounding it with braces."""

import tkinter as tk
from types import SimpleNamespace
from unittest.mock import Mock

from app.app import App, _split_dnd_paths
from tests.app.test_link_handoff import _Var


def test_drop_of_a_file_with_space_and_unpaired_brace(tmp_path):
    media = tmp_path / "lecture {draft 1.wav"
    media.touch()
    tcl = tk.Tcl()  # list quoting only, no Tk window or display
    tcl.setvar("media", media.as_posix())
    payload = tcl.eval("list $media")
    assert tcl.splitlist(payload) == (media.as_posix(),)
    app = App.__new__(App)
    app.tk = tcl.tk
    app.fv = _Var()
    app.nb = Mock()
    app.t1 = "transcribe"
    app.log = Mock()
    app._bulk_enqueue = Mock()

    app._on_drop(SimpleNamespace(data=payload))

    assert app.fv.get() == media.as_posix()
    app._bulk_enqueue.assert_not_called()


def test_escaped_token_preserves_a_neighboring_unc_path():
    raw = r"\\server\share\one.wav C:/recordings/lecture\ \{draft\ 1.wav {D:\clips\two files.wav}"
    assert _split_dnd_paths(raw) == [
        r"\\server\share\one.wav", "C:/recordings/lecture {draft 1.wav", r"D:\clips\two files.wav",
    ]


def test_unpaired_braces_without_spaces_keep_native_path_separators():
    raw = r"C:/recordings/lecture\{draft.wav /clips/end\}.wav C:\clips\{draft.wav \\server\share\}end.wav"
    assert _split_dnd_paths(raw) == [
        "C:/recordings/lecture{draft.wav", "/clips/end}.wav",
        r"C:\clips\{draft.wav", r"\\server\share\}end.wav",
    ]
