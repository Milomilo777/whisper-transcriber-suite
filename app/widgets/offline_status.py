"""Work offline, made visible: the status line under the tabs and the Network log.

While Work offline is on (``core.offline``), a one-line bar at the bottom of the
window says what the switch has done in this window's process and whether the
app has any connection to another computer open right now. Its three states:

* clean: a fresh look at the app's open TCP connections found none to another
  computer;
* cannot check: there was no fresh look, or it failed (never shown as clean);
* warning: a connection to another computer is open (shown, never hidden).

**Network log** opens the "Check privacy" window (Help menu) at its details, with the recent refused actions, automatic
requests that were not sent and connections allowed because they stay on this
computer, the open connections, a **Verify offline now** button and the limits
of what is checked. The text is copyable and holds host and feature names only.

The text builders are pure functions, tested without a window.
"""
from __future__ import annotations

import os
import threading
import time
import tkinter as tk
from collections.abc import Callable, Sequence
from tkinter import ttk
from typing import Any
from urllib.parse import urlsplit

from app import rtl_shaping
from app.i18n import N_, _, ngettext, pgettext, plain, translate
from app.dpi import place_over, px
from app.theme import fonts, tokens
from app.widgets.disclosure import Disclosure
from app.widgets.reading_text import copy_the_text
from app.widgets.wrap_row import wrap_to_width
from core import distribution, offline, updates, yt_dlp_update
from core.backends.availability import normalise_engine
from core.config import DEFAULT_CONFIG, effective_stats_url
from core.finish_hooks import webhook_url_allowed

#: How often the open connections are listed while the bar is shown.
POLL_MS = 10_000
#: A look older than this no longer counts as "clean".
FRESH_SECONDS = 30.0

#: Shown at the end of the Network log; marked with N_() and translated where shown.
LIMITS = (
    N_("What this shows, and what it does not:"),
    N_("- The counts and events come from this window's process. Transcription "
       "workers refuse in their own process; yt-dlp and ffmpeg are not started "
       "by the actions that would go online; Demucs only gets offline proxy and "
       "Hugging Face settings. Their refusals are not counted here."),
    N_("- The open-connection check lists the TCP connections of this app and of "
       "the processes it started that are still running under it, about every "
       "10 seconds. UDP sockets are not listed (Windows does not report where a "
       "UDP socket is connected). A connection that opens and closes between two "
       "checks can be missed. Another computer means any address that is not "
       "loopback, including this computer's own network address."),
    N_("- Refused here: outgoing TCP connections, host-name lookups and UDP sends "
       "to another computer (also through asyncio). Not covered: a UDP socket "
       "connected to another computer and then used with send(), and native code "
       "that does not use Python's socket module."),
    N_("- Bytes are not measured. To watch all traffic yourself, see "
       "docs/WORK_OFFLINE.md (Resource Monitor, Get-NetTCPConnection, Wireshark)."),
)

#: Cloud transcription backends (core.config ``transcribe_backend``) -> display label.
_CLOUD_BACKENDS: dict[str, str] = {
    "scribe": N_("ElevenLabs Scribe"),
    "cloud_stt": N_("Google Gemini API"),
    "google_cloud_stt": N_("Google Cloud Speech-to-Text"),
}


def _clock(when: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(when))


def _counts_text(act: offline.Activity) -> str:
    refused = act.counts.get(offline.REFUSED, 0)
    skipped = act.counts.get(offline.SKIPPED, 0)
    return ngettext(
        "{refused} refused, {n} automatic request not sent since {time}",
        "{refused} refused, {n} automatic requests not sent since {time}",
        skipped, refused=refused, time=_clock(act.since)[:5],
    )


def bar_state(check: offline.ConnectionCheck | None, now: float) -> str:
    """``"warning"``, ``"clean"`` or ``"unknown"`` for the last look at the connections."""
    if check is not None and check.ok and check.outside:
        return "warning"
    if check is None or not check.ok or not 0 <= now - check.when <= FRESH_SECONDS:
        return "unknown"
    return "clean"


def _connection_text(conn: offline.OpenConnection) -> str:
    values = {"process": conn.process, "pid": conn.pid, "protocol": conn.protocol,
              "remote": conn.remote}
    if conn.incoming:
        return _("{process} (pid {pid}) {protocol} incoming {remote}", **values)
    return _("{process} (pid {pid}) {protocol} outgoing {remote}", **values)


def bar_text(check: offline.ConnectionCheck | None, act: offline.Activity, now: float) -> str:
    """The one line shown under the tabs."""
    state = bar_state(check, now)
    if state == "warning" and check is not None:
        n = len(check.outside)
        first = _connection_text(check.outside[0])
        return ngettext(
            "Work offline: WARNING, this app has {n} open connection to another computer "
            "({connection}). See the Network log.",
            "Work offline: WARNING, this app has {n} open connections to another computer "
            "({connection}). See the Network log.",
            n, connection=first,
        )
    counts = _counts_text(act)
    if state == "clean" and check is not None:
        return _("Work offline: this app has no open TCP connection to another computer "
                 "(checked {time}) · {counts}", time=_clock(check.when), counts=counts)
    if check is not None and not check.ok:
        return _("Work offline: this app's open connections unknown (could not check: "
                 "{error}) · {counts}", error=check.error, counts=counts)
    if check is not None:
        return _("Work offline: this app's open connections unknown (last check {time} is "
                 "too old) · {counts}", time=_clock(check.when), counts=counts)
    return _("Work offline: this app's open connections unknown (not checked yet) · {counts}",
             counts=counts)


#: Event kind -> the word shown in the Network log (translated where shown).
_KIND_WORDS = {
    offline.REFUSED: N_("refused"),
    offline.SKIPPED: N_("not sent"),
    offline.LOCAL: N_("allowed (this computer)"),
    offline.TEST: N_("refused (test)"),
}


def _content_leaves(config: dict[str, Any], server_backend: str) -> bool:
    """True when the settings send a recording or its text to another service."""
    if distribution.is_store_build():
        return False
    engines = (config.get("transcribe_backend"), server_backend)
    return (any(normalise_engine(engine) in _CLOUD_BACKENDS for engine in engines if engine)
            or _remote_ai_ready(config)
            or bool(config.get("finish_webhook_include_text")
                    and webhook_url_allowed(str(config.get("finish_webhook_url") or ""))))


def privacy_answer(config: dict[str, Any], *, server_backend: str = "") -> str:
    """The answer to "do my recordings leave this computer?" for the current settings."""
    if _content_leaves(config, server_backend):
        return _("With your settings, audio or transcript text is sent to an online service.")
    return _("Your recordings and transcripts stay on this computer.")


def _remote_ai_ready(config: dict[str, Any]) -> bool:
    return bool(config.get("ai_enabled")
                and str(config.get("llm_provider") or "").strip().lower() == "remote"
                and _has_web_endpoint(config.get("llm_remote_base_url"))
                and str(config.get("llm_remote_model") or "").strip())


def _has_web_endpoint(value: object) -> bool:
    try:
        url = urlsplit(str(value or "").strip())
        return url.scheme in ("http", "https") and bool(url.hostname)
    except ValueError:
        return False


_CONFIG_LINE = N_("- App configuration: fetched automatically.")


def network_use_lines(config: dict[str, Any], *, server_webhook_enabled: bool = False,
                      server_backend: str = "") -> list[str]:
    """Describe network use allowed by the current settings when online."""
    store = distribution.is_store_build()
    cloud_label = None if store else _CLOUD_BACKENDS.get(normalise_engine(config.get("transcribe_backend")))
    lines: list[str] = []
    if cloud_label is None:
        lines.append(_("- One-time model download: each local model downloads if it is missing."))
    else:
        lines.append(_("- Optional cloud engine ({engine}): sends audio to that service.",
                       engine=translate(cloud_label)))
    if server_backend:
        server_cloud = _CLOUD_BACKENDS.get(normalise_engine(server_backend))
        detail = (_("- Optional cloud engine ({engine}): sends audio to that service.",
                    engine=translate(server_cloud)) if server_cloud
                  else _("- One-time model download: each local model downloads if it is missing."))
        lines.append(_("Phone access") + " " + detail)
    if not store and _has_web_endpoint(config.get("config_url", DEFAULT_CONFIG["config_url"])):
        lines.append(translate(_CONFIG_LINE))
    if not store and updates.automatic_check_enabled(config):
        lines.append(_("- Update check: contacts GitHub automatically."))
    if not store and yt_dlp_update.update_mode(config) == "auto":
        lines.append(_("- The video downloader may update before downloads."))
    consent = config.get("telemetry_opt_in", distribution.telemetry_default())
    from core.stats import automatic_stats_allowed
    if offline.coerce_flag(consent, False) and automatic_stats_allowed(config):
        if _has_web_endpoint(effective_stats_url(config)):
            lines.append(_("- Optional usage statistics: sends run details and an install ID, "
                           "without file names or audio."))
        if _has_web_endpoint(os.environ.get("WHISPER_TELEMETRY_URL")):
            lines.append(_("- Launch ping: sends a separate install ID along with app and system details."))
        if os.environ.get("SENTRY_DSN", "").strip():
            lines.append(_("- Crash reports: may be sent automatically."))
    if store:
        lines.append(_("- Links and video downloads go online."))
        return lines
    if _remote_ai_ready(config):
        lines.append(_("- Remote AI: sends transcript text when used."))
    if webhook_url_allowed(str(config.get("finish_webhook_url") or "")):
        if config.get("finish_webhook_include_text"):
            lines.append(_("- Finish webhook: sends job details and transcript text on completion."))
        else:
            lines.append(_("- Finish webhook: sends job details on completion."))
    if server_webhook_enabled:
        lines.append(_("- Web access webhook: sends a job summary from the server."))
    lines.append(_("- Links and video downloads go online."))
    return lines


def log_text(
    act: offline.Activity,
    check: offline.ConnectionCheck | None,
    probes: Sequence[offline.ProbeResult] = (),
    probes_when: float | None = None,
    *,
    config: dict[str, Any] | None = None,
    offline_on: bool = True,
    now: float | None = None,
    server_webhook_enabled: bool = False,
    server_backend: str = "",
) -> str:
    """The Network log as plain, copyable text."""
    lines: list[str] = []
    if config is not None:
        lines += [_("What may use the network"),
                  *network_use_lines(config, server_webhook_enabled=server_webhook_enabled,
                                     server_backend=server_backend), ""]
    lines += [
        _("Work offline: Network log of this window since {time}", time=_clock(act.since)),
        _("Refused: {refused}    Automatic requests not sent: {skipped}    Connections allowed "
          "on this computer: {local}    Verify offline now refusals (not in the counts): {test}",
          refused=act.counts.get(offline.REFUSED, 0), skipped=act.counts.get(offline.SKIPPED, 0),
          local=act.counts.get(offline.LOCAL, 0), test=act.counts.get(offline.TEST, 0)),
        "",
    ]
    if not offline_on:
        lines.append(_("Open connections are checked only while Work offline is on."))
    elif check is None:
        lines.append(_("Open connections to other computers: not checked yet"))
    elif not 0 <= (time.time() if now is None else now) - check.when <= FRESH_SECONDS:
        lines.append(_("Open connections to other computers: last check is too old"))
    elif not check.ok:
        lines.append(_("Open connections to other computers: could not check ({error})",
                       error=check.error))
    else:
        lines.append(ngettext(
            "Open TCP connections to other computers (checked {time}, {n} process of this app):",
            "Open TCP connections to other computers (checked {time}, {n} processes of this app):",
            check.processes, time=_clock(check.when),
        ))
        if check.outside:
            lines.extend("  " + _("WARNING  {connection}", connection=_connection_text(c))
                         for c in check.outside)
        else:
            lines.append("  " + pgettext("network log, open connections", "none"))
    if probes:
        lines.append("")
        if probes_when is not None:
            lines.append(_("Verify offline now ({time}):", time=_clock(probes_when)))
        else:
            lines.append(_("Verify offline now:"))
        lines.extend(
            "  " + (_("OK  {check}: {detail}", check=p.what, detail=p.detail) if p.refused
                    else _("FAILED  {check}: {detail}", check=p.what, detail=p.detail))
            for p in probes
        )
    lines += ["", ngettext(
        "Events (oldest first, {n} shown; the log keeps the last {size} refused or not sent "
        "and the last {size} allowed; the counts above are not capped):",
        "Events (oldest first, {n} shown; the log keeps the last {size} refused or not sent "
        "and the last {size} allowed; the counts above are not capped):",
        len(act.events), size=offline._LOG_SIZE)]
    if not act.events:
        lines.append("  " + _("none yet"))
    for ev in act.events:
        target = f" -> {ev.host}" if ev.host else ""
        word = _KIND_WORDS.get(ev.kind)
        kind = translate(word) if word is not None else ev.kind
        lines.append("  " + _clock(ev.when) + "  " + kind + "  " + ev.feature + target)  # + keeps `kind`'s identity
    limits = (LIMITS[0], *LIMITS[2:4]) if distribution.is_store_build() else LIMITS
    lines += ["", *(translate(line) for line in limits)]
    return rtl_shaping.join("\n", lines)  # keeps the shaped lines' logical text for the copy


class NetworkLogWindow(tk.Toplevel):
    """"Check privacy": the answer and what may use the network in plain words; behind
    "Show details" the Network log (read-only text, Verify offline now, Refresh, Copy)."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        get_check: Callable[[], offline.ConnectionCheck | None],
        post_to_main: Callable[[Callable[[], None]], None],
        get_config: Callable[[], dict[str, Any]] | None = None,
        get_server_webhook_enabled: Callable[[], bool] | None = None,
        get_server_backend: Callable[[], str] | None = None,
    ) -> None:
        super().__init__(master)
        self.title(_("Check privacy"))
        self.bind("<Escape>", lambda _e: self.destroy())  # as the close button
        self._get_check = get_check
        self._post = post_to_main
        self._get_config = get_config
        self._get_server_webhook_enabled = get_server_webhook_enabled
        self._get_server_backend = get_server_backend
        self._probes: list[offline.ProbeResult] = []
        self._probes_when: float | None = None
        self._probes_since: float | None = None
        self._verifying = False
        self._verify_after: str | None = None
        self._copy_text = ""
        page = ttk.Frame(self, padding=16)
        page.pack(fill="both", expand=True)
        self.answer = ttk.Label(page, font=fonts.font(page, "strong"), wraplength=px(560), justify="left")
        self.answer.pack(anchor="w")
        self.uses = ttk.Label(page, wraplength=px(560), justify="left")
        self.uses.pack(anchor="w", pady=(12, 0))
        self._close_button = ttk.Button(page, text=_("Close"), command=self.destroy)
        self._close_button.pack(side="bottom", anchor="e", pady=(12, 0))
        self.details = Disclosure(page, _("Show details"), config={}, key="open", on_toggle=self._fit)
        self.details.pack(fill="both", expand=True, pady=(12, 0))
        body = self.details.body
        self._close_button.lift()  # last in the Tab order
        buttons = ttk.Frame(body)
        buttons.pack(side="bottom", fill="x", pady=(8, 0))
        self.verify_button = ttk.Button(
            buttons, text=_("Verify offline now"), command=self.verify,
        )
        self.verify_button.pack(side="left")
        ttk.Button(buttons, text=_("Refresh"), command=self.refresh).pack(side="left", padx=(8, 0))
        ttk.Button(buttons, text=_("Copy all"), command=self.copy_all).pack(side="left", padx=(8, 0))
        self.text = tk.Text(body, wrap="word", width=96, height=18)
        copy_the_text(self.text)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.refresh()
        self._close_button.focus_set()

    def show_details(self) -> None:
        self.details.set_open(True)

    def _fit(self) -> None:
        """The size the shown parts ask for, over the middle of the app again."""
        self.geometry("")
        place_over(self, self.master)

    def content(self) -> str:
        cfg = self._get_config() if self._get_config is not None else None
        activity = offline.activity()
        offline_on = offline.is_offline()
        show_probes = offline_on and self._probes_since == activity.since
        get_server_backend = getattr(self, "_get_server_backend", None)
        return log_text(
            activity,
            self._get_check(),
            self._probes if show_probes else (),
            self._probes_when if show_probes else None,
            config=cfg,
            offline_on=offline_on,
            server_webhook_enabled=(self._get_server_webhook_enabled()
                                    if self._get_server_webhook_enabled is not None else False),
            server_backend=get_server_backend() if get_server_backend else "",
        )

    def refresh(self) -> None:
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self._show_answer()
        content = self.content()
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", content)
        self._copy_text = plain(content)
        self.text.configure(state="disabled")
        can_verify = offline.is_offline() and not self._verifying
        self.verify_button.configure(state="normal" if can_verify else "disabled")

    def _show_answer(self) -> None:
        config = self._get_config() if self._get_config is not None else {}
        backend = self._get_server_backend() if self._get_server_backend is not None else ""
        webhook = self._get_server_webhook_enabled() if self._get_server_webhook_enabled is not None else False
        if offline.is_offline():
            answer = privacy_answer({})
            lines = [_("Work offline is on, so the app makes no network connection.")]
        else:
            answer = privacy_answer(config, server_backend=backend)
            # The app's own settings file says nothing to most people: behind "Show details" only.
            settings_file = translate(_CONFIG_LINE)
            lines = [_("What may use the network"), *(line for line in network_use_lines(
                config, server_webhook_enabled=webhook, server_backend=backend) if line != settings_file)]
        self.answer.configure(text=answer)
        self.uses.configure(text=rtl_shaping.join("\n", lines))

    def copy_all(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self._copy_text)

    def verify(self) -> None:
        """Run :func:`core.offline.self_test` off the Tk thread, then show the result."""
        if not offline.is_offline() or self._verifying:
            return
        since = offline.activity().since
        self._verifying = True
        self.verify_button.configure(state="disabled")
        pending: list[list[offline.ProbeResult]] = []

        def deliver() -> None:
            if not pending:
                return
            if self._verify_after is not None:
                self.after_cancel(self._verify_after)
                self._verify_after = None
            self._show_probes(pending.pop(), since)

        def poll() -> None:
            # The main callback queue may have dropped the completion.
            self._verify_after = None
            if pending:
                deliver()
            else:
                self._verify_after = self.after(500, poll)

        def work() -> None:
            try:
                probes = offline.self_test()
            except Exception as e:
                probes = [offline.ProbeResult(_("Verify offline now"), False, str(e))]
            pending.append(probes)
            self._post(deliver)

        self._verify_after = self.after(500, poll)
        try:
            threading.Thread(target=work, name="offline-verify", daemon=True).start()
        except RuntimeError as e:
            pending.append([offline.ProbeResult(_("Verify offline now"), False, str(e))])
            deliver()

    def destroy(self) -> None:
        if self._verify_after is not None:
            self.after_cancel(self._verify_after)
            self._verify_after = None
        super().destroy()

    def _show_probes(self, probes: list[offline.ProbeResult], since: float) -> None:
        self._verifying = False
        self._probes = probes
        self._probes_when = time.time()
        self._probes_since = since
        self.refresh()


class OfflineStatusBar(ttk.Frame):
    """The line at the bottom of the window while Work offline is on."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        post_to_main: Callable[[Callable[[], None]], None],
        poll: Callable[[], offline.ConnectionCheck] = offline.poll_connections,
        on_open_log: Callable[[], object] | None = None,
    ) -> None:
        super().__init__(master, padding=(10, 0, 10, 4))
        self._post = post_to_main
        self._poll = poll
        self._on_open_log = on_open_log
        self._after_id: str | None = None
        self._closed = False
        self._polling = False
        self._poll_result: tuple[offline.ConnectionCheck, int] | None = None
        self._poll_generation = 0
        self.check: offline.ConnectionCheck | None = None
        self._log_window: NetworkLogWindow | None = None
        ttk.Separator(self, orient="horizontal").pack(fill="x", pady=(0, 4))
        row = ttk.Frame(self)
        row.pack(fill="x")
        self.text_var = tk.StringVar(master=self, value="")
        # Reserve the log button and let long translations wrap beside it.
        self.label = wrap_to_width(ttk.Label(row, textvariable=self.text_var, anchor="w", width=1))
        button = ttk.Button(row, text=_("Network log"), command=self.open_log)
        button.pack(side="right")
        self.label.pack(side="left", fill="x", expand=True)
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _on_destroy(self, event: tk.Event) -> None:
        # A tick left pending would call a deleted command ('invalid command name').
        if event.widget is self:
            self._closed = True
            self._cancel_tick()

    def _cancel_tick(self) -> None:
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    @property
    def visible(self) -> bool:
        return bool(self.winfo_manager())

    def show(self, *, before: tk.Misc) -> None:
        if not self.visible:
            self.pack(side="bottom", fill="x", before=before)
        self.tick()

    def hide(self) -> None:
        self._cancel_tick()
        self._poll_generation += 1
        self.check = None
        self.text_var.set("")
        if self.visible:
            self.pack_forget()

    def tick(self) -> None:
        """Look at the open connections now and every :data:`POLL_MS` while shown.

        The poll runs on a daemon thread and lands via :meth:`_land`:
        ``offline.poll_connections`` walks psutil's per-process socket
        tables for this process AND every worker child, and doing that on
        the Tk thread stalled event processing every cycle while the bar
        was showing (NetworkLogWindow.verify already runs off-thread for
        the same reason). Single-flight: while a poll is in the air, a
        tick just re-renders with the last result and retries on the next
        cadence.
        """
        if self._closed:
            return
        self._cancel_tick()
        if self._poll_result is not None:
            self._deliver_poll()
            return
        # Stay on the timer even during a slow poll or a full callback queue.
        self._after_id = self.after(POLL_MS, self.tick)
        if self._polling:
            self.render()
            return

        generation = self._poll_generation

        def work() -> None:
            try:
                result = self._poll()
            except Exception as e:  # noqa: BLE001 - shown as "unknown", never as clean
                result = offline.ConnectionCheck(
                    time.time(), False, error=f"{type(e).__name__}: {e}"
                )
            self._poll_result = (result, generation)
            self._post(self._deliver_poll)

        self._polling = True
        try:
            threading.Thread(target=work, name="offline-bar-poll", daemon=True).start()
        except RuntimeError as e:
            self._land(offline.ConnectionCheck(time.time(), False, error=str(e)), generation)
            return
        # Before the first result lands the bar stays empty rather than
        # flashing "not checked yet" — the poll takes a moment, not a
        # cadence. Later ticks re-render to refresh the activity counter.
        if self.check is not None:
            self.render()

    def _deliver_poll(self) -> None:
        pending = self._poll_result
        if pending is not None:
            self._poll_result = None
            self._land(*pending)

    def _land(self, result: offline.ConnectionCheck, generation: int) -> None:
        """Take a finished poll back on the Tk thread and schedule the next."""
        self._polling = False
        if self._closed or not self.visible:
            return
        if generation != self._poll_generation:
            self.tick()
            return
        self.check = result
        self._cancel_tick()
        self._after_id = self.after(POLL_MS, self.tick)
        self.render()

    def render(self) -> None:
        now = time.time()
        self.text_var.set(bar_text(self.check, offline.activity(), now))
        warning = bar_state(self.check, now) == "warning"
        self.label.configure(foreground=tokens.themed(tokens.DANGER_TEXT) if warning else "")

    def open_log(self) -> None:
        if self._on_open_log is not None:
            self._on_open_log()
            return
        win = self._log_window
        if win is not None and win.winfo_exists():
            win.lift()
            win.refresh()
            return
        self._log_window = NetworkLogWindow(
            self.winfo_toplevel(),
            get_check=lambda: self.check,
            post_to_main=self._post,
        )
