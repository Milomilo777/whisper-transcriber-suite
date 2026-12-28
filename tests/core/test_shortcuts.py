"""Platform-aware shortcut labels and bindings (app/shortcuts.py).

macOS must show Command-based hints and bind Command keys; Windows and Linux
keep the exact Ctrl labels they always had.
"""
from __future__ import annotations

import sys

import pytest

pytest.importorskip("tkinter")

from app import shortcuts

CMD = chr(0x2318)


def _platform(monkeypatch, name: str) -> None:
    monkeypatch.setattr(sys, "platform", name)


def test_accel_text_windows_linux_use_ctrl(monkeypatch):
    for plat in ("win32", "linux"):
        _platform(monkeypatch, plat)
        assert shortcuts.accel_text("o") == "Ctrl+O"
        assert shortcuts.accel_text("Return") == "Ctrl+Enter"


def test_accel_text_macos_uses_command(monkeypatch):
    _platform(monkeypatch, "darwin")
    assert shortcuts.accel_text("o") == CMD + "O"
    assert shortcuts.accel_text("o", plain=True) == "Cmd+O"
    assert "Ctrl" not in shortcuts.accel_text("f")
    assert shortcuts.accel_text("Return") == CMD + "Return"


def test_bind_sequences_per_platform(monkeypatch):
    _platform(monkeypatch, "win32")
    assert shortcuts.bind_sequences("o") == ["<Control-o>", "<Control-O>"]
    assert shortcuts.bind_sequences("Return") == ["<Control-Return>"]
    _platform(monkeypatch, "darwin")
    assert shortcuts.bind_sequences("o") == ["<Command-o>", "<Command-O>"]
    assert shortcuts.bind_sequences("Return") == ["<Command-Return>"]


def test_windows_layout_shortcuts(monkeypatch):
    from types import SimpleNamespace

    _platform(monkeypatch, "win32")
    bindings = {}
    calls = []

    def bind(sequence, callback, add=None):
        if not add:
            bindings[sequence] = []
        bindings.setdefault(sequence, []).append(callback)

    widget = SimpleNamespace(bind=bind)
    for key in "ofszyq":
        shortcuts.bind_shortcut(widget, key, lambda k=key: calls.append(k))

    def press(symbol, vk, state=4):
        calls.clear()
        event = SimpleNamespace(keysym=symbol, keycode=ord(vk), state=state)
        # Tk picks the most specific sequence for each bind tag.
        for callback in bindings.get(f"<Control-{symbol}>", bindings.get("<Control-KeyPress>", [])):
            callback(event)
        return calls[:]

    for key in "ofszyq":
        assert press("Arabic_beh", key.upper()) == [key]
    assert press("??", "F", 0xC) == ["f"]  # NumLock
    assert press("Z", "Y") == ["z"]
    assert press("a", "Q") == []
    assert press("f", "F", 0x20004) == []
    assert press("Cyrillic_a", "F", 0x20004) == []
    shortcuts.bind_shortcut(widget, "F", lambda: calls.append("new"))
    assert press("Arabic_beh", "F") == ["new"]
    shortcuts.bind_shortcut(widget, "Return", lambda: calls.append("add"))
    assert press("Return", "\r", 0x20004) == []
    assert press("Return", "\r") == ["add"]


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows native Text bindings')
def test_text_field_owns_undo_redo():
    import tkinter as tk

    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    try:
        field = tk.Text(root, undo=True)
        field.pack()
        calls = []
        for key in "zy":
            shortcuts.bind_shortcut(root, key, lambda: TranscriptViewer._history_shortcut(
                root, lambda: calls.append(1)))
        root.update()
        field.focus_force()
        root.update()
        field.insert("end", "one")
        field.edit_separator()
        field.insert("end", "two")
        field.edit_separator()
        field.event_generate("<Control-z>")
        assert field.get("1.0", "end-1c") == "one"
        field.event_generate("<Control-y>")
        assert field.get("1.0", "end-1c") == "onetwo"
        assert calls == []
    finally:
        root.destroy()


def test_shift_redoes_where_the_letter_alone_undoes():
    import tkinter as tk

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        calls = []
        shortcuts.bind_shortcut(root, "z", lambda: calls.append("undo"))
        shortcuts.bind_shift_shortcut(root, "z", lambda: calls.append("redo"))
        root.update()
        root.focus_force()
        root.update()
        mod = "Command" if sys.platform == "darwin" else "Control"
        for event in (f"<{mod}-z>", f"<{mod}-Shift-Z>", f"<{mod}-Shift-z>"):
            root.event_generate(event, when="now")
        if not calls:
            pytest.skip("window could not take keyboard focus here")
        assert calls == ["undo", "redo", "redo"]
    finally:
        root.destroy()


def test_menu_item_windows_keeps_exact_legacy_labels(monkeypatch):
    _platform(monkeypatch, "win32")
    assert shortcuts.menu_item("Browse...", "o", gap=26) == {
        "label": "Browse...                          Ctrl+O"
    }
    assert shortcuts.menu_item(shortcuts.quit_label(), "q", gap=34) == {
        "label": "Exit                                  Ctrl+Q"
    }


def test_menu_item_macos_uses_native_accelerator(monkeypatch):
    _platform(monkeypatch, "darwin")
    assert shortcuts.menu_item("Browse...", "o", gap=26) == {
        "label": "Browse...", "accelerator": "Command-O"
    }
    assert shortcuts.menu_accelerator("z") == "Command-Z"  # from the symbol Tk makes a shortcut without its letter
    _platform(monkeypatch, "win32")
    assert shortcuts.menu_accelerator("z") == "Ctrl+Z"


def test_quit_label(monkeypatch):
    _platform(monkeypatch, "darwin")
    assert shortcuts.quit_label() == "Quit"
    for plat in ("win32", "linux"):
        _platform(monkeypatch, plat)
        assert shortcuts.quit_label() == "Exit"


@pytest.mark.parametrize("plat,mod", [("darwin", "Command"), ("win32", "Control")])
def test_bind_shortcut_really_binds_and_fires(monkeypatch, plat, mod):
    """The sequence is accepted by Tk and invokes the callback (event_generate)."""
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        _platform(monkeypatch, plat)
        calls: list[int] = []
        shortcuts.bind_shortcut(root, "o", lambda: calls.append(1))
        assert root.bind(f"<{mod}-o>")
        assert root.bind(f"<{mod}-O>")
        if plat == "win32":  # Command is a real modifier only on Tk/aqua
            root.deiconify()
            root.update()
            root.focus_force()
            root.update()
            root.event_generate("<Control-o>", when="now")
            if not calls:
                pytest.skip("window could not take keyboard focus here")
            assert calls == [1]
    finally:
        root.destroy()


def test_about_text_is_platform_neutral_and_menus_have_no_ctrl_on_macos(monkeypatch):
    from app.app import build_about_sections

    def blob() -> str:
        out: list[str] = []
        for title, subs in build_about_sections():
            out.append(title)
            for sub, bullets in subs:
                out.append(sub)
                out.extend(bullets)
        return "\n".join(out)

    _platform(monkeypatch, "darwin")
    mac = blob()
    assert "Ctrl+" not in mac
    assert "Exit" not in mac.replace("Exit with queued", "")
    assert CMD + "O" in mac and CMD + "Q" in mac
    _platform(monkeypatch, "win32")
    win = blob()
    assert "Ctrl+O" in win and "Ctrl+Q" in win and "Exit" in win


def test_vlc_hint_mentions_bitness_only_on_windows(monkeypatch):
    from app.dialogs import transcript_viewer as tv

    assert "64-bit" in tv._vlc_missing_hint("win32")
    for plat in ("darwin", "linux"):
        for fn in (tv._vlc_missing_hint, tv._vlc_start_failed_hint):
            text = fn(plat)
            assert "32-bit" not in text and "64-bit" not in text
    assert "64-bit" in tv._vlc_start_failed_hint("win32")


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_vlc_hints_describe_playback_without_claiming_editing_is_locked(platform):
    from app.dialogs import transcript_viewer as tv

    install = tv._vlc_missing_hint(platform)
    reinstall = tv._vlc_start_failed_hint(platform)
    assert "Install " in install and "embedded playback" in install
    assert "Reinstall " in reinstall and "embedded playback" in reinstall
    assert "read-only" not in install and "read-only" not in reinstall


# ---------------------------------------------------------------------------
# Call sites (real widgets), with shortcuts.is_mac patched
# ---------------------------------------------------------------------------


def _mac(monkeypatch, value: bool) -> None:
    monkeypatch.setattr(shortcuts, "is_mac", lambda: value)


def _walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk(child)


@pytest.mark.parametrize("mac", [True, False])
def test_transcript_viewer_binds_and_button_texts(monkeypatch, tmp_path, mac):
    import json
    import tkinter as tk
    from tkinter import ttk

    from app.dialogs import transcript_viewer as tv
    from tests.core.test_transcript_viewer import SAMPLE_SEGMENTS

    _mac(monkeypatch, mac)
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, "no vlc in test"))
    tips = {}
    real_tip = tv.bind_tooltip
    monkeypatch.setattr(tv, "bind_tooltip",
                        lambda widget, text, *a, **kw: (tips.__setitem__(widget, text), real_tip(widget, text, *a, **kw))[1])
    p = tmp_path / "demo.json"
    p.write_text(json.dumps(SAMPLE_SEGMENTS), encoding="utf-8")
    # Record the sequences as the viewer asks for them: how Tk then reports a <Command-...> binding
    # depends on the Tk build (Tk 8.6 lists <Mod1-Key-f>, Tk 9 on Windows folds Command into Control).
    requested: list[tuple[object, str]] = []
    real_bind = tk.Misc.bind

    def recording_bind(self, sequence=None, func=None, add=None):
        if isinstance(sequence, str):
            requested.append((self, sequence))
        return real_bind(self, sequence, func, add)

    monkeypatch.setattr(tk.Misc, "bind", recording_bind)
    root = tk.Tk()
    root.withdraw()
    try:
        viewer = tv.TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            asked = {seq for widget, seq in requested if widget is viewer}
            bound = set(viewer.bind())
            mod, other = ("Command", "Control") if mac else ("Control", "Command")
            for k in ("f", "s"):
                assert f"<{mod}-{k}>" in asked and f"<{mod}-{k.upper()}>" in asked
                assert f"<{other}-{k}>" not in asked and f"<{other}-{k.upper()}>" not in asked
                # ...and the binding really exists, under whatever name this Tk gives that sequence.
                probe = tk.Toplevel(root)
                try:
                    real_bind(probe, f"<{mod}-{k}>", lambda _e: None)
                    expected = set(probe.bind())
                finally:
                    probe.destroy()
                assert expected and expected <= bound
            buttons = [w for w in _walk(viewer) if isinstance(w, ttk.Button)]
            find = next(t for t in (w.cget("text") for w in buttons) if t.startswith("Find & Replace"))
            save, = [tips[w]() for w in buttons if w.cget("text") == "Save"]
            if mac:
                assert find.endswith(f"({CMD}F)") and save.endswith(f"({CMD}S)")
            else:
                assert find == "Find & Replace  (Ctrl+F)"
                assert save == "Save changes  (Ctrl+S)"
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def _bare_app():
    import tkinter as tk
    from unittest.mock import MagicMock

    from app.app import App

    root = App.__new__(App)
    tk.Tk.__init__(root)
    root.withdraw()
    root.theme_var = tk.StringVar(root, value="light")
    root.app_config = {}
    root.integrations_service = MagicMock()
    return root


def _file_menu_entries(root):
    menu = root.nametowidget(root._menubar.entrycget(root._menubar.index("File"), "menu"))
    out = []
    for i in range(menu.index("end") + 1):
        kind = menu.type(i)
        if kind in ("command", "checkbutton", "cascade"):
            out.append((menu.entrycget(i, "label"), menu.entrycget(i, "accelerator")
                        if kind == "command" else ""))
    return out


@pytest.mark.parametrize("mac", [True, False])
def test_file_menu_entries(monkeypatch, mac):
    _mac(monkeypatch, mac)
    root = _bare_app()
    try:
        root._build_menu()
        entries = _file_menu_entries(root)
        labels = [lbl for lbl, _ in entries]
        if mac:
            assert ("Browse...", "Command-O") in entries
            assert not any(l in ("Exit", "Quit") for l in labels)
            assert not any("Ctrl+" in l for l in labels)
        else:
            assert ("Browse...                          Ctrl+O", "") in entries
            assert "Exit                                  Ctrl+Q" in labels
    finally:
        root.destroy()


@pytest.mark.parametrize("plat", ["win32", "linux", "darwin"])
def test_clipboard_hook_platform_contract_without_window(plat):
    from tests.core.test_clipboard_platform_dispatch import _installed

    assert (_installed(plat) is not None) is (plat == "win32")


@pytest.mark.parametrize("plat", ["win32", "linux", "darwin"])
def test_main_window_bindings_and_clipboard_hook(monkeypatch, plat):
    root = _bare_app()
    try:
        _platform(monkeypatch, plat)
        _mac(monkeypatch, plat == "darwin")
        root._install_clipboard_keys()
        assert bool(root.bind_all("<Control-KeyPress>")) is (plat == "win32")
    finally:
        root.destroy()


@pytest.mark.parametrize("mac,word", [(True, "Quit"), (False, "Exit")])
def test_queued_tasks_prompt_wording(monkeypatch, mac, word):
    import types

    from app.app import App

    seen: list[tuple] = []
    monkeypatch.setattr(
        "app.app.messagebox",
        types.SimpleNamespace(askyesno=lambda *a, **k: seen.append(a) or False),
    )
    _mac(monkeypatch, mac)
    app = types.SimpleNamespace(
        _exit_from_tray=True, app_config={}, tray=None,
        queue=[types.SimpleNamespace(status="running")], download_queue=[],
    )
    App.on_exit(app)  # type: ignore[arg-type]
    title, text = seen[0]
    assert title == f"{word} with queued tasks"
    assert text.endswith(f"{word} anyway?")
