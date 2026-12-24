"""Tk lowers every letter of a class but the first; .desktop files must name the result."""
import tkinter as tk


def test_class_name_reaches_the_window():
    root = tk.Tk(className="Whispertranscribersuite")
    try:
        assert root.winfo_class() == "Whispertranscribersuite"
    finally:
        root.destroy()
