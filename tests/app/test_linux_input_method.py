"""On GNOME every input context waits for ibus, so only a focused text field may have the input method on."""
import sys
import tkinter as tk
from tkinter import ttk

import pytest

from app.app import _input_method_only_for_text

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="X11 input methods")


@pytest.mark.parametrize("make", [tk.Entry, ttk.Entry, tk.Text, ttk.Combobox, tk.Spinbox, ttk.Spinbox])
def test_the_input_method_is_on_only_in_a_text_field(make):
    root = tk.Tk()
    try:
        def on() -> bool:
            root.update()
            return bool(int(root.tk.call("tk", "useinputmethods")))

        assert on()  # Tk's own default
        _input_method_only_for_text(root)
        field, button = make(root), ttk.Button(root, text="b")
        seen = []
        field.bind("<FocusIn>", lambda _e: seen.append(bool(int(root.tk.call("tk", "useinputmethods")))))
        field.pack()
        button.pack()
        assert not on()
        button.focus_force()
        assert not on()
        for _round in range(2):
            seen.clear()
            field.focus_force()
            assert on()
            # Tk hands the focus to the input context only in a <FocusIn> that finds the method on.
            assert seen == [False, True]
            button.focus_force()
            assert not on()
    finally:
        root.destroy()
