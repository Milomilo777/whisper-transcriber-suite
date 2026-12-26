"""Quick start: two questions on the first launch of a new install.

The user picks the main spoken language and "Fast" or "Best". The folders are behind
"Change...", which opens by itself when the model does not fit. The model comes from the
rule shared with the Accuracy levels
(``core.hardware.model_for_computer``: language, memory, processor and GPU);
each choice shows its download size and a rough time per minute of audio on this
computer (``core.hardware.estimate_seconds_per_audio_minute``). The hardware check can
take a few seconds (it loads the CUDA libraries), so it runs on a daemon thread and a
main-thread ``after`` poll picks the result up, as in ``model_advisor``.

The window never touches the network: the model still downloads on the first
transcription, after Finish. Skip and Finish mean the window never shows again. Closing
or Escape leaves it available on the next launch. After either, the app asks for a model
folder only when the default one cannot be used (``App._settle_model_folder``).
``should_show`` is false for an existing install (see ``core.config.load_config``) and
when ``quick_start_enabled`` is off.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import tkinter as tk
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

from app.dpi import centred_position, fit_size, px, work_area
from app.i18n import N_, _, ngettext, translate
from app.model_text import localize_size_text
from app.theme import fonts, tokens
from app.widgets.platform import pack_dialog_buttons
from app.widgets.tooltip import help_icon
from core import hardware as _hw
from core import hub as _hub
from core import language_models as _lm
from core import distribution, storage
from core.paths import typed_folder

logger = logging.getLogger(__name__)

#: Shown with translate(); the code saved for it is "" (auto-detect), never the label.
AUTO_LANGUAGE_LABEL = N_("Several languages / not sure")
#: (stored mode, label shown with translate())
MODES = (("fast", N_("Fast")), ("best", N_("Best")))

# (GPU status, physical cores) or (GPU status, physical cores, RAM in GB; 0 = unknown).
Probe = Callable[[], "tuple[_hw.CudaStatus, int] | tuple[_hw.CudaStatus, int, float]"]


def language_name_for(code: str) -> str:
    """The Transcribe tab's (English) language name for a Whisper code, or "" (auto / unknown)."""
    from app.domain.languages import WHISPER_LANGUAGES
    from core.language_prior import normalize_whisper_language

    wanted = normalize_whisper_language(code)
    return next((name for name, value in WHISPER_LANGUAGES.items() if value == wanted), "")


def language_options() -> list[tuple[str, str]]:
    """``[(label, whisper code), ...]``; the first entry ("" = auto-detect) is the default.

    The labels are translated; the dialog maps a label back to its code through this list,
    so only the code is ever saved.
    """
    from app.domain.languages import WHISPER_LANGUAGES, subtitle_language_label

    options = [(translate(AUTO_LANGUAGE_LABEL), "")]
    options += [(subtitle_language_label(name), code) for name, code in WHISPER_LANGUAGES.items()]
    return options


def should_show(config: dict[str, Any]) -> bool:
    """True for a new install: a config without ``quick_start_done`` counts as done."""
    # The packaged app starts with a bundled model and managed storage.
    # Quick start would replace that model and offer a video download folder.
    if distribution.is_store_build():
        return False
    return bool(config.get("quick_start_enabled", True)) and not bool(
        config.get("quick_start_done", True)
    )


def should_show_first_file_guidance(
    config: Mapping[str, Any],
    *,
    has_finished_history: bool,
    already_shown: bool = False,
) -> bool:
    """True only for a new user with no finished transcript who has not seen this guidance yet."""
    if already_shown or has_finished_history:
        return False
    return not bool(config.get("first_file_guidance_done", False))


def default_output_folder(config: dict[str, Any]) -> str:
    """The saved download folder, else the user's Downloads folder, else home."""
    current = str(config.get("download_folder") or "").strip()
    if current:
        return current
    downloads = Path.home() / "Downloads"
    return str(downloads if downloads.is_dir() else Path.home())


def short_model_name(config: dict[str, Any], slug: str) -> str:
    """"Small" from the catalog label "Small — fast, moderate accuracy, ...", and a language model's
    name from "Podlodka Whisper Turbo Russian · RU (~1.6 GB)"."""
    from core.model_manager import catalog_entry_info

    label = str((catalog_entry_info(config, slug) or {}).get("label") or slug)
    return re.split(" — | · ", label, maxsplit=1)[0].strip() or slug


def format_per_minute(seconds: float) -> str:
    """Decode time for one minute of audio, rounded the way a person would say it."""
    if seconds < 10:
        return _("under 10 seconds")
    nearest_five = int(round(seconds / 5.0)) * 5
    if nearest_five < 60:
        # English never needs the singular here (10 to 55); other languages get their forms.
        return ngettext("about {n} seconds", "about {n} seconds", nearest_five)
    minutes, rest = divmod(int(round(seconds / 15.0)) * 15, 60)
    if rest == 0:
        return _("about {minutes} min", minutes=minutes)
    return _("about {minutes} min {seconds} s", minutes=minutes, seconds=rest)


@dataclass(frozen=True)
class QuickStartChoice:
    language: str  # Whisper code; "" = several languages / not sure
    mode: str  # "fast" or "best"
    output_folder: str
    ram_gb: float = 0.0  # this computer's memory; 0 = unknown (no cap)
    storage_folder: str = ""  # only an explicit choice changes the old cache layout
    cores: int = 0  # physical; 0 = unknown
    gpu: bool | None = None  # Large v3 can run on the GPU; None = not checked
    engine: str = _lm.ENGINE_WHISPER  # what runs the Whisper picks here

    @property
    def model_slug(self) -> str:
        """The language's measured pick that suits this computer."""
        return _hw.model_for_computer(self.language, self.mode, self._computer)

    @property
    def _computer(self) -> _hw.Computer:
        return _hw.Computer(self.ram_gb, self.cores, self.gpu)

    @property
    def outcome(self) -> str:
        """The model that will really run."""
        row = self.language_model
        return row.model if row is not None else self.model_slug

    @property
    def language_model(self) -> _lm.LanguageModel | None:
        """The one-language model "Best" switches to (Persian: Nemotron ASR), else None."""
        return (_best_language_model(self.language, self._computer, self.engine)
                if self.mode == "best" else None)


def _best_language_model(language: str, computer: _hw.Computer, engine: str) -> _lm.LanguageModel | None:
    usual = _hw.model_for_computer(language, "best", computer)
    return _lm.quick_start_best(language, computer.ram_gb, instead_of=usual, engine=engine)


def _engine(config: dict[str, Any]) -> str:
    return str(config.get("transcribe_backend") or _lm.ENGINE_WHISPER)


@dataclass(frozen=True)
class QuickStartDismissed:
    """The window closed without a persistent setup decision."""


DISMISSED = QuickStartDismissed()
QuickStartResult = QuickStartChoice | QuickStartDismissed | None


def apply_choice(config: dict[str, Any], choice: QuickStartResult) -> None:
    """Write the outcome into ``config``; the caller saves it.

    ``None`` (Skip) only marks the window as done. Finish sets the model the same way
    the Transcribe tab's picker does, the download folder, and the default model
    folder when none is set (so a second first-run window does not follow).
    """
    if isinstance(choice, QuickStartDismissed):
        return
    config["quick_start_done"] = True
    if choice is None:
        return
    from core.model_manager import catalog_resolve_entry

    if choice.storage_folder:
        config["storage_folder"] = choice.storage_folder
        config["hub_folder"] = str(Path(choice.storage_folder) / "models")
        config["model_path"] = ""
    entry = catalog_resolve_entry(config, choice.model_slug)
    if entry is None:
        logger.warning("Quick start: %r is not in the model catalog", choice.model_slug)
    else:
        config["whisper_model"] = choice.model_slug
        config["model"] = entry
        config["model_path"] = ""
        config["model_choice"] = "quick_start"
    if choice.gpu is not None and _hw.large_model_gpu(None, config) is None:
        config["large_model_gpu"] = choice.gpu  # "Best" means the same model after a restart
    row = choice.language_model
    if row is not None:
        # After the Whisper pick above, so the Transcribe tab's way back returns to it.
        _lm.apply_language_model(config, row)
        config["model_choice"] = "quick_start"
    config["download_folder"] = choice.output_folder
    if not _hub.is_hub_configured(config):
        config["hub_folder"] = _hub.normalise_hub_path(str(_hub.default_hub_folder()))


def _probe_hardware() -> tuple[_hw.CudaStatus, int, float]:
    return _hw.isolated_cuda_status(), _hw.physical_cpu_cores(), _hw.system_ram_gb()


def _run_hardware_check(
    config: dict[str, Any], probe: Probe, result: dict[str, Any],
) -> None:
    """Run the blocking hardware check off the Tk thread, holding no Tk objects."""
    try:
        result["force_cpu"] = _hw.cpu_forced(config)
        result["done"] = probe()
    except Exception as e:
        logger.exception("Quick start hardware check failed")
        result["error"] = e


def free_space(folder: Path, *, existing: bool) -> int:
    """Free bytes for ``folder``; raises when it cannot be written. Slow on some volumes."""
    from app.domain.task_outputs import probe_folder_writable

    path = folder
    if not existing:
        # A first-run default cache may not have been created yet.
        while path != path.parent and not path.exists():
            path = path.parent
    probe_folder_writable(str(path))
    return shutil.disk_usage(path).free


def probe_storage(
    owner: tk.Misc, folder: Path, done: Callable[[int | Exception], None], *, existing: bool = True,
) -> None:
    """Check slow volumes away from Tk. Only the owner thread delivers the answer."""
    result: list[int | Exception] = []

    def check() -> None:
        try:
            result.append(free_space(folder, existing=existing))
        except Exception as error:
            result.append(error)

    timer: str | None = None

    def close(event: tk.Event) -> None:
        if event.widget is owner and timer is not None:
            owner.after_cancel(timer)

    def poll() -> None:
        nonlocal timer
        try:
            if not owner.winfo_exists():
                return
        except tk.TclError:
            return
        if result:
            timer = None
            owner.unbind("<Destroy>", binding)
            done(result[0])
        else:
            timer = owner.after(75, poll)

    try:
        threading.Thread(target=check, daemon=True, name="storage-space").start()
    except RuntimeError as error:
        result.append(error)
    binding = owner.bind("<Destroy>", close, add="+")
    timer = owner.after(75, poll)


def space_text(folder: Path, free: int) -> str:
    from core.model_manager import _fmt_bytes

    # An external disk on macOS or Linux has the same anchor as the system disk.
    return _("Free disk space: {free} on {drive}", free=_fmt_bytes(free), drive=folder)


def _download_bytes(config: dict[str, Any], choice: QuickStartChoice) -> int:
    from core.backends import mlx_whisper_be
    from core.model_manager import _approx_model_bytes

    row = choice.language_model
    if row:
        extra = _lm.TRANSFORMERS_ENGINE_GB if row.engine == _lm.ENGINE_TRANSFORMERS else 0
        return int((row.size_gb + extra) * 1024**3)
    if config.get("transcribe_backend") == "mlx_whisper":
        size = mlx_whisper_be.approx_bytes_for({"whisper_model": choice.model_slug})
        if size:
            return size
    return _approx_model_bytes(config, choice.model_slug)


def _space_problem(config: dict[str, Any], choice: QuickStartChoice, folder: Path, free: int, *,
                   sample: bool = False) -> str:
    """Why the chosen model does not fit into ``folder``, or ""."""
    from core.model_manager import _FREE_SPACE_MARGIN, _fmt_bytes

    if sample and (config.get("transcribe_backend") or "faster_whisper") == "faster_whisper" and not choice.language_model:
        from core.model_manager import _approx_model_bytes
        from core.sample_clip import SAMPLE_MODEL
        need = _approx_model_bytes(config, SAMPLE_MODEL)
    else:
        need = _download_bytes(config, choice)
    if free >= need + _FREE_SPACE_MARGIN:
        return ""
    return _(
        "Not enough free disk space: this needs about {need} plus {margin} kept free on {drive} "
        "and only {free} is free. Free some space, then try again.",
        need=_fmt_bytes(need), margin=_fmt_bytes(_FREE_SPACE_MARGIN), drive=folder, free=_fmt_bytes(free))


def default_folder_problem(config: dict[str, Any], folder: Path) -> str:
    """Why the default model folder cannot hold the model in use, or "". Blocking."""
    from core.model_manager import (
        DEFAULT_MODEL_SLUG, _FREE_SPACE_MARGIN, _approx_model_bytes, _fmt_bytes, model_downloaded,
    )

    slug = str(config.get("whisper_model") or DEFAULT_MODEL_SLUG)
    try:
        free = free_space(folder, existing=False)
    except (OSError, ValueError) as error:
        return f"The default model folder cannot be used: {folder}: {error}"
    need = 0 if model_downloaded(config, slug) else _approx_model_bytes(config, slug)
    if free < need + _FREE_SPACE_MARGIN:
        return (f"The default model folder is too small: {folder}: about {_fmt_bytes(need)} needed, "
                f"{_fmt_bytes(free)} free")
    return ""


def storage_error(owner: tk.Misc, folder: Path, error: Exception) -> None:
    messagebox.showwarning(
        _("Folder unavailable"),
        _("Cannot create or use this folder:\n{folder}\n\n{error}", folder=folder, error=error),
        parent=owner,
    )


class QuickStartDialog(tk.Toplevel):
    """Modal window; Finish, Skip and temporary dismissal have distinct results."""

    def __init__(
        self,
        master: "tk.Misc",
        config: dict[str, Any],
        *,
        on_done: Callable[[QuickStartResult], bool | None],
        probe: Probe | None = None,
        on_try_sample: Callable[[], None] | None = None,
        on_choose_file: Callable[[], object] | None = None,
    ) -> None:
        super().__init__(master)
        self._on_try_sample = on_try_sample
        self._on_choose_file = on_choose_file
        self._choose_file_next = False
        self._placed = False
        try:
            self._open_window(master, config, on_done, probe)
        except Exception:
            # Never leave an empty window (holding the grab) behind: the caller
            # falls back to the old first-run path.
            try:
                self.grab_release()
                self.destroy()
            except tk.TclError:
                pass
            raise

    def _open_window(
        self,
        master: "tk.Misc",
        config: dict[str, Any],
        on_done: Callable[[QuickStartResult], bool | None],
        probe: Probe | None,
    ) -> None:
        self.title(_("Quick start"))
        self.transient(master)  # type: ignore[arg-type]
        self.resizable(True, True)
        self.protocol("WM_DELETE_WINDOW", self.dismiss)
        self.bind("<Escape>", lambda _e: self.dismiss())  # as the close button
        self._config = config
        self._on_done = on_done
        self._closed = False
        self._hardware: tuple[_hw.CudaStatus, int] | None = None
        # Read at once (it is instant) so Finish before the slow GPU check ends
        # still caps the model; an injected probe (tests) supplies its own.
        self._ram_gb = _hw.system_ram_gb() if probe is None else 0.0
        self._cores = 0
        self._gpu = _hw.large_model_gpu(None, config)
        self._finish_after_check: bool | None = None  # finish()'s try_sample while it waits
        self._force_cpu = False
        self._result: dict[str, Any] = {}
        self._storage_folder = ""
        self._space_request = 0
        self._free: tuple[Path, int] | None = None  # the folder asked about, its free bytes
        self._download_size = dict.fromkeys((mode for mode, _title in MODES), "")
        self._space = tk.StringVar(master=self, value=_("Checking…"))

        self._languages = language_options()
        self.language_var = tk.StringVar(master=self, value=self._languages[0][0])
        self.mode_var = tk.StringVar(master=self, value="fast")
        self.folder_var = tk.StringVar(master=self, value=default_output_folder(config))
        self.mode_detail_vars = {m: tk.StringVar(master=self) for m, _label in MODES}
        self.language_model_note_var = tk.StringVar(master=self)
        self.hardware_var = tk.StringVar(master=self, value=_("Checking this computer…"))
        self._build()
        self.mode_var.trace_add("write", lambda *_a: self._refresh_try_button())
        self._refresh_details()

        self.update_idletasks()
        try:
            self.grab_set()
        except tk.TclError:
            pass  # headless test runs cannot always grab
        self._center_on(master)

        self._thread = threading.Thread(
            target=_run_hardware_check,
            args=(dict(config), probe or _probe_hardware, self._result),
            daemon=True,
        )
        self._thread.start()
        self._poll_id: str | None = self.after(100, self._poll)

    # ---------- layout -----------------------------------------------------

    def _build(self) -> None:
        from app.widgets.tabs import fit_or_scroll

        self._scroll_body = fit_or_scroll(self)
        body = ttk.Frame(self._scroll_body, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Frame(body, width=px(524), height=1).pack()  # room for the wrapped lines below
        ttk.Label(
            body, text=_("Welcome! Two quick questions"), font=fonts.font(body, "strong"),
        ).pack(anchor="w")
        ttk.Label(
            body, text=_("You can change each of them later."), foreground=tokens.themed(tokens.TEXT_MUTED),
        ).pack(anchor="w", pady=(0, 12))

        ttk.Label(body, text=_("1. Main language you will transcribe")).pack(anchor="w")
        self.language_combo = ttk.Combobox(
            body, textvariable=self.language_var, state="readonly", width=34,
            values=[label for label, _code in self._languages],
        )
        self.language_combo.pack(anchor="w", pady=(4, 12))
        self.language_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_details())

        question = ttk.Frame(body)
        question.pack(anchor="w")
        ttk.Label(question, text=_("2. Speed or quality")).pack(side="left")
        # Where the times come from, for who wants to know.
        help_icon(question, self.hardware_var.get).pack(side="left", padx=(6, 0))
        for mode, title in MODES:
            ttk.Radiobutton(
                body, text=translate(title), value=mode, variable=self.mode_var,
            ).pack(anchor="w", pady=(4, 0))
            ttk.Label(
                body, textvariable=self.mode_detail_vars[mode], foreground=tokens.themed(tokens.TEXT_MUTED),
                wraplength=px(500), justify="left",
            ).pack(anchor="w", padx=(24, 0))
        ttk.Label(
            body, textvariable=self.language_model_note_var, foreground=tokens.themed(tokens.TEXT_MUTED),
            wraplength=px(500), justify="left",
        ).pack(anchor="w", padx=(24, 0))
        self._hardware_note = ttk.Label(
            body, text=self.hardware_var.get(), foreground=tokens.themed(tokens.TEXT_MUTED),
            wraplength=px(500), justify="left",
        )
        self._hardware_note.pack(anchor="w", pady=(4, 0))
        self.hardware_var.trace_add("write", lambda *_a: self._show_hardware_note())
        self._download_note = ttk.Label(body, wraplength=px(500), justify="left")
        self._download_note.pack(anchor="w", pady=(4, 12))

        ttk.Label(body, text=_("Folder for downloaded videos and audio")).pack(anchor="w")
        self._folder_line = ttk.Frame(body)
        self._folder_line.pack(fill="x", pady=(4, 0))
        ttk.Button(self._folder_line, text=_("Change..."), command=self._show_folders).pack(side="right")
        ttk.Label(
            self._folder_line, textvariable=self.folder_var, foreground=tokens.themed(tokens.TEXT_MUTED),
            wraplength=px(390), justify="left",
        ).pack(side="left")
        self._folders = ttk.Frame(body)
        self._build_folders(self._folders)
        self._check_space()

        actions = self._actions = ttk.Frame(self, padding=(16, 6, 16, 12))
        actions.grid(row=1, column=0, columnspan=2, sticky="ew")
        ttk.Button(actions, text=_("Skip"), command=self.skip).pack(side="left", padx=(0, 24))
        finish = ttk.Button(actions, text=_("Finish"), command=self.finish_only)
        self._try_button: ttk.Button | None = None
        others = [finish]
        if self._on_try_sample is not None:
            self._try_button = ttk.Button(
                actions, text=_("Save & try English sample"), command=self.finish_and_try_sample,
            )
            others.insert(0, self._try_button)
        main = finish
        if self._on_choose_file is not None:
            main = ttk.Button(
                actions, text=_("Transcribe your first file"), command=self.finish_and_choose_file,
            )
        main.configure(style="Accent.TButton")
        pack_dialog_buttons(main, *(button for button in others if button is not main))

    def _build_folders(self, panel: ttk.Frame) -> None:
        """What "Change…" opens: the download folder, the storage folder and its free space."""
        row = ttk.Frame(panel)
        row.pack(fill="x", pady=(0, 12))
        ttk.Button(row, text=_("Browse…"), command=self._browse).pack(side="right", padx=(6, 0))
        ttk.Entry(row, textvariable=self.folder_var, width=52).pack(
            side="left", fill="x", expand=True,
        )

        storage_row = ttk.Frame(panel)
        storage_row.pack(fill="x")
        ttk.Label(storage_row, text=_("Models, optional components and temporary media"),
                  wraplength=px(290)).pack(side="left", fill="x", expand=True)
        ttk.Button(storage_row, text=_("Browse…"), command=self._browse_storage).pack(side="right")
        self._use_default = ttk.Button(storage_row, text=_("Use default"), command=self._use_default_storage,
                                       state="disabled")
        self._use_default.pack(side="right", padx=(4, 6))
        self._space_label = ttk.Label(panel, textvariable=self._space, wraplength=px(500), justify="left")
        self._space_label.pack(anchor="w")
        self._model_note = tk.StringVar(master=self)
        ttk.Label(
            panel, textvariable=self._model_note,
            foreground=tokens.themed(tokens.TEXT_MUTED), wraplength=px(500), justify="left",
        ).pack(anchor="w", pady=(0, 6))

    def _show_hardware_note(self) -> None:
        """Under the choices only while checking or when it failed; then in the hover help."""
        if "done" in self._result:
            self._hardware_note.pack_forget()
        else:
            self._hardware_note.configure(text=self.hardware_var.get())

    def _show_folders(self) -> None:
        """Open the folder rows; also done without a click when the space is short."""
        if self._folders.winfo_manager():
            return
        self._folder_line.pack_forget()
        self._folders.pack(fill="x", pady=(4, 0))
        self._grow_to_fit()

    def _wanted_size(self) -> tuple[int, int]:
        return fit_size(self, max(self._actions.winfo_reqwidth(),
                                  self._scroll_body.winfo_reqwidth() + px(24)),
                        self._actions.winfo_reqheight() + self._scroll_body.winfo_reqheight() + px(24))

    def _grow_to_fit(self) -> None:
        """Make room for text that got longer; never shrink the window under the pointer."""
        if not self._placed:
            return  # _center_on measures everything once
        self.update_idletasks()
        old = (self.winfo_width(), self.winfo_height())
        width, height = (max(pair) for pair in zip(old, self._wanted_size()))
        if (width, height) == old:
            return
        area_x, area_y, area_w, area_h = work_area(self)[:4]
        x = max(area_x, min(self.winfo_x(), area_x + area_w - width))
        y = max(area_y, min(self.winfo_y(), area_y + area_h - height - px(32)))
        self.geometry(f"{width}x{height}+{x}+{y}")

    def _center_on(self, master: "tk.Misc") -> None:
        try:
            master.update_idletasks()
            w, h = self._wanted_size()
            box = None
            if master.winfo_viewable():
                box = (master.winfo_rootx(), master.winfo_rooty(), master.winfo_width(), master.winfo_height())
            x, y = centred_position(box, (w, h), work_area(master)[:4], px(32))
            self.geometry(f"{w}x{h}+{x}+{y}")
        except tk.TclError:
            pass
        self._placed = True

    # ---------- state ------------------------------------------------------

    def language_code(self) -> str:
        label = self.language_var.get()
        return next((code for name, code in self._languages if name == label), "")

    def choice(self) -> QuickStartChoice:
        return QuickStartChoice(
            language=self.language_code(),
            mode=self.mode_var.get(),
            output_folder=self.folder_var.get().strip(),
            ram_gb=self._ram_gb,
            storage_folder=self._storage_folder,
            cores=self._cores,
            gpu=self._gpu,
            engine=_engine(self._config),
        )

    def _refresh_details(self) -> None:
        from core.backends import mlx_whisper_be
        from core.model_manager import approx_download_size_text

        language = self.language_code()
        mlx = self._config.get("transcribe_backend") == "mlx_whisper"
        self.language_model_note_var.set("")
        self._download_size = dict.fromkeys(self._download_size, "")
        for mode, _title in MODES:
            computer = _hw.Computer(self._ram_gb, self._cores, self._gpu)
            row = _best_language_model(language, computer, _engine(self._config)) if mode == "best" else None
            if row is not None:
                # No time estimate: the benchmark speeds are Whisper's.
                size = row.size_gb + (_lm.TRANSFORMERS_ENGINE_GB if row.engine == _lm.ENGINE_TRANSFORMERS else 0.0)
                self._download_size[mode] = localize_size_text(f"about {size:g} GB")
                self.mode_detail_vars[mode].set(" · ".join(
                    [row.name, _("{size} download", size=self._download_size[mode])]))
                note = _("{name} writes {language} only, whatever language is picked.",
                         name=row.name, language=self.language_var.get())
                if row.engine == _lm.ENGINE_TRANSFORMERS:
                    note += " " + _(
                        "It runs on the local transformers engine, which installs once the first "
                        "time (about 1 GB more), gives no word-level timestamps and ignores the "
                        "Whisper options (hot words, prompt).")
                self.language_model_note_var.set(note)
                continue
            slug = _hw.model_for_computer(language, mode, computer)
            uncapped = _hw.model_for_computer(language, mode, replace(computer, ram_gb=float("inf")))
            parts = [short_model_name(self._config, slug)]
            size_text = approx_download_size_text(self._config, slug)
            if mlx and (nbytes := mlx_whisper_be.approx_bytes_for({"whisper_model": slug})):
                size_text = (f"about {nbytes // 1_000_000} MB" if nbytes < 1_000_000_000
                             else f"about {nbytes / 1_000_000_000:.2g} GB")
            size = self._download_size[mode] = localize_size_text(size_text)
            # Each part is a whole phrase; " · " lists them.
            if size:
                parts.append(_("{size} download", size=size))
            if self._hardware is not None and not mlx:
                status, cores = self._hardware
                seconds = _hw.estimate_seconds_per_audio_minute(
                    slug, status, physical_cores=cores, force_cpu=self._force_cpu,
                )
                if seconds is not None:
                    parts.append(_("{time} per minute of audio", time=format_per_minute(seconds)))
            if slug != uncapped:
                parts.append(_("sized for this computer's {ram} GB of memory",
                               ram=f"{self._ram_gb:.0f}"))
            self.mode_detail_vars[mode].set(" · ".join(parts))
        self._refresh_try_button()
        self._grow_to_fit()

    def _refresh_try_button(self) -> None:
        """Follow the chosen model: its one-time download, whether it fits on the drive, and
        the English sample, which is off for a model that writes only another language."""
        size = self._download_size.get(self.mode_var.get())
        self._download_note.configure(text=_(
            "The speech model is downloaded once ({size}). After that it works offline.", size=size,
        ) if size else "")
        if self._model_folder() != self._preview_folder:
            self._check_space()
        else:
            self._show_space()
        button = getattr(self, "_try_button", None)
        if button is None:
            return
        from core.sample_clip import SAMPLE_CLIP_LANGUAGE

        row = self.choice().language_model
        button.state(["disabled"] if row is not None and row.language != SAMPLE_CLIP_LANGUAGE else ["!disabled"])

    def _hardware_text(self, status: _hw.CudaStatus, cores: int) -> str:
        # {where} is one of two whole phrases, set into the sentences below.
        where = _("{cores}-core processor", cores=cores) if cores else _("processor")
        if self._force_cpu:
            return _(
                "The settings run transcription on this computer's {where}, so the times "
                "are for it (Advanced settings > Re-detect hardware changes that).", where=where,
            )
        if status.usable:
            gpu = status.gpu_name or _("your NVIDIA GPU")
            if status.memory_mb:
                return _(
                    "Times are rough estimates for {gpu} ({memory} GB), from faster-whisper's "
                    "published GPU benchmark; a model too large for its memory runs on the "
                    "{where} and shows that slower time.",
                    gpu=gpu, memory=f"{status.memory_mb / 1024:.0f}", where=where,
                )
            return _(
                "Times are rough estimates for {gpu}, from faster-whisper's "
                "published GPU benchmark; a model too large for its memory runs on the "
                "{where} and shows that slower time.", gpu=gpu, where=where,
            )
        if status.gpu_present:
            return _(
                "{gpu} cannot be used yet, so the times are "
                "for this computer's {where} (Advanced settings > Re-detect hardware "
                "explains why).", gpu=status.gpu_name or _("Your NVIDIA GPU"), where=where,
            )
        return _(
            "Times are rough estimates for this computer's {where}, measured on a "
            "4-core desktop processor; a newer processor is faster, an older laptop slower.",
            where=where,
        )

    # ---------- background check ------------------------------------------

    def _poll(self) -> None:
        self._poll_id = None
        if self._closed:
            return
        if "error" in self._result:
            self._gpu = bool(self._gpu)  # an unchecked GPU cannot be counted on
            self.hardware_var.set(_("Could not check this computer, so no time estimate is shown."))
            self._refresh_details()
            self._resume_finish()
            return
        if "done" not in self._result:
            self._poll_id = self.after(100, self._poll)
            return
        self._force_cpu = bool(self._result.get("force_cpu", False))
        status, cores, *rest = self._result["done"]
        if rest:
            self._ram_gb = float(rest[0])
        self._hardware = (status, cores)
        self._cores = cores
        self._gpu = _hw.large_model_gpu(
            status, {**self._config, **({"device": "cpu"} if self._force_cpu else {})})
        # The timing benchmarks describe Faster-Whisper on CPU or CUDA.
        if self._config.get("transcribe_backend") == "mlx_whisper":
            self.hardware_var.set("MLX · " + _("Apple GPU"))
        else:
            self.hardware_var.set(self._hardware_text(status, cores))
        self._refresh_details()
        self._resume_finish()

    def _resume_finish(self) -> None:
        """Carry out a Finish that waited for the answer about the GPU."""
        try_sample, self._finish_after_check = self._finish_after_check, None
        if try_sample is not None:
            self.finish(try_sample)

    # ---------- actions ----------------------------------------------------

    def _browse_storage(self) -> None:
        folder = filedialog.askdirectory(
            parent=self, title=_("Models, optional components and temporary media"), mustexist=True,
        )
        if folder:
            self._storage_folder = str(storage.new_folder(Path(folder).absolute()))
            self._use_default.configure(state="normal")
            self._check_space()

    def _use_default_storage(self) -> None:
        self._storage_folder = ""
        self._use_default.configure(state="disabled")
        self._check_space()

    def _model_folder(self) -> Path:
        choice = self.choice()
        row = choice.language_model
        if row and row.engine == _lm.ENGINE_TRANSFORMERS:
            if self._storage_folder:
                return Path(self._storage_folder) / "huggingface"
            from huggingface_hub.constants import HF_HUB_CACHE
            return Path(HF_HUB_CACHE)
        hub = (Path(self._storage_folder) / "models" if self._storage_folder else
               Path(str(self._config.get("hub_folder") or "").strip() or _hub.default_hub_folder()))
        if row is None and self._config.get("transcribe_backend") == "mlx_whisper":
            from core.backends import mlx_whisper_be
            return mlx_whisper_be.model_folder({"hub_folder": str(hub), "whisper_model": choice.model_slug})
        return hub

    def _show_space(self) -> None:
        """Free space in the folder rows; too little for the chosen model opens them."""
        if self._free is None:
            return  # still checking, or the folder cannot be used
        problem = _space_problem(self._config, self.choice(), *self._free)
        self._space.set(problem or space_text(*self._free))
        self._space_label.configure(foreground=tokens.themed(tokens.DANGER_TEXT) if problem else "")
        if problem:
            self._show_folders()

    def _check_space(self, finish: QuickStartChoice | None = None, try_sample: bool = False) -> None:
        self._space_request += 1
        request = self._space_request
        chosen = self._storage_folder
        hub = self._preview_folder = self._model_folder()
        folder = Path(chosen).parent if chosen else hub
        self._model_note.set(_(
            "Transcripts are saved next to the file they come from. The model "
            "downloads the first time you transcribe and is kept in "
            "{folder}.", folder=hub,
        ))
        self._space.set(_("Checking…"))
        self._free = None

        def ready(result: int | Exception) -> None:
            if self._closed or request != self._space_request:
                return
            if isinstance(result, Exception):
                self._space.set(_("Folder unavailable"))
                self._show_folders()
                if chosen or finish is not None:
                    storage_error(self, folder, result)
                return
            self._free = (folder, result)
            self._show_space()
            if finish is None:
                return
            if self.choice() != finish:
                # Options (including the hardware estimate) changed while checking.
                self.finish(try_sample)
                return
            problem = _space_problem(self._config, finish, folder, result, sample=try_sample)
            if problem:
                messagebox.showwarning(_("Folder unavailable"), problem, parent=self)
                return
            if not chosen:
                self._finish_choice(finish, try_sample)
                return
            root = Path(chosen)
            try:
                storage.reserve(root)
            except OSError as error:
                storage_error(self, root, error)
                return
            if not self._finish_choice(finish, try_sample):
                # Failed saves never adopt the choice. Retry with a fresh directory.
                try:
                    root.rmdir()
                except OSError:
                    self._storage_folder = str(storage.new_folder(folder))
                    self._check_space()

        probe_storage(self, folder, ready, existing=bool(chosen))

    def _browse(self) -> None:
        initial = self.folder_var.get().strip()
        folder = filedialog.askdirectory(
            parent=self, title=_("Folder for downloaded videos and audio"),
            initialdir=initial if os.path.isdir(initial) else None, mustexist=False,
        )
        if folder:
            self.folder_var.set(os.path.normpath(folder))

    def finish_and_try_sample(self) -> None:
        """Finish, then transcribe the bundled sample clip with the chosen model."""
        self.finish(try_sample=True)

    def finish_and_choose_file(self) -> None:
        """Finish, then ask for the first file to transcribe."""
        self._choose_file_next = True
        self.finish()

    def finish_only(self) -> None:
        self._choose_file_next = False
        self.finish()

    def finish(self, try_sample: bool = False) -> None:
        choice = self.choice()
        if try_sample and self._try_button is not None and self._try_button.instate(["disabled"]):
            return
        if not choice.output_folder:
            messagebox.showwarning(
                _("Pick a folder"), _("Choose a folder for downloaded videos and audio."), parent=self,
            )
            return
        try:
            # A relative name typed by hand must not land in the app's working folder.
            folder = os.path.normpath(typed_folder(choice.output_folder))
            os.makedirs(folder, exist_ok=True)
            choice = replace(choice, output_folder=folder)
        except (OSError, ValueError) as e:  # ValueError: e.g. a NUL character
            messagebox.showwarning(
                _("Folder unavailable"),
                _("Cannot create or use this folder:\n{folder}\n\n{error}",
                  folder=choice.output_folder, error=e),
                parent=self,
            )
            return
        self.folder_var.set(folder)
        if choice.gpu is None and choice.outcome != replace(choice, gpu=False).outcome:
            # "Checking this computer…" is still shown: the answer decides the model.
            self._finish_after_check = try_sample
            return
        self._check_space(choice, try_sample)

    def _finish_choice(self, choice: QuickStartChoice, try_sample: bool) -> bool:
        if not self._close(choice):
            if not self._closed:
                messagebox.showwarning(
                    _("Save failed"),
                    _("Not saved, so the app stays open."), parent=self,
                )
            return False
        if try_sample and self._on_try_sample is not None:
            self._on_try_sample()
        elif self._choose_file_next and self._on_choose_file is not None:
            self._on_choose_file()
        return True

    def skip(self) -> None:
        self._close(None)

    def dismiss(self) -> None:
        self._close(DISMISSED)

    def _close(self, choice: QuickStartResult) -> bool:
        if self._closed:
            return False
        self._closed = True
        if self._poll_id is not None:
            try:
                self.after_cancel(self._poll_id)
            except tk.TclError:
                pass
            self._poll_id = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        refused = False
        try:
            refused = self._on_done(choice) is False
        finally:
            if refused:
                self._closed = False
                try:
                    self.grab_set()
                    self._poll_id = self.after(100, self._poll)
                except tk.TclError:
                    pass
            else:
                try:
                    self.destroy()
                except tk.TclError:
                    pass
        return not refused
