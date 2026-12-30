"""Hardware autodetect wizard (v0.8).

Modal Toplevel that surfaces every accelerator tier the host
supports (probed by :mod:`core.hardware`), highlights the one the
bundled faster_whisper backend can actually drive, lets the user
override the auto-pick, and persists the choice to
``hardware.json``. ``core.transcriber.detect_device`` reads that
file on the next model load.

Layout:

  +----------------------------------------------------------+
  |  Detected hardware:                                       |
  |  +------+---------------------------------+-------------+ |
  |  |  ✓   | NVIDIA CUDA (float16) — RTX… | recommended  | |
  |  |      | Snapdragon X NPU (QNN) — …    | install ext. | |
  |  |      | CPU int8 — Intel i7-…         | fallback     | |
  |  +------+---------------------------------+-------------+ |
  |  Selected tier: NVIDIA CUDA (float16)                     |
  |  (why an NVIDIA GPU cannot be used yet + how to fix it)   |
  |  [ Re-probe ] [ Copy diagnostics ]                        |
  |  [ Install GPU support ]  (only when that is the fix)     |
  |                                                           |
  |                    [ Cancel ] [ Save and use ]            |
  +----------------------------------------------------------+

There is no speed benchmark here: transcription runs in a worker
process, so the GUI process has no loaded model to time, and a timing
on a silent clip says nothing about the tier being saved.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Callable, Optional

from app.domain.log_line import for_details, for_person
from app import rtl_layout
from app.dpi import place_over, px
from app.i18n import N_, _, pgettext, translate
from app.theme import fonts, tokens
from app.widgets.error_dialog import show_error
from app.widgets.platform import pack_dialog_buttons
from app.offline_text import refusal_text
from core import hardware as _hw
from core import offline

if TYPE_CHECKING:
    from app.app import App


logger = logging.getLogger(__name__)


# Tree iid of the informational "NVIDIA CUDA — needs setup" row; not a tier.
_CUDA_INFO_ROW = "cuda_unusable"


# The reasons of core.hardware for "no card is used", word for word, for the catalogs.
_REASONS_WITHOUT_CARD = (
    N_("The NVIDIA driver is missing or too old. If this computer has an NVIDIA card, install the current driver."),
    N_("No NVIDIA CUDA GPU was found."),
    N_("This build runs on the processor only."),
)


@dataclass
class _ProbeBox:
    """Plain shared state between the reprobe worker thread and the Tk poll."""

    seq: int = 0
    result: tuple[int, list[_hw.Tier], _hw.CudaStatus | None] | None = None


def _run_reprobe_worker(lock: threading.Lock, box: _ProbeBox, seq: int) -> None:
    """Daemon-thread body: run the blocking probe, stash the result without holding Tk objects."""
    with lock:
        if seq != box.seq:
            return
    tiers, status = _hw.probe_hardware_snapshot()
    with lock:
        if seq == box.seq:
            box.result = (seq, tiers, status)


def graphics_offer() -> str:
    return _("Use the graphics chip (AMD, Intel) · 39 MB · experimental")


class HardwareWizard(tk.Toplevel):
    """Modal wizard for picking the acceleration tier."""

    PROBE_TIMEOUT_S = 60.0

    def __init__(self, master: "tk.Tk | tk.Toplevel", *, app: "App | None" = None,
                 graphics: Callable[[], None] | None = None) -> None:
        super().__init__(master)
        self.app = app
        self._graphics = graphics
        self.title(_("Hardware autodetect"))
        self.transient(master)
        # Tk keeps a single grab per display and does not stack them, so
        # our grab_set() silently replaces the master's (Advanced settings
        # launches this wizard and owns the grab at that point). Destroying
        # this window does not hand the grab back, which would leave the
        # master non-modal; remember it so _on_close can restore it.
        try:
            self._master_had_grab = master.grab_current() is master
        except (tk.TclError, KeyError):  # KeyError: an open list or dialog of Tk itself
            self._master_had_grab = False
        self.grab_set()
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _e: self._on_close())  # as the close button

        self._tiers: list[_hw.Tier] = []
        self._cuda_status: _hw.CudaStatus | None = None
        self._busy: bool = False
        self._selected_idx: int = -1
        # True once the user clicked a tier; the pre-selected automatic pick
        # is not a choice (see _save_and_close).
        self._user_picked: bool = False
        # Generation token and result box: kept in a plain object so the
        # background thread holds no reference to this Tk widget.
        self._probe_box = _ProbeBox()
        # Kept so tests / callers can join the in-flight probe before
        # asserting on the populated tree (the probe runs off-thread).
        self._probe_thread: threading.Thread | None = None
        self._probe_after_id: str | None = None
        self._probe_deadline = 0.0
        # The worker thread stashes (seq, tiers, status) in _probe_box under
        # the lock; a main-thread after()-poll picks it up. We deliberately do
        # NOT call self.after() from the worker thread — on Python 3.14 that
        # raises "main thread is not in main loop".
        self._probe_lock = threading.Lock()
        # Guard synchronous callbacks during a programmatic selection.
        # Queued TreeviewSelect events arrive after this resets, so their
        # handler must never write the widget selection back to itself.
        self._selecting: bool = False

        self._build()
        place_over(self, master)
        self._reprobe()

    # ---------- UI -----------------------------------------------------

    def _build(self) -> None:
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)

        ttk.Label(
            body,
            text=_("Detected hardware (best first):"),
            font=fonts.font(body, "strong"),
        ).pack(anchor="w", pady=(0, 6))

        cols = ("pick", "label", "note")
        self.tree = ttk.Treeview(
            body, columns=cols, show="headings", height=8,
        )
        self.tree.heading("pick", text="")
        self.tree.heading("label", text=pgettext("hardware table", "Tier"))
        self.tree.heading("note", text=pgettext("hardware table", "Status"))
        self.tree.column("pick", width=px(40), anchor="center", stretch=False)
        self.tree.column("label", width=px(480), anchor="w")
        self.tree.column("note", width=px(140), anchor="w")
        self.tree.tag_configure("supported", foreground=tokens.themed(tokens.SUCCESS_STRONG))
        self.tree.tag_configure("unsupported", foreground=tokens.themed(tokens.TEXT_MISSING))
        self.tree.pack(fill="x")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        self.status_var = tk.StringVar(value=_("Probing…"))
        ttk.Label(body, textvariable=self.status_var, foreground=tokens.themed(tokens.TEXT_MUTED)).pack(
            anchor="w", pady=(6, 0)
        )

        # Why a detected NVIDIA GPU cannot be used yet, and what fixes it
        # (core.hardware.cuda_status). Before this line existed the wizard
        # just listed "CPU" with no explanation (GitHub issue #7).
        self.cuda_var = tk.StringVar(value="")
        ttk.Label(
            body, textvariable=self.cuda_var, foreground=tokens.themed(tokens.WARNING_TEXT),
            wraplength=px(640), justify="left",
        ).pack(anchor="w", pady=(4, 0))

        tools = ttk.Frame(body)
        tools.pack(fill="x", pady=(8, 4))
        self.reprobe_btn = ttk.Button(tools, text=_("Re-probe"), command=self._reprobe)
        self.reprobe_btn.pack(side="left")
        self.graphics_btn = ttk.Button(body, text=graphics_offer(), command=self._try_graphics)
        self.diag_btn = ttk.Button(
            tools, text=_("Copy diagnostics"), command=self._copy_diagnostics,
        )
        self.diag_btn.pack(side="left", padx=(8, 0))
        self.install_btn = ttk.Button(
            tools, text=_("Install GPU support…"), command=self._install_gpu_support,
        )
        # Packed only when installing NVIDIA's cuBLAS is the fix
        # (see _update_cuda_line).

        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(12, 0))
        self.save_btn = ttk.Button(
            actions, text=_("Save and use"), command=self._save_and_close, style="Accent.TButton",
        )
        pack_dialog_buttons(
            self.save_btn, ttk.Button(actions, text=_("Cancel"), command=self._on_close))

    # ---------- behaviour ----------------------------------------------

    def _try_graphics(self) -> None:
        # Advanced owns the engine choice and the only pending preference.
        if self._graphics is not None:
            self._on_close()
            self._graphics()

    @property
    def _probe_seq(self) -> int:
        return self._probe_box.seq

    @_probe_seq.setter
    def _probe_seq(self, value: int) -> None:
        self._probe_box.seq = value

    @property
    def _probe_result(
        self,
    ) -> tuple[int, list[_hw.Tier], _hw.CudaStatus | None] | None:
        return self._probe_box.result

    @_probe_result.setter
    def _probe_result(
        self, value: tuple[int, list[_hw.Tier], _hw.CudaStatus | None] | None,
    ) -> None:
        self._probe_box.result = value

    def _reprobe(self) -> None:
        """Re-run the hardware probe OFF the Tk main thread.

        ``probe_tiers()`` does seconds-long first imports (ctranslate2 /
        onnxruntime / openvino / torch) and loads the CUDA runtime library
        (cuBLAS), which can BLOCK for many seconds on a broken CUDA stack.
        A daemon thread stashes its result for a main-thread timer to poll.
        A generation token rejects results after timeout or cancellation.
        Do not start another native probe while an old one is still running.
        """
        if self._probe_thread is not None and self._probe_thread.is_alive():
            if not self._busy:
                self.status_var.set(_(
                    "Hardware check is still finishing. Choose CPU or close this window."
                ))
            return
        with self._probe_lock:
            self._probe_seq += 1
            seq = self._probe_seq
            self._probe_result = None
        self._probe_deadline = time.monotonic() + self.PROBE_TIMEOUT_S
        self.status_var.set(_("Probing…"))
        self._set_buttons_enabled(False)
        self._probe_thread = threading.Thread(
            target=_run_reprobe_worker,
            args=(self._probe_lock, self._probe_box, seq),
            daemon=True,
        )
        if not self._start_worker(self._probe_thread):
            self._probe_thread = None
            return
        # Drain the result on the Tk main thread. Scheduling the poll here
        # (we are on the main thread) is safe; scheduling self.after() from
        # the worker thread is NOT (RuntimeError on Python 3.14: "main thread
        # is not in main loop"). The worker only stashes the result.
        self._schedule_probe_poll()

    def _schedule_probe_poll(self) -> None:
        if self._probe_after_id is not None:
            return
        try:
            self._probe_after_id = self.after(50, self._poll_probe_result)
        except Exception:  # noqa: BLE001
            logger.exception("Probe poll failed to schedule")

    def _poll_probe_result(self) -> None:
        """Main-thread poll: apply the worker's result once it lands."""
        self._probe_after_id = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        with self._probe_lock:
            pending = self._probe_result
            self._probe_result = None
        if pending is None:
            if time.monotonic() >= self._probe_deadline:
                # The child probe has its own termination deadline. Reject
                # any late delivery and require an explicit CPU choice.
                with self._probe_lock:
                    self._probe_seq += 1
                    self._probe_result = None
                self._tiers = [_hw.Tier("cpu_int8", "CPU int8", "cpu", "int8")]
                self._cuda_status = None
                self._selected_idx = -1
                self._user_picked = False
                self._refresh_tree()
                self._update_cuda_line()
                self._set_buttons_enabled(True)
                self.status_var.set(_("Hardware check timed out. Select CPU or try again."))
                return
            self._schedule_probe_poll()
            return
        seq, tiers, status = pending
        if seq != self._probe_seq:
            self._schedule_probe_poll()
            return
        self._reprobe_done(seq, tiers, status)

    def _reprobe_done(
        self,
        seq: int,
        tiers: list[_hw.Tier],
        status: "_hw.CudaStatus | None" = None,
    ) -> None:
        """Main-thread continuation: refresh the tree + re-enable buttons.

        Ignores a stale result (an older probe finishing after a newer
        _reprobe) or a destroyed wizard.
        """
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        if seq != self._probe_seq:
            return  # superseded by a newer probe
        self._tiers = tiers
        self._cuda_status = status
        self._user_picked = False  # the list was rebuilt: the old click no longer counts
        self._refresh_tree()
        self._update_cuda_line()
        self._set_buttons_enabled(True)
        if not self._tiers:
            self.status_var.set(_("No tier detected — falling back to CPU."))
            return
        recommended = _hw.first_supported_tier(self._tiers)
        # Pre-select the recommended tier so the user can just hit Save.
        # Keep the automatic pick distinct from a user selection event.
        # The ✓ column + _selected_idx convey it without changing focus.
        for idx, t in enumerate(self._tiers):
            if t.slug == recommended.slug:
                self._select_index(idx, set_widget_selection=False)
                break
        self.status_var.set(_(
            "Recommended: {tier}  (device={device}, compute_type={compute_type})",
            tier=recommended.label, device=recommended.device,
            compute_type=recommended.compute_type,
        ))

    def _set_buttons_enabled(self, enabled: bool) -> None:
        """Toggle Re-probe / Save / Install while a probe is in flight."""
        flag = "!disabled" if enabled else "disabled"
        self._busy = not enabled
        for btn in (
            getattr(self, "reprobe_btn", None),
            getattr(self, "save_btn", None),
            getattr(self, "install_btn", None),
            getattr(self, "graphics_btn", None),
            getattr(self, "diag_btn", None),
        ):
            if btn is None:
                continue
            try:
                btn.state([flag])
            except tk.TclError:
                pass
        if enabled:
            self._sync_save_button()

    def _sync_save_button(self) -> None:
        """Save is off for a tier whose backend is not bundled: such a choice
        is ignored by the device pick, so saving it would only mislead."""
        if self._busy:
            return
        idx = self._selected_idx
        usable = 0 <= idx < len(self._tiers) and self._tiers[idx].backend == "faster_whisper"
        try:
            self.save_btn.state(["!disabled" if usable else "disabled"])
        except tk.TclError:
            pass

    def _refresh_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for idx, tier in enumerate(self._tiers):
            supported = tier.backend == "faster_whisper"
            note = (pgettext("hardware tier status", "ready") if supported
                    else pgettext("hardware tier status", "needs backend"))
            tags = ("supported",) if supported else ("unsupported",)
            self.tree.insert(
                "", "end", iid=str(idx),
                values=("", tier.label, note), tags=tags,
            )
        status = self._cuda_status
        if status is not None and status.gpu_present and not status.usable:
            # List the GPU even though it cannot be picked yet, so "only CPU
            # detected" never looks like the GPU was not seen at all. The
            # non-numeric iid keeps it out of selection (_on_select).
            self.tree.insert(
                "", 0, iid=_CUDA_INFO_ROW,
                values=(
                    "",
                    f"NVIDIA CUDA — {status.gpu_name or 'NVIDIA GPU'}",
                    pgettext("hardware tier status", "needs setup"),
                ),
                tags=("unsupported",),
            )

    def _update_cuda_line(self) -> None:
        """Under the table: why no NVIDIA GPU is used, or a first-run note."""
        status = self._cuda_status
        text = ""
        if status is not None and status.gpu_present:
            if status.usable:
                text = status.note
            else:
                name = status.gpu_name or "NVIDIA GPU"
                text = _("{name} cannot be used yet. {summary}", name=name,
                         summary=status.summary())
        elif status is not None and sys.platform != "darwin":  # a Mac has no CUDA to explain
            text = translate(status.summary())
        if getattr(self, "_graphics", None) is not None:
            if (status is not None and not status.inconclusive and not status.usable
                    and not status.gpu_present and any(t.device == "cpu" for t in self._tiers)):
                text = _("Faster-Whisper uses the processor here.")
                self.graphics_btn.pack(**rtl_layout.pack_kw(
                    self.graphics_btn, anchor="w", before=self.reprobe_btn.master, pady=4))
            else:
                self.graphics_btn.pack_forget()
        self.cuda_var.set(text)
        try:
            if status is not None and status.can_install_runtime:
                if not self.install_btn.winfo_ismapped():
                    self.install_btn.pack(side="left", padx=(8, 0))
            elif self.install_btn.winfo_ismapped():
                self.install_btn.pack_forget()
        except tk.TclError:
            pass

    def _select_index(self, idx: int, *, set_widget_selection: bool = True) -> None:
        """Mark tier ``idx`` as chosen (logical state + the ✓ column).

        ``set_widget_selection`` also drives the Treeview selection and
        focus. Skip it in the selection event handler: selecting even the
        same row queues another event on Tk 8.6. Automatic recommendations
        also use only the logical state and checkmark, without marking a
        user choice or moving keyboard focus.
        """
        if not (0 <= idx < len(self._tiers)):
            return
        self._selected_idx = idx
        # Protect synchronous callbacks while updating the checkmarks.
        # _on_select handles later queued events without reselecting.
        self._selecting = True
        try:
            for child in self.tree.get_children():
                try:
                    self.tree.set(child, "pick", "")
                except tk.TclError:
                    continue
            try:
                self.tree.set(str(idx), "pick", "✓")
                if set_widget_selection:
                    self.tree.selection_set(str(idx))
                    self.tree.focus(str(idx))
            except tk.TclError:
                pass
        finally:
            self._selecting = False
        self._sync_save_button()

    def _on_select(self, _event: tk.Event) -> None:
        # Tk 8.6 queues this event even for an unchanged selection. Do not
        # reselect the row here: the synchronous guard is already reset
        # when queued events arrive, creating an endless feedback loop.
        if getattr(self, "_selecting", False):
            return
        sel = self.tree.focus()
        if not sel:
            return
        try:
            idx = int(sel)
        except ValueError:
            # The informational "NVIDIA CUDA — needs setup" row.
            if sel == _CUDA_INFO_ROW and self._cuda_status is not None and not getattr(self, "_busy", False):
                self.status_var.set(self._cuda_status.summary())
            return
        self._user_picked = True
        self._select_index(idx, set_widget_selection=False)
        if getattr(self, "_busy", False):
            return  # Keep the progress message while the tree is still interactive.
        if 0 <= idx < len(self._tiers):
            t = self._tiers[idx]
            if t.backend == "faster_whisper":
                text = _("Selected: {tier}  (device={device}, compute_type={compute_type})",
                         tier=t.label, device=t.device, compute_type=t.compute_type)
            else:
                text = _("Selected: {tier}  (device={device}, compute_type={compute_type}) -- its "
                         "backend is not bundled, so it cannot be saved",
                         tier=t.label, device=t.device, compute_type=t.compute_type)
            self.status_var.set(text)

    # ---------- diagnostics / GPU runtime install ----------------------

    def _start_worker(self, worker: threading.Thread) -> bool:
        try:
            worker.start()
        except RuntimeError as error:
            self._set_buttons_enabled(True)
            self.status_var.set(_("Failed.") + " " + str(error))
            return False
        return True

    def _run_in_background(
        self,
        fn: Callable[[], object],
        on_done: Callable[[object, BaseException | None], None],
    ) -> None:
        """Run ``fn`` off the Tk thread; call ``on_done(result, error)`` on it.

        Same stash-and-poll pattern as the probe: the worker never touches Tk
        (self.after from a non-main thread raises on Python 3.14).
        """
        box: dict[str, tuple[object, BaseException | None]] = {}

        def _work() -> None:
            try:
                box["done"] = (fn(), None)
            except Exception as e:  # noqa: BLE001
                box["done"] = (None, e)

        if not self._start_worker(threading.Thread(target=_work, daemon=True)):
            return

        def _poll() -> None:
            try:
                if not self.winfo_exists():
                    return
            except tk.TclError:
                return
            if "done" not in box:
                self.after(100, _poll)
                return
            result, error = box["done"]
            on_done(result, error)

        self.after(100, _poll)

    def _copy_diagnostics(self) -> None:
        """Copy a full GPU/CUDA report to the clipboard for a bug report."""
        if self._busy:
            return
        self._set_buttons_enabled(False)
        self.status_var.set(_("Collecting GPU diagnostics…"))

        def _done(report: object, error: object) -> None:
            try:
                self._set_buttons_enabled(True)
            except tk.TclError:
                return
            text = str(report) if error is None else f"Diagnostics failed: {error}"
            if self.app is not None:
                # A report names failures too: only one that could not be made is told.
                self.app.log(for_details(text) if error is None else text)
            try:
                self.clipboard_clear()
                self.clipboard_append(text)
            except tk.TclError:
                self.status_var.set(_("Copy diagnostics") + " — " + _("Failed."))
                return
            self.status_var.set(_(
                "GPU diagnostics copied to the clipboard (also written to the "
                "log) — paste them into a GitHub issue."
            ))

        self._run_in_background(_hw.isolated_diagnostics_report, _done)

    def _install_gpu_support(self) -> None:
        """pip-install NVIDIA cuBLAS (core.optional_deps 'cuda_runtime')."""
        status = self._cuda_status
        if status is None or not status.can_install_runtime or self._busy:
            return
        from core import optional_deps

        if offline.is_offline():
            self.status_var.set(refusal_text(offline.refused("installing GPU support")))
            return
        if not messagebox.askyesno(
            _("Install GPU support"),
            _("Your NVIDIA GPU needs NVIDIA's cuBLAS library, which the graphics "
              "driver does not include.\n\n"
              "Download and install it now? It is a one-time download of about "
              "550 MB from NVIDIA (via PyPI) into:\n"
              "{folder}", folder=optional_deps.extras_dir()),
            parent=self,
        ):
            return
        self._set_buttons_enabled(False)
        self.status_var.set(_("Installing GPU support (about 550 MB)… this can take a few minutes."))
        tail: list[str] = []
        app = self.app

        def _log(line: str) -> None:
            tail.append(line)
            del tail[:-15]
            if app is not None:
                log = app.log
                app.post_to_main(lambda: log(for_details(f"[GPU support] {line}")))

        # A present-but-unloadable copy must be reinstalled, not reported as
        # already installed by install()'s short-circuit.
        force = optional_deps.is_available("cuda_runtime")

        def _work() -> bool:
            return optional_deps.install("cuda_runtime", log_cb=_log, force=force)

        def _done(ok: object, error: object) -> None:
            try:
                if not self.winfo_exists():
                    return
            except tk.TclError:
                return
            if ok is True and error is None:
                if app is not None:
                    app.log("GPU support installed; re-probing hardware.")
                self._reprobe()
                return
            self._set_buttons_enabled(True)
            if offline.is_offline():
                self.status_var.set(refusal_text())
                return
            self.status_var.set(_("GPU support install failed — see the log."))
            show_error(
                self, _("Install failed"),
                _("Could not install NVIDIA's cuBLAS library."),
                detail=str(error) if error is not None else "\n".join(tail),
            )

        self._run_in_background(_work, _done)

    # ---------- save / close -------------------------------------------

    def _save_and_close(self) -> None:
        if not (0 <= self._selected_idx < len(self._tiers)):
            messagebox.showinfo(
                _("Pick a tier"), _("Select a tier in the table first."), parent=self
            )
            return
        tier = self._tiers[self._selected_idx]
        if tier.backend != "faster_whisper":
            messagebox.showinfo(
                _("Cannot be used yet"),
                _("{tier}\n\nThis needs a backend that is not bundled, so the "
                  "app would ignore it. Pick a tier marked ready.", tier=tier.label),
                parent=self,
            )
            return
        if not self._user_picked and tier.device == "cpu":
            # Nothing was chosen and no GPU is usable right now. Saving "cpu"
            # would pin it for good, so a later card, driver or runtime fix
            # would never reach the automatic CUDA pick.
            if self.app is not None:
                detail = ("Hardware: no tier chosen and no NVIDIA GPU is usable yet; "
                          "nothing saved, the automatic pick stays in charge.")
                status = self._cuda_status
                if status is None or status.inconclusive or status.gpu_present:
                    self.app.log(for_person(_("Settings not saved"), detail=detail))
                else:  # the processor is all there is: nothing for the person to act on
                    self.app.log(for_details(detail))
            self._on_close()
            return
        try:
            path = _hw.save_hardware_choice(tier)
        except Exception as e:  # noqa: BLE001
            show_error(
                self, _("Save failed"),
                _("Could not save your hardware preference."), detail=str(e),
            )
            return
        if self.app is not None:
            self.app.log(
                f"Hardware preference saved → {path}  "
                f"(device={tier.device}, compute_type={tier.compute_type})"
            )
            # Explicit profile settings override the wizard file, including
            # its compute type. Restarting would only interrupt the job.
            cfg = getattr(self.app, "app_config", {})
            if str(cfg.get("device") or "auto").strip().lower() == "auto":
                self._restart_idle_engine()
            else:
                self.app.log(for_details("Hardware preference saved for automatic mode. "
                                         "Set device to auto in config.json to use it."))
        self._on_close()

    def _restart_idle_engine(self) -> None:
        """Make a saved choice take effect on the next transcription.

        The transcription worker picks its device once, when it starts, so
        without a restart a new choice only applied after the app was
        restarted. Stops the workers (a fresh one starts on the next
        transcription) -- after asking, if one is busy.
        """
        svc = getattr(self.app, "transcription_service", None)
        if svc is None or self.app is None:
            return
        try:
            workers = svc.active_workers()
        except Exception:  # noqa: BLE001
            return
        if not workers:
            return
        index = getattr(self, "_selected_idx", -1)
        if 0 <= index < len(self._tiers):
            tier = self._tiers[index]
            if all(w.get("device") == tier.device and w.get("compute_type") == tier.compute_type
                   for w in workers):
                return
        # Same "a transcription is running -- stop it?" prompt as an engine
        # or model switch (App._confirm_backend_switch); no prompt when idle.
        # kind "hardware" = app.app.BACKEND_SWITCH_HARDWARE (the prompt's text lives there).
        confirm = getattr(self.app, "_confirm_backend_switch", None)
        if callable(confirm) and not confirm(self, kind="hardware"):
            return
        try:
            svc.stop_all()
            self.app.log(for_details("The new hardware setting is used from the next transcription."))
        except Exception as e:  # noqa: BLE001
            self.app.log(f"Could not restart the transcription worker: {e}")

    def _on_close(self) -> None:
        with self._probe_lock:
            self._probe_seq += 1
            self._probe_result = None
        if self._probe_after_id is not None:
            try:
                self.after_cancel(self._probe_after_id)
            except tk.TclError:
                pass
            self._probe_after_id = None
        if self.app is not None:
            self.app._accuracy_gpu = None  # a repaired GPU counts for the next Accuracy pick
        try:
            self.grab_release()
        except tk.TclError:
            pass
        # Hand the master's modal grab back (see __init__), but only when
        # nothing newer holds it -- never steal a grab from another dialog.
        if self._master_had_grab:
            try:
                if self.master.winfo_exists() and self.master.grab_current() is None:
                    self.master.grab_set()
            except (tk.TclError, KeyError):  # KeyError: an open list or dialog of Tk itself
                pass
        self.destroy()


def open_hardware_wizard(
    master: "tk.Tk | tk.Toplevel",
    *,
    app: Optional["App"] = None,
) -> None:
    """Helper for callers that want to spawn the wizard programmatically."""
    HardwareWizard(master, app=app)
