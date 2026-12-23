"""The "Best model for this computer" dialog: Whisper models for this hardware.

Opened from the Transcribe tab's "Best for this PC…" button. The hardware
check (``core.hardware.cuda_status`` + ``recommend_models``) can take a few
seconds on a first run (it loads the CUDA libraries), so it runs on a daemon
thread; the result is picked up by a main-thread ``after`` poll -- the worker
never touches Tk (``after`` from another thread raises on Python 3.14).
"""
from __future__ import annotations

import logging
import sys
import threading
import tkinter as tk
from tkinter import ttk
from typing import TYPE_CHECKING, Any

from app.dpi import place_over, px
from app import i18n
from app.i18n import N_, _, pgettext, translate
from app.model_text import localize_model_label, localize_size_text
from app.theme import fonts, tokens
from core import hardware as _hw
from core import distribution, offline
from core.accuracy import BALANCED_MODEL
from core.language_models import normalize

if TYPE_CHECKING:
    from app.app import App

logger = logging.getLogger(__name__)

# The names of the Transcribe tab's Accuracy choice: Large v3 Turbo is "Balanced" there.
_TITLES = {"fastest": N_("Fast"), "accurate": N_("Best")}


def advisor_summary(
    status: _hw.CudaStatus,
    *,
    cores: int,
    ram_gb: float,
    platform: str = sys.platform,
    force_cpu: bool = False,
) -> str:
    """The sentence above the picks: which hardware the advice is for."""
    # {cpu} is one of four whole phrases, set into the sentences below.
    ram = f"{ram_gb:.0f}"
    if cores and ram_gb:
        cpu = _("{cores} CPU cores, {ram} GB memory", cores=cores, ram=ram)
    elif cores:
        cpu = _("{cores} CPU cores", cores=cores)
    elif ram_gb:
        cpu = _("the CPU, {ram} GB memory", ram=ram)
    else:
        cpu = _("the CPU")
    if distribution.is_store_build():
        return cpu
    if force_cpu:
        return _(
            "The settings run transcription on the CPU, so these are for {cpu}. "
            "Advanced > Re-detect hardware changes that.", cpu=cpu,
        )
    if status.usable:
        gpu = status.gpu_name or _("NVIDIA GPU")
        if status.memory_mb:
            return _("{gpu}, {memory} GB: models run on the GPU.", gpu=gpu,
                     memory=f"{status.memory_mb / 1024:.0f}")
        return _("{gpu}: models run on the GPU.", gpu=gpu)
    if status.gpu_present:
        return _(
            "{gpu} cannot be used yet, so "
            "these are for {cpu}. Advanced > Re-detect hardware explains "
            "why and can fix it; then open this window again.",
            gpu=status.gpu_name or _("Your NVIDIA GPU"), cpu=cpu,
        )
    if platform == "darwin":
        return _("This Mac runs models on {cpu}.", cpu=cpu)
    return _("No usable NVIDIA GPU, so models run on {cpu}.", cpu=cpu)


def _run_advisor_check(
    config: dict[str, Any], result: dict[str, Any], language: str | None = None,
) -> None:
    """Run the blocking hardware check off the Tk thread, holding no Tk objects."""
    try:
        status = _hw.CudaStatus(False, False) if distribution.is_store_build() else _hw.isolated_cuda_status()
        force_cpu = _hw.cpu_forced(config)
        ram_gb = _hw.system_ram_gb()
        cores = _hw.physical_cpu_cores()
        result["done"] = (
            status,
            _hw.recommend_models(
                status, ram_gb=ram_gb, cpu_cores=cores, force_cpu=force_cpu, language=language,
            ),
            ram_gb,
            cores,
            force_cpu,
        )
    except Exception as e:
        logger.exception("Model recommendation failed")
        result["error"] = e


class ModelAdvisorDialog(tk.Toplevel):
    """Shows one or two recommended models with a "Use this model" button."""

    def __init__(self, master: "tk.Misc", app: "App") -> None:
        super().__init__(master)
        self.app = app
        self.title(_("Best model for this computer"))
        self.transient(master)  # type: ignore[arg-type]
        self.resizable(False, False)
        self.bind("<Escape>", lambda _e: self.destroy())  # as the close button
        self._result: dict[str, Any] = {}

        body = ttk.Frame(self, padding=14)
        body.pack(fill="both", expand=True)
        self.summary_var = tk.StringVar(value=_("Checking this computer…"))
        ttk.Label(
            body, textvariable=self.summary_var, wraplength=px(520), justify="left",
        ).pack(anchor="w", pady=(0, 10))
        self.picks_frame = ttk.Frame(body)
        self.picks_frame.pack(fill="x")
        ttk.Button(body, text=pgettext("button", "Close"), command=self.destroy).pack(anchor="e", pady=(12, 0))
        place_over(self, master)

        self._thread = threading.Thread(
            target=_run_advisor_check,
            args=(dict(app.app_config), self._result, normalize(app._selected_transcribe_language())),
            daemon=True,
        )
        self._thread.start()
        self.after(100, self._poll)

    # ---------- background check ----------------------------------------

    def _poll(self) -> None:
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        if "error" in self._result:
            self.summary_var.set(_("Could not check this computer: {error}", error=self._result["error"]))
            return
        if "done" not in self._result:
            self.after(100, self._poll)
            return
        status, picks, ram_gb, cores, force_cpu = self._result["done"]
        self.app._accuracy_gpu = _hw.runs_on_gpu("large-v3", status)
        self._show(status, picks, ram_gb, cores, force_cpu)

    # ---------- result ----------------------------------------------------

    def _show(
        self,
        status: _hw.CudaStatus,
        picks: list[_hw.ModelPick],
        ram_gb: float,
        cores: int,
        force_cpu: bool = False,
    ) -> None:
        self.summary_var.set(
            advisor_summary(status, cores=cores, ram_gb=ram_gb, force_cpu=force_cpu)
        )

        from core.model_manager import (
            DEFAULT_MODEL_SLUG,
            approx_download_size_text,
            catalog_models,
            model_downloaded,
        )

        cfg = self.app.app_config
        labels = dict(catalog_models(cfg))
        current = str(cfg.get("whisper_model") or DEFAULT_MODEL_SLUG)
        english = i18n.current_language() == "en"
        shown = 0
        for pick in picks:
            if pick.slug not in labels:
                continue  # not in this catalog (e.g. a trimmed online catalog)
            if len(picks) == 1:
                title = _("Recommended")
            else:
                title = _("Balanced") if pick.slug == BALANCED_MODEL else translate(_TITLES[pick.kind])
            card = ttk.LabelFrame(self.picks_frame, text=title, padding=10)
            card.pack(fill="x", pady=(0, 8))
            ttk.Label(
                card, text=localize_model_label(cfg, pick.slug, labels[pick.slug]),
                font=fonts.font(card, "strong"),
            ).pack(anchor="w")
            if english:  # core.hardware words its reasons in English only
                ttk.Label(card, text=pick.reason, wraplength=px(500), justify="left").pack(
                    anchor="w", pady=(2, 4),
                )
            shown += 1
            if model_downloaded(cfg, pick.slug):
                note = _("Already downloaded.")
            elif offline.is_offline(cfg):
                note = _(
                    "Not downloaded yet, and Work offline is on: turn it off "
                    "to download this model."
                )
            else:
                size = localize_size_text(approx_download_size_text(cfg, pick.slug))
                note = (_("Downloads once on first use ({size}).", size=size) if size
                        else _("Downloads once on first use."))
            ttk.Label(card, text=note, foreground=tokens.themed(tokens.TEXT_MUTED)).pack(anchor="w")
            btn = ttk.Button(
                card, text=_("Use this model"),
                command=lambda slug=pick.slug: self._use(slug),
            )
            btn.pack(anchor="e", pady=(6, 0))
            if pick.slug == current:
                btn.configure(text=_("Current model"))
                btn.state(["disabled"])
        if not shown:
            ttk.Label(
                self.picks_frame, wraplength=px(500), justify="left",
                text=_(
                    "None of the recommended models is in this model list. "
                    "Pick a model in the Transcribe tab instead."
                ),
            ).pack(anchor="w")

    def _use(self, slug: str) -> None:
        """Pick ``slug`` exactly as choosing it in the Transcribe tab does."""
        from core.model_manager import catalog_models

        label = dict(catalog_models(self.app.app_config)).get(slug)
        var = getattr(self.app, "transcribe_model_var", None)
        if not label or var is None:
            return
        var.set(label)
        self.app._on_model_selected(choice="advisor")
        if str(self.app.app_config.get("whisper_model") or "") == slug:
            self.destroy()  # applied (a declined "stop the running job?" keeps it open)


def open_model_advisor(master: "tk.Misc", app: "App") -> ModelAdvisorDialog:
    return ModelAdvisorDialog(master, app)
