"""Swap the theme-following colours of existing widgets when the Light/Dark theme changes.

sv_ttk restyles the ttk widgets, but a colour a widget was given (``foreground=themed(...)``, a
Treeview or Text tag's tint) stays what it was. ``apply`` records the new theme for
``tokens.themed`` and walks the widget tree once: every colour that is a light-theme token with a
dark variant (``tokens.DARK_VARIANTS``), or such a variant, becomes the one of the new theme.
Colours outside that table are left alone.

Not reached: ttk styles (they belong to a theme; whoever configures a custom style with a themed
colour configures it again after a switch, like ``live_tab.apply_theme``), menu entries, Canvas
and Listbox items.
"""
from __future__ import annotations

import logging
import sys
import tkinter as tk
from collections.abc import Iterator
from tkinter import ttk

from app import rtl_layout
from app.theme import tokens

logger = logging.getLogger(__name__)

_WIDGET_OPTIONS = ("foreground", "background")
_TAG_OPTIONS = ("foreground", "background")


def _swap(value: object, theme: str) -> str | None:
    """The colour that replaces ``value`` on ``theme``, or None to keep it."""
    colour = str(value).strip().lower()
    if not colour.startswith("#"):
        return None
    table = tokens.LIGHT_VARIANTS if theme == "light" else tokens.DARK_VARIANTS
    new = table.get(colour)
    return new if new is not None and new != colour else None


def _widgets(root: tk.Misc) -> Iterator[tk.Misc]:
    stack: list[tk.Misc] = [root]
    while stack:
        widget = stack.pop()
        yield widget
        try:
            stack.extend(widget.winfo_children())
        except tk.TclError:
            continue


def _recolour_widget(widget: tk.Misc, theme: str) -> int:
    changed = 0
    for option in _WIDGET_OPTIONS:
        try:
            new = _swap(widget.cget(option), theme)
            if new is not None:
                widget.configure({option: new})
                changed += 1
        except (tk.TclError, ValueError):
            continue  # the widget has no such option
    return changed


def _recolour_tags(widget: tk.Misc, theme: str) -> int:
    """Treeview and Text tags (row tints, confidence colours, links)."""
    changed = 0
    try:
        tags = widget.tk.splitlist(widget.tk.call(widget._w, "tag", "names"))  # type: ignore[attr-defined]
    except tk.TclError:
        return 0
    is_tree = widget.winfo_class() == "Treeview"
    for tag in tags:
        for option in _TAG_OPTIONS:
            try:
                if is_tree:
                    value = widget.tk.call(widget._w, "tag", "configure", tag, f"-{option}")  # type: ignore[attr-defined]
                else:
                    value = widget.tk.call(widget._w, "tag", "cget", tag, f"-{option}")  # type: ignore[attr-defined]
                new = _swap(value, theme)
                if new is not None:
                    widget.tk.call(widget._w, "tag", "configure", tag, f"-{option}", new)  # type: ignore[attr-defined]
                    changed += 1
            except tk.TclError:
                continue
    return changed


def recolour(root: tk.Misc, theme: str) -> int:
    """Give every widget under ``root`` (Toplevels included) the colours of ``theme``.

    Returns how many colours changed.
    """
    resolved = "light" if theme == "light" else "dark"
    changed = 0
    for widget in _widgets(root):
        changed += _recolour_widget(widget, resolved)
        if widget.winfo_class() in ("Treeview", "Text"):
            changed += _recolour_tags(widget, resolved)
    return changed


def keep_own_colours(root: tk.Misc) -> None:
    """Load the palette and keep the colours that the program gave a widget.

    sv_ttk sets a palette for every theme, and Tk 9 puts it on every widget: links, (i) signs and
    states lost their colour. Call once, before the first ``sv_ttk.set_theme``."""
    # Tcl caches the search path even if reading tclIndex failed. In that case
    # every theme switch would call an unknown command. Try Tk's own script.
    root.tk.eval("""
        if {[info commands ::tk_setPalette] eq ""} {
            catch {auto_load tk_setPalette}
            if {[info commands ::tk_setPalette] eq "" && [info exists ::tk_library]
                    && [file pathtype $::tk_library] eq "absolute"} {
                catch {source -encoding utf-8 [file join $::tk_library palette.tcl]}
            }
        }""")
    if tk.TkVersion < 9:
        return
    root.tk.eval("""
        if {[info procs ::tk::RecolorTree] ne "" && [info procs ::tk::RecolorTree9] eq ""} {
            rename ::tk::RecolorTree ::tk::RecolorTree9
            proc ::tk::RecolorTree {w colors} {
                upvar $colors c
                set own {}
                foreach name [array names c] {
                    set option -[string tolower $name]
                    if {[catch {$w configure $option} value]} continue
                    lassign $value -> dbname class default now
                    if {$now ni [list "" $default [option get $w $name $class]]} {lappend own $option $now}
                }
                set result [::tk::RecolorTree9 $w c]
                if {[llength $own]} {$w configure {*}$own}
                return $result
            }
        }""")


def fix_accent_button(root: tk.Misc) -> None:
    """Give the pressed primary button readable text (>= 4.5:1) in the theme just set.

    Call right after ``sv_ttk.set_theme``, before the theme fonts: a style change makes Tk send
    <<ThemeChanged>>, which sv_ttk answers by resetting the entry fonts. Only the pressed entry
    of the foreground map changes; the disabled colour and the other states stay sv_ttk's.
    """
    style = ttk.Style(root)
    current = style.map("Accent.TButton", "foreground")
    fixed: list[tuple[str, str]] = []
    seen_pressed = False
    for entry in current:
        *states, value = entry
        if "pressed" in states:
            value = tokens.ACCENT_BUTTON_PRESSED_TEXT
            seen_pressed = True
        fixed.append((" ".join(str(s) for s in states), str(value)))
    if not seen_pressed:
        fixed.insert(0, ("pressed", tokens.ACCENT_BUTTON_PRESSED_TEXT))
    style.map("Accent.TButton", foreground=fixed)


def fix_selected_row(root: tk.Misc, theme: str) -> None:
    """Make the selected row of every list stand out: sv_ttk's own colour (#292929 on the dark
    theme's #1c1c1c) hardly differs from the other rows. Call beside ``fix_accent_button``."""
    ttk.Style(root).map("Treeview", background=[("selected", tokens.themed(tokens.ROW_SELECTED, theme))])


def _paint_submenu_arrows(menu: tk.Menu) -> None:
    """Windows draws the arrow of an enabled submenu itself, ignoring -foreground.

    Change the row behind it. Leave the menu bar and the active row alone.
    """
    last = menu.index("end")
    if last is None:
        return
    for index in range(last + 1):
        if menu.type(index) != "cascade":
            continue
        current = str(menu.entrycget(index, "background"))
        if current not in ("", tokens.WINDOWS_CASCADE_BG_DARK):
            continue
        fg, bg = (sum(menu.winfo_rgb(str(menu.cget(key)))) for key in ("foreground", "background"))
        colour = tokens.WINDOWS_CASCADE_BG_DARK if fg > bg else ""
        if current != colour:
            menu.entryconfigure(index, background=colour)


def _paint_menu_ticks(root: tk.Misc) -> None:
    for widget in _widgets(root):
        if isinstance(widget, tk.Menu):
            widget.configure(selectcolor=str(widget.cget("foreground")))
            if sys.platform == "win32" and isinstance(widget.master, tk.Menu):
                _paint_submenu_arrows(widget)
    sample = tk.Menu(root)
    root.option_add("*Menu.selectColor", str(sample.cget("foreground")))  # menus made later
    sample.destroy()


def fix_menu_ticks(root: tk.Misc) -> None:
    """Draw the ticks of menu entries in the menu's text colour: sv_ttk gives them its
    selected-text colour, white on the light theme's white menu and black on the dark one's.

    sv_ttk recolours the menus when <<ThemeChanged>> arrives, after this call: the root window's
    handler sets a new palette (every system) and on Linux each menu has a handler too. The
    bindings added here run right after those two. The Linux one ends with an error for every
    dropdown (it asks the menu, its own toplevel, for a -menu option) when the colours are set;
    uncaught, that error would keep the rest of the binding from running.
    """
    _paint_menu_ticks(root)
    window = root.nametowidget(".")
    if not getattr(window, "_menu_ticks_bound", False):
        setattr(window, "_menu_ticks_bound", True)
        root.bind_class(window.winfo_class(), "<<ThemeChanged>>", lambda _event: _paint_menu_ticks(root), add="+")
        handler = root.tk.call("bind", "Menu", "<<ThemeChanged>>")
        root.tk.call("bind", "Menu", "<<ThemeChanged>>",
                     f"catch {{{handler}}}\n%W configure -selectcolor [%W cget -foreground]")


def fix_file_dialog(root: tk.Misc) -> None:
    """Keep the names readable in Tk's own file and folder dialogs (Linux): the list of Tk 8.6.12
    is always white, but its text takes the palette's colour, white on the dark theme."""
    if root.tk.call("tk", "windowingsystem") == "x11":
        for dialog in ("__tk_filedialog", "__tk_choosedir"):
            root.option_add(f"*{dialog}*icons*Canvas.foreground", "black")


def apply(root: tk.Misc, theme: str) -> int:
    """Call after every ``sv_ttk.set_theme``: record the theme, then recolour existing widgets
    and define the right-to-left twin styles again (ttk layouts live per theme)."""
    tokens.set_theme(theme)
    fix_file_dialog(root)
    changed = recolour(root, theme)
    rtl_layout.refresh_styles(root)
    logger.debug("Theme %s: %d widget colours swapped", theme, changed)
    return changed
