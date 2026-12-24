"""The "Supreme Master TV" tab: an introduction to the channel plus a
browsable, searchable view of its video library.

Layout, top to bottom:

* a hero banner (gradient, channel name, tagline, live stats and a row of
  pill buttons: "About the channel" and five featured programs);
* a search bar (keyword, program, site language), a row of one-click
  program chips ("Browse programs") and a row with one chip per book
  ("Books"), each with a heading of its own and each book opening a showcase
  panel (``book_panel.py``) in place of the video list;
* a scrolling list of video cards (thumbnail, title, program, date,
  length, views, summary) with Watch / Download actions, and "Load more"
  paging.

All network work (search pages, thumbnails) runs on background threads
and comes back through ``app.post_to_main``; Tk is only touched on the
main thread. Data comes from :mod:`core.integrations.smtv_browse`.
Download prefills the existing Download tab (which already
understands SMTV episode URLs) rather than duplicating that pipeline.
"""
from __future__ import annotations

import io
import logging
import math
import threading
import tkinter as tk
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from tkinter import ttk
from typing import Any, Callable

from app.dpi import scale_factor, scaled
from app.offline_text import RefusalText, english_error, shown_error
from app.theme import system_fonts, tokens
from app.widgets.book_panel import BookPanel
from app.widgets import WidgetResult, chip_cloud
from app.widgets.chip_cloud import ChipCloud
from app.widgets.wheel import WheelSteps, bind_wheel_while_inside
from app.widgets.wrap_row import wrap_to_width
from core import distribution
from core._threads import safe_thread
from core.integrations import smtv_books

logger = logging.getLogger(__name__)

_HERO_H = 186
_PILLS_Y = 134   # top of the banner's pill row (96 dpi)
_THUMB_W, _THUMB_H = 192, 108
# Fixed hero palette (reads the same under sv_ttk light/dark).
_HERO_LEFT = (12, 25, 58)     # deep navy
_HERO_RIGHT = (8, 110, 130)   # teal
_HERO_TEXT = tokens.HERO_TEXT
_HERO_SUB = tokens.HERO_SUB
_HERO_ACCENT = tokens.HERO_ACCENT      # warm gold
# Shown in the Store edition: whose content the tab lists.
_SOURCE_NOTE = ("Third-party content from suprememastertv.com, crisis2peace.org and smchbooks.com. "
                "These sites are not affiliated with this app.")
_SEARCH_CHARS = 42  # width of the search field, in average characters
# Programs shown as buttons in the banner, next to "About the channel".
_HERO_PROGRAMS = (
    "Veggie Elite", "Messages From Celebrities", "Cinema Scene", "Golden Age Technology",
    "Ancient Predictions",
)
_SHORTCUTS = (
    "Models of Success", "Healthy Living", "Animal World: Our Co-inhabitants",
    "Climate Change", "Prophecies about Maitreya Buddha", "Show", "Our Noble Lineage",
    "Veg Trend News", "Make Peace", "Cultural Traces Around the World", "Nature Beauty",
    "Good People, Good Work", "A Journey through Aesthetic Realms", "Featured Programs",
    "Noteworthy News", "Between Master and Disciples", "Words of Wisdom",
    "Vegan Cooking Show", "Science and Spirituality",
)


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> str:
    r, g, bl = (int(round(x + (y - x) * t)) for x, y in zip(a, b))
    return f"#{r:02x}{g:02x}{bl:02x}"


def format_views(n: int | None) -> str:
    if n is None:
        return ""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M views"
    if n >= 10_000:
        k = round(n / 1000)
        if k >= 1000:  # rounded up to a million: a K figure nobody writes
            return f"{n / 1_000_000:.1f}M views"
        return f"{k}K views"
    if n >= 1000:
        return f"{n / 1000:.1f}K views"
    return f"{n} views"


_RTL_LANGS = frozenset({"fa", "ar"})


def detail_line(item: Any) -> str:
    """Date · length · views -- digits and Latin only, so it never mixes
    directions with a right-to-left program name on the same label."""
    parts = [item.date, item.duration, format_views(item.views)]
    return "   ·   ".join(p for p in parts if p)


def shorten(text: str, limit: int = 260) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(",.;: ") + "…"


# --------------------------------------------------------------------- build


# Adapted from SiriWave (https://github.com/kopiro/siriwave) — the "classic"
# curve set (attenuation, line width, opacity) and ClassicCurve's
# globalAttFn / xPos / yPos (MIT, Copyright (c) 2020 Flavio Maria De Stefano).
_HERO_CURVES = ((-2, 1, 0.1), (-6, 1, 0.2), (4, 1, 0.4), (2, 1, 0.6), (1, 1.5, 1.0))


def _hero_curve_points(attenuation: float, width: float, height_max: float,
                       amplitude: float, phase: float) -> list[float]:
    out: list[float] = []
    scale = 0.6 * height_max * amplitude / attenuation
    steps = 200
    for k in range(steps + 1):
        x = -2 + 4 * k / steps
        att = (4 / (4 + x ** 4)) ** 4
        out.append(width * ((x + 2) / 4))
        out.append(height_max + att * scale * math.sin(6 * x - phase))
    return out


def build_smtv_tab(app: Any, parent: Any) -> None:
    from core.integrations import smtv_browse as sb

    state = _TabState(app)
    app.smtv_state = state
    parent.columnconfigure(0, weight=1)
    parent.rowconfigure(3, weight=1)

    _build_hero(app, state, parent).grid(row=0, column=0, sticky="ew")

    # ── Search bar ─────────────────────────────────────────────────────
    bar = ttk.Frame(parent, padding=(15, 12, 15, 4))
    bar.grid(row=1, column=0, sticky="ew")
    # One compact group, left-aligned: the search field keeps a fixed, readable width with its
    # button right next to it, then the two filters with their own labels. A field stretched
    # across a wide window looked unfinished; the space on the right stays empty instead.
    bar.columnconfigure(7, weight=1)
    ttk.Label(bar, text="Search").grid(row=0, column=0, sticky="w")
    state.query_var = tk.StringVar()
    entry = ttk.Entry(bar, textvariable=state.query_var, width=_SEARCH_CHARS)
    entry.grid(row=0, column=1, sticky="w", padx=(8, 6))
    entry.bind("<Return>", lambda _e: state.new_search())
    ttk.Button(
        bar, text="Search", style="Accent.TButton", command=state.new_search,
    ).grid(row=0, column=2, sticky="w")
    ttk.Label(bar, text="Program", foreground=tokens.themed(tokens.TEXT_MUTED)).grid(
        row=0, column=3, sticky="e", padx=(24, 6))
    state.program_var = tk.StringVar(value=sb.PROGRAMS[0][0])
    ttk.Combobox(
        bar, textvariable=state.program_var, state="readonly", width=28,
        values=[label for label, _t, _c in sb.PROGRAMS],
    ).grid(row=0, column=4, sticky="w")
    ttk.Label(bar, text="Language", foreground=tokens.themed(tokens.TEXT_MUTED)).grid(
        row=0, column=5, sticky="e", padx=(16, 6))
    state.lang_var = tk.StringVar(value="English")
    lang_combo = ttk.Combobox(
        bar, textvariable=state.lang_var, state="readonly", width=18,
        values=[sb.language_label(c) for c, _n in sb.LANGUAGES],
    )
    lang_combo.grid(row=0, column=6, sticky="w")
    for combo in bar.grid_slaves(row=0):
        if isinstance(combo, ttk.Combobox):
            combo.bind("<<ComboboxSelected>>", lambda _e: state.new_search())

    if distribution.is_store_build():
        state.source_note = wrap_to_width(
            ttk.Label(bar, text=_SOURCE_NOTE, foreground=tokens.themed(tokens.TEXT_MUTED)))
        state.source_note.grid(row=1, column=0, columnspan=8, sticky="ew", pady=(8, 0))

    # Program shortcuts and books: each row has its own heading on a line of its own, and the
    # chips start at the left margin (the canvas keeps a few pixels around them for the focus
    # ring, so the frame is that much narrower and the headings are indented by the same).
    m = chip_cloud.MARGIN
    chips = ttk.Frame(parent, padding=(15 - m, 0, 15 - m, 0))
    chips.grid(row=2, column=0, sticky="ew")
    chips.columnconfigure(0, weight=1)
    try:
        chips_bg = str(ttk.Style().lookup("TFrame", "background") or "")
    except tk.TclError:
        chips_bg = ""
    state.explore_heading = _section_heading(chips, "Browse programs", len(_SHORTCUTS),
                                             row=0, top=16)
    explore = ChipCloud(chips, list(_SHORTCUTS), state.show_program,
                        display=lambda lb: lb.split(":")[0], background=chips_bg,
                        panel_background=True)
    explore.grid(row=1, column=0, sticky="ew", pady=(4, 0))
    state.explore = explore
    state.program_var.trace_add(
        "write", lambda *_a: explore.set_selected(state.program_var.get()))
    # A second row: one entry per book; each opens that book's panel in place of the list.
    state.books_heading = _section_heading(chips, "Books", len(smtv_books.BOOKS), row=2, top=10)
    books_row = ChipCloud(chips, [b.title for b in smtv_books.BOOKS], state.show_book,
                          background=chips_bg, panel_background=True)
    books_row.grid(row=3, column=0, sticky="ew", pady=(4, 0))
    state.books_row = books_row
    ttk.Separator(chips, orient="horizontal").grid(
        row=4, column=0, sticky="ew", padx=(m, m), pady=(10, 0))

    # ── Results ────────────────────────────────────────────────────────
    body = ttk.Frame(parent)
    body.grid(row=3, column=0, sticky="nsew", padx=(15, 0), pady=(0, 6))
    body.columnconfigure(0, weight=1)
    body.rowconfigure(1, weight=1)
    state.status_var = tk.StringVar(value="")
    ttk.Label(body, textvariable=state.status_var, foreground=tokens.themed(tokens.TEXT_MUTED)).grid(
        row=0, column=0, sticky="w", pady=(12, 4)
    )
    canvas = tk.Canvas(body, highlightthickness=0, borderwidth=0)
    try:
        bg = str(ttk.Style().lookup("TFrame", "background") or "")
        if bg:
            canvas.configure(background=bg)
    except Exception:  # noqa: BLE001
        pass
    vsb = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vsb.set)
    canvas.grid(row=1, column=0, sticky="nsew")
    vsb.grid(row=1, column=1, sticky="ns")
    inner = ttk.Frame(canvas)
    window = canvas.create_window((0, 0), window=inner, anchor="nw")
    inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))

    def _on_canvas_resize(e: "tk.Event[tk.Canvas]") -> None:
        canvas.itemconfigure(window, width=e.width)
        state.set_wrap(e.width)

    canvas.bind("<Configure>", _on_canvas_resize)
    _bind_wheel(canvas, inner)
    state.canvas, state.inner = canvas, inner

    # The book panel shares the results' grid cell; only one of the two shows.
    panel = BookPanel(parent, post_to_main=lambda fn: app.post_to_main(fn),
                      submit=state.submit_background,
                      on_close=state.hide_book)
    panel.grid(row=3, column=0, sticky="nsew", padx=15, pady=(6, 10))
    panel.grid_remove()
    state.body, state.panel = body, panel

    # First load waits until the tab is actually shown: no network traffic
    # at app start for anyone who never opens it, and by then the app's
    # post_to_main bridge (built after the tabs) exists.
    def _first_show(_e: Any = None) -> None:
        if state.page == 0 and not state.loading:
            state.new_search()

    parent.bind("<Map>", _first_show, add="+")


def _section_heading(parent: Any, text: str, count: int, *, row: int, top: int) -> ttk.Frame:
    """A heading on its own line: the title in semibold and a muted count after it."""
    box = ttk.Frame(parent)
    box.grid(row=row, column=0, sticky="w", padx=(chip_cloud.MARGIN, 0), pady=(top, 0))
    ttk.Label(box, text=text, font=system_fonts.ui_font(box, "Segoe UI Semibold", 11)).pack(side="left")
    ttk.Label(box, text=f"   ·   {count}", foreground=tokens.themed(tokens.TEXT_MUTED),
              font=system_fonts.ui_font(box, "Segoe UI", 10)).pack(side="left")
    return box


def _bind_wheel(canvas: tk.Canvas, inner: Any) -> None:
    """Mouse-wheel scrolls the list only while the pointer is over it.

    The shared binder keeps the wheel alive while the pointer crosses
    between the list's own children (a <Leave> onto a child is detail
    Inferior, not an exit — see app/widgets/wheel.py).
    """
    steps = WheelSteps()

    def _wheel(e: "tk.Event[Any]") -> None:
        canvas.yview_scroll(steps(e), "units")

    bind_wheel_while_inside(canvas, _wheel, inner)


class _HeroPills:
    """The banner's buttons: pills drawn straight on the hero canvas.

    Same shape and font as the program chips, but translucent white over the gradient (so the
    picture shows through), a gold border while hovered and a gold ring while focused. The
    canvas takes the focus with Tab; Left/Right move between the pills, Return or Space press
    the focused one, like the chips.
    """

    def __init__(self, hero: tk.Canvas, entries: list[tuple[str, Callable[[], None]]]) -> None:
        self.hero = hero
        self.labels = [label for label, _cmd in entries]
        self.commands = [cmd for _label, cmd in entries]
        self.hover: int | None = None
        self.focus_index = 0
        self.has_focus = False
        self.boxes: list[tuple[float, float, float, float]] = []  # x, y, w, h of each pill
        self._images: dict[tuple[object, ...], object] = {}
        self._font = chip_cloud.semibold_font(hero)
        hero.configure(takefocus=1)
        hero.bind("<Motion>", self._on_motion, add="+")
        hero.bind("<Leave>", lambda _e: self._set_hover(None), add="+")
        hero.bind("<Button-1>", self._on_click, add="+")
        hero.bind("<FocusIn>", lambda _e: self._set_focus(True), add="+")
        hero.bind("<FocusOut>", lambda _e: self._set_focus(False), add="+")
        hero.bind("<Left>", lambda _e: self._move(-1), add="+")
        hero.bind("<Right>", lambda _e: self._move(1), add="+")
        hero.bind("<Return>", self._on_key, add="+")
        hero.bind("<space>", self._on_key, add="+")

    def layout(self, x: float, y: float) -> None:
        """Place the pills in one row starting at (x, y), in canvas pixels."""
        k = scale_factor(self.hero)
        self.boxes = []
        for label in self.labels:
            w = self._font.measure(label) + 2 * chip_cloud.PAD_X * k
            self.boxes.append((x, y, w, chip_cloud.CHIP_H * k))
            x += w + chip_cloud.GAP * k

    def draw(self) -> None:
        hero, pal, k = self.hero, tokens.HERO_PILLS, scale_factor(self.hero)
        hero.delete("pills")
        scrim = (pal["scrim"], pal["scrim_alpha"])
        rest = chip_cloud.flatten([scrim, (pal["fill"], pal["rest_alpha"])])
        lift = chip_cloud.flatten([scrim, (pal["fill"], pal["hover_alpha"])])
        edge = chip_cloud.flatten([scrim, (pal["border"], pal["border_alpha"])])
        bw = max(1, round(chip_cloud.BORDER * k))
        for i, (x, y, w, h) in enumerate(self.boxes):
            hovered = i == self.hover
            photo = chip_cloud.pill_photo(hero, self._images, w, h, lift if hovered else rest,
                                          pal["hover_border"] if hovered else edge, bw)
            hero.create_image(round(x), round(y), anchor="nw", image=photo, tags="pills")
            hero.create_text(x + w / 2, y + h / 2, text=self.labels[i], fill=pal["text"],
                             font=self._font, tags="pills")
            if self.has_focus and i == self.focus_index:
                o = (chip_cloud.RING + chip_cloud.RING_OFFSET) * k
                ring = chip_cloud.pill_photo(hero, self._images, w + 2 * o, h + 2 * o, None,
                                             pal["ring"], max(1, round(chip_cloud.RING * k)))
                hero.create_image(round(x - o), round(y - o), anchor="nw", image=ring,
                                  tags="pills")

    def _index_at(self, px: float, py: float) -> int | None:
        for i, (x, y, w, h) in enumerate(self.boxes):
            if x <= px <= x + w and y <= py <= y + h:
                return i
        return None

    def _on_motion(self, e: "tk.Event[tk.Misc]") -> None:
        i = self._index_at(e.x, e.y)
        self.hero.configure(cursor="hand2" if i is not None else "")
        self._set_hover(i)

    def _set_hover(self, index: int | None) -> None:
        if index != self.hover:
            self.hover = index
            self.draw()

    def _on_click(self, e: "tk.Event[tk.Misc]") -> None:
        i = self._index_at(e.x, e.y)
        if i is not None:
            self.focus_index = i
            self.activate(i)

    def _on_key(self, _e: object) -> str:
        self.activate(self.focus_index)
        return "break"

    def _set_focus(self, on: bool) -> None:
        self.has_focus = on
        self.draw()

    def _move(self, step: int) -> str:
        if self.boxes:
            self.focus_index = (self.focus_index + step) % len(self.boxes)
            self.draw()
        return "break"

    def activate(self, index: int) -> None:
        if 0 <= index < len(self.commands):
            self.commands[index]()


def _build_hero(app: Any, state: "_TabState", parent: Any) -> tk.Canvas:
    from core.integrations import smtv_browse as sb

    hero = tk.Canvas(parent, height=scaled(parent, _HERO_H), highlightthickness=0,
                     borderwidth=0, background=_mix(_HERO_LEFT, _HERO_LEFT, 0))
    # "About the channel" looks exactly like the program pills and comes first.
    entries: list[tuple[str, Callable[[], None]]] = [
        ("About the channel", lambda: state.open_link("about-us/"))]
    for label in _HERO_PROGRAMS:
        entries.append((label, lambda lb=label: state.show_program(lb)))
    pills = _HeroPills(hero, entries)
    state.hero_pills = pills

    def _draw(_e: Any = None) -> None:
        hero.delete("all")
        k = scale_factor(hero)  # coordinates below are designed at 96 dpi
        hero_h = _HERO_H * k
        w = max(hero.winfo_width(), int(400 * k))
        steps = 64
        for i in range(steps):
            x0 = w * i / steps
            hero.create_rectangle(x0, 0, w * (i + 1) / steps + 1, hero_h,
                                  fill=_mix(_HERO_LEFT, _HERO_RIGHT, i / (steps - 1)),
                                  outline="")
        # Decorative sine waves on the right.
        wave_w = w * 0.45
        for att, width, opacity in _HERO_CURVES:
            pts = _hero_curve_points(att, wave_w, hero_h / 2, 0.85, math.pi / 3)
            pts = [p + (w - wave_w) if i % 2 == 0 else p for i, p in enumerate(pts)]
            hero.create_line(*pts, fill=_mix((253, 230, 138), _HERO_RIGHT, 1 - opacity * 0.7),
                             width=width * k, smooth=True)
        hero.create_text(24 * k, 26 * k, anchor="nw", text="SUPREME MASTER TELEVISION",
                         fill=_HERO_ACCENT, font=system_fonts.ui_font(hero, "Segoe UI", 10, "bold"))
        hero.create_text(24 * k, 46 * k, anchor="nw", text="Good news from around our beautiful planet",
                         fill=_HERO_TEXT, font=system_fonts.ui_font(hero, "Segoe UI Semibold", 20))
        hero.create_text(24 * k, 86 * k, anchor="nw", text=state.stats_text(),
                         fill=_HERO_SUB, font=system_fonts.ui_font(hero, "Segoe UI", 10))
        hero.create_text(24 * k, (_PILLS_Y - 22) * k, anchor="nw", text="FEATURED PROGRAMS",
                         fill=_HERO_ACCENT, font=system_fonts.ui_font(hero, "Segoe UI", 9, "bold"))
        pills.layout(24 * k, _PILLS_Y * k)
        pills.draw()

    hero.bind("<Configure>", _draw)
    state.redraw_hero = _draw
    return hero


# --------------------------------------------------------------------- state


class _TabState:
    """Mutable state + actions for one SMTV tab instance."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.query_var: tk.StringVar
        self.program_var: tk.StringVar
        self.explore: ChipCloud | None = None
        self.books_row: ChipCloud | None = None
        self.explore_heading: Any = None
        self.books_heading: Any = None
        self.hero_pills: _HeroPills | None = None
        self.source_note: ttk.Label | None = None  # Store edition only
        self.panel: BookPanel | None = None
        self.body: Any = None
        self.lang_var: tk.StringVar
        self.status_var: tk.StringVar
        self.canvas: tk.Canvas | None = None
        self.inner: Any = None
        self.redraw_hero: Any = None
        self.total: int | None = None
        self.page = 0
        self.has_more = False
        self.loading = False
        self._generation = 0
        self._search_params: tuple[str, str, str, str] | None = None
        self._cards: list[dict[str, Any]] = []
        self._images: dict[str, Any] = {}   # url -> PhotoImage (keeps refs alive)
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="smtv-thumb")
        self._more_btn: ttk.Button | None = None
        self._placeholder: tk.PhotoImage | None = None
        self._rtl = False
        self._wrap = 600
        self._audio_after_id: str | None = None

    def destroy(self) -> None:
        self._pool.shutdown(wait=False)
        if self._audio_after_id is not None:
            try:
                self.app.after_cancel(self._audio_after_id)
            except tk.TclError:
                logger.debug("Failed to cancel audio timer", exc_info=True)
            self._audio_after_id = None

    # -- queries --------------------------------------------------------

    def _params(self) -> tuple[str, str, str, str]:
        from core.integrations import smtv_browse as sb

        lang = sb.code_for_label(self.lang_var.get())
        type_, cat = next(
            ((t, c) for label, t, c in sb.PROGRAMS if label == self.program_var.get()),
            ("all", ""),
        )
        return lang, self.query_var.get().strip(), type_, cat

    def lang_code(self) -> str:
        return self._params()[0]

    def stats_text(self) -> str:
        from core.integrations import smtv_browse as sb

        unfiltered = self._search_params is not None and self._search_params[1:] == ("", "all", "")
        videos = f"{self.total:,} videos" if self.total and unfiltered else "Thousands of videos"
        return f"On air 24/7   ·   {len(sb.LANGUAGES)} languages   ·   {videos}"

    def show_program(self, label: str) -> None:
        self.query_var.set("")
        self.program_var.set(label)
        self.new_search()

    # -- books --------------------------------------------------------------

    def submit_background(self, fn: Any) -> Any:
        return self._pool.submit(fn)

    def show_book(self, title: str) -> None:
        """Show the panel of the book called ``title`` in place of the video list."""
        book = smtv_books.find(title)
        if book is None or self.panel is None or self.body is None:
            return
        self.body.grid_remove()
        self.panel.grid()
        self.panel.show(book)
        if self.books_row is not None:
            self.books_row.set_selected(book.title)
        if self.explore is not None:
            self.explore.set_selected(None)

    def hide_book(self) -> None:
        """Back from a book panel to the video list."""
        if self.panel is None or self.body is None or not self.panel.winfo_manager():
            return
        self.panel.grid_remove()
        self.body.grid()
        if self.books_row is not None:
            self.books_row.set_selected(None)
        if self.explore is not None:
            self.explore.set_selected(self.program_var.get())

    def new_search(self) -> None:
        self.hide_book()
        # Supersede any request still in flight: its result is dropped by
        # the generation check in _on_page, so it must not block this one.
        self._generation += 1
        self.loading = False
        self._search_params = self._params()
        self._rtl = self._search_params[0] in _RTL_LANGS
        self.page = 0
        self.total = None
        self._clear_cards()
        if self.canvas is not None:
            self.canvas.yview_moveto(0)
        self.load_more()

    def load_more(self) -> None:
        if self.loading:
            return
        from core.integrations import smtv_browse as sb

        self.loading = True
        gen = self._generation
        page = self.page + 1
        lang, query, type_, cat = self._search_params or self._params()
        self._set_status("Loading…" if page == 1 else "Loading more…")
        if self._more_btn is not None:
            self._more_btn.configure(state="disabled", text="Loading…")

        delivery = WidgetResult(self.inner, self.app.post_to_main)

        def work() -> None:
            try:
                result = sb.search(lang, query, type_, cat, page)
                delivery.post(lambda: self._on_page(gen, result))
            except Exception as e:  # noqa: BLE001
                logger.warning("SMTV search failed: %s", e)
                msg = shown_error(e)
                delivery.post(lambda: self._on_error(gen, msg))

        try:
            safe_thread(work, name="video-search")
        except RuntimeError as error:
            delivery.cancel()
            self._on_error(gen, str(error))

    def _on_page(self, gen: int, result: Any) -> None:
        if gen != self._generation:
            return  # a newer search replaced this one
        self.loading = False
        self.page = result.page
        self.total = result.total
        self.has_more = result.has_more and bool(result.items)
        self._remove_more_button()
        for item in result.items:
            self._add_card(item)
        shown = len(self._cards)
        if not shown:
            self._set_status("No videos found. Try another word, program or language.")
        elif self.total:
            self._set_status(f"Showing {shown:,} of {self.total:,} videos")
        else:
            self._set_status(f"Showing {shown:,} videos")
        if self.has_more:
            self._add_more_button()
        if self.redraw_hero is not None:
            try:
                self.redraw_hero()
            except Exception:  # noqa: BLE001
                pass

    def _on_error(self, gen: int, msg: str) -> None:
        if gen != self._generation:
            return
        self.loading = False
        if isinstance(msg, RefusalText):
            self._set_status(msg)  # names the switch
        else:
            self._set_status("Could not reach Supreme Master TV — check the internet "
                             "connection and press Search to try again.")
        self.app.log(f"Supreme Master TV: {english_error(msg)}")
        if self._more_btn is not None:
            self._more_btn.configure(state="normal", text="Load more")

    # -- cards ------------------------------------------------------------

    def _clear_cards(self) -> None:
        for card in self._cards:
            # The separator under the card goes with it: left packed, each earlier search
            # stacked another grey strip above the first card of the next one.
            for key in ("frame", "sep"):
                try:
                    card[key].destroy()
                except Exception:  # noqa: BLE001
                    pass
        self._cards = []
        self._images.clear()
        self._remove_more_button()

    def set_wrap(self, canvas_width: int) -> None:
        self._wrap = max(260, canvas_width - _THUMB_W - 60)
        for card in self._cards:
            for label in (card["title"], card["abstract"]):
                try:
                    label.configure(wraplength=self._wrap)
                except Exception:  # noqa: BLE001
                    pass

    def _add_card(self, item: Any) -> None:
        if self.inner is None:
            return
        frame = ttk.Frame(self.inner, padding=(0, 10, 12, 10))
        frame.pack(fill="x")
        frame.columnconfigure(1, weight=1)
        if self._placeholder is None:
            # A Label with no image sizes itself in text characters; a
            # blank image of the thumbnail size keeps every card aligned
            # while the real picture downloads.
            self._placeholder = tk.PhotoImage(width=_THUMB_W, height=_THUMB_H)
        thumb = tk.Label(frame, image=self._placeholder, background=tokens.THUMB_BG,
                         cursor="hand2", borderwidth=0)
        thumb.grid(row=0, column=0, rowspan=4, sticky="nw", padx=(0, 14))
        thumb.bind("<Button-1>", lambda _e, u=item.url: webbrowser.open(u))
        rtl = self._rtl
        side, anchor, justify = ("right", "e", "right") if rtl else ("left", "w", "left")
        title = ttk.Label(frame, text=item.title, font=system_fonts.ui_font(frame, "Segoe UI Semibold", 11),
                          wraplength=self._wrap, justify=justify, cursor="hand2")
        title.grid(row=0, column=1, sticky=anchor)
        title.bind("<Button-1>", lambda _e, u=item.url: webbrowser.open(u))
        meta = ttk.Frame(frame)
        meta.grid(row=1, column=1, sticky=anchor, pady=(2, 2))
        if item.program:
            ttk.Label(meta, text=item.program, foreground=tokens.PROGRAM_ACCENT).pack(side=side)
            ttk.Label(meta, text="   ·   ", foreground=tokens.TEXT_SUBTLE).pack(side=side)
        ttk.Label(meta, text=detail_line(item), foreground=tokens.themed(tokens.TEXT_MUTED)).pack(side=side)
        abstract = ttk.Label(frame, text=shorten(item.abstract), wraplength=self._wrap,
                             justify=justify, foreground=tokens.themed(tokens.TEXT_MUTED))
        abstract.grid(row=2, column=1, sticky=anchor)
        actions = ttk.Frame(frame)
        actions.grid(row=3, column=1, sticky=anchor, pady=(6, 0))
        buttons = (
            ("▶  Watch", "Accent.TButton", lambda u=item.url: webbrowser.open(u)),
            ("⬇  Download", "TButton",
             lambda u=item.url: self.send_to_download(u, transcribe=False)),
        )
        for text, style, cmd in buttons:
            ttk.Button(actions, text=text, style=style, command=cmd).pack(
                side=side, padx=(0, 6) if not rtl else (6, 0))
        sep = ttk.Separator(self.inner, orient="horizontal")
        sep.pack(fill="x", padx=(0, 12))
        card = {"frame": frame, "sep": sep, "title": title, "abstract": abstract, "thumb": thumb}
        self._cards.append(card)
        if item.thumbnail:
            self._load_thumb(item.thumbnail, thumb)

    def _load_thumb(self, url: str, label: tk.Label) -> None:
        cached = self._images.get(url)
        if cached is not None:
            label.configure(image=cached)
            return

        generation = self._generation

        def work() -> None:
            if generation != self._generation:
                return
            try:
                from core.integrations import smtv_browse as sb
                from PIL import Image

                raw = sb.fetch_bytes(url)
                img = Image.open(io.BytesIO(raw)).convert("RGB")
                img = _cover(img, _THUMB_W, _THUMB_H)
            except Exception:  # noqa: BLE001
                logger.debug("Thumbnail failed: %s", url, exc_info=True)
                return
            self.app.post_to_main(lambda: self._show_thumb(url, img, label))

        self._pool.submit(work)

    def _show_thumb(self, url: str, img: Any, label: tk.Label) -> None:
        try:
            from PIL import ImageTk

            if not label.winfo_exists():
                return
            photo = self._images.get(url)
            if photo is None:
                photo = ImageTk.PhotoImage(img, master=label)
                self._images[url] = photo
            label.configure(image=photo)
        except Exception:  # noqa: BLE001
            logger.debug("Could not show thumbnail", exc_info=True)

    def _add_more_button(self) -> None:
        if self.inner is None:
            return
        self._more_btn = ttk.Button(self.inner, text="Load more", command=self.load_more)
        self._more_btn.pack(pady=12)

    def _remove_more_button(self) -> None:
        if self._more_btn is not None:
            try:
                self._more_btn.destroy()
            except Exception:  # noqa: BLE001
                pass
            self._more_btn = None

    # -- actions ----------------------------------------------------------

    def _set_status(self, text: str) -> None:
        try:
            self.status_var.set(text)
        except Exception:  # noqa: BLE001
            pass

    def open_link(self, target: str) -> None:
        from core.integrations import smtv_browse as sb

        url = target if target.startswith("http") else sb.page_url(self.lang_code(), target)
        webbrowser.open(url)

    def send_to_download(self, url: str, *, transcribe: bool) -> None:
        """Prefill the Download tab with ``url`` and switch to it.

        Transcribe also turns on "Transcribe after download" and, once the
        Download tab's own format lookup has filled the audio list, switches
        to the audio-only download. Pages without an mp3 yet (the site adds it
        weeks after the video) list "Audio (taken from the video)": the 720p
        video is fetched and only its sound is kept.
        """
        app = self.app
        try:
            app.download_mode_var.set("Audio and video")
            try:
                app.update_download_mode()
            except Exception:  # noqa: BLE001
                logger.debug("update_download_mode failed", exc_info=True)
            # A card is one specific video; the Download tab's series
            # checkbox (default on for pasted links) stays visible there
            # for anyone who wants every part.
            parts_var = getattr(app, "smtv_download_all_parts_var", None)
            if parts_var is not None:
                parts_var.set(False)
            app.download_url_var.set(url)
            if transcribe:
                app.auto_transcribe_var.set(True)
                try:
                    app._save_auto_transcribe_pref()
                except Exception:  # noqa: BLE001
                    pass
            app.nb.select(app.t3)
        except Exception:  # noqa: BLE001
            logger.exception("Could not hand the video to the Download tab")
            return
        if transcribe:
            app.log("Supreme Master TV: transcription set up in the Download tab — "
                    "press Download to start.")
            self._prefer_audio_when_available(url, tries=40)
        else:
            app.log("Supreme Master TV: video added to the Download tab — press "
                    "Download to start.")

    def _prefer_audio_when_available(self, url: str, tries: int) -> None:
        app = self.app
        try:
            if app.download_url_var.get().strip() != url:
                return  # the user moved on to another link
            episode = getattr(app, "_smtv_episode", None)
            if episode is not None and getattr(episode, "page_url", "") == url:
                if getattr(app, "audio_format_map", None):
                    app.download_mode_var.set("Audio")
                    app.update_download_mode()
                return
        except Exception:  # noqa: BLE001
            logger.debug("Audio preference check failed", exc_info=True)
            return
        if tries > 0:
            try:
                if getattr(self, "_audio_after_id", None) is not None:
                    app.after_cancel(self._audio_after_id)
                self._audio_after_id = app.after(500, lambda: self._prefer_audio_when_available(url, tries - 1))
            except Exception:  # noqa: BLE001
                pass


def _cover(img: Any, width: int, height: int) -> Any:
    """Scale ``img`` to fill width x height, centre-cropping the overflow."""
    from PIL import Image

    scale = max(width / img.width, height / img.height)
    resized = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                         Image.Resampling.LANCZOS)
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))
