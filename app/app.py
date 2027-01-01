"""The Tk root. Wires services + dialogs + widgets together."""
from __future__ import annotations

import copy
import logging
import os
import re
import sqlite3
import sys
import threading
import time
import tkinter as tk
from dataclasses import replace
from datetime import date
from pathlib import Path
from queue import Empty, Full, Queue
from tkinter import filedialog, messagebox, ttk
from typing import TYPE_CHECKING, Any, Callable, Literal, Mapping, NamedTuple, TypeVar

import sv_ttk

from app.dialogs.advanced import AdvancedDialog
from app.dialogs.model_download import ModelDownloadDialog
from app.dialogs.quick_start import (
    QuickStartDismissed,
    QuickStartDialog,
    QuickStartResult,
    apply_choice,
    short_model_name,
    should_show,
    should_show_first_file_guidance,
)
from app.dialogs import language_suggestion, share_page, ui_language
from app import desktop_alert, mac_native, rtl_layout, rtl_shaping, shortcuts
from app.i18n import N_, _, closed_mark, display, ngettext, pgettext, plain, translate, with_mark
from app.model_text import localize_size_text
from app.offline_text import RefusalText, english_error, refusal_text, shown_error
from app.dialogs.transcript_viewer import confirm_unsaved_before_exit as confirm_unsaved_viewers_before_exit
from app.dialogs.transcript_viewer import dirty_viewers as _dirty_viewers_now
from app.dialogs.transcript_viewer import export_revision as _viewer_export_revision
from app.dialogs.transcript_viewer import open_viewer as _open_transcript_viewer
from app.dialogs.transcript_viewer import open_result_subtitle
from app.domain.log_line import (
    LogLine,
    about_file,
    font_warning,
    for_details,
    for_person,
    is_logger_line,
    settings_not_saved,
    to_person,
)
from app.domain.task_outputs import (
    DiskFullDetail, check_output_folders_writable,
    is_sidecar_json,
    missing_input_file,
    output_folders_for_paths,
    pick_openable_transcript,
    pick_transcript_json,
    task_output_file,
    task_output_folder,
    task_srt_output,
    task_transcript_json,
    task_transcript_language,
)
from app.domain.tasks import TranscriptionTask, VideoDownloadTask
from app.observability import clear_telemetry, configure_telemetry, init_sentry, send_launch_ping_async
from app.services.download_service import DownloadService, caption_shortcut_allowed
from app.services.format_service import FormatService
from app.services.integrations_service import IntegrationsService
from app.services.transcription_service import (
    HEADLESS_LOAD_CAP_S,
    TranscriptionService,
    bring_back_replaced,
    changed_source_text,
    copy_lock_notice,
    drop_download_request,
    failure_reason,
    keep_unused_resume,
    mark_load_failed,
    output_formats_for,
)
from app.dialogs.statistics import show_statistics as _show_stats
from app.dpi import place_over, px, remember_scale, scaled_size, work_area, work_area_at
from app.dpi import scaled as dpi_scaled
from app.widgets.console import apply_console_theme, build_console, insert_log_line
from app.widgets.status_bar import StatusBar, build_status_bar
from app.widgets.disclosure import Disclosure
from app.widgets.reading_text import copy_the_text, select_all
from app.widgets.error_dialog import show_error
from app.widgets.wrap_row import WrapRow
from app.widgets.notice import discard_notice, notify
from app.widgets import subtitle_edit as subtitle_edit_ui
from app.widgets.platform import open_file as _open_file_helper
from app.widgets.platform import open_folder as _open_folder_helper
from app.widgets.platform import folder_action_label, folder_label, reveal_label
from app.widgets.live_tab import build_live_tab, stop_live_session
from app.widgets.live_tab import _close_phones as close_live_phones
from app.widgets.live_tab import _stop_obs as stop_obs
from app.widgets.live_tab import apply_theme as live_tab_theme
from app.widgets.live_tab import save_before_exit as live_save_before_exit
from app.widgets.tabs import (
    build_download_tab,
    build_queue_tab,
    build_server_tab,
    build_transcribe_tab,
    path_too_long_text,
    speaker_shortfall_text,
    sync_transcribe_empty_state,
)
from app.widgets.tray import TrayController
from app.widgets.accuracy_choice import AccuracyChoice
from app.widgets.update_bar import FirstFileBar
from core import __version__ as _APP_VERSION
from core import distribution, offline, subtitle_edit, task_settings
from core import hardware as _hw
from app.theme import (
    fonts, mac_appearance, script_fonts, system_appearance, theme_colours, tokens, win_chrome, win_taskbar,
)
from app.theme.bidi_display import ltr_base
from core._errors import OUT_OF_MEMORY_NOTE
from core._proc import kill_download_tree
from core.config import (
    LoadedConfig,
    _PROJECT_KEY_RANGES,
    load_cached_config as load_config,
    parse_download_rate_limit,
    report_permission_error,
    user_data_dir,
    log_effective_stats_url,
    save_config,
    webhook_secret_from_input,
    webhook_secret_valid,
)
from core.history import EXIT_REASON, HistoryDB
from core.stats import forget_install_id
from core.speed_meter import task_summary_line
from core.task import apply_run_options, relocate_task, source_unchanged, task_repair_path, task_run_options
from core.hub import voice_clone_tab_enabled
from core.logging_setup import active_log_file, get_ui_logger, open_log_folder, setup_logging
from core.paths import bin_dir as _resource_bin_dir
from core.paths import bundled_binary as _bundled_binary
from core.paths import path_key as _path_key
from core.paths import save_suggestion
from core.paths import same_file as _same_file
from core.paths import too_long_for_windows as _path_too_long
from core.watcher import FolderWatcher, has_download_sibling, is_download_intermediate, is_media_file

if TYPE_CHECKING:
    from app.widgets.offline_status import NetworkLogWindow
    from core.playlist import Entry

from app.widgets.smtv_tab import build_smtv_tab

if TYPE_CHECKING or not distribution.is_store_build():
    from app.widgets.voice_clone_tab import VoiceCompletion, build_voice_clone_tab, stop_voice_clone_worker

logger = logging.getLogger(__name__)
_CheckResult = TypeVar("_CheckResult")
_ResumeSource = tuple[str, tuple[int, int] | None]
_CheckedResume = tuple[dict[str, _ResumeSource], list[tuple[TranscriptionTask, str]]]
_LocateIssue = Literal["restored", "original_unreadable", "changed", "unreadable", "missing_track"]

# Menu labels the update notice decorates with a dot (_refresh_update_signs).
# English msgids (N_): translate() them where they are shown. The menus remember the index of
# each item, so no lookup ever goes by the (translated) label.
_HELP_MENU_LABEL = N_("Help")
_CHECK_FOR_UPDATES_LABEL = N_("Check for updates...")


def _help_label_with_dot() -> str:
    """The Help menu label with the update dot; the dot ends a right-to-left label, so the whole
    label is shaped once (Linux) instead of gluing the dot to a shaped word."""
    return display(translate(_HELP_MENU_LABEL) + " " + chr(0x25CF))


_ABOUT_MENU_LABEL = N_("About")
_WORK_OFFLINE_LABEL = N_("Work offline")
# core.star_invite's two lines, marked here: the app shows them, and core/ is not translated.
# tests/app/test_i18n_app_walk.py keeps them equal to core's English.
#: How long macOS's Quit command (app menu, Cmd+Q, Dock) waits before the exit question opens;
#: see App._install_quit_handler.
_MAC_QUIT_DELAY_MS = 200
# The texts of core.translate_task.unsupported_reason, for the catalogs.
_TRANSLATE_REASONS = (
    N_("Only the Faster-Whisper engine can translate to English."),
    N_("The turbo model was not trained for translation; pick another model (for example Small, Medium or Large-v3)."),
    N_("English-only models cannot translate; pick a multilingual model."),
    N_("A one-language model cannot translate; switch back to Whisper."),
)
_STAR_ABOUT_LINE = N_("Like the app? A star on its GitHub page helps other people find it.")
_STAR_BAR_TEXT = N_("Enjoying it? A star on GitHub helps other people find it.")
# An app left open keeps checking about once a day (the date throttle in
# _maybe_quiet_update_check still applies).
_UPDATE_RECHECK_MS = 24 * 60 * 60 * 1000
# A launch check that finds a release while a job runs keeps the bar back and
# looks again this often until the queue is idle (_retry_update_bar).
_UPDATE_BAR_RETRY_MS = 2 * 60 * 1000

# What App._confirm_backend_switch is asked about (advanced.py and hardware_wizard.py pass
# the same strings).
BACKEND_SWITCH_ENGINE = "engine"
BACKEND_SWITCH_MODEL = "model"
BACKEND_SWITCH_HARDWARE = "hardware"
_BACKEND_SWITCH_KINDS = frozenset({BACKEND_SWITCH_ENGINE, BACKEND_SWITCH_MODEL,
                                   BACKEND_SWITCH_HARDWARE})


def backend_switch_texts(kind: str, n: int) -> tuple[str, str]:
    """Title and question of the "stop the running transcription?" prompt for ``kind``.

    One whole message per kind (no translated phrase is set into another sentence), with
    the plural forms for the ``n`` running transcriptions.
    """
    if kind == BACKEND_SWITCH_MODEL:
        return _("Change the Whisper model?"), ngettext(
            "{n} transcription is running right now. Changing the model stops it immediately "
            "-- more abruptly than a normal Cancel, so more progress may be lost."
            "\n\nChange it anyway?",
            "{n} transcriptions are running right now. Changing the model stops them "
            "immediately -- more abruptly than a normal Cancel, so more progress may be lost."
            "\n\nChange it anyway?",
            n)
    if kind == BACKEND_SWITCH_HARDWARE:
        return _("Apply now?"), ngettext(
            "{n} transcription is running right now. Applying the new hardware setting now "
            "stops it immediately -- more abruptly than a normal Cancel, so more progress may "
            "be lost.\n\nApply it now? Choose No to let it finish; the setting is then used "
            "after the app is restarted.",
            "{n} transcriptions are running right now. Applying the new hardware setting now "
            "stops them immediately -- more abruptly than a normal Cancel, so more progress "
            "may be lost.\n\nApply it now? Choose No to let it finish; the setting is then "
            "used after the app is restarted.",
            n)
    if kind == BACKEND_SWITCH_ENGINE:
        return _("Switch transcription engine?"), ngettext(
            "{n} transcription is running right now. Switching engines stops it immediately "
            "-- more abruptly than a normal Cancel, so more progress may be lost."
            "\n\nSwitch anyway?",
            "{n} transcriptions are running right now. Switching engines stops them "
            "immediately -- more abruptly than a normal Cancel, so more progress may be lost."
            "\n\nSwitch anyway?",
            n)
    raise ValueError(f"unknown backend switch kind: {kind!r}")


def offline_question(what: str) -> str:
    """The question App.ensure_online asks before ``what`` while Work offline is on.

    ``what`` is the action's English name (it also goes to the log). Each known action has
    its own whole message, so no translated phrase is set into another sentence; an action
    missing here gets a message without its name (and a warning in the log).
    """
    if what == "Checking for updates":
        return _("Checking for updates needs the internet, and Work offline is on, so the "
                 "app makes no network connection.\n\nTurn Work offline off now?")
    if what == "Installing the YouTube helper":
        return _("Installing the YouTube helper needs the internet, and Work offline is on, "
                 "so the app makes no network connection.\n\nTurn Work offline off now?")
    if what == "Updating the video downloader":
        return _("Updating the video downloader needs the internet, and Work offline is on, "
                 "so the app makes no network connection.\n\nTurn Work offline off now?")
    if what == "Downloading this link":
        return _("Downloading this link needs the internet, and Work offline is on, so the "
                 "app makes no network connection.\n\nTurn Work offline off now?")
    if what == "Fetching the subtitles of this link":
        return _("Fetching the subtitles of this link needs the internet, and Work offline "
                 "is on, so the app makes no network connection.\n\nTurn Work offline off "
                 "now?")
    logger.warning("ensure_online: no message for the action %r; asking without its name", what)
    return _("This needs the internet, and Work offline is on, so the app makes no network "
             "connection.\n\nTurn Work offline off now?")


# The actions offline_question knows (tests check every ensure_online caller against it).
OFFLINE_ACTIONS = (
    "Checking for updates", "Installing the YouTube helper", "Updating the video downloader",
    "Downloading this link", "Fetching the subtitles of this link",
)


def _today() -> date:
    """Today's local date (one seam for the update-notice tests)."""
    return date.today()


def cancel_pending_after_callbacks(root: tk.Misc) -> None:
    """Cancel every pending ``after()`` callback of the interpreter, at Tcl level only.

    ``Misc.after_cancel`` also deletes the callback's Tcl command, but that command
    belongs to whichever widget called ``after()``. Deleted through the root, it stays
    listed by its owner (the scrollable tab page's canvas runs its own ``after()`` loop),
    so the owner's ``destroy()`` raises ``TclError: can't delete Tcl command``, the root
    is never destroyed and the process keeps running behind a half-empty window. A plain
    ``after cancel`` stops the callbacks; each owner deletes its own commands when it is
    destroyed.
    """
    try:
        ids = root.tk.splitlist(root.tk.call("after", "info"))
    except tk.TclError:
        return
    for cb_id in ids:
        try:
            root.tk.call("after", "cancel", cb_id)
        except tk.TclError:
            logger.debug("after() callback %s already gone", cb_id, exc_info=True)


def _set_enabled(button: "ttk.Button", enabled: bool) -> None:
    """Enable or disable a ttk button, touching it only when its state changes.

    The action bars are recomputed every 500 ms; on a visible tab each ``state()`` call
    repaints the button even when nothing changed (part of the idle CPU load on macOS).
    """
    if button.instate(["disabled"]) == enabled:
        button.state(["!disabled"] if enabled else ["disabled"])


def _migrate_recent_dismissals(config: dict[str, Any], history: HistoryDB) -> None:
    """Bound legacy clears and retire stale ones before this session adds jobs."""
    if not config.get("recent_files_dismissed"):
        return
    try:
        rows = history.list_transcriptions(limit=10, by_id=True)
        latest = rows[0]["id"] if rows else 0
        through = config.get("recent_files_dismissed_through")
        if type(through) is int:
            # IDs are monotonic until History is rebuilt. A new database
            # can already contain a CLI job with the same ID at startup.
            anchor = next((row for row in rows if row["id"] == through), None)
            if latest >= through and (
                anchor is None or anchor.get("started_at") == config.get("recent_files_dismissed_started")
            ):
                return
            config["recent_files_dismissed"] = []
            config.pop("recent_files_dismissed_through", None)
            config.pop("recent_files_dismissed_started", None)
        else:
            config["recent_files_dismissed_through"] = latest
            config["recent_files_dismissed_started"] = rows[0].get("started_at") if rows else None
        save_config(config)
    except Exception:
        logger.warning("Could not update recent file preferences", exc_info=True)


def _pick_dropped_file(app: Any, path: str) -> None:
    app.nb.select(app.t1)  # The box scrolls best once its tab is shown.
    _show_file_in_box(app, path)
    app.log(for_details(f"Picked: {os.path.basename(path)} (drag-and-drop)"))


def _show_file_in_box(app: Any, path: str) -> None:
    """Put ``path`` in the File or video link box with its END in sight: an Entry shows the
    start of a long path, so the file name and extension were cut off (round-2 screenshot
    critics, 2026-10-21). Only for paths the app writes; typing is left alone. A function, not
    a method, so the test doubles that run the drop and Browse code need nothing new."""
    app.fv.set(path)
    entry = _inst_attr(app, "file_entry")  # absent on test doubles
    if entry is not None:
        entry.icursor("end")
        entry.xview_moveto(1.0)
        # Again once Tk has laid out a tab that was just shown (a drop or a Recent file from
        # another tab): an Entry that is not mapped has no width to scroll against.
        entry.after_idle(lambda: entry.xview_moveto(1.0))


def _select_the_running_task(tree: Any, row_map: dict[str, Any], tasks: list[Any],
                             last: Any) -> Any | None:
    """Select the one running task in ``tree`` and return it, or return None and change nothing.

    Only when nothing is selected or only ended rows are, exactly one task runs, and it is not
    ``last`` (the task picked before: a selection the user cleared stays cleared)."""
    selected = [row_map.get(i) for i in tree.selection()]
    if any(t is not None and getattr(t, "status", "") not in ("finished", "cancelled", "error")
           for t in selected):
        return None
    running = [t for t in tasks if getattr(t, "status", "") == "running"]
    if len(running) != 1 or running[0] is last:
        return None
    iids = _iids_for_tasks(row_map, running)
    if not iids:
        return None
    tree.selection_set(iids)
    tree.see(iids[0])
    return running[0]


def _same_rows(
    shown: "list[tuple[Any, tuple[str, ...], tuple[str, ...]]] | None",
    rows: "list[tuple[Any, tuple[str, ...], tuple[str, ...]]]",
) -> bool:
    """True when ``rows`` (task, cell texts, tags) equal what the Queue tree shows.

    Tasks are compared by identity, never by ``==``: a task object that replaced another
    with identical text must still rebuild the tree so ``row_map`` points at the new one.
    """
    if shown is None or len(shown) != len(rows):
        return False
    return all(
        a[0] is b[0] and a[1] == b[1] and a[2] == b[2] for a, b in zip(shown, rows)
    )


def _iids_for_tasks(
    row_map: dict[str, Any], tasks: "list[Any]"
) -> list[str]:
    """Map task objects back to their (new) Treeview iids after a rebuild.

    refresh() rebuilds the tree every tick with fresh iids, wiping the
    selection. Given the freshly-built ``row_map`` (iid -> task) and the
    tasks that were selected before the rebuild, return the iids that now
    hold those same task objects (by identity), preserving tree order and
    dropping any task that has since left the queue. Pure + Tk-free so the
    selection-preservation contract can be unit-tested.
    """
    wanted = {id(t) for t in tasks}
    if not wanted:
        return []
    return [iid for iid, t in row_map.items() if id(t) in wanted]


def _comparison_source_task(
    queue: list[TranscriptionTask], media_path: str, source_json: str,
) -> TranscriptionTask | None:
    """Match both recorded paths. Another run of the same media can be a different clip."""
    for previous in reversed(queue):
        if previous.status != "finished":
            continue
        original = task_transcript_json(previous)
        if original and _same_file(original, source_json) and _same_file(previous.file_path, media_path):
            return previous
    return None


def _inst_attr(obj: Any, name: str, default: Any = None) -> Any:
    """Read an attribute from the instance dict only.

    ``getattr(obj, name, default)`` is unsafe on a bare ``App.__new__(App)``
    test double: ``tkinter.Misc.__getattr__`` proxies any missing attribute
    to ``self.tk``, which is itself missing, so the lookup recurses forever
    (see the same gotcha documented in tests/core/test_model_selector.py).
    Reading ``__dict__`` cannot recurse and answers the useful question:
    "was this attribute actually assigned yet?".
    """
    return obj.__dict__.get(name, default)


def _save_selection(config: dict[str, Any], **changes: Any) -> None:
    """Keep the loaded profile's change tracking and undo an unsaved pick."""
    previous = {key: config[key] for key in changes if key in config}
    config.update(changes)
    try:
        save_config(config)
    except Exception:
        for key in changes:
            if key not in previous:
                config.pop(key, None)
        config.update(previous)
        raise


def _model_selection(app: App) -> tuple[str, str]:
    cfg = _inst_attr(app, "app_config", {})
    return str(cfg.get("transcribe_backend") or "faster_whisper"), str(cfg.get("whisper_model") or "")


def _allow_local_retry(app: App, task: Any) -> bool:
    if getattr(task, "lan_host", ""):
        from app.services.transcription_service import CLOUD_BACKENDS
        from core.backends.availability import normalise_engine

        if normalise_engine(_model_selection(app)[0]) in CLOUD_BACKENDS:
            show_error(app, _("Retry locally"), _("Select Faster-Whisper first."))
            return False
    return True


def _sample_sources(tasks: list[TranscriptionTask]) -> None:
    """Sample the waiting files that the check of added files did not see (a repeated job, a download),
    all of them in one thread."""
    unseen = [task for task in tasks if getattr(task, "status", "") == "waiting"
              and getattr(task, "source_identity", None) and not getattr(task, "source_head", "")
              and not getattr(task, "repair_name", None)]
    if unseen:
        from core.media_audio import start_recording_samples

        start_recording_samples(unseen)


def _remember_waiting(app: App, batch: list[TranscriptionTask], log: Callable[[str], None] | None = None,
                      *, waiting_model: str = "", sample: bool = False) -> None:
    history = _inst_attr(app, "history")
    if isinstance(history, HistoryDB):
        try:
            # SQLite TEXT rejects surrogate escapes. Keep the remaining rows and their IDs aligned.
            valid = [t for t in batch if not re.search(r"[\ud800-\udfff]", t.file_path)]
            if len(valid) != len(batch):
                (log or app.log)(for_person(_("Some file names cannot be saved for restart."), problem=True))
            batch = valid
            jobs = ((t.file_path, t.language or "", t.whisper_task, task_run_options(t, dispatched=True))
                    for t in batch)
            ids = (history.record_waiting_batch(jobs, waiting_model=waiting_model, sample=sample)
                   if waiting_model or sample else history.record_waiting_batch(jobs))
            for queued, row_id in zip(batch, ids):
                queued.waiting_history_id = queued.history_id = row_id
        except (sqlite3.Error, UnicodeEncodeError) as exc:
            (log or app.log)(for_person(_("The waiting files are not remembered after a restart."), problem=True,
                               detail=f"Waiting files cannot be recovered after a restart: {exc}"))


def _queue_approved(app: App, task: TranscriptionTask, *, checked_download: str | None = None,
                    sample: bool = True, persist: bool = True) -> None:
    """Remember the loader approved before a waiting task can change hands.
    With ``sample=False`` the caller ends its loop with :func:`_sample_sources`."""
    # The track picker can span another file's successful preflight.
    if (getattr(task, "lan_code", "") and task.lan_epoch == vars(app).get("_lan_epoch", 0)
            and task.lan_host == vars(app).get("_lan_name") and vars(app).get("_lan_code")):
        task.lan_code, task.lan_model = vars(app)["_lan_code"], vars(app)["_lan_model"]
    task.queue_selection = ("" if getattr(task, "lan_host", "") else
                            task_settings.model_selection(_inst_attr(app, "app_config", {}) or {}))
    if sample:
        _sample_sources([task])
    bar = _inst_attr(app, "status_bar")
    if bar is not None:
        bar.clear()  # what the line said was about something earlier
    if persist and not task.waiting_history_id and not task.resume_interrupted_ids:
        _remember_waiting(app, [task])
    app.queue.append(task)
    _attach_download_row(app, task, checked_download=checked_download)


def _drop_replaced_row(app: App, old: TranscriptionTask, new: TranscriptionTask | None = None) -> None:
    """Take a failed or cancelled job off the list when queuing its new run: the same file
    stood there twice. Only the row: its files, its history entry and its checkpoint stay."""
    if getattr(old, "status", "") not in ("error", "cancelled") or old not in app.queue:
        return
    app.queue.remove(old)
    if new is None:
        return
    # A job that failed before it started still owns its "waiting" history row: the new run
    # takes it over, or the next launch offers a file that was transcribed meanwhile.
    if row_id := getattr(old, "waiting_history_id", 0):
        new.waiting_history_id = new.history_id = row_id
    new.resume_interrupted_ids = getattr(old, "resume_interrupted_ids", ())
    if App._task_has_checkpoint(app, old):
        new.replaced_task = old


def _attach_download_row(app: App, task: TranscriptionTask, *, checked_download: str | None = None) -> None:
    """Give a resumed or repeated transcription back to the download row that waits for it."""
    row_id = getattr(task, "download_id", 0)
    if not row_id or getattr(task, "source_download", None) is not None:
        return
    row = next((r for r in _inst_attr(app, "download_queue", None) or ()
                if getattr(r, "history_id", 0) == row_id), None)
    if row is None:
        return
    path = getattr(row, "saved_path", None) or ""
    if checked_download is not None:
        if not checked_download or path != checked_download:
            return
    elif not _same_file(path, task.file_path):
        return
    # A cancelled job still holds the row until the worker answers; its successor takes it
    # over. A subtitle burn stays with the job that was cancelled.
    ending = row.transcription_task if row.status == "transcribing" else None
    if ending is not None and ending.cancelled and not getattr(row, "make_subbed_video", False):
        ending.source_download = None
    elif row.status != "finished" or not getattr(row, "transcript_error", ""):
        return
    row.transcript_error = ""
    row.status = "transcribing"
    row.end_time = None
    row.transcription_task = task
    task.source_download = row
    app.refresh_download_queue()


def _set_aside_silent_files(app: App, tasks: list[TranscriptionTask]) -> list[TranscriptionTask]:
    """Show the files with nothing to transcribe as failed rows; return the other tasks.

    Runs before the model is loaded or downloaded, which used to come before the same news.
    """
    failed = [t for t in tasks if t.audio_check is not None and t.audio_check[0] != "ok"]
    if not failed:
        return tasks
    # One file: the red line of the tab the person sees says it; not in the status bar as well.
    box = _inst_attr(app, "fv")
    said = len(failed) == 1 and (not App._on_transcribe_tab(app) or (
        box is not None and _same_file(_clean_pasted_path(box.get()), failed[0].file_path)))
    for task in failed:
        name = os.path.basename(task.file_path)
        task.status = "error"
        task.end_time = time.time()
        task.error_reason = (
            _("{name} could not be read as audio or video.", name=name)
            if task.audio_check is not None and task.audio_check[0] == "unreadable" else
            failure_reason(task.file_path, f"{name} has no audio track, so there is nothing to transcribe."))
        if task.audio_check is not None and task.audio_check[0] == "unreadable":
            task.error_reason = display(
                task.error_reason + " " + _("It may be damaged or incomplete. Try a new copy."))
        app.queue.append(task)
        app.log(for_details(task.error_reason) if said else
                for_person(translate(task.error_reason), detail=task.error_reason, problem=True,
                           path=task.file_path))
    App._show_queued_job(app)
    app.refresh()
    _select_first_row(app, failed)
    return [t for t in tasks if t.status != "error"]


def _say_unloaded(app: App, tasks: list[TranscriptionTask], *, box: str = "") -> str:
    """Tell why ``tasks`` did not start when the worker died over the model; "" when it did not.
    ``box``: the title of a message box for a person who is not looking at the main window."""
    failure = _inst_attr(app, "_load_end")
    if not failure:
        return ""
    probe = TranscriptionTask("")
    mark_load_failed(probe, failure)
    path = tasks[0].file_path if len(tasks) == 1 else ""
    app.log(for_person(about_file(path, translate(probe.error_reason)), problem=True, path=path,
                       detail=f"{path or f'{len(tasks)} files'}: the worker died while it loaded the model."))
    if box:
        show_error(app, box, translate(probe.error_reason))
    return probe.error_reason


def _keep_unloaded(app: App, tasks: list[TranscriptionTask]) -> None:
    """Keep chosen files whose model did not load as Queue rows, to be run again together: failed
    ones when the worker died, cancelled ones after a Cancel. Nothing when a question said no."""
    failure = _inst_attr(app, "_load_end")
    if failure is None or _inst_attr(app, "_closing", False):
        return
    box = _inst_attr(app, "fv")
    if not failure and len(tasks) == 1 and box is not None and _same_file(
            _clean_pasted_path(box.get()), tasks[0].file_path):
        return  # the box still holds it
    _say_unloaded(app, tasks)
    kept = [t for t in tasks if t in app.queue or not app._same_job_active(t)]
    for task in kept:
        task.waiting_model = ""
        if failure:
            mark_load_failed(task, failure)
            if task.waiting_history_id:
                App._dismiss_waiting_resume(app, task, waiting_only=True)
        else:
            task.status, task.cancelled, task.end_time = "cancelled", True, time.time()
            keep_unused_resume(task)
        if task not in app.queue:
            app.queue.append(task)
    if len(tasks) == 1:
        App._show_queued_job(app)
    else:
        app.nb.select(app.t2)
    app.refresh()
    _select_first_row(app, kept)


def _select_first_row(app: App, tasks: list[TranscriptionTask]) -> None:
    iids = _iids_for_tasks(_inst_attr(app, "row_map") or {}, tasks)
    if iids:
        app.tree.selection_set(iids[:1])  # the line under the list says why
        app.tree.see(iids[0])


def _find_saved_part(task: TranscriptionTask, cfg: dict[str, Any], project: dict[str, Any]) -> None:
    """Note on ``task`` the part a stopped run of the same job saved. Off the Tk thread."""
    from core import _checkpoint

    task.saved_part = None
    if (task.clip_start or task.clip_end or task.repair_name or task.preserve_existing_run
            or not _checkpoint.has_checkpoint(task.file_path)):
        return
    settings = task.task_settings
    if not isinstance(settings, dict):
        settings = task_settings.snapshot(task_settings.with_disk_tuning(cfg))
    merged = {**cfg, **settings, **project}
    model = merged.get("model")
    name = str((model.get("name") if isinstance(model, dict) else "") or merged.get("whisper_model") or "")
    if merged.get("transcribe_backend") == "kirinki":
        from core.backends.kirinki_be import PIN
        name = PIN
    try:
        task.saved_part = _checkpoint.unfinished_part(
            task.file_path, merged, model_name=name, language=task.language,
            languages=task.languages, whisper_task=task.whisper_task,
        )
    except Exception:  # noqa: BLE001 - a file is added without the offer rather than not at all
        logger.warning("Could not look for the saved part of an earlier run", exc_info=True)


def _offer_saved_parts(app: App, tasks: list[TranscriptionTask]) -> None:
    """Ask once whether the added files go on where an earlier run of them stopped.

    After No they start at the beginning; the worker keeps the saved part.
    """
    found = [t for t in tasks if t.saved_part and not t.separate_channels
             and (t.audio_track is None or t.audio_track == t.saved_part[1])
             and not app._same_job_active(t)]
    if not found:
        return
    names = [os.path.basename(t.file_path) for t in found]
    if len(names) > 10:
        names[10:] = ["…"]
    if not messagebox.askyesno(
        _("Resume"), _("Resume interrupted transcriptions?") + "\n\n" + "\n".join(names), parent=app,
    ):
        return
    for task in found:
        assert task.saved_part is not None
        task.resume = True
        task.resume_from_checkpoint, task.audio_track = task.saved_part[:2]


def _confirm_task_model(app: App, task: TranscriptionTask) -> bool:
    """Check the submitted speech language, including the non-English half of a pair."""
    if _inst_attr(app, "_closing", False):
        return False
    if not _model_selection(app)[1]:
        return True  # The default Whisper model is multilingual.
    pair = getattr(task, "languages", None)
    language = next((code for code in pair if code != "en"), None) if pair else getattr(task, "language", None)
    return (App._confirm_english_only_model(app, language_override=language)
            and not _inst_attr(app, "_closing", False))


def _model_still_ready(app: App, selection: tuple[str, str]) -> bool:
    """A modal can return after the checked model has been replaced."""
    if _inst_attr(app, "_closing", False):
        return False
    current = _model_selection(app)
    if selection != current:
        changed = 0 if selection[0] != current[0] else 1
        app.log(for_person(f"{_('Cancelled.')} {selection[changed]} → {current[changed]}", problem=True))
        return False
    return True


#: How long an exit waits (window hidden) for a package install to leave its merge phase.
INSTALL_EXIT_WAIT_S = 30.0


def _stop_installs_on_exit() -> None:
    """Stop on-demand package installs and wait (bounded) for the merge phase."""
    try:
        from core import optional_deps

        optional_deps.request_stop_installs()
        if not optional_deps.wait_until_idle(INSTALL_EXIT_WAIT_S):
            logger.warning(
                "A package install was still running %.0f s after the exit request%s; "
                "ending anyway", INSTALL_EXIT_WAIT_S,
                " (in its merge phase: a leftover .bak folder may remain in the "
                "extras folder)" if optional_deps.installs_merging() else "",
            )
    except Exception:  # noqa: BLE001 - the exit must go on
        logger.exception("Could not stop the package installs on exit")


def _restore_check(
    app: App, work: Callable[[], _CheckResult], done: Callable[[_CheckResult], None],
) -> None:
    """Use the input worker in the desktop app. A headless host has no event loop."""
    check = getattr(app, "_run_input_check", None)
    if check is None:
        done(work())
    else:
        check(work, done)


def _including_reruns(app: App) -> list[TranscriptionTask]:
    saving = _inst_attr(app, "_saving_reruns", {})
    return [*app.queue, *saving.values()] if saving else app.queue


def _index_new_arrivals(
    app: App, retry: Callable[[], None], incoming: tuple[TranscriptionTask, ...] = (),
    *, drive: str | None = None,
) -> bool:
    """A restore and a checked batch can land in either order. Stat late rows off Tk."""
    late = [t for t in _including_reruns(app) if t.status in ("waiting", "running", "paused")
            and getattr(t, "folder_source_key", None) is None
            and (drive is None or os.path.normcase(os.path.splitdrive(t.file_path)[0]) == drive)]
    late.extend(t for t in incoming if t.folder_source_key is None)
    if not late:
        return False

    def identify() -> None:
        from app.services.folder_scan import source_key
        for row in late:
            row.folder_source_key = source_key(row.file_path)

    _restore_check(app, identify, lambda _: retry())
    return True


_RecoveryKey = tuple[str, tuple[float, float], tuple[int | None, bool], str]


def _failed_checkpoint(row: dict[str, Any]) -> tuple[str, str] | None:
    """Keep strict receipt selection separate from verified legacy progress."""
    from core import _checkpoint

    options = row["run_options"]
    if options.get("separate_channels") is True:
        return None
    if receipt := options.get("resume_checkpoint_id"):
        return (receipt, "") if _checkpoint.has_resume_checkpoint(row["file_path"], receipt) else None
    digest = options.get("resume_legacy_digest", "")
    if _checkpoint.load_legacy_progress(row["file_path"], digest) is not None:
        return "", digest
    return None


def _interrupted_checkpoint(row: dict[str, Any], task: TranscriptionTask | None = None) -> str | None:
    """Return this attempt's candidate receipt, '' for fresh, None for legacy lookup."""
    from core import _checkpoint

    options = row.get("run_options")
    if not isinstance(options, dict):
        return None
    if options.get("separate_channels") is True:
        dispatch = options.get("checkpoint_dispatch")
        if isinstance(dispatch, dict) and isinstance(dispatch.get("owner"), str):
            from core.channel_transcription import require_unpublished
            require_unpublished(dispatch["owner"])
        return ""  # The channel worker verifies its own saved sides.
    dispatch = options.get("checkpoint_dispatch")
    if options.get("queued_only") is True and not (
        isinstance(dispatch, dict) and (dispatch.get("selected") or dispatch.get("offer"))
    ):
        return ""
    if not isinstance(dispatch, dict):
        return "" if options.get("preserve_existing_run") or options.get("retry_output_id") else None
    if options.get("clip_start") or options.get("clip_end"):
        return ""
    path = row["file_path"]
    data = _checkpoint.recovery_header(path)
    if data is None:
        if dispatch.get("selected") or dispatch.get("offer"):
            raise OSError("The selected checkpoint is unavailable")
        return ""
    # A second interruption can occur before the new worker's first write.
    # Only its explicitly selected predecessor may stand in for that write.
    selected = _checkpoint.resume_checkpoint_id(dispatch.get("selected"))
    owned = bool(dispatch.get("owner")) and data.get("owner_run_id") == dispatch["owner"]
    if not owned and not (selected and selected == data.get("resume_id")):
        if dispatch.get("offer") and dispatch["offer"] == _checkpoint.checkpoint_offer_token(path):
            return None
        if selected or dispatch.get("offer"):
            raise OSError("The selected checkpoint has changed")
        return ""
    if not _checkpoint.resume_checkpoint_id(data.get("resume_id")):
        return None  # no file ID: recheck by digest at the worker
    if _checkpoint.matching_resume_source(data, path, candidate=True) is None:
        raise OSError("The original recording has changed")
    if task is not None:
        from core.media_audio import audio_ordinal

        # The worker may have picked the default track after dispatch.
        if task.audio_track is None:
            task.audio_track = audio_ordinal(data.get("audio_track"))
    return _checkpoint.resume_checkpoint_id(data.get("resume_id"))


def _input_method_only_for_text(root: tk.Misc) -> None:
    """Use the X input method (ibus) only while a text field has the focus.

    Otherwise Tk opens an input context for every widget, and on GNOME each one waits for ibus:
    the first window then needs up to a minute. Tk gives an input context the focus only while it
    handles <FocusIn>, so that event is repeated once the method is on; the first key counts too.
    """
    root.tk.eval("""
        tk useinputmethods 0
        proc wts_input_method_on {w} {
            if {![tk useinputmethods]} {
                tk useinputmethods 1
                event generate $w <FocusIn>
            }
        }
        foreach class {Entry TEntry Text TCombobox Spinbox TSpinbox} {
            bind $class <FocusIn> {+wts_input_method_on %W}
            bind $class <FocusOut> {+tk useinputmethods 0}
        }
    """)


def _same_run_saved_again(row: dict[str, Any]) -> bool:
    """The worker of a killed app lives on for some seconds and saves its own progress once more."""
    from core import _checkpoint

    options = row.get("run_options")
    dispatch = options.get("checkpoint_dispatch") if isinstance(options, dict) else None
    owner = dispatch.get("owner") if isinstance(dispatch, dict) else None
    data = _checkpoint.recovery_header(row["file_path"]) if owner else None
    return data is not None and data.get("owner_run_id") == owner


def _restore_pending_retry(task: TranscriptionTask, options: Any) -> None:
    """A retry interrupted before its first checkpoint still needs the worker's guard."""
    if not task.retry_output_id or not isinstance(options, dict):
        return
    dispatch = options.get("checkpoint_dispatch")
    if not isinstance(dispatch, dict):
        return
    model = dispatch.get("retry_model")
    if isinstance(model, list) and len(model) == 2 and all(isinstance(part, str) for part in model):
        task.retry_model = (model[0], model[1])
        task.retry_checkpoint_id = dispatch.get("retry_checkpoint_id", "")
        task.retry_checkpoint_owner = dispatch.get("retry_checkpoint_owner", "")


def _resume_prompt_text(rows: list[dict[str, Any]]) -> str:
    question = _resume_question(rows)
    for row in rows:
        options = row.get("run_options")
        if isinstance(options, dict) and any(
            isinstance(bound, (int, float)) and not isinstance(bound, bool) and 0 < bound < float("inf")
            for bound in (options.get("clip_start"), options.get("clip_end"))
        ):
            return question + "\n\n" + _("Each time range restarts from its beginning.")
    return question


def _resume_question(rows: list[dict[str, Any]]) -> str:
    """The resume offer's sentence, worded after why the jobs stopped.

    Rows ended by a confirmed exit carry ``EXIT_REASON``; a crash leaves no
    error text. All closed on purpose: say so (a quit is not a crash); mixed:
    stay neutral.
    """
    n = len(rows)
    closed = sum(1 for r in rows if (r.get("error") or "") == EXIT_REASON)
    # One whole sentence per cause, each with its plural forms.
    if closed == n:
        return ngettext(
            "We found {n} transcription that was interrupted when the app was closed. "
            "Resume it now?",
            "We found {n} transcriptions that were interrupted when the app was closed. "
            "Resume them now?", n)
    if closed == 0 and all(r.get("status") != "error" for r in rows):
        return ngettext(
            "We found {n} transcription that was interrupted by a previous crash. "
            "Resume it now?",
            "We found {n} transcriptions that were interrupted by a previous crash. "
            "Resume them now?", n)
    return ngettext(
        "We found {n} transcription that was interrupted the last time the app ran. "
        "Resume it now?",
        "We found {n} transcriptions that were interrupted the last time the app ran. "
        "Resume them now?", n)


def _clip_bounds(start: Any, end: Any) -> tuple[float, float]:
    def positive(value: Any) -> float:
        if type(value) in (int, float) and 0 < value < float("inf"):
            return float(value)
        return 0.0

    left, right = positive(start), positive(end)
    return left, right if right > left else 0.0


def _task_bounds(task: Any) -> tuple[float, float]:
    return _clip_bounds(getattr(task, "clip_start", None), getattr(task, "clip_end", None))


def _task_kind(task: Any) -> str:
    """"transcribe" or "translate": an English translation of a file is its own job."""
    return str(getattr(task, "whisper_task", None) or "transcribe")


def job_choices(task: Any) -> tuple[tuple[float, float], Any, str]:
    """Time range, audio track and channel mode, transcribe or translate."""
    track = getattr(task, "audio_track", None)
    return _task_bounds(task), (track, bool(getattr(task, "separate_channels", False))), _task_kind(task)


def _only_other_kind_active(queue: list[Any], task: Any) -> bool:
    """True when the file is busy only with the other job: transcription or translation."""
    kinds = {
        _task_kind(other) for other in queue
        if getattr(other, "status", "") not in ("finished", "cancelled", "error")
        and _same_file(os.path.abspath(other.file_path), os.path.abspath(task.file_path))
    }
    return bool(kinds) and _task_kind(task) not in kinds


def _resume_source_id(path: str) -> tuple[int, int] | None:
    """Identify hard links when the volume supplies a usable file number."""
    try:
        stat = os.stat(path)
    except (OSError, ValueError):
        return None
    return (stat.st_dev, stat.st_ino) if stat.st_ino else None


def _resume_source_name(path: str) -> str:
    # Match core.paths.same_existing_file on volumes without file IDs.
    # A folded lookup key alone can merge distinct existing macOS names.
    try:
        return os.path.realpath(path, strict=True)
    except OSError:
        from core.paths import path_key
        return path_key(path)


def _record_exit_interruptions(history: Any, active: list[Any]) -> None:
    """Mark this app's running transcription rows as ended by a confirmed exit."""
    if history is None:
        return
    ids = [int(getattr(t, "history_id", 0) or 0) for t in active]
    try:
        n = history.mark_transcriptions_closed_by_user(ids)
    except Exception:  # noqa: BLE001
        logger.warning("Could not record the exit on the running jobs", exc_info=True)
        return
    if n:
        logger.info("Exit confirmed with %d running transcription(s)", n)


def _resolve_theme(name: str) -> str:
    """"light" / "dark" for a saved choice; "system" asks the OS (app.theme.system_appearance)."""
    return system_appearance.resolve_theme(name)


def _resolve_entry_file() -> str:
    """Where does ``bin/`` live? Frozen exe sits beside it; source uses gui.py."""
    if getattr(sys, "frozen", False):
        return sys.executable
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "gui.py",
    )


def _split_dnd_paths(raw: str) -> list[str]:
    """Split a tkdnd ``<<Drop>>`` payload into individual paths.

    tkdnd packs all dropped items into one string: space-separated
    tokens, with any token that contains a space wrapped in ``{...}``.
    We intentionally do NOT use ``Tk.splitlist`` here: Tcl's list
    parser treats a leading ``\\\\`` as an escaped backslash and
    collapses it to a single one, so a UNC path like
    ``{\\\\server\\share\\my file.mp4}`` comes back as
    ``\\server\\share\\my file.mp4`` — no longer a valid UNC path, and
    the dropped network file is then silently dropped by the later
    ``os.path.isfile`` gate. This brace/space splitter preserves the
    backslashes verbatim so UNC drops survive (local ``C:\\`` and mapped
    ``Z:\\`` paths were never affected, having no leading ``\\\\``).
    """
    raw = raw.strip()
    out: list[str] = []
    i, n = 0, len(raw)
    while i < n:
        while i < n and raw[i] == " ":
            i += 1
        if i >= n:
            break
        if raw[i] == "{":
            # Scan for the CLOSING brace of this token. '{' and '}' are legal
            # filename characters, so a naive raw.find('}') split a real file
            # like 'my clip {v2}.mp4' at the inner '}', producing two bogus
            # tokens that both fail the later os.path.isfile gate (the file
            # is then silently not enqueued). Honour brace nesting AND only
            # accept a '}' as the token delimiter when it is followed by
            # end-of-string or a space (i.e. it really ends the token), so
            # embedded literal braces inside a filename survive. Backslashes
            # are NOT treated as escapes here: tkdnd's <<Drop>> payload keeps
            # them literal (UNC paths like \\server\share rely on that).
            j = i + 1
            depth = 1
            close = -1
            while j < n:
                c = raw[j]
                if c == "{":
                    depth += 1
                elif c == "}":
                    if depth == 1 and (j + 1 >= n or raw[j + 1] == " "):
                        # The real end of the brace-wrapped token.
                        close = j
                        break
                    if depth > 1:
                        depth -= 1
                    # else: a depth-1 '}' NOT at a token boundary is a
                    # literal brace inside the filename — leave depth alone
                    # and keep scanning for the true close.
                j += 1
            if close == -1:
                # Unbalanced brace — take the rest as one token.
                out.append(raw[i + 1:])
                break
            out.append(raw[i + 1:close])
            i = close + 1
        else:
            j = i
            # Tcl cannot wrap an unbalanced brace in another brace pair.
            # It quotes that word with backslashes, including each space.
            escaped = False
            while j < n and raw[j] != " ":
                if raw[j] == "\\" and j + 1 < n and raw[j + 1] in "\\ ":
                    escaped |= raw[j + 1] == " "
                    j += 2
                else:
                    j += 1
            word = raw[i:j]
            # Tcl escapes an unpaired brace even without spaces. A raw
            # Windows separator before a brace is ambiguous, so keep it
            # for native drive and UNC paths unless Tcl also quoted a space.
            if escaped or (
                re.search(r"\\[{}]", word)
                and not re.match(r"^(?:[A-Za-z]:\\(?!\\)|\\\\(?!\\))", word)
            ):
                # Decode only this word. Ordinary drive and UNC tokens in
                # the same payload keep their literal backslashes.
                word = re.sub(r'\\([\\ {}"\[\]$;])', r'\1', word)
            out.append(word)
            i = j
    return out


def _file_uri_to_path(uri: str) -> str:
    """Convert a ``file://`` URI to a local filesystem path.

    Handles the common shapes a drop target sees:
    ``file:///C:/dir/clip.mp4`` (Windows), ``file:///home/u/clip.mp4``
    (POSIX), and the UNC form ``file://server/share/clip.mp4``. Returns ""
    when ``uri`` isn't a ``file://`` URI or can't be parsed, so the caller
    can fall through to its unsupported-scheme path.
    """
    if not uri.startswith("file://"):
        return ""
    from urllib.parse import urlsplit
    from urllib.request import url2pathname
    try:
        parts = urlsplit(uri)
        # A non-empty netloc on file:// is a UNC host (file://server/share);
        # localhost/empty is the ordinary local-file case.
        netloc = parts.netloc
        # url2pathname decodes the %XX escapes itself; decoding first as well would turn
        # an encoded '%41' or '#' in a file name into a second, different character.
        path = url2pathname(parts.path)
        if netloc and netloc.lower() != "localhost":
            return r"\\{}{}".format(netloc, path)
        return path
    except Exception:  # noqa: BLE001
        return ""


# Watched folder: a new file is queued once its size and modification time
# stayed the same at _WATCH_STABLE_CHECKS checks in a row, _WATCH_CHECK_MS
# apart. One unchanged pair 1.2 s apart let a copy that paused for a moment
# through half-written. A file that stays empty is dropped after
# _WATCH_EMPTY_CHECKS checks (about two minutes).
#: Newest history rows looked through for the result card at start.
_LAST_RESULT_ROWS = 20
_WATCH_CHECK_MS = 1200
_WATCH_STABLE_CHECKS = 2
_WATCH_EMPTY_CHECKS = 100


def _file_signature(path: str) -> tuple[int, int, int] | None:
    """``(size, mtime_ns, inode)`` of ``path``, or None when it cannot be read."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_size, st.st_mtime_ns, st.st_ino)


def _watch_stability_step(
    prev: tuple[int, ...], now: tuple[int, ...], same_checks: int,
) -> tuple[str, int]:
    """One stability check of a watched file: ``(verdict, same_checks)``.

    ``verdict`` is "ready" (queue it), "wait" (check again later) or
    "empty" (still zero bytes after _WATCH_EMPTY_CHECKS checks: give up).
    """
    if now != prev:
        return "wait", 0
    same_checks += 1
    if now[0] == 0:
        return ("empty", same_checks) if same_checks >= _WATCH_EMPTY_CHECKS else ("wait", same_checks)
    if same_checks >= _WATCH_STABLE_CHECKS:
        return "ready", same_checks
    return "wait", same_checks


def _held_by_writer(path: str) -> bool:
    """True while another program keeps ``path`` closed to readers (Windows).

    A running copy does: it has set the final size already, so a paused one
    looks finished to the size and time checks.
    """
    if sys.platform != "win32":
        return False
    try:
        with open(path, "rb"):
            return False
    except PermissionError:
        return True
    except OSError:
        return False


_GEOMETRY_RE = re.compile(r"^(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)$")


#: Saved as ``window_geometry`` when a Linux window was closed maximised. On Windows the corner of
#: its monitor follows ("maximised+1920+23"), so that it opens on the same one.
_MAXIMISED = "maximised"
_MAXIMISED_AT_RE = re.compile(rf"^{_MAXIMISED}\+(-?\d+)\+(-?\d+)$")
#: Height of the menu bar and the frame below it at 96 dpi, beyond the title bar and frame that
#: ``app.dpi`` leaves room for.
_MENU_BAR = 12


def _saved_geometry_visible(geom: str, point_visible: Callable[[int, int], bool]) -> bool:
    """False when a saved ``WxH+X+Y`` puts the title bar off every monitor.

    The middle of the title bar is the point the user must be able to grab.
    A geometry without a position (``WxH``) is always fine.
    """
    m = _GEOMETRY_RE.match(geom.strip())
    if m is None:
        return True
    width = int(m.group(1))
    x, y = int(m.group(3).replace("+", "", 1)), int(m.group(4).replace("+", "", 1))
    return point_visible(x + width // 2, y + 10)


def _point_on_a_monitor(x: int, y: int) -> bool:
    """True when the screen point lies on a connected monitor.

    Windows asks the system (MonitorFromPoint); elsewhere there is no cheap
    check, so the window manager is trusted to place the window.
    """
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        monitor_defaulttonull = 0
        return bool(user32.MonitorFromPoint(wintypes.POINT(x, y), monitor_defaulttonull))
    except Exception:  # noqa: BLE001 - a failed check must not hide the window
        return True


def _cloud_placeholder(path: str) -> bool:
    """The stand-in macOS leaves for a recording that is only in iCloud. Windows fetches online-only files itself."""
    return path.lower().endswith(".icloud") and "." in os.path.basename(path)[:-7].lstrip(".")


def _cloud_advice() -> str:
    return _("Download this file to your computer first, then try again.")


def _clean_pasted_path(text: str) -> str:
    """The path inside what a user pasted into the file field.

    Explorer's "Copy as path" wraps the path in double quotes, a paste can
    bring spaces or a line break along, and Linux file managers copy
    ``file://`` URIs. URLs and plain paths come back stripped only.
    """
    cleaned = text.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in "\"'":
        cleaned = cleaned[1:-1].strip()
    if cleaned.startswith("file://"):
        cleaned = _file_uri_to_path(cleaned) or cleaned
    return cleaned


def _media_files_in_folder(folder: str, unreadable: list[str] | None = None,
                           too_long: list[str] | None = None) -> list[str]:
    """Top-level media files inside a dropped folder (sorted, stable order).

    Only the folder's own files are scanned — deliberately no recursion, so
    dropping e.g. a drive root can't silently enqueue thousands of files.
    Media-ness comes from core.watcher's single extension list. Returns []
    on any listing error (permissions, folder vanished mid-drop). ``too_long``
    gets the media files whose path Windows cannot open.
    """
    from core.watcher import is_media_file

    try:
        names = sorted(os.listdir(folder))
    except OSError:
        if unreadable is not None:
            unreadable.append(folder)
        return []
    out: list[str] = []
    for name in names:
        full = os.path.join(folder, name)
        if os.path.isfile(full) and is_media_file(full):
            out.append(full)
        elif too_long is not None and _path_too_long(full) and is_media_file(full):
            too_long.append(full)
    return out


class BatchChoices(NamedTuple):
    """Transcribe controls at drop time, before we even know which items are folders."""

    bounds: tuple[str, str] | None
    language: str | None
    pair: tuple[str, str] | None
    pair_warning: str
    translate: bool
    translation_warning: str
    formats: tuple[str, ...]
    model: tuple[str, str]
    template: str | None
    lan_destination: tuple[int, str, str] | None = None


def _lan_destination(app: Any) -> tuple[int, str, str] | None:
    if not vars(app).get("_lan_selected"):
        return None
    return (vars(app).get("_lan_epoch", 0), vars(app).get("_lan_name", ""), vars(app).get("_lan_model", ""))


def batch_choices(app: Any, *, manual: bool = True) -> BatchChoices | None:
    # Startup and file-only hosts can accept paths without a Transcribe tab.
    if not callable(getattr(app, "_selected_transcribe_language", None)):
        return None
    bounds = ((app.transcribe_start_time_var.get(), app.transcribe_end_time_var.get())
              if hasattr(app, "transcribe_start_time_var") else None)
    pair, pair_warning = (app._selected_language_pair() if app.__dict__.get("mixed_lang_var") is not None
                     else (None, ""))
    cfg = _inst_attr(app, "app_config", {})
    translate = bool(cfg.get("translate_to_english", False))
    destination = _lan_destination(app) if manual else None
    warning = ""
    if translate:
        warning = App._transcribe_translation_warning(app) if destination else app._translate_unsupported_reason()
    return BatchChoices(bounds, app._selected_transcribe_language(), pair, pair_warning, translate,
                        warning, tuple(cfg.get("output_formats") or ()), _model_selection(app),
                        cfg.get("output_filename_template"), destination)


class _OpenedPaths(NamedTuple):
    paths: list[str]
    urls: list[str]
    folders: list[str]
    unsupported: list[str]
    unreadable: list[str]
    too_long: list[str]
    messages: list[str]


def _model_did_not_load(app: "App", path: str, log_text: str) -> LogLine:
    """The line for a file nobody was watching over (after a download, a watched folder), or for
    several (``path`` empty). Without the model on disk nothing failed to start: its download was
    refused, cancelled or cut off."""
    text = (_("The transcription engine or model could not start; try the file again.")
            if app._model_bytes_present() else _("Model is required"))
    return for_person(about_file(path, text), detail=log_text, problem=True, path=path)


def _report_unreadable(app: Any, paths: list[str]) -> None:
    if paths:
        names = ", ".join(os.path.basename(p) or p for p in paths[:5])
        app.log(for_details(f"Not queued, could not read: {names}"))
        show_error(app, _("Cannot transcribe these files"),
                   _("Could not check the files or folders.") + "\n" + names,
                   detail="\n".join(paths))


def _report_too_long(app: Any, paths: list[str]) -> None:
    """Files chosen together that Windows cannot open. The first name is enough: all are in the details."""
    if paths:
        app.log(for_details("Not queued, Windows cannot open a path this long: " + "; ".join(paths)))
        show_error(app, _("Cannot transcribe these files"), path_too_long_text(paths[0]), detail="\n".join(paths))


# --- About dialog content (pure, Tk-free, unit-testable) -------------------
# The About dialog's text and links live in these two module-level helpers so
# they can be unit-tested without ever building a tk.Tk() root. The dialog in
# App._show_about only walks the returned data structures into widgets.

# A section is (title, [(subsection_title, [bullet, ...]), ...]).
AboutSection = tuple[str, list[tuple[str, list[str]]]]
_PRIVACY_POLICY = "https://whisper-transcriber-suite.com/store/"


def new_issue_url() -> str:
    """A GitHub "new issue" link with the app version and system filled in.

    Only the version, the operating system and the Python version go into the
    form: no file names, paths or settings. The person sees and edits the text
    in the browser before anything is sent.
    """
    import platform
    import urllib.parse

    from core.updates import NEW_ISSUE_URL

    body = (
        "**What happened?**\n\n\n**What did you expect?**\n\n\n**Steps to reproduce**\n1. \n\n"
        "---\n"
        f"App version: {_APP_VERSION}\n"
        f"System: {platform.system()} {platform.release()} ({platform.machine()})\n"
        f"Python: {platform.python_version()}\n"
    )
    return NEW_ISSUE_URL + "?" + urllib.parse.urlencode({"body": body})


def _open_update_url(parent: tk.Misc, url: str) -> bool:
    """A browser accepting the URL says nothing about download completion."""
    import webbrowser

    warning = _("Couldn't open the browser. Try again.")
    try:
        accepted = webbrowser.open(url)
    except Exception:  # noqa: BLE001 - browser errors may contain local paths
        accepted = False
    if not accepted:
        notify(parent, warning, "warning")
        return False
    discard_notice(parent, warning, "warning")
    return True


def _open_new_issue() -> None:
    import webbrowser

    webbrowser.open(new_issue_url())


def _about_notices() -> str:
    """Read the bundled notices locally, including in a one-file build."""
    from core.paths import resource_base

    path = Path(resource_base()) / "THIRD_PARTY_NOTICES.md"
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return _("Could not read {path}:\n{error}", path=path.name, error=str(exc))


def build_about_sections() -> list[AboutSection]:
    """Return the full, plain-language feature inventory for the About dialog.

    Many capabilities ship enabled-by-default but live behind the Advanced
    dialog or have no surface in the main UI, so this is the canonical
    "what does this app actually do" reference and is intentionally
    exhaustive. Pure data: no Tk, no I/O — safe to call from a test.
    """
    sound_credit = _("Source: {name}", name="sounddevice / PortAudio (MIT)")
    if distribution.is_store_build():
        return [
            (_("Transcription engine"), [
                (_("Input"), [
                    _("Any audio or video file ffmpeg can read"),
                    _("Drag-and-drop one or many files onto the window"),
                    _("Work offline: one switch that keeps the app off the network"),
                ]),
                (_("Playback"), [sound_credit]),
                (_("Check privacy…"), [
                    _("Speech is processed on this computer. Additional models download from Hugging Face."),
                    _("This edition stores models, settings and history separately. Uninstalling removes them."),
                    _("Usage statistics are on from the start. They send job and system details and a "
                      "random install id, never your recordings, their text or file names. You can "
                      "turn them off in Help."),
                ]),
            ]),
        ]
    return [
        # No "what's new" list here: it went stale; the releases link shows the real one.
        (_("Highlights"), [
            ("", [
                _("Make a subtitled video: burn the subtitles into a copy of "
                "the video, with progress and a Stop button"),
                _("Translate speech straight to English, and share a "
                "transcript as a single web page"),
                _("Work offline: one switch that keeps the app off the network"),
                _("Speed and time left for every job, and taskbar progress on "
                "Windows"),
                _("A more native Mac app: Open With, the Dock, the menus and "
                "notifications, and a video downloader that updates itself"),
                _("Quick start on the first launch, a \"Try it now\" sample "
                "clip, and quiet notices instead of message boxes"),
            ]),
        ]),
        (_("Transcription engine"), [
            (_("Input"), [
                _("Any audio or video file ffmpeg can read"),
                _("Drag-and-drop one or many files onto the window"),
                _("Browse… ({shortcut}) for single or multi-select",
                  shortcut=shortcuts.accel_text('o')),
                _("Recent-files submenu (last 10 from history)"),
            ]),
            (_("Models"), [
                _("Default: {model}", model=_("Whisper Large v3 Turbo (~5× faster, ~1.6 GB)")),
                _("{model} model: {size} download on first use", model="Whisper Large v3", size="~3 GB"),
                _("Distil Large v3.5 (fastest English-only, ~1.5 GB)"),
            ]),
            (_("Backends (pluggable)"), [
                _("Local Whisper via faster-whisper — the default, runs "
                "offline once its model is downloaded, your audio never "
                "leaves your computer"),
                _("whisper.cpp via pywhispercpp — optional, quantised, "
                "kinder to weak CPUs"),
                _("NVIDIA Parakeet TDT v3 via transformers — optional, "
                "local, multilingual"),
            ]),
            (_("Cloud transcription (optional, uploads your audio)"), [
                _("Off by default. These send your audio to Google, so they "
                "break the offline guarantee — only use them on purpose."),
                _("Gemini (simple API key): paste one free key from "
                "aistudio.google.com and it just works. Free tier is about "
                "60 minutes a month."),
                _("Google Cloud Speech-to-Text (service account): a "
                "purpose-built transcription service with real word "
                "timestamps and speaker labels — the only engine here "
                "that combines all three: real word-level timestamps, "
                "speaker diarization, and a cheap Batch mode for long "
                "files. New accounts get 60 free minutes a month plus a "
                "$300 / 90-day credit."),
                _("It needs a service-account JSON file — set it under "
                "Advanced › Model & engine, where a \"How do I get this file?\" "
                "button walks you through it step by step."),
                _("Batch mode (Cloud Speech-to-Text): about 75% cheaper "
                "(~$0.004/minute vs ~$0.016/minute standard) but slower — "
                "usually ready within 24 hours — and needs a Cloud "
                "Storage bucket. Good for large jobs you are not waiting "
                "on."),
            ]),
            (_("Hardware"), [
                _("Autodetect at first launch (CUDA / NPU / DirectML / CPU)"),
                _("Manual override in the Advanced dialog"),
            ]),
            (_("Quality controls"), [
                _("Voice Activity Detection (Silero VAD), tunable"),
                _("Word-level timestamps (opt-in)"),
                _("Optional stable-ts word-alignment refinement"),
                _("Separate voices from music first (slow)"),
                _("Source: {name}", name="Ultimate Vocal Remover (UVR_MDXNET_9482), python-audio-separator (MIT)"),
            ]),
        ]),
        (_("Output formats"), [
            (_("Files written next to your source"), [
                _("SubRip — .srt"),
                _("WebVTT — .vtt"),
                _("Whisper JSON — .json (segments + word-level data)"),
                _("Plain text — .txt"),
                _("Tab-separated — .tsv"),
                _("LRC lyrics — .lrc"),
                _("Markdown — .md"),
                _("Microsoft Word — .docx"),
                _("PDF — via reportlab"),
            ]),
            (_("Round-trip"), [
                _("oTranscribe import (.otr → .srt)"),
                _("oTranscribe export (.srt → .otr) for manual editing"),
                _("ELAN import/export (.eaf)"),
                _("InqScribe import/export (.inqscr / [hh:mm:ss.ff])"),
                _("Express Scribe export (.txt / [hh:mm:ss]) — export only"),
            ]),
        ]),
        (_("Post-processing"), [
            (_("Per-file extras"), [
                _("Speaker diarisation (sherpa-onnx, no HF token)"),
                _("Auto-chapter markers (long-silence heuristic)"),
                _("Hallucination detector — flags suspect segments "
                "in the viewer (red rows)"),
            ]),
            (_("Optional local LLM"), [
                _("Qwen3.5 2B, installed with one button"),
                _("Summaries, Q&A, AI-generated chapter titles"),
                _("Off by default; opt in from the Advanced dialog"),
            ]),
        ]),
        (_("Video download"), [
            (_("Sources"), [
                _("Any URL yt-dlp supports (YouTube, Vimeo, …)"),
                # The video-site feature stays English-only: never wrapped, never in a catalog.
                "Supreme Master TV episode pages "
                "(multi-quality + article text + series parts)",
            ]),
            (_("Pipeline options"), [
                _("Format/quality picker per URL"),
                _("Audio-only mode (MP3 / m4a / opus)"),
                _("Subtitle download + burn-in to video"),
                _("SponsorBlock category skipping"),
                _("Auto-transcribe after download"),
                _("Cookies from browser — download login-walled / "
                "age-gated content (Facebook / Instagram / TikTok, "
                "some YouTube Shorts)"),
            ]),
        ]),
        (_("Phone access"), [
            (_("Share transcription from a browser"), [
                _("One click on the \"Phone access\" tab opens a simple "
                "web page served by this app — no app to install on the "
                "other devices"),
                _("Loopback by default: only this computer can reach it "
                "(no firewall prompt)"),
                _("Optional \"Share on local network\" so phones and other "
                "PCs can use it (your system may ask to allow the firewall — "
                "click Allow)"),
                _("Optional access password if you want to limit who can use it"),
                _("Use it only on a network you trust — it is not encrypted"),
                _("Source: {name}", name="Segno (QR, BSD-3-Clause)"),
            ]),
        ]),
        (_("Transcript viewer"), [
            (_("Open via"), [
                _("File → Open transcript viewer…"),
                _("Last-Result card → Open transcript"),
            ]),
            (_("Editing"), [
                _("Find / replace ({shortcut}), case-insensitive default",
                  shortcut=shortcuts.accel_text('f')),
                _("Speaker rename — rewrites every same-labelled segment"),
                _("Remove fillers — strips uh/um/er… with whole-word regex"),
                _("Atomic save ({shortcut})", shortcut=shortcuts.accel_text('s')),
            ]),
            (_("Playback"), [
                sound_credit,
                _("Embedded VLC when python-vlc + libvlc are installed"),
                _("Click-to-seek on any segment"),
                _("Karaoke — active word wrapped in [brackets] as VLC plays"),
            ]),
            (_("Display"), [
                _("Word-confidence colour coding "
                "(green ≥ 0.85, amber ≥ 0.6, red below)"),
                _("Type-as-you-search filter"),
            ]),
        ]),
        (_("Workflow + system integration"), [
            (_("Queue"), [
                _("Multi-file batch with per-file progress"),
                _("Parallel workers (configurable, default 2)"),
                _("Right-click any item for Pause, Resume, Cancel, "
                "Re-run, and Remove — per task"),
                _("Cancel a running job (Esc)"),
            ]),
            (_("Automation"), [
                _("Watched folder — auto-enqueue files dropped in"),
                _("Windows Explorer right-click "
                "\"Transcribe with Whisper Transcriber Suite\" (optional install task)"),
                _("Per-folder .whisperproject.json overrides"),
            ]),
            (_("Desktop"), [
                _("System tray + minimise-to-tray (opt-in)"),
                _("Source: {name}", name="Jeepney (Linux, MIT)"),
                _("Native Windows toast on completion + chime"),
                _("High-DPI scaling"),
                _("Light / dark / system theme"),
            ]),
            (_("Reliability"), [
                _("Crash-auto-resume — re-enqueues interrupted files"),
                _("--safe-mode CLI flag backs up config and re-runs first-run"),
            ]),
        ]),
        (_("Updates"), [
            (_("Staying current"), [
                _("Daily check against GitHub for a newer version (on by "
                "default) — it only "
                "tells you; it never downloads or installs on its own"),
                _("A newer version shows a quiet bar under the menu: What's "
                "new, Download (the file for this kind of install), Later "
                "(again in 3, 7, then 14 days, then about once a month; "
                "never while a job runs) or Skip this version"),
                _("Run it any time from Help → Check for updates…; turn the "
                "daily check off in Advanced → App behaviour"),
                _("When you install the newer Setup it upgrades in place over "
                "the old version — you do NOT need to uninstall first"),
            ]),
        ]),
        (_("Search + statistics"), [
            (_("History"), [
                _("Every finished job recorded in SQLite history.db"),
                _("File → Recent files (last 10)"),
                _("File → Statistics… — total minutes transcribed, etc."),
            ]),
        ]),
        (_("Keyboard shortcuts"), [
            (_("Global"), [
                _("{shortcut} — Browse for files", shortcut=shortcuts.accel_text('o')),
                _("{shortcut} — Transcribe selected", shortcut=shortcuts.accel_text('Return')),
                _("Esc — Cancel running job"),
                (_("{shortcut} — Quit (bypasses minimise-to-tray)", shortcut=shortcuts.accel_text('q'))
                 if shortcuts.is_mac() else
                 _("{shortcut} — Exit (bypasses minimise-to-tray)", shortcut=shortcuts.accel_text('q'))),
            ]),
            (_("Viewer"), [
                _("{shortcut} — Find / replace", shortcut=shortcuts.accel_text('f')),
                _("{shortcut} — Save edits", shortcut=shortcuts.accel_text('s')),
            ]),
        ]),
        (_("Privacy"), [
            (_("Default"), [
                _("Local engines transcribe on this computer; your audio "
                "is not uploaded"),
                _("The cloud backends above are the exception — they upload "
                "audio only when you choose one and start a job"),
                _("Network use: update check, online app settings, model "
                "downloads on first use, usage statistics — the full list "
                "is in the project's docs on GitHub (docs/CONFIG.md, "
                "Network use)"),
                _("File → Work offline stops all network use; anything that "
                "needs the internet then says so (config: work_offline)"),
            ]),
            (_("Usage statistics"), [
                _("Sent after each transcription, including failed and cancelled ones; on by default. "
                "Switch: Help → Usage statistics, or Advanced → App "
                "behaviour (config: telemetry_opt_in)"),
                _("A failed model or video download sends only the kind of failure, "
                "the app version and the operating system"),
                _("What is sent: model, language, audio length, processing "
                "time, job status, word count, app version, OS name/version, "
                "CPU and memory size, and the two-letter country of the OS "
                "region setting; the payload never includes the file's name "
                "or folder, the computer name or an IP address"),
                _("Also a random install id made by the app; turning usage "
                "statistics off deletes it"),
                _("Launch ping and Sentry crash reports: only when "
                "WHISPER_TELEMETRY_URL / SENTRY_DSN are set"),
            ]),
        ]),
    ]


def build_about_links() -> list[tuple[str, str]]:
    """Return (label, url) pairs of helpful links for the About dialog.

    Pure data: the dialog binds each to ``webbrowser.open``. The releases
    URL is sourced from ``core.updates`` so it tracks the repo move note
    there (single source of truth for the GitHub coordinates).
    """
    if distribution.is_store_build():
        return [
            (_("Privacy policy"), _PRIVACY_POLICY),
            ("FFmpeg 9.0.2 (GPLv3+) — source", "https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz"),
            ("FFmpeg — GPLv3", (Path(sys.executable).parent / "COPYING.GPLv3.txt").as_uri()),
        ]
    from core.updates import RELEASES_PAGE_URL

    return [
        (_("Downloads & new versions (GitHub releases)"), RELEASES_PAGE_URL),
        (_("Get a free Gemini API key — aistudio.google.com"),
         "https://aistudio.google.com/apikey"),
        (_("Google Cloud console (service account, billing)"),
         "https://console.cloud.google.com"),
        (_("Cloud setup guide — Gemini (paste a key)"),
         "https://github.com/Milomilo777/whisper-transcriber-suite"
         "/blob/master/docs/CLOUD_STT.md"),
        (_("Cloud setup guide — Google Cloud Speech-to-Text"),
         "https://github.com/Milomilo777/whisper-transcriber-suite"
         "/blob/master/docs/CLOUD_STT_GOOGLE.md"),
        (_("Powered by tiny-ava (Mehdi Allahyari / OncillaAI)"),
         "https://huggingface.co/mehdi-hf/tiny-ava"),
    ]


#: Longest list of file names the "not updated" message shows; the rest is counted.
_MAX_FILES_LISTED = 8


def _file_list(left: list[str]) -> str:
    """The files the exit gave up on, one per line.

    File names, not paths; a name that two folders share also gets its folder, so the person can
    tell the files apart; a long list is cut and counted.
    """
    paths = list(dict.fromkeys(left))
    counts: dict[str, int] = {}
    for path in paths:
        counts[os.path.basename(path)] = counts.get(os.path.basename(path), 0) + 1
    labels = []
    for path in paths:
        name = os.path.basename(path)
        folder = os.path.basename(os.path.dirname(path))
        labels.append(f"{name} ({folder})" if counts[name] > 1 and folder else name)
    shown = labels[:_MAX_FILES_LISTED]
    lines = [f"  {label}" for label in shown]
    if len(labels) > len(shown):
        rest = len(labels) - len(shown)
        lines.append("  " + ngettext("...and {n} more", "...and {n} more", rest))
    return "\n".join(lines)


def _not_updated_message(left: list[str]) -> str:
    """The text of the box shown when the exit gave up on some export rebuilds."""
    return _(
        "Your transcript was saved, but these files were still being rebuilt when the "
        "app had to close, so they still hold the old text:\n\n{files}\n\n"
        "Check these files against the saved JSON transcript before using them.",
        files=_file_list(left),
    )


def _viewable_parent(app: Any) -> Any:
    """``app`` as the parent of a message box when its window is showing, else None (a window
    hidden in the tray, or a stand-in, cannot be the parent of a visible box)."""
    try:
        if isinstance(app, tk.Misc) and app.winfo_viewable():
            return app
    except tk.TclError:
        pass
    return None


def _warn_exports_not_updated(app: Any, left: list[str], unsaved: "list[str] | None" = None) -> None:
    """Tell the person which files kept the old text (an ordinary modal; they dismiss it), and
    which new ones (*unsaved*) were not finished.

    Shown after the wait window is gone and before the app tears down; the exit is never
    blocked by a failure here (the transcripts are saved and the log names the files).
    """
    app._exit_prompt_open = True  # a second close press must not stack another exit
    try:
        if left:
            messagebox.showwarning(
                _("Some files were not updated"), _not_updated_message(left),
                parent=_viewable_parent(app))
        if unsaved:
            messagebox.showwarning(
                _("Export failed"), _("Could not save the file") + "\n\n" + _file_list(unsaved),
                parent=_viewable_parent(app))
    except Exception:  # noqa: BLE001 - never block the exit
        logger.exception("Could not show the 'exports not updated' message")
    finally:
        app._exit_prompt_open = False


def _finish_viewer_exports(app: Any) -> None:
    """Wait (at most 30 s) for the transcript viewers' export rebuilds, new documents and clips
    before the app ends.

    Only what exists on ``app`` is used (the exit tests pass stand-ins): its title says why
    the window stays, its event loop keeps running, its log names what was not rebuilt. When the
    limit is reached with files still old, a message box names them (the exit goes on after the
    person dismisses it); the transcript itself was saved before the wait began.
    """
    from app.dialogs.transcript_viewer import finish_exports_before_exit, unfinished_files

    dialog: tk.Toplevel | None = None

    def _say(_working: int) -> None:
        nonlocal dialog
        if dialog is None and isinstance(app, tk.Misc):
            dialog = _open_exit_wait_dialog(app)

    app._exit_prompt_open = True  # a second close press must not stack another exit
    # While waiting, the queue pump starts nothing new (loop()); results that finish are
    # still collected and saved by their own pollers.
    app._exit_waiting = True
    try:
        left = finish_exports_before_exit(on_wait=_say, pump=getattr(app, "update", None))
    except Exception:  # noqa: BLE001 - the transcripts are saved: never block the exit
        logger.exception("Waiting for the viewers' exports failed")
        left = []
    finally:
        app._exit_waiting = False
        app._exit_prompt_open = False
        if dialog is not None:
            try:
                dialog.grab_release()
                dialog.destroy()
            except tk.TclError:
                pass
    if left:
        new = unfinished_files()
        unsaved = [path for path in left if path in new]
        old = [path for path in left if path not in new]
        for text, paths in (("Closed before these exports were rebuilt; they keep the old text: ", old),
                            ("Closed before these files were saved: ", unsaved)):
            if paths:
                app.log(for_details(text + ", ".join(os.path.basename(p) for p in paths)))
        _warn_exports_not_updated(app, old, unsaved)


def _open_exit_wait_dialog(app: tk.Misc) -> tk.Toplevel | None:
    """A small modal "Finishing exports before closing" window; None if it cannot be made.

    The grab keeps clicks and keys away from the transcript viewers and the main window while
    the exports finish (a viewer typed into now would lose its edits at the exit). It stands
    on its own, centred on the screen, so it is also seen when the app was hidden in the tray.
    """
    try:
        dlg = tk.Toplevel(app)
        dlg.title("Whisper Transcriber Suite")  # the product name is not translated
        dlg.resizable(False, False)
        dlg.protocol("WM_DELETE_WINDOW", lambda: None)  # it closes itself
        body = ttk.Frame(dlg, padding=20)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=_("Finishing exports before closing…"),
                  font=fonts.font(body, "strong")).pack(anchor="w")
        ttk.Label(
            body, justify="left", wraplength=360,
            text=_("Your transcripts are saved. The other files next to them are being "
                   "updated with the same text; the app closes as soon as they are done."),
        ).pack(anchor="w", pady=(6, 10))
        bar = ttk.Progressbar(body, mode="indeterminate", length=320)
        bar.pack(fill="x")
        bar.start(20)
        dlg.update_idletasks()
        x = max(0, (dlg.winfo_screenwidth() - dlg.winfo_reqwidth()) // 2)
        y = max(0, (dlg.winfo_screenheight() - dlg.winfo_reqheight()) // 3)
        dlg.geometry(f"+{x}+{y}")
        try:
            dlg.attributes("-topmost", True)
        except tk.TclError:
            pass
        dlg.update()
        dlg.grab_set()
        return dlg
    except tk.TclError:
        logger.warning("Could not show the exit wait window", exc_info=True)
        return None


_last_menu: tk.Menu | None = None


def _context_menu(owner: tk.Misc) -> tk.Menu:
    """A new right-click menu. Tk keeps every menu until it is destroyed, so the one before goes now."""
    global _last_menu
    if isinstance(_last_menu, tk.Misc):
        try:
            _last_menu.destroy()
        except (tk.TclError, RuntimeError):
            pass  # its window has closed
    _last_menu = tk.Menu(owner, tearoff=0)
    return _last_menu


class App(tk.Tk):
    """The Tk root.

    Many attributes are populated *after* construction by the tab-
    builder functions in :mod:`app.widgets.tabs` (``fv``, ``pb``,
    every ``*_var`` and ``*_combo``, etc.). They live as forward-
    declared annotations on the class so pyright sees them and so
    refactoring tools follow them; the actual assignment still
    happens in the tab builder.
    """

    entry_file: str = _resolve_entry_file()
    _accepted_crash_resume = False

    # --- forward declarations of attributes assigned after init -----------
    # Transcribe tab
    fv: tk.StringVar
    file_entry: "ttk.Entry"
    overall_row: "ttk.Frame"
    overall_var: tk.StringVar
    vad_enabled_var: tk.BooleanVar
    word_timestamps_var: tk.BooleanVar
    translate_var: tk.BooleanVar
    translate_check: ttk.Checkbutton
    # Queue tab
    tree: "ttk.Treeview"
    pb: "ttk.Progressbar"
    row_map: dict[str, Any]
    # R2 per-task action bar (assigned in tabs.build_queue_tab).
    queue_action_buttons: dict[str, "ttk.Button"]
    queue_action_bar: "ttk.Frame"  # above the Queue list, as on the Download tab
    queue_result_buttons: dict[str, "ttk.Button"]  # "view", "folder": a finished job's result
    queue_select_hint: "ttk.Label"  # "Select a job in the list..." while nothing is selected
    # Download tab
    download_url_var: tk.StringVar
    # Download tab "Log-in cookies" picker (mirrors Advanced › Downloads).
    download_cookies_var: tk.StringVar
    download_cookies_combo: "ttk.Combobox"
    download_folder_var: tk.StringVar
    # "Install YouTube helper" (Deno for yt-dlp; core.js_runtime).
    js_runtime_button: "ttk.Button"
    format_status_label: "ttk.Label"
    _js_runtime_installing: bool = False
    # v1.0.3 — optional time-range slice on the Download tab. Both
    # vars are created by tabs.build_download_tab and are per-job
    # (DownloadService clears them after enqueue, no config save).
    download_start_time_var: tk.StringVar
    download_end_time_var: tk.StringVar
    # Transcribe-tab time-slice (created by tabs.build_transcribe_tab).
    transcribe_start_time_var: tk.StringVar
    transcribe_end_time_var: tk.StringVar
    # Phone access tab (created by tabs.build_server_tab).
    server_port_var: tk.StringVar
    server_share_lan_var: tk.BooleanVar
    server_token_var: tk.StringVar
    server_https_enabled_var: tk.BooleanVar
    server_speech_var: tk.BooleanVar
    server_keep_var: tk.BooleanVar
    server_speech_check: "ttk.Checkbutton"
    server_keep_check: "ttk.Checkbutton"
    server_speech_stop: "ttk.Button"
    refresh_server_speech: Callable[[], None]
    server_webhook_url_var: tk.StringVar
    server_webhook_secret_var: tk.StringVar
    server_status_var: tk.StringVar
    server_url_var: tk.StringVar
    server_toggle_btn: "ttk.Button"
    server_open_btn: "ttk.Button"
    server_setting_widgets: "tuple[ttk.Widget, ...]"
    # Phone QR code under the address (shown while shared on the network).
    server_qr_frame: "ttk.Frame"
    server_qr_label: "ttk.Label"
    server_qr_note_var: tk.StringVar
    server_url_label: "ttk.Label"
    # Download-tab position sliders (created by tabs.build_download_tab).
    download_start_scale: "ttk.Scale"
    download_end_scale: "ttk.Scale"
    download_duration_var: tk.StringVar
    download_mode_var: tk.StringVar
    download_mode_combo: "ttk.Combobox"
    audio_format_var: tk.StringVar
    audio_format_combo: "ttk.Combobox"
    video_format_var: tk.StringVar
    video_format_combo: "ttk.Combobox"
    output_format_var: tk.StringVar
    output_format_combo: "ttk.Combobox"
    download_rate_limit_var: tk.StringVar
    download_subtitles_var: tk.BooleanVar
    subtitle_lang_var: tk.StringVar
    subtitle_lang_combo: "ttk.Combobox"
    subtitle_status_var: tk.StringVar
    auto_transcribe_var: tk.BooleanVar
    # A link handed over by the Transcribe button: FormatService starts its download once
    # the link's formats are listed ("" = none waiting).
    pending_link_start: str = ""
    make_subbed_video_var: tk.BooleanVar
    # "Use the subtitles" shortcut (built in tabs.build_download_tab;
    # shown/hidden by update_caption_shortcut_state based on what the most
    # recent format lookup found — see app.services.format_service).
    caption_shortcut_status_var: tk.StringVar
    caption_shortcut_button: "ttk.Button"
    # "Subtitles available: ..." line under the link field (update_caption_bar).
    caption_bar_var: tk.StringVar
    caption_bar_label: "ttk.Label"
    smtv_download_all_parts_var: tk.BooleanVar
    # Diarization toggle (Transcribe tab)
    diarization_check: "ttk.Checkbutton"
    diarization_var: tk.BooleanVar
    diarization_speakers_label: "ttk.Label"
    transcribe_time_range_label: "ttk.Label"  # the Speakers count packs back in front of it
    diarization_speakers_var: tk.StringVar
    diarization_speakers_combo: "ttk.Combobox"
    diarization_help_icon: "ttk.Label"
    # Quick-options row on the Transcribe tab
    transcribe_lang_var: tk.StringVar
    sync_transcribe_languages: Callable[[], None]
    # The line beside the Transcribe button: the chosen file's name and size, a link, or why not.
    transcribe_ready_var: tk.StringVar
    transcribe_drop_zone: "ttk.Frame"  # all of it opens Browse
    transcribe_browse_btn: "ttk.Button"
    # The tab's own job while it waits or runs: how far, how long still, Cancel.
    transcribe_job_panel: "ttk.Frame"
    transcribe_job_var: tk.StringVar
    transcribe_job_bar: "ttk.Progressbar"
    transcribe_slow_label: "ttk.Label"  # why the job takes so long, while the graphics card cannot be used
    transcribe_cancel_btn: "ttk.Button"
    transcribe_resume_btn: "ttk.Button"
    # While a job the tab started runs: the button beside that line, and the redraw App.refresh calls.
    transcribe_show_in_queue_btn: "ttk.Button"
    sync_transcribe_ready: "Callable[[], None]"
    mixed_lang_var: tk.BooleanVar
    transcribe_lang2_var: tk.StringVar
    transcribe_lang2_frame: "ttk.Frame"
    # Engine picker row on the Transcribe tab (built in tabs.py).
    transcribe_engine_var: tk.StringVar
    transcribe_engine_combo: "ttk.Combobox"
    engine_status_var: tk.StringVar
    engine_status_label: "ttk.Label"
    # Deep (import-based) EngineStatus results cached by value so the picker
    # markers can reflect them without re-probing every engine on the UI
    # thread; cleared whenever the Advanced dialog closes (credentials /
    # installs may have changed while it was open).
    _engine_deep_statuses: "dict[str, Any]"
    # Model picker row on the Transcribe tab (built in tabs.py).
    transcribe_model_var: tk.StringVar
    transcribe_model_advisor_btn: "ttk.Button"
    transcribe_model_combo: "ttk.Combobox"
    _transcribe_model_label_to_slug: "dict[str, str]"
    model_status_var: tk.StringVar
    model_status_label: "ttk.Label"
    # Accuracy row (Fast / Balanced / Best, core/accuracy.py) and the "More options"
    # disclosure on the Transcribe tab, built in tabs.py. The engine + model pickers
    # above live in transcribe_expert_frame, which is never shown.
    transcribe_expert_frame: "ttk.Frame"
    transcribe_accuracy_var: tk.StringVar
    transcribe_accuracy_choice: "AccuracyChoice"
    transcribe_engine_note: "ttk.Label"  # in place of the choice while another engine is picked
    transcribe_engine_note_var: tk.StringVar
    transcribe_accuracy_pick: "ttk.Frame"
    transcribe_accuracy_note_var: tk.StringVar
    transcribe_accuracy_check_link: "ttk.Label"
    transcribe_more_options: "Disclosure"
    download_more_options: "Disclosure"
    server_more_options: "Disclosure"
    download_quality_row: "WrapRow"
    download_after_row: "WrapRow"
    _transcribe_accuracy_label_to_level: "dict[str, str]"
    _accuracy_ram_gb: float  # this computer's memory; 0 = unknown
    _accuracy_cores: int  # physical; 0 = unknown
    _accuracy_gpu: "bool | None"  # Large v3 fits the GPU; None = not looked for yet
    _accuracy_checking: bool  # a picked level waits for that answer
    _accuracy_choice: "str | None"  # the level picked or shown last; None = Custom
    # The level a person picked in this session (None = none, or a Custom model since):
    # only this one follows a language change.
    _accuracy_picked_level: "str | None"
    # The "a model trained for <language>" line (ADR 0015), built in tabs.py.
    language_model_anchor: "ttk.Frame"
    language_model_row: "ttk.Frame"
    language_model_hint_var: tk.StringVar
    language_model_button: "ttk.Button"
    language_model_alternative: tuple[ttk.Frame, tk.StringVar, ttk.Button] | None
    language_model_dismiss_buttons: "list[ttk.Button]"
    _finished_language: str  # the last finished file's language (set by note_finished_language)
    # R3: GPU/CPU device badge. The text var is set in update_model_state();
    # the two Labels (Transcribe-tab header + Queue-tab status line) are built
    # in tabs.py and registered here so apply_device_badge can recolour them.
    device_badge_var: tk.StringVar
    device_badge_labels: "list[ttk.Label]"
    device_badge_tip: str
    hotwords_var: tk.StringVar
    format_status_var: tk.StringVar
    # The real yt-dlp/SMTV failure reason from the most recent format
    # lookup, or "" when the lookup succeeded (or hasn't run yet). Lets
    # enqueue_from_form show the user WHY a URL has no formats instead of
    # a generic "wait for formats to load" that's misleading when the
    # lookup already failed and never will load. Set in format_service.
    format_lookup_error: str
    download_tree: "ttk.Treeview"
    download_row_map: dict[str, Any]
    # R2 per-download action bar (assigned in tabs.build_download_tab).
    download_action_buttons: dict[str, "ttk.Button"]
    download_action_bar: "ttk.Frame"  # above the downloads table
    # Set by format_service.lookup_formats / _apply_smtv_formats
    _smtv_episode: Any | None
    # Set by tabs.build_download_tab — toggles the series checkbox.
    # Signature: (visible: bool) -> None
    _smtv_series_toggle: Any
    # Console widget (built by app.widgets.console.build_console), behind the
    # status bar's "Show details"
    txt: "tk.Text"
    status_bar: "StatusBar"
    # Optional history DB; None when SQLite init fails
    history: "HistoryDB | None"
    # Last-result card on the Transcribe tab
    last_result_frame: "ttk.LabelFrame"
    last_result_body: "ttk.Frame"
    last_result_open_btn: "ttk.Button | None"  # "Open transcript"; None without anything to open
    # Transcribe-tab hints in the drop area (shown while the queue is empty)
    transcribe_empty_state: "ttk.Frame"
    transcribe_empty_headline_var: tk.StringVar
    transcribe_browse_row: "ttk.Frame"
    transcribe_sample_row: "ttk.Frame | None"  # the sample button under Browse; None without a sample
    transcribe_has_sample: bool
    # True once drag-and-drop is wired (tkinterdnd2 present and registered)
    _dnd_ready: bool
    # Queue tab: the sentence and button shown without a job, and everything else
    queue_empty_state: "ttk.Frame"
    queue_filled: "ttk.Frame"
    queue_clear_btn: "ttk.Button"  # "Remove ended jobs", while there is one
    queue_repair_row: "ttk.Frame"  # the repair buttons under a failed job's reason
    queue_detail_var: tk.StringVar  # how fast the selected job runs or ran
    queue_estimate_var: tk.StringVar
    queue_estimate_label: ttk.Label
    queue_next_btn: ttk.Button
    continue_model_btn: ttk.Button
    queue_detail_label: "ttk.Label"
    queue_status_line: "ttk.Frame"  # the last words and the processor, while a job runs
    queue_failure_var: tk.StringVar
    queue_failure_label: "ttk.Label"
    queue_repair_button: "ttk.Button"
    queue_smaller_model_button: "ttk.Button"
    # Whether to chime the system bell when a job finishes (View menu)
    chime_on_complete_var: tk.BooleanVar
    # Recent-files submenu rebuilt every time it opens
    _recent_menu: tk.Menu
    # System tray + watched-folder controllers (created lazily)
    tray: "TrayController | None"
    _folder_watcher: "FolderWatcher | None"
    # When True, on_exit treats Tk close as a true exit even when
    # minimise_to_tray is on (set by TrayController._exit_app).
    _exit_from_tray: bool

    def __init__(self) -> None:
        if sys.platform == "linux":
            # The X11 window class. A desktop finds the program's icon and pinned launcher by it
            # (StartupWMClass in the .desktop files); every other Tk program is plain "Tk".
            # Tk keeps only the first letter of a class in upper case.
            super().__init__(className="Whispertranscribersuite")
            _input_method_only_for_text(self)
        else:
            super().__init__()
        if sys.platform == "darwin":
            # A blinking insert cursor costs 35-50% CPU in Tk/aqua while a text
            # box has the focus (measured on macOS 13); a steady caret does not.
            self.option_add("*Text.insertOffTime", 0)
        # Window-title base carries the version so the user can always see
        # which build is running (title bar / taskbar / Alt-Tab).
        self._base_title = f"Whisper Transcriber Suite v{_APP_VERSION}"
        # Cached deep EngineStatus results, keyed by backend value. The
        # pickers overlay these onto their cheap statuses so an engine's
        # "unavailable" marker appears as soon as it has really been probed.
        self._engine_deep_statuses = {}
        self.title(self._base_title)
        # Make any on-demand-installed optional packages importable so
        # feature-availability checks (e.g. stable-ts alignment) see them.
        if not distribution.is_store_build():
            try:
                from core.optional_deps import activate as _activate_extras
                from core.optional_deps import start_leftover_sweep as _sweep_extras
                _activate_extras()
                # Undo what an install cut short by a crash or an exit left behind.
                _sweep_extras()
            except Exception:  # noqa: BLE001
                pass
        self._install_icon()
        # High-DPI scaling: pick up the system DPI so fonts and
        # paddings don't shrink to dollhouse size on 150 % displays.
        self._apply_hidpi_scaling()
        # Restore the user's saved window geometry if any; falls back
        # to a sensible default. _save_window_geometry persists it on
        # the WM_DELETE_WINDOW exit path.
        startup_config = load_config()
        self._apply_saved_geometry(startup_config.get("window_geometry") or "")
        # Nothing previously stopped the user (or a stale saved
        # window_geometry from an older, less-crowded layout) from
        # shrinking the window below the size every tab's layout is
        # actually laid out for — pack(side="left") rows don't wrap,
        # they silently clip. 960x640 is the app's own chosen default,
        # not an arbitrary number; this only stops shrinking below it,
        # growing is unaffected.
        self.minsize(*scaled_size(self, 960, 640, menu=_MENU_BAR))
        self.protocol("WM_DELETE_WINDOW", self.on_exit)

        # Per-instance queues (no more module-globals — AUDIT B3 fix).
        self.queue: list[TranscriptionTask] = []
        self.download_queue: list[VideoDownloadTask] = []
        self.download_current: VideoDownloadTask | None = None

        self.status_var = tk.StringVar(value="")
        # R3: device badge state created up-front so a worker "ready" event
        # firing before the tabs are built can't AttributeError. The Labels
        # register themselves in tabs.py; apply_device_badge recolours them.
        self.device_badge_var = tk.StringVar(value="")
        self.device_badge_labels: list[ttk.Label] = []
        self.device_badge_tip = ""
        self.model_ready = False
        self.model_loading = False
        self._model_setup_scheduled = False
        self.model_setup_running = False
        self.workers: list[dict[str, Any]] = []
        # Audit A13: bound the inter-thread event queues. 2000 is
        # well above normal traffic (~1-5 events/s per worker) but
        # caps memory in catastrophic cases (Tk frozen, thousands
        # of files dropped into the watcher at once). Producers
        # block on Full rather than OOM the process — easier to
        # diagnose.
        self.worker_events: Queue = Queue(maxsize=2000)
        self.worker_ready = False
        # Background threads (burn-subs worker, hardware-wizard benchmark,
        # tray clicks, …) can't call self.after() directly on Python 3.14
        # (RuntimeError; undefined on earlier 3.x). They push callables
        # here; _drain_main_calls() runs them on the Tk main thread.
        # Created before _build_tabs: tab builders start background probes
        # (e.g. the engine-status check) whose post_to_main used to land
        # before this queue existed -> AttributeError in that thread and
        # the result silently lost.
        self._main_thread_calls: Queue = Queue(maxsize=2000)
        self.app_config = startup_config
        # Work offline, held in memory from here on (before the crash
        # reporter and the launch ping, which both ask it).
        offline.set_offline(offline.flag_from(self.app_config))
        if offline.is_offline():
            self.title(_("{title} — Work offline", title=self._base_title))
        setup_logging(self.app_config.get("log_level", "INFO"))
        # Keep optional senders bound to this app's current in-memory choice.
        self._telemetry_config_provider = lambda: self.app_config
        configure_telemetry(self._telemetry_config_provider)
        self.bind("<Destroy>", lambda event: clear_telemetry(self._telemetry_config_provider)
                  if event.widget is self else None, add="+")
        self._ui_logger = get_ui_logger()
        logger.info("App startup; theme=%s", self.app_config.get("theme", "dark"))
        log_effective_stats_url(self.app_config)
        self.theme_var = tk.StringVar(value=self.app_config.get("theme", "light"))
        # macOS: pin each window's title bar to the theme mode BEFORE it is resolved ("System" must
        # be set back to auto first: Tk's isdark answer comes from the window's own appearance).
        mac_appearance.set_enabled(self.app_config.get("native_window_theme", True))
        mac_appearance.install(self, self.theme_var.get())
        start_theme = _resolve_theme(self.theme_var.get())
        theme_colours.keep_own_colours(self)
        sv_ttk.set_theme(start_theme)
        theme_colours.fix_accent_button(self)
        theme_colours.fix_selected_row(self, start_theme)
        theme_colours.fix_menu_ticks(self)
        script_fonts.apply_theme_fonts(self)
        theme_colours.apply(self, start_theme)
        win_chrome.set_enabled(self.app_config.get("native_window_theme", True))
        win_chrome.install(self, start_theme)
        win_taskbar.set_enabled(self.app_config.get("native_taskbar", True))
        self._system_theme_watch = system_appearance.SystemThemeWatcher(
            self, self._on_system_theme_change)
        self._sync_system_theme_watch(self.theme_var.get())
        remember_scale(self)
        # 0 = automatic: one job at a time on a CPU, two on a GPU (TranscriptionService.worker_limit).
        self.parallel_workers = max(0, int(self.app_config.get("parallel_workers", 0)))
        self.next_worker_id = 1
        self.format_events: Queue = Queue(maxsize=2000)
        self.download_events: Queue = Queue(maxsize=2000)
        self.audio_format_map: dict[str, dict[str, Any]] = {}
        self.video_format_map: dict[str, dict[str, Any]] = {}
        self.current_video_title = ""
        self.current_video_id = ""
        self.current_video_language = ""
        # code -> "manual" / "auto"; set by format_service after each
        # lookup, read by update_caption_shortcut_state.
        self.current_video_caption_langs: dict[str, str] = {}
        self.format_lookup_after: str | None = None

        # Services
        self.format_service = FormatService(self)
        self.download_service = DownloadService(self)
        self.transcription_service = TranscriptionService(self)
        self.integrations_service = IntegrationsService(self)
        # Optional in-process web / LAN server (built lazily on first
        # Start so importing core.server — and its model load — is paid
        # only when the user actually turns it on). None = never started.
        self._server_handle: Any = None
        # True while a start/stop worker thread is in flight, so the
        # toggle button can't be double-fired into a half-built state.
        self._server_busy = False

        # SQLite history (Phase 3a). Mark any pre-crash row as interrupted on launch.
        try:
            self.history = HistoryDB()
            _migrate_recent_dismissals(self.app_config, self.history)
            interrupted = self.history.mark_interrupted_on_launch()
            # Only the owning instance offers crash resume: the other's
            # "interrupted" rows may be on offer (or re-queued) there.
            self._history_owner = interrupted is not None
            if self._history_owner:
                try:
                    self._launch_download_ids = self.history.recovery_download_ids()
                except Exception:
                    logger.warning("Could not snapshot unfinished downloads")
            if interrupted is None:
                logger.info("Another app instance owns the history; running rows left alone")
            elif interrupted:
                logger.info("Marked %d running rows as interrupted on launch", interrupted)
        except Exception as e:  # noqa: BLE001
            logger.warning("history.db unavailable: %s", e)
            self.history = None

        # Update notice (core.updates + app.widgets.update_bar): the bar is
        # built on first use; the last check result feeds its buttons.
        self._update_bar: Any = None
        self._latest_update: Any = None
        self._whats_new_window: Any = None
        self._update_bar_shown_this_launch = False
        # The timer of a bar held back while a job runs (_retry_update_bar).
        self._update_bar_retry_id: Any = None
        # "The video downloader may be out of date" bar (core.yt_dlp_update):
        # offered after a download or format lookup fails the way an
        # outdated yt-dlp fails; "Not now" keeps it away for this launch.
        self._yt_dlp_bar: Any = None
        self._yt_dlp_bar_dismissed = False
        self._yt_dlp_updating = False
        # True while the bar shows only the offer (not an update's progress or
        # result): a later successful lookup or download takes it down again.
        self._yt_dlp_offer_open = False
        # The gentle star invitation (core.star_invite): local counters in
        # app_config, the bar is built on first use.
        self._star_bar: Any = None
        if not distribution.is_store_build():
            self._star_stamp_first_run()
        # One-time first-file guidance after Quick start (app.widgets.update_bar.FirstFileBar).
        self._first_file_bar: FirstFileBar | None = None
        self._awaiting_first_result = False
        self._first_file_history_before: int | None = None
        self._first_file_result_task: TranscriptionTask | None = None
        # The quiet offer to send technical details of an unexplained failure (consent first).
        from app.services.diagnostic_offer import DiagnosticOffer
        self.diagnostic_offer = DiagnosticOffer(self)

        self._build_menu()
        # macOS: the app menu, Finder "Open With" and the Dock icon call back
        # into the app. Registered before the first event-loop turn so a file
        # that launched the app waits in a queue instead of being lost.
        self._start_ran = False
        self._hub_setup_open = False
        mac_native.install(self)
        self._refresh_update_signs()
        # Right-to-left interface: every dialog is mirrored once when it first shows; the
        # tabs are mirrored one by one at the end of _build_tabs (the root is never).
        rtl_layout.install_window_hook(self)
        self._build_tabs()
        # Packed first at the bottom, so a short window takes the room from the tab.
        self.status_bar = build_status_bar(
            self, details_open=bool(self.app_config.get("log_details_open", False)),
            on_details=self._save_log_details_pref,
        )
        self.status_bar.pack(side="bottom", fill="x", before=self.nb)
        self.txt = build_console(self.status_bar.body, theme=_resolve_theme(self.theme_var.get()))
        self._refresh_offline_status()

        # Wire global keyboard shortcuts now that the widgets exist:
        #   Ctrl+O          → Browse for a file to transcribe
        #   Ctrl+Enter      → Start transcribing whatever is in the
        #                     file picker
        #   Esc             → Cancel the currently-running task
        #   Ctrl+Q          → Quit (same as File → Exit)
        # Ctrl on Windows/Linux, Command on macOS (app/shortcuts.py).
        # On macOS too: for a key Tk only flashes the menu title and leaves the work to a binding.
        shortcuts.bind_shortcut(self, "o", self.browse)
        shortcuts.bind_shortcut(self, "Return", self.add)
        self.bind("<Escape>", lambda _e: self._cancel_running())
        if not shortcuts.is_mac():
            # Ctrl+Q always exits — same convention as File→Exit. On macOS
            # Command-Q arrives through the native app-menu Quit instead
            # (tk::mac::Quit, registered by _install_quit_handler once the
            # attributes on_exit reads exist, see below).
            shortcuts.bind_shortcut(self, "q", self._force_exit)

        # Opt-in drag-and-drop on the main window. tkinterdnd2 is in
        # requirements.txt but the desktop app stays usable even if
        # the import fails — we just log and skip.
        self._pending_pick = object()
        self.fv.trace_add("write", lambda *_: setattr(self, "_pending_pick", object()))
        self._install_drag_drop()

        # System tray + watched folder. Both are best-effort: missing
        # dependencies (pystray / Pillow / watchdog) silently disable
        # the feature rather than blocking app startup.
        self.tray = None
        self._folder_watcher = None
        self._exit_from_tray = False
        # Flag flipped to True at the top of on_exit so watcher
        # callbacks / stability-check ticks short-circuit before
        # touching destroyed widgets. Keep watched_after_ids so
        # each path only schedules ONE stability-check ladder.
        self._closing = False
        self._exit_waiting = False  # True while on_exit waits for viewer exports (loop() starts nothing)
        # Cmd+Q / app-menu Quit / Dock Quit (macOS) reach on_exit, which reads
        # tray, _exit_from_tray and _closing: install only once they exist.
        self._install_quit_handler()
        # Last error text per loop() step, so a step that keeps failing is
        # logged once instead of twice a second (see _log_loop_error).
        self._loop_errors: dict[str, str] = {}
        # Last Tk callback error shown in the console (report_callback_exception).
        self._last_callback_error = ""
        # True while the quick start window is open (see _on_start).
        self._quick_start_open = False
        # True while the "Whisper model required" question is on screen.
        self._model_question_open = False
        self._watched_after_ids: dict[str, str] = {}
        # Watched files waiting for the model to load before they are queued,
        # so a second event for the same file meanwhile does not queue it twice.
        self._watched_pending: set[str] = set()
        self._watched_downloads: dict[str, tuple[str, tuple[int, int, int], float]] = {}
        # Thread-safe queue drained on the Tk main thread by
        # _drain_watched_paths. watchdog fires callbacks from a
        # background thread; on Python 3.14 calling self.after()
        # from a non-main thread raises RuntimeError. Routing
        # through this queue lets us bounce safely.
        #
        # Sibling queue: _main_thread_calls (below) — same idea, but
        # for arbitrary callables coming from ANY background thread
        # (burn-subs worker, hardware-wizard benchmark, tray clicks).
        # _watched_path_queue is filesystem-watcher → main thread;
        # _main_thread_calls is any-thread → main thread.
        self._watched_path_queue: Queue = Queue(maxsize=2000)
        # (_main_thread_calls itself is created near the top of __init__,
        # before _build_tabs -- see the comment there.)
        self._install_tray()
        self._install_clipboard_keys()
        shortcuts.select_all_with_ctrl_a(self)
        self._install_text_context_menu()
        self._restart_watched_folder()
        self.after(250, self._drain_watched_paths)
        self.after(50, self._drain_main_calls)

        # Auto-resume after crash: history.mark_interrupted() above
        # flipped rows from running → interrupted. If any of those
        # files still exist on disk, offer to re-enqueue them.
        self.after(650, self._restore_model_waits)
        self.after(700, self._maybe_offer_crash_resume)
        # The result of an earlier session, for "where is what I made yesterday?".
        self.after(200, self._look_for_last_result)

        # Bound the partials/ dir: sweep orphaned resume slices + aged-out
        # checkpoints so a killed/declined run doesn't accumulate forever.
        self.after(1500, self._sweep_partials_at_startup)
        # First run, Windows: offer the language the regional format and the keyboard point to.
        self.after(2500, lambda: language_suggestion.maybe_suggest(self))

        self.after(100, self._on_start)
        self.after(300, self.loop)
        mac_native.run_behind_native_windows(self, self.work_behind_native_window)
        if not distribution.is_store_build():
            self.after(1200, self._refresh_online_config)

            # GitHub update check (on by default). Fired ~4 s after launch
            # so it never competes with first-paint / model-setup work. The
            # check runs on a daemon thread; it is gated by
            # update_check_enabled AND a once-per-day throttle, and it stays
            # SILENT unless an update is actually available (no nagging when
            # up to date, offline, or on a private repo); a found update shows
            # the quiet bar, never a dialog. See _run_update_check /
            # core.updates.
            self.after(4000, self._maybe_quiet_update_check)
            # Re-read the versions of the bundled and the updated yt-dlp copy when
            # either changed since they were recorded (after an app update);
            # local only, and a no-op until the copy exists.
            self.after(6000, self._refresh_yt_dlp_versions)

        if not distribution.is_store_build() or self.app_config.get("telemetry_opt_in") is True:
            self._start_optional_telemetry()

    def _refresh_online_config(self) -> None:
        """Warm the cache without replacing choices already edited in this window."""
        if self._closing or not self.app_config.get("config_url") or offline.is_offline():
            return
        from core import config
        from core._threads import safe_thread
        try:
            safe_thread(config.load_config, name="settings-refresh")
        except (RuntimeError, OSError):
            logger.debug("Settings refresh could not start", exc_info=True)

    def _start_optional_telemetry(self) -> None:
        """Start configured optional senders after application initialization."""
        try:
            init_sentry()
        except Exception:  # noqa: BLE001 - optional services cannot abort startup
            logger.warning("Optional crash reporting could not start", exc_info=True)
        try:
            send_launch_ping_async()
        except Exception:  # noqa: BLE001 - one sender must not disable another
            logger.warning("Optional launch reporting could not start", exc_info=True)

    def _sweep_partials_at_startup(self) -> None:
        """Off-thread best-effort cleanup of the partials/ checkpoint dir."""
        import threading as _t

        def _work() -> None:
            try:
                from core import _checkpoint
                removed = _checkpoint.sweep_partials()
                if removed:
                    logger.info(
                        "Startup sweep removed %d stale partial file(s).", removed
                    )
            except Exception:  # noqa: BLE001
                logger.debug("partials sweep failed", exc_info=True)
            # What a crashed or killed run left of a subtitle burn (journal-driven).
            try:
                from core import burn_subs
                burn_subs.sweep_stale_burns()
            except Exception:  # noqa: BLE001
                logger.warning("burn leftovers sweep failed", exc_info=True)

        _t.Thread(target=_work, name="partials-sweep", daemon=True).start()

    # Bootstrap ---------------------------------------------------------------
    def _on_start(self) -> None:
        # First-run windows: quick start, then the Hub Folder picker.
        #
        # v1.0.3 — lazy model load.
        # We used to call ``transcription_service.start_standby()`` here
        # (and in the hub-setup callbacks) so the Whisper model was
        # already in RAM when the user clicked Transcribe. That cost
        # ~1.5 GB of idle memory + a CPU spike on EVERY launch, even
        # for sessions where the user never transcribed (e.g. opened
        # the app just to browse history or download a video).
        #
        # The worker now spawns on the first transcribe request via
        # ``TranscriptionService.ensure_worker_ready``, which shows a
        # short modal "Loading Whisper model…" dialog. Do NOT re-add
        # the standby calls here — the trade-off is intentional.
        #
        # A new install first gets the quick start window (language, Fast or
        # Best). Afterwards models go to the default folder; the hub-setup
        # dialog asks only when that folder cannot be used.
        # The first-run window is created below, in this one call; files
        # macOS handed over earlier (mac_native) may now wait for it.
        self._start_ran = True
        if should_show(self.app_config):
            try:
                self._quick_start_open = True
                from core.sample_clip import bundled_clip_path

                def _try_sample_soon() -> None:
                    # After the dialog is gone, so the model prompt is not under it.
                    self.after(200, self.try_sample_clip)

                QuickStartDialog(
                    self, self.app_config, on_done=self._on_quick_start_done,
                    on_try_sample=_try_sample_soon if bundled_clip_path() else None,
                    # After the dialog is gone, so the file window is not under it.
                    on_choose_file=lambda: self.after(200, self._first_file_pick),
                )
                return
            except Exception as e:  # noqa: BLE001
                self._quick_start_open = False
                logger.warning("Quick start window failed: %s", e)
        self._ensure_hub_folder()

    def _on_quick_start_done(self, choice: QuickStartResult) -> bool:
        """Save the quick start outcome, then sync the widgets that show it."""
        if isinstance(choice, QuickStartDismissed):
            self._quick_start_open = False
            self._settle_model_folder(remember=False)
            return True
        offer_first_file = (
            choice is not None
            and _inst_attr(self, "nb") is not None
            and should_show_first_file_guidance(
                self.app_config,
                has_finished_history=any(task.status == "finished" for task in self.queue),
                already_shown=_inst_attr(self, "_first_file_bar") is not None,
            )
        )
        try:
            candidate = copy.deepcopy(self.app_config)
            apply_choice(candidate, choice)
            if offer_first_file:
                candidate["first_file_guidance_done"] = True
            save_config(candidate)
        except Exception as e:  # noqa: BLE001
            logger.exception("Failed to save the quick start choices")
            self.log(settings_not_saved(e, f"Could not save the quick start choices: {e}"))
            if choice is not None:
                return False
        else:
            # Adopt the saved candidate in place. ``apply_choice`` only sets
            # keys on a copy of this same dict, so an update reaches the same
            # state; clearing first would blank the shared config for a moment,
            # and a reader on another thread (telemetry senders, finish hooks,
            # the local server) would see defaults instead of the user's
            # choices in that window.
            self.app_config.update(candidate)
            if isinstance(self.app_config, LoadedConfig) and isinstance(candidate, LoadedConfig):
                # save_config advanced the staged snapshot, not the live object's
                # merge baseline. Keep later unrelated saves from replaying it.
                self.app_config._config_baseline = candidate._config_baseline
        self._quick_start_open = False
        if choice is None:
            self._settle_model_folder(remember=True)
            return True
        var = getattr(self, "download_folder_var", None)
        if var is not None:
            var.set(self.app_config.get("download_folder", ""))
        # The language the user just named is this session's Transcribe language (the picker
        # still opens on Auto next launch); before, the window chose the model with it and the
        # tab kept showing Auto (found in a click-through test, 2026-10-21).
        from app.dialogs.quick_start import language_name_for
        lang_var = getattr(self, "transcribe_lang_var", None)
        name = language_name_for(choice.language)
        if (choice.language_model is None
                and self.app_config.get("whisper_model") == choice.model_slug):
            self._accuracy_choice = self._accuracy_picked_level = choice.mode
        if choice.gpu is not None:
            self._accuracy_gpu = choice.gpu
        if lang_var is not None and name:
            lang_var.set(name)
        self._refresh_model_selector()
        # The engine row was probed at start-up, before the model folder existed;
        # re-probe it (and drop the cached verdicts) so it agrees with the model row.
        self._refresh_engine_selector()
        # "Best" for Persian switched to the Persian model: the Transcribe tab's
        # language-model line must stop offering it (and offer the way back for other languages).
        self._refresh_language_model_hint()
        row = choice.language_model
        model = (f"{row.name} ({row.model}, engine {row.engine})" if row is not None
                 else self.app_config.get('whisper_model'))
        if not distribution.is_store_build():
            self.log(
                f"Quick start: model {model}, downloads go to "
                f"{self.app_config.get('download_folder')}. The model downloads on the first "
                "transcription."
            )
        if offer_first_file and not self._closing:
            from core._threads import safe_thread

            # A result saved while the off-thread read is pending belongs to
            # this onboarding session. History records whole seconds.
            self._first_file_history_before = int(time.time())
            self._awaiting_first_result = True
            try:
                safe_thread(self._check_first_file_history, name="first-file-history")
            except RuntimeError:
                self._awaiting_first_result = False
                logger.exception("Could not start the first-file history check")
        return True

    def _settle_model_folder(self, *, remember: bool) -> None:
        """After Skip or a closed quick start: use the default model folder without a second
        question. The picker opens only when the folder cannot be written or is too small
        for the model. ``remember`` saves the folder as Finish does."""
        from core import hub as _hub
        from core._threads import safe_thread

        config = self.app_config
        if distribution.is_store_build() or _hub.is_hub_configured(config):
            return
        folder = _hub.default_hub_folder()

        def _check() -> None:
            from app.dialogs.quick_start import default_folder_problem

            problem = default_folder_problem(dict(config), folder)
            self.post_to_main(lambda: _settle(problem))

        def _settle(problem: str) -> None:
            if getattr(self, "_closing", False):
                return
            if problem:
                self.log(for_details(problem))  # the folder question below follows it
                self._ensure_hub_folder()
                return
            if not remember:
                return
            self.app_config["hub_folder"] = _hub.normalise_hub_path(str(folder))
            try:
                save_config(self.app_config)
            except Exception:  # noqa: BLE001
                # Used for this session all the same; the next start settles it again.
                logger.exception("Could not save the default model folder")
            self._refresh_model_selector()
            self._refresh_engine_selector()

        try:
            safe_thread(_check, name="model-folder-space")
        except RuntimeError:
            logger.exception("Could not check the default model folder")

    def _ensure_hub_folder(self) -> None:
        """First-run Hub Folder picker, when no model folder is set yet."""
        # The hub-setup dialog still fires on first launch so the user
        # picks where models live; we just don't preload the model.
        from core import hub as _hub

        if distribution.is_store_build() or _hub.is_hub_configured(self.app_config):
            return

        try:
            from app.dialogs.hub_setup import ensure_hub_configured

            def _hub_picked(path: str) -> None:
                self._hub_setup_open = False
                self.log(for_details(f"Model hub folder set to: {path}"))
                try:
                    self.app_config = load_config()
                except Exception:  # noqa: BLE001
                    pass
                # The model rows were worked out before this folder was chosen.
                self._refresh_model_selector()
                self._refresh_engine_selector()

            # Open until on_done (Choose and Cancel both call it); the macOS
            # file queue waits for it (mac_native.ready_for_documents).
            self._hub_setup_open = True
            ensure_hub_configured(
                self, self.app_config,
                on_done=_hub_picked,
            )
        except Exception as e:  # noqa: BLE001
            self._hub_setup_open = False
            logger.warning("Hub setup dialog failed: %s", e)

    # Menu --------------------------------------------------------------------
    def _build_menu(self) -> None:
        # Tk's macOS (Aqua) port gives the app menu, the Window menu and the
        # Help menu their native form (app/mac_native.py); Windows and Linux
        # build the menu bar exactly as before.
        aqua = mac_native.is_aqua(self)
        m = tk.Menu(self)
        f = tk.Menu(m, tearoff=0)
        f.add_command(**shortcuts.menu_item(_("Browse..."), "o", gap=26), command=self.browse)
        # Recent files submenu — populated from history.db at menu-open
        # time so it always reflects the latest run. Skips when history
        # is None (SQLite init failed) and shows a single disabled
        # "(no recent files)" placeholder.
        self._recent_menu = tk.Menu(f, tearoff=0, postcommand=self._populate_recent_menu)
        f.add_cascade(label=_("Recent files"), menu=self._recent_menu)
        f.add_command(label=_("Open transcript viewer..."), command=self._open_transcript_viewer_picker)
        f.add_command(label=_("Search transcripts..."), command=self._open_search_dialog)
        f.add_command(label=_("Audio track or channels…"), command=lambda: self.browse(choose_track=True))
        f.add_separator()
        f.add_command(label=_("Convert transcript..."), command=self.convert_transcript)
        from app.dialogs.translate_subtitles import open_translation
        f.add_command(label=_("Translate subtitles…"), command=lambda: open_translation(self))
        # oTranscribe round-trip: a secondary workflow most users never touch, so
        # one line here with its own submenu.
        otr = tk.Menu(f, tearoff=0)
        otr.add_command(
            label=_("Import oTranscribe (.otr) → SRT..."),
            command=self.integrations_service.import_otr_to_srt,
        )
        if not distribution.is_store_build():
            otr.add_command(label=_("Open oTranscribe website..."),
                            command=self.integrations_service.open_otranscribe)
        f.add_cascade(label="oTranscribe", menu=otr)
        f.add_separator()
        f.add_command(label=_("Statistics..."), command=self.show_statistics)
        f.add_separator()
        if not aqua:  # the app menu has Settings there
            f.add_command(label=_("Advanced settings…"), command=lambda: self.open_advanced_dialog())
        # Work offline (core.offline): no network connection at all while
        # ticked. Same config key as the Advanced → App behaviour checkbox;
        # open_advanced_dialog re-syncs this item after the dialog closes.
        self.work_offline_var = tk.BooleanVar(value=offline.is_offline())
        f.add_checkbutton(
            label=translate(_WORK_OFFLINE_LABEL),
            variable=self.work_offline_var,
            command=self._toggle_work_offline,
        )
        if not shortcuts.is_mac():
            f.add_separator()
            # File→Exit bypasses the minimise-to-tray redirect. When the
            # user explicitly clicks Exit they mean exit; the redirect is
            # only for the window-close (X) button. macOS has no Exit item
            # here: the app menu already carries "Quit <App>".
            f.add_command(**shortcuts.menu_item(_("Exit"), "q", gap=34),
                          command=self._force_exit)
        if aqua:
            # Command-W closes the front secondary window (viewer, dialog) with
            # its own close handler; it never closes the main window.
            f.add_separator()
            f.add_command(
                **shortcuts.menu_item(_("Close Window"), "w"),
                command=lambda: mac_native.close_front_window(self),
            )

        v = tk.Menu(m, tearoff=0)
        # The label is display only; the radio button stores the English value.
        for label, value in ((pgettext("theme", "Light"), "light"),
                             (pgettext("theme", "Dark"), "dark"),
                             (pgettext("theme", "System"), "system")):
            v.add_radiobutton(label=label, value=value, variable=self.theme_var, command=self.apply_theme)
        v.add_separator()
        # Audible-cue toggle. Stored in app_config so the user's choice
        # survives a restart. Default ON — first-time users want to
        # know when a long job completes.
        self.chime_on_complete_var = tk.BooleanVar(
            value=bool(self.app_config.get("chime_on_complete", True))
        )
        v.add_checkbutton(
            label=desktop_alert.chime_menu_label(self),
            variable=self.chime_on_complete_var,
            command=self._save_chime_pref,
        )
        v.add_separator()
        # The same chooser as the globe button above the tabs.
        v.add_command(label=_("Interface language…"), command=self.open_ui_language_chooser)

        h = tk.Menu(m, tearoff=0, **mac_native.help_menu_kwargs(self))
        if not distribution.is_store_build():
            # Manual update check — always runs (ignores the once-per-day
            # throttle the quiet launch check obeys) and DOES report the
            # "you're up to date" / "couldn't reach the server" cases, unlike
            # the silent launch check. Never downloads/installs anything.
            # _refresh_update_signs adds a dot to this item (and, off macOS, to the
            # "Help" title) while a newer version is known (the passive sign).
            h.add_command(label=translate(_CHECK_FOR_UPDATES_LABEL),
                          command=self._check_for_updates_manual)
            self._help_menu = h
            self._check_updates_index = h.index("end")
            h.add_separator()
        h.add_command(label=_("Check privacy…"), command=lambda: self.open_network_log())
        # The usage-statistics switch, reachable without opening Advanced.
        # Same config key as the Advanced → App behaviour checkbox: the dialog
        # reads app_config when it opens, and open_advanced_dialog re-syncs
        # this item after the dialog closes, so the two never disagree.
        self.telemetry_opt_in_var = tk.BooleanVar(
            value=(self.app_config.get("telemetry_opt_in") is True if distribution.is_store_build()
                   else bool(self.app_config.get("telemetry_opt_in", True)))
        )
        h.add_checkbutton(
            label=_("Usage statistics"),
            variable=self.telemetry_opt_in_var,
            command=self._save_telemetry_pref,
        )
        if distribution.is_store_build():
            import webbrowser
            h.add_command(label=_("Privacy policy"), command=lambda: webbrowser.open(_PRIVACY_POLICY))
            # The report form uses the same consent switch as statistics.
            self._report_menu = h
        h.add_separator()
        h.add_command(label=folder_label(_("Open log folder"), _("Open Log Folder in Finder")),
                      command=self.open_log_folder)
        # Report a problem sits right above About. About is the last Help item
        # (the usual place), one click from Help. On macOS it lives in the app
        # menu instead ("About <App>", wired to tkAboutDialog by
        # mac_native.install), so Help does not repeat it.
        h.add_command(label=_("Report a problem…"),
                      command=lambda: self._open_problem_report(self))
        if distribution.is_store_build():
            self._report_menu_index = h.index("end")
            App._sync_report_menu(self)
        if not aqua:
            h.add_command(label=translate(_ABOUT_MENU_LABEL), command=self._show_about)
        m.add_cascade(label=pgettext("menu", "File"), menu=f)
        if aqua:
            mac_native.add_edit_menu(self, m)
        m.add_cascade(label=pgettext("menu", "View"), menu=v)
        if aqua:
            # The standard Window menu: Minimize, Zoom, Bring All to Front and
            # the list of open windows are added by macOS itself.
            m.add_cascade(
                label=pgettext("menu", "Window"),
                menu=tk.Menu(m, tearoff=0, **mac_native.window_menu_kwargs(self)),
            )
        # macOS adds its search field only to a Help menu titled exactly "Help" (see
        # _refresh_update_signs), so the Aqua title stays English.
        m.add_cascade(label=_HELP_MENU_LABEL if aqua else translate(_HELP_MENU_LABEL), menu=h)
        self._menubar = m
        self._help_cascade_index = m.index("end")
        self.config(menu=m)

    def _populate_recent_menu(self) -> None:
        """Re-populate the File > Recent files submenu from history.db.

        Called automatically by Tk every time the user opens the
        submenu (via the ``postcommand`` hook), so the list is always
        current. We list the last 10 file_paths from the history.db
        transcriptions table; an "Open file" click sets fv + selects
        the Transcribe tab without auto-enqueueing.
        """
        menu = self._recent_menu
        menu.delete(0, "end")
        history = getattr(self, "history", None)
        rows: list[dict[str, Any]] = []
        if history is not None:
            try:
                rows = history.list_transcriptions(limit=10) or []
            except Exception:  # noqa: BLE001
                rows = []
        # Paths the user cleared via "Clear list" are hidden until a new
        # transcription re-adds them. Stored in config.json (the storage
        # this app manages) because HistoryDB has no clear method.
        dismissed: set[str] = set(self.app_config.get("recent_files_dismissed") or [])
        through = self.app_config.get("recent_files_dismissed_through")
        if not rows:
            menu.add_command(label=_("(no recent files)"), state="disabled")
            return
        seen: set[str] = set()
        added = 0
        for row in rows:
            path = row.get("file_path") if isinstance(row, dict) else None
            if not path or path in seen:
                continue
            row_id = row.get("id")
            if path in dismissed and not (type(through) is int and type(row_id) is int and row_id > through):
                continue
            seen.add(path)
            label = f"{os.path.basename(path)}  —  {os.path.dirname(path)[:48]}"
            menu.add_command(
                label=label,
                command=lambda p=path: self._open_recent(p),
            )
            added += 1
            if added >= 10:
                break
        if added == 0:
            # Every history row is currently dismissed (the user clicked
            # "Clear list"); show the empty placeholder instead of a lone
            # "Clear list" that has nothing to clear.
            menu.add_command(label=_("(no recent files)"), state="disabled")
            return
        menu.add_separator()
        menu.add_command(label=_("Clear list"), command=self._clear_recent)

    def _burn_subs_for(self, task: TranscriptionTask, *, switchable: bool = False) -> None:
        """Burn the task's SRT into a new MP4.

        Uses the SRT the task really wrote (``task.output_paths``), so a
        re-run burns its own subtitles, not the previous run's. Runs ffmpeg
        in a daemon thread so the UI stays responsive on long videos. On
        completion, surfaces a log line + chimes + opens the output folder.
        Failure logs via messagebox.
        """
        from core import burn_subs

        recording = copy.copy(task)
        base, _unused = os.path.splitext(task.file_path)
        srt_path = task_srt_output(task)
        if srt_path is None:
            message = (
                _("This task has no SRT file on disk. Add SRT to the output "
                  "formats and run it again.\nLooked for:\n{path}", path=f"{base}.srt")
                if getattr(task, "output_paths", None) is None else
                _("This task has no SRT file on disk — add SRT to the output "
                  "formats and run it again.")
            )
            messagebox.showwarning(_("No SRT found"), message, parent=self)
            return
        title = _("Save video with switchable subtitles…") if switchable else _("Save burned-in video as...")
        if switchable and (not getattr(task, "output_paths", None) or not messagebox.askokcancel(
                _("Save video with switchable subtitles…"), _("Save a new MP4 copy. Subtitle styling will be removed."), parent=self)):
            return
        suggested = save_suggestion(os.path.basename(base), "-captions.mp4" if switchable else "-subbed.mp4")
        out_path = filedialog.asksaveasfilename(
            parent=self,
            title=title,
            initialdir=os.path.dirname(os.path.abspath(task.file_path)),
            initialfile=suggested,
            defaultextension=".mp4",
            filetypes=[(_("MP4 video"), "*.mp4"), (_("All files"), "*.*")],
        )
        if not out_path:
            return

        if switchable and (os.path.lexists(out_path) or not out_path.lower().endswith(".mp4")):
            messagebox.showwarning(title, _("Choose a new MP4 file name."), parent=self)
            return
        target = None if switchable else burn_subs.manual_target(out_path)
        from app.dialogs import transcript_viewer as viewer
        from core._threads import safe_thread

        cancel_copy = threading.Event()
        progress: tk.Toplevel | None = None

        def prepare() -> None:
            try:
                raw = Path(srt_path).read_bytes()
                save = viewer._SUBTITLE_SAVES.get(os.path.abspath(srt_path))
                state = viewer._subtitle_state(srt_path, raw)
                # Checking the linked transcript can outlast a subtitle replacement.
                if state == "current" and Path(srt_path).read_bytes() != raw:
                    self.post_to_main(lambda: self._burn_subs_failed(_("The selected file changed. Choose it again.")))
                    return
            except OSError as exc:
                self.post_to_main(lambda msg=str(exc): self._burn_subs_failed(msg))
                return

            def approve() -> None:
                if save is not viewer._SUBTITLE_SAVES.get(os.path.abspath(srt_path)):
                    self._burn_subs_failed(_("The selected file changed. Choose it again."))
                    return
                if not viewer.can_burn_subtitle(self, srt_path, raw, state=state):
                    return
                self.log(for_person(about_file(out_path, pgettext("task status", "adding subtitles")),
                                    detail=f"Burning subtitles into {os.path.basename(out_path)}..."))
                nonlocal progress
                if switchable:
                    progress = tk.Toplevel(self)
                    progress.title(title)
                    progress.transient(self)
                    ttk.Label(progress, text=os.path.basename(out_path)).pack(padx=16, pady=8)
                    cancel_button = ttk.Button(progress, text=_("Cancel"), command=cancel_copy.set)
                    cancel_button.pack(pady=8)
                    progress.protocol("WM_DELETE_WINDOW", cancel_copy.set)
                    progress.bind("<Escape>", lambda e: cancel_copy.set())
                    progress.bind("<Destroy>", lambda e: cancel_copy.set())
                    viewer.focus_cancel(progress, cancel_button)
                    safe_thread(lambda: worker(raw, state == "stale"), name="copy-subtitles", daemon=False)
                    return
                safe_thread(lambda: worker(raw, state == "stale"), name="burn-subs")

            self.post_to_main(approve)

        audio_track = getattr(task, "audio_track", None)

        def verify_video() -> None:
            share_page.verify_source(recording, recording.file_path)

        def worker(approved_srt: bytes, prompted: bool) -> None:
            try:
                if prompted and Path(srt_path).read_bytes() != approved_srt:
                    self.post_to_main(lambda: self._burn_subs_failed(_("The selected file changed. Choose it again.")))
                    return
                verify_video()
                if switchable:
                    from core import soft_subs
                    final = soft_subs.save(Path(recording.file_path), Path(srt_path), Path(out_path),
                                           approved_srt, verify=verify_video, cancel=cancel_copy)
                    def saved() -> None:
                        messagebox.showinfo(title, final, parent=self)
                    self.post_to_main(saved)
                    return
                final_out = burn_subs.burn(
                    recording.file_path, srt_path, out_path, audio_track=audio_track, manual_target=target,
                    verify_video=verify_video, approved_srt=approved_srt,
                ) or out_path
                # Tk methods touched from a thread → route via the
                # main-thread queue (self.after(0, ...) from a worker
                # raises RuntimeError on Python 3.14).
                self.post_to_main(lambda p=final_out: self._burn_subs_done(p))
            except burn_subs.BurnCancelled:
                # The app is closing (burn_subs.abandon_active_burns).
                logger.info("Subtitle burn stopped: %s", out_path)
            except Exception as e:  # noqa: BLE001
                # Audit B3: log the stack trace before the lossy
                # UI string-conversion so postmortem diagnosis is
                # possible from logs alone.
                logger.exception(
                    "burn_subs.burn failed: file=%s out=%s",
                    task.file_path, out_path,
                )
                if switchable:
                    if cancel_copy.is_set():
                        return
                    def failed() -> None:
                        messagebox.showerror(
                            title, _("Could not save this copy. You can burn subtitles instead."), parent=self)
                    self.post_to_main(failed)
                    return
                msg = (_("Cannot open the selected audio track in {name}.", name=os.path.basename(task.file_path))
                       if isinstance(e, burn_subs.AudioTrackError) else str(e))
                self.post_to_main(lambda: self._burn_subs_failed(msg))

            finally:
                if progress is not None:
                    self.post_to_main(progress.destroy)

        safe_thread(prepare, name="read-burn-subtitles")

    def _burn_subs_done(self, out_path: str) -> None:
        from core.burn_subs import EstimatedSubtitles

        self.log(for_person(_("Saved {name}", name=os.path.basename(out_path)),
                            detail=f"✓ Burned subtitles → {out_path}"))
        if isinstance(out_path, EstimatedSubtitles):
            self.log(for_person(_("Some subtitle split times are estimates.")))
        if getattr(out_path, "missing_glyphs", False):
            self.log(for_person(font_warning(), problem=True))
        if getattr(self, "chime_on_complete_var", None) is not None:
            try:
                if self.chime_on_complete_var.get():
                    self.bell()
            except Exception:  # noqa: BLE001
                pass
        desktop_alert.burn_done(self, out_path)
        self._open_folder(os.path.dirname(out_path) or ".", select=out_path)

    def _burn_subs_failed(self, msg: str) -> None:
        self.log(for_details(f"Burn-subs failed: {msg}"))
        messagebox.showerror(_("Burn subtitles failed"), msg, parent=self)

    def _open_transcript_viewer_picker(self) -> None:
        """Open the transcript viewer with a file picker."""
        _open_transcript_viewer(self, None)

    def _open_search_dialog(self) -> None:
        """Open the full-text search dialog over every saved transcript."""
        from app.dialogs.search_dialog import open_search_dialog
        open_search_dialog(self)

    def open_transcript_viewer_for(
        self, file_path: str, json_path: str | None = None,
        language: str | None = None, *, playback_path: str | None = None,
        allow_guess: bool = True, output_paths: list[str] | None = None,
    ) -> None:
        """Open the viewer for the transcript JSON belonging to a task.

        Used by the Last Result card's and queue menu's "Open transcript"
        button so the user is one click away from the just-finished output.

        Prefer the ACTUAL .json the worker reported writing (``json_path``,
        usually pulled from ``task.output_paths``): the basename can differ
        from the source media when the output was templated or relocated, so
        recomputing ``splitext(file_path)[0] + '.json'`` would miss it and
        pop a confusing file picker even though a real transcript exists.
        Guess the beside-input name only for legacy jobs without an output
        list. Otherwise offer the picker if the JSON is unavailable. ``language`` (the
        transcript's output language) reaches the viewer for its
        per-script fonts; a file picked by hand gets none.
        """
        App._end_first_file_result(self)
        # The task's own source is the viewer's media: pairing by the JSON's
        # name misses re-runs ("name (1).json") and relocated outputs.
        if json_path and os.path.isfile(json_path):
            _open_transcript_viewer(
                self, json_path, language=language, media_path=file_path, playback_path=playback_path,
                output_paths=output_paths,
            )
            return
        base, _unused = os.path.splitext(file_path)
        guessed = base + ".json"
        if allow_guess and json_path is None and os.path.isfile(guessed):
            _open_transcript_viewer(
                self, guessed, language=language, media_path=file_path, playback_path=playback_path,
            )
        else:
            if json_path:
                message = (
                    _("The transcript file is no longer where it was saved. It may have been moved or deleted.")
                    + "\n" + json_path + "\n\n" + _("Browse") + "?"
                )
            else:
                message = _(
                    "No transcript .json was saved for {name}: "
                    "the viewer opens .json files only. Turn on \"Whisper JSON\" in the "
                    "output formats to get one next time. "
                    "Choose a .json file yourself?", name=os.path.basename(file_path),
                )
            if messagebox.askyesno(_("Open transcript"), message, parent=self):
                _open_transcript_viewer(self, None)

    def _save_shareable_page_for(
        self, file_path: str, json_path: str, language: str | None = None,
        *, task: Any = None,
    ) -> None:
        """Last Result card: save the task's transcript JSON as a shareable web page,
        linking the task's own source media."""
        try:
            segments = share_page.load_transcript(json_path)
        except (OSError, ValueError) as e:
            messagebox.showerror(
                translate(share_page.BUTTON_TEXT),
                _("Could not read {path}:\n{error}", path=json_path, error=e),
                parent=self,
            )
            return
        media: str | None = file_path
        if any(s.get("audio_repaired") is True for s in segments):
            media = task_repair_path(task)
            if not media and any(s.get("audio_track") is not None for s in segments):
                media = file_path
        options: dict[str, Any] = {}
        if media == file_path and getattr(task, "source_identity", None):
            options["recording"] = copy.copy(task)
        elif media and media != file_path and getattr(task, "repair_identity", None):
            recording = options["recording"] = TranscriptionTask(media)
            recording.source_identity = task.repair_identity
            recording.source_digest = getattr(task, "repair_digest", "")
            recording.source_sample = getattr(task, "repair_sample", "")
        share_page.save_shareable_page(
            self,
            segments=segments,
            media_path=media,
            json_path=json_path,
            chapters=share_page.load_chapters(json_path),
            language=language,
            **({"original_media": file_path} if media != file_path else {}),
            **options,
        )

    @staticmethod
    def _task_json_output(task: Any) -> str | None:
        """Return the transcript .json path the task actually wrote, if known.

        Reads ``task.output_paths`` (the exact files the worker reported),
        the source of truth for the viewer, robust to templated/relocated
        output names. The auto-chapters ``.chapters.json`` sidecar is not a
        transcript and is never returned (None when json was not an output).
        """
        return task_transcript_json(task)


    def _open_recent(self, path: str) -> None:
        """Open the newest saved transcript of the recording ``path``; without one, put the
        recording back in the box to be transcribed."""
        history = getattr(self, "history", None)
        try:
            runs = history.finished_runs_for(path) if history is not None else []
        except Exception:  # noqa: BLE001 - the recording can still be offered below
            logger.warning("Could not look up the transcripts of a recent file", exc_info=True)
            runs = []
        for run in runs:
            json_path = pick_transcript_json(run["output_paths"], path, must_exist=True)
            if json_path is not None:
                # A shared output folder: another recording of the same name may have written this file since.
                owner = history.media_for_transcript(json_path) if history is not None else None
                if owner and _path_key(owner) != _path_key(path):
                    continue
                language = "en" if run["task"] == "translate" else run["language"] or None
                self.open_transcript_viewer_for(
                    path, json_path, language, allow_guess=False, output_paths=run["output_paths"])
                return
        if not os.path.isfile(path):
            messagebox.showwarning(
                _("File missing"),
                _("That file is no longer at:\n{path}", path=path),
                parent=self,
            )
            return
        self.nb.select(self.t1)  # first: the box scrolls best once its tab is shown
        _show_file_in_box(self, path)

    def _clear_recent(self) -> None:
        """Clear the File > Recent files list.

        HistoryDB has no clear method (and core/history.py is owned
        elsewhere), so instead of deleting history rows we hide the
        currently-listed paths via a dismissed-set persisted in config.json
        — the storage this app already manages. _populate_recent_menu
        filters these out, so the submenu shows "(no recent files)" until
        new transcriptions arrive. This is a true clear of the *list* the
        user sees, without touching the underlying history DB.
        """
        history = getattr(self, "history", None)
        # Row IDs increase even when the same file is submitted twice in a second.
        paths: list[str] = []
        if history is not None:
            try:
                rows = history.list_transcriptions(limit=10) or []
                if rows and isinstance(rows[0], dict) and type(rows[0].get("id")) is int:
                    latest = history.list_transcriptions(limit=1, by_id=True)[0]
                    self.app_config["recent_files_dismissed_through"] = latest["id"]
                    self.app_config["recent_files_dismissed_started"] = latest.get("started_at")
            except Exception:  # noqa: BLE001
                rows = []
            for row in rows:
                p = row.get("file_path") if isinstance(row, dict) else None
                if isinstance(p, str) and p:
                    paths.append(p)
        dismissed = set(self.app_config.get("recent_files_dismissed") or [])
        dismissed.update(paths)
        self.app_config["recent_files_dismissed"] = sorted(dismissed)
        try:
            save_config(self.app_config)
        except Exception as e:  # noqa: BLE001
            logger.exception("Failed to persist cleared recent-files list")
            self.log(settings_not_saved(e, f"Could not save cleared recent list: {e}"))

    def _save_download_rate_limit(self) -> None:
        """Apply the Download tab speed preference only after strict validation."""
        try:
            rate = parse_download_rate_limit(self.download_rate_limit_var.get())
        except ValueError as error:
            messagebox.showwarning(_("Invalid download speed"), str(error), parent=self)
            return
        self.app_config["download_rate_limit_kib"] = rate
        self._save_download_prefs()

    def _save_download_prefs(self) -> None:
        """Write the Download tab's remembered state (the "More options" disclosure) to disk."""
        try:
            save_config(self.app_config)
        except Exception as e:
            logger.exception("Failed to save the Download tab preferences")
            self.log(settings_not_saved(e))

    def _save_chime_pref(self) -> None:
        self.app_config["chime_on_complete"] = bool(self.chime_on_complete_var.get())
        try:
            save_config(self.app_config)
        except Exception as e:
            logger.exception("Failed to save chime preference")
            self.log(settings_not_saved(e))

    def _save_telemetry_pref(self) -> None:
        """Help → Usage statistics: store the choice like the Advanced checkbox does."""
        on = bool(self.telemetry_opt_in_var.get())
        try:
            if on:
                candidate = copy.deepcopy(self.app_config)
                candidate["telemetry_opt_in"] = True
                save_config(candidate)
                self.app_config["telemetry_opt_in"] = candidate["telemetry_opt_in"]
                if isinstance(self.app_config, LoadedConfig) and isinstance(candidate, LoadedConfig):
                    if candidate.get("work_offline") is True:
                        self.app_config["work_offline"] = True
                    if candidate.get("update_check_enabled") is False:
                        self.app_config["update_check_enabled"] = False
                    self.app_config._config_baseline = candidate._config_baseline
            else:
                self.app_config["telemetry_opt_in"] = False
                forget_install_id(self.app_config)
                save_config(self.app_config)
        except Exception as e:
            logger.exception("Failed to save the usage-statistics choice")
            self.telemetry_opt_in_var.set(bool(self.app_config.get("telemetry_opt_in", distribution.telemetry_default())))
            self.log(settings_not_saved(e))
        else:
            self.log("Usage statistics: on." if on else "Usage statistics: off (nothing is sent).")
        App._sync_report_menu(self)
        self._refresh_network_log_window()

    def _sync_report_menu(self) -> None:
        menu = _inst_attr(self, "_report_menu")
        if menu is not None:
            state = "normal" if self.app_config.get("telemetry_opt_in") is True else "disabled"
            menu.entryconfigure(self._report_menu_index, state=state)

    def _sync_telemetry_menu(self) -> None:
        """Make the Help menu item show the current config (after the Advanced dialog)."""
        var = getattr(self, "telemetry_opt_in_var", None)
        if var is not None:
            var.set(bool(self.app_config.get("telemetry_opt_in", distribution.telemetry_default())))
        App._sync_report_menu(self)

    def _toggle_work_offline(self) -> None:
        """File → Work offline: apply and store the ticked state."""
        self._set_work_offline(bool(self.work_offline_var.get()))

    def _set_work_offline(self, on: bool) -> None:
        """Turn Work offline on or off for this process and store the choice.

        The in-memory switch changes first, so nothing in this process goes
        online after the click even if the save fails; worker processes read
        the saved file, so a failed save is reported.
        """
        self.app_config[offline.CONFIG_KEY] = on
        if on and not offline.is_offline():
            offline.reset_activity()
        offline.set_offline(on)
        var = getattr(self, "work_offline_var", None)
        if var is not None:
            var.set(on)
        try:
            save_config(self.app_config)
        except Exception as e:  # noqa: BLE001
            logger.exception("Failed to save the Work offline choice")
            text = _(
                "Could not save the Work offline choice ({error}); a transcription "
                "that starts a new worker follows the old setting.", error=e,
            )
            self.log(for_person(text, problem=True))
            notify(self, text, "warning")
        if on:
            self.log(
                "Work offline: on. From now on the app starts no network "
                "connection; a download or install already running finishes first."
            )
            if _inst_attr(self, "_update_bar") is not None:
                self._hide_update_bar()
            self._hide_star_bar()
        else:
            self.log("Work offline: off.")
            self._retry_refused_link_lookup()
        self._refresh_window_title()
        self._refresh_offline_status()

    def _retry_refused_link_lookup(self) -> None:
        """Look the pasted link up again when only Work offline had stopped it."""
        error = getattr(self, "format_lookup_error", "")
        url_var = getattr(self, "download_url_var", None)
        service = getattr(self, "format_service", None)
        if (
            isinstance(error, RefusalText)
            and url_var is not None and url_var.get().strip()
            and service is not None
        ):
            service.lookup_formats()

    def _sync_offline_menu(self) -> None:
        """After the Advanced dialog: the File menu item and the switch follow the config."""
        on = offline.flag_from(self.app_config)
        was = offline.is_offline()
        if on and not was:
            offline.reset_activity()
        offline.set_offline(on)
        var = getattr(self, "work_offline_var", None)
        if var is not None:
            var.set(on)
        if on and not was:
            if _inst_attr(self, "_update_bar") is not None:
                self._hide_update_bar()
            self._hide_star_bar()
        elif was and not on:
            self._retry_refused_link_lookup()
        self._refresh_window_title()
        self._refresh_offline_status()

    def _refresh_offline_status(self) -> None:
        """Show the Work offline line (and its Network log button) only while the switch is on."""
        nb = _inst_attr(self, "nb")
        if nb is None:
            return  # before the tabs exist; called again once they do
        bar = _inst_attr(self, "_offline_bar")
        if not offline.is_offline():
            if bar is not None:
                bar.hide()
        else:
            if bar is None:
                from app.widgets.offline_status import OfflineStatusBar
                bar = OfflineStatusBar(
                    self, post_to_main=self.post_to_main,
                    on_open_log=lambda: self.open_network_log(details=True),
                )
                rtl_layout.mirror_tree(bar)
                self._offline_bar = bar
            bar.show(before=nb)
        self._refresh_network_log_window()

    def _refresh_network_log_window(self) -> None:
        """Refresh an open Network log window after a privacy setting changes."""
        handle = _inst_attr(self, "_server_handle")
        if handle is not None and handle.is_running():
            from core.backends.availability import normalise_engine
            from core.server.httpd import running_backend

            serving = running_backend()
            if serving != normalise_engine(self.app_config.get("transcribe_backend")):
                self.log(for_person(
                    _("Restart web access to use the new engine."), problem=True,
                    detail=f"Web access still uses {serving}. Restart web access to use the new engine."))
        win = _inst_attr(self, "_network_log_window")
        if win is not None:
            win.refresh()

    def open_network_log(
        self, parent: tk.Toplevel | None = None, *, details: bool = False,
    ) -> NetworkLogWindow:
        """Open (or lift and refresh) "Check privacy"; ``details`` opens its Network log too."""
        from app.widgets.grab import take_grab_over
        from app.widgets.offline_status import NetworkLogWindow

        win: NetworkLogWindow | None = _inst_attr(self, "_network_log_window")
        if parent is None:
            # The native Help menu can run while another dialog holds a grab.
            try:
                grab = self.grab_current()
            except (tk.TclError, KeyError):
                grab = None
            if isinstance(grab, tk.Toplevel) and grab is not win:
                parent = grab
        if win is not None and win.winfo_exists():
            if parent is None or win.master is parent:
                win.deiconify()
                win.lift()
                win.refresh()
                if details:
                    win.show_details()
                return win
            win.destroy()

        def _current_check() -> offline.ConnectionCheck | None:
            bar = _inst_attr(self, "_offline_bar")
            if bar is None or not offline.is_offline():
                return None
            return bar.check

        def _server_webhook_enabled() -> bool:
            handle = _inst_attr(self, "_server_handle")
            return bool(handle is not None and handle.is_running() and handle.webhook_url)

        def _server_backend() -> str:
            handle = _inst_attr(self, "_server_handle")
            if handle is None or not handle.is_running():
                return ""
            from core.server.httpd import running_backend
            return running_backend()

        win = NetworkLogWindow(
            parent if parent is not None else self,
            get_check=_current_check,
            post_to_main=self.post_to_main,
            get_config=lambda: self.app_config,
            get_server_webhook_enabled=_server_webhook_enabled,
            get_server_backend=_server_backend,
        )
        rtl_layout.mirror_tree(win)
        if parent is not None:
            # Before it is shown: Tk hides a shown window that is made transient.
            win.transient(parent)
        place_over(win, parent if parent is not None else self)
        if details:
            win.show_details()
        if parent is not None:
            take_grab_over(parent, win)
        self._network_log_window = win
        return win

    def ensure_online(self, what: str) -> bool:
        """True when ``what`` may use the network; asks to turn Work offline off first.

        ``what`` names the action in English, one of ``OFFLINE_ACTIONS`` (e.g. "Downloading
        this link"): the question is that action's own message (:func:`offline_question`),
        the log line keeps the English. Saying no leaves the switch on and the action is not
        started.
        """
        if not offline.is_offline():
            return True
        from tkinter import messagebox
        if not messagebox.askyesno(
            _("Offline mode is on"),
            offline_question(what),
            parent=self,
        ):
            self.log(offline.refused(what.lower()[:1] + what[1:]))
            return False
        self._set_work_offline(False)
        return True

    def _show_about(self) -> None:
        """A full feature inventory in a scrollable Toplevel.

        Many capabilities ship enabled-by-default but live behind
        the Advanced dialog or have no surface in the main UI; this
        dialog is the canonical "what does this app actually do"
        reference and is intentionally exhaustive.
        """
        dlg = tk.Toplevel(self)
        dlg.title(_("About Whisper Transcriber Suite"))
        dlg.transient(self)
        about_w, about_h = scaled_size(dlg, 680, 620)
        dlg.geometry("%dx%d" % (about_w, about_h))
        mac_native.centre_over(dlg, self, about_w, about_h)
        place_over(dlg, self, about_w, about_h)
        dlg.minsize(*scaled_size(dlg, 560, 480))

        header = ttk.Frame(dlg, padding=(16, 14, 16, 8))
        header.pack(fill="x")
        from core import __version__ as _app_ver
        ttk.Label(
            header,
            text=f"Whisper Transcriber Suite — v{_app_ver}",
            font=fonts.font(header, "title"),
        ).pack(anchor="w")
        ttk.Label(
            header,
            text=_(
                "A desktop app that turns audio and video into "
                "subtitles on your own computer. Powered by OpenAI "
                "Whisper via faster-whisper. No account and no API key "
                "needed."
            ),
            wraplength=px(640),
            justify="left",
            foreground=tokens.themed(tokens.TEXT_MUTED),
        ).pack(anchor="w", pady=(4, 0))
        if not distribution.is_store_build():
            # Passive update sign: the newest version seen, unless skipped.
            from core import updates as _updates
            newer = _updates.passive_sign_version(self.app_config, _app_ver)
            if newer:
                ttk.Label(
                    header,
                    text=_("Version {version} is available. Help → Check for updates… shows it.",
                       version=newer),
                ).pack(anchor="w", pady=(4, 0))
            # One quiet line: the repo page (never /stargazers, it has no Star button).
            star_line = ttk.Label(
                header, text=translate(_STAR_ABOUT_LINE), foreground=tokens.themed(tokens.LINK),
                cursor="hand2",
            )
            star_line.pack(anchor="w", pady=(4, 0))
            star_line.bind("<Button-1>", lambda _e: self._star_open())

        body_frame = ttk.Frame(dlg, padding=(16, 4, 16, 8))
        body_frame.pack(fill="both", expand=True)
        text = tk.Text(
            body_frame, wrap="word", borderwidth=0, highlightthickness=0,
            font=fonts.font(body_frame, "caption"), padx=4, pady=4,
        )
        copy_the_text(text)
        scroll = ttk.Scrollbar(body_frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        text.tag_configure(
            "section", font=fonts.font(text, "strong"),
            spacing1=8, spacing3=2,
        )
        text.tag_configure(
            "subsection", font=fonts.font(text, "strong"),
            lmargin1=14, lmargin2=14, spacing1=4,
        )
        text.tag_configure(
            "bullet", lmargin1=28, lmargin2=42, spacing1=1, spacing3=1,
        )

        sections = build_about_sections()

        for section_title, subsections in sections:
            text.insert("end", section_title + "\n", "section")
            for sub_title, bullets in subsections:
                if sub_title:
                    text.insert("end", sub_title + "\n", "subsection")
                for line in bullets:
                    text.insert("end", "• " + line + "\n", "bullet")

        # Helpful links — each rendered as a clickable, underlined row that
        # opens in the default browser. A per-link Text tag carries the URL
        # so one bound handler can serve them all.
        import webbrowser

        text.tag_configure(
            "link", foreground=tokens.themed(tokens.LINK), underline=True,
            lmargin1=28, lmargin2=42, spacing1=1, spacing3=1,
        )
        text.insert("end", _("Helpful links") + "\n", "section")
        for idx, (label, url) in enumerate(build_about_links()):
            tag = f"link-{idx}"
            text.tag_configure(tag)

            def _open(_e: object, _u: str = url) -> None:
                webbrowser.open(_u)

            text.tag_bind(tag, "<Button-1>", _open)
            text.tag_bind(
                tag, "<Enter>",
                lambda _e: text.configure(cursor="hand2"),
            )
            text.tag_bind(
                tag, "<Leave>",
                lambda _e: text.configure(cursor=""),
            )
            text.insert("end", "• " + label + "\n", ("link", tag))

        text.configure(state="disabled")

        # The credit gets its own row: next to the buttons it was cut off on
        # narrow windows (seen on macOS 10.15).
        credit_row = ttk.Frame(dlg, padding=(16, 4, 16, 0))
        credit_row.pack(fill="x")
        footer = ttk.Frame(dlg, padding=(16, 6, 16, 14))
        footer.pack(fill="x")
        ttk.Button(footer, text=_("OK"), command=dlg.destroy).pack(side="right")

        # Keep the legal text out of the feature list until requested. Read it
        # here so offline users need neither a browser nor a Markdown viewer.
        show_details = closed_mark(_("Show details ▸"))

        def toggle_notices() -> None:
            text.configure(state="normal")
            if "notices" in text.mark_names():
                text.delete("notices", "end-1c")
                text.mark_unset("notices")
                details.configure(text=show_details)
                text.yview_moveto(0)
            else:
                text.mark_set("notices", "end-1c")
                text.mark_gravity("notices", "left")
                text.insert("end", _about_notices())
                details.configure(text=_("Hide details ▾"))
                text.yview("notices")
            text.configure(state="disabled")

        details = ttk.Button(footer, text=show_details, command=toggle_notices)
        details.pack(side="left")
        if not distribution.is_store_build() or self.app_config.get("telemetry_opt_in") is True:
            ttk.Button(footer, text=_("Report a problem…"),
                       command=lambda: self._open_problem_report(dlg)).pack(side="right", padx=(0, 8))
        if not distribution.is_store_build():
            # The project's home is this repository; translation-robot co-wrote it.
            credit = ttk.Label(
                credit_row,
                text=_("{site}  ·  co-author: {author}",
                       site="github.com/Milomilo777/whisper-transcriber-suite",
                       author="translation-robot"),
                foreground=tokens.themed(tokens.LINK), cursor="hand2",
            )
            credit.pack(side="left")

            def _open_repo(_e: object) -> None:
                import webbrowser
                from core.updates import REPO_URL
                webbrowser.open(REPO_URL)

            credit.bind("<Button-1>", _open_repo)

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.update_idletasks()
        try:
            dlg.grab_set()
        except tk.TclError:
            pass

    def _open_problem_report(self, parent: tk.Misc) -> None:
        """About → Report a problem: a short message without a GitHub account."""
        from app.dialogs.problem_report import open_problem_report

        if distribution.is_store_build() and self.app_config.get("telemetry_opt_in") is not True:
            return
        open_problem_report(parent, self.app_config, new_issue_url())

    def show_statistics(self) -> None:
        _show_stats(self)

    def convert_transcript(self) -> None:
        """File → Convert transcript: parse a transcript file and re-emit it
        in another text format, written beside the input.

        Keeps the UI minimal: an open dialog for the source, a small themed
        format chooser, then a synchronous write (parsing a subtitle file is
        instant — no worker thread needed). All errors surface in a messagebox;
        nothing here can raise out of the Tk event loop.
        """
        from core import convert as _convert

        in_path = filedialog.askopenfilename(
            parent=self,
            title=_("Convert transcript — pick the source file"),
            filetypes=[
                (_("Transcripts"), "*.json *.srt *.vtt *.tsv *.otr *.eaf *.inqscr *.txt"),
                ("SubRip", "*.srt"),
                ("WebVTT", "*.vtt"),
                ("TSV", "*.tsv"),
                ("Whisper JSON", "*.json"),
                ("oTranscribe", "*.otr"),
                ("ELAN", "*.eaf"),
                ("InqScribe", "*.inqscr *.txt"),
                (_("All files"), "*.*"),
            ],
        )
        if not in_path:
            return

        fmt = self._ask_convert_format(in_path)
        if not fmt:
            return
        # The format picker blocks in wait_window, inside which the exit can
        # tear the app down; do not write the converted file (or touch the
        # destroyed console) after that.
        if getattr(self, "_closing", False):
            return

        if fmt in ("Hans", "Hant"):
            from pathlib import Path
            from app.dialogs.chinese_script import review
            review(self, Path(in_path), fmt)
            return

        try:
            with _convert.track_skipped_entries() as skipped:
                out_path = _convert.convert_file(in_path, fmt)
        except _convert.ConvertError as e:
            messagebox.showerror(_("Convert transcript"), str(e), parent=self)
            return
        except OSError as e:
            messagebox.showerror(
                _("Convert transcript"),
                _("Could not write the output file: {error}", error=e),
                parent=self,
            )
            return

        self.log(for_person(_("Saved {name}", name=os.path.basename(out_path)),
                            detail=f"Converted {os.path.basename(in_path)} -> {out_path}"))
        message = (
            _("Wrote:\n{path}\n\nReveal it in Finder?", path=out_path) if shortcuts.is_mac()
            else _("Wrote:\n{path}\n\nOpen its folder?", path=out_path)
        )
        if skipped.count:
            warning = _("Skipped {count}. First at {location}.", count=skipped.count, location=skipped.first)
            message = f"{warning}\n\n{message}"
        if messagebox.askyesno(
            _("Convert transcript"),
            message,
            parent=self,
        ):
            try:
                _open_folder_helper(os.path.dirname(out_path) or ".", select=out_path)
            except Exception as e:  # noqa: BLE001
                self.log(for_person(_("Could not open: {folder}", folder=os.path.dirname(out_path) or "."),
                                    detail=f"Could not open output folder: {e}", problem=True))

    # Shown first in the Convert-transcript format picker, ahead of the
    # rest of core.convert.CONVERT_TARGETS (alphabetical) — these four are
    # what almost every user actually wants; burying them alphabetically
    # among internal-registry names like "elan" / "smtv_docx" made the
    # common case require scrolling/hunting (UX pass, 2026-07-04).
    _COMMON_CONVERT_FORMATS = ("srt", "vtt", "txt", "json")

    def _ask_convert_format(self, in_path: str) -> str | None:
        """Small themed modal: pick the target format. Returns it or None.

        Defaults to ``srt`` unless the source already is ``.srt`` (then
        ``json``), so the common one-click case never re-emits the same format.

        The combobox shows "name (.ext)" rather than the bare registry key
        (e.g. "elan (.eaf)", "smtv_docx (.docx)") since the on-disk extension
        often differs from the internal name and users otherwise have no way
        to tell what file they're about to get.
        """
        from core import convert as _convert

        src_ext = os.path.splitext(in_path)[1].lower().lstrip(".")
        all_targets = _convert.convert_targets()
        ordered = [f for f in self._COMMON_CONVERT_FORMATS if f in all_targets]
        ordered += sorted(f for f in all_targets if f not in ordered)
        labels = {f: f"{f} (.{_convert.output_extension_for(f)})" for f in ordered}
        if "audacity" in labels:
            labels["audacity"] = _("Audacity labels (.aud)")
        label_to_fmt = {v: k for k, v in labels.items()}
        choices = [labels[f] for f in ordered]

        default = "json" if src_ext == "srt" else "srt"
        if default not in ordered:
            default = ordered[0]

        dlg = tk.Toplevel(self)
        dlg.title(_("Convert transcript"))
        dlg.transient(self)
        dlg.resizable(False, False)
        result: dict[str, str | None] = {"fmt": None}

        body = ttk.Frame(dlg, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(
            body, text=_("Source: {name}", name=os.path.basename(in_path)),
            foreground=tokens.themed(tokens.TEXT_MUTED),
        ).pack(anchor="w", pady=(0, 8))
        ttk.Label(body, text=_("Convert to format:")).pack(anchor="w")
        fmt_var = tk.StringVar(value=labels[default])
        formats = ttk.Combobox(
            body, textvariable=fmt_var, state="readonly",
            values=choices, width=max(26, max(map(len, choices))),
        )
        formats.pack(anchor="w", pady=(4, 12))
        writing: ttk.Combobox | None = None
        detected: Queue[bool] = Queue()

        def _probe() -> None:
            from app.dialogs.chinese_script import has_chinese
            detected.put(has_chinese(Path(in_path)))

        def _offer_script() -> None:
            nonlocal writing
            if not dlg.winfo_exists():
                return
            try:
                if not detected.get_nowait():
                    return
            except Empty:
                self.after(40, _offer_script)
                return
            anchor = hint.pack_info()["anchor"]
            ttk.Label(body, text=_("Chinese writing")).pack(before=hint, anchor=anchor)
            writing = ttk.Combobox(body, state="readonly", values=(
                _("Keep original"), _("Simplified"), _("Traditional")))
            writing.current(0)
            writing.pack(before=hint, anchor=anchor, pady=4)

            def _script_changed(_event: tk.Event) -> None:
                if writing is None:
                    return
                active = writing.current() > 0
                fmt_var.set(labels[src_ext if active else default])
                formats.configure(state="disabled" if active else "readonly")

            writing.bind("<<ComboboxSelected>>", _script_changed)

        hint = ttk.Label(body)
        hint.pack(anchor="w")
        fmt_var.trace_add("write", lambda *_args: hint.configure(
            text=_("Import this text file as labels in Audacity.")
            if label_to_fmt.get(fmt_var.get()) == "audacity" else ""))

        def _ok() -> None:
            if writing is not None and writing.current() > 0:
                result["fmt"] = ("Hans", "Hant")[writing.current() - 1]
            else:
                result["fmt"] = label_to_fmt.get(fmt_var.get(), fmt_var.get())
            dlg.destroy()

        def _cancel() -> None:
            result["fmt"] = None
            dlg.destroy()

        btns = ttk.Frame(body)
        btns.pack(fill="x")
        ttk.Button(btns, text=_("Convert"), command=_ok).pack(side="right")
        ttk.Button(btns, text=_("Cancel"), command=_cancel).pack(
            side="right", padx=(0, 8)
        )
        dlg.protocol("WM_DELETE_WINDOW", _cancel)
        dlg.bind("<Return>", lambda _e: _ok())
        dlg.bind("<Escape>", lambda _e: _cancel())
        place_over(dlg, self)
        dlg.grab_set()
        if src_ext in ("txt", "srt", "vtt"):
            threading.Thread(target=_probe, daemon=True).start()
            self.after(40, _offer_script)
        self.wait_window(dlg)
        return result["fmt"]

    def open_log_folder(self) -> None:
        path = open_log_folder()
        if path:
            logger.info("Opened log folder: %s", path)
        else:
            logger.warning("Could not open the log folder")

    def _restyle(self, name: str) -> None:
        """Draw the app, its open dialogs and (Windows) their title bars in theme ``name``."""
        mac_appearance.apply_all(self, name)
        resolved = _resolve_theme(name)
        sv_ttk.set_theme(resolved)
        theme_colours.fix_accent_button(self)
        theme_colours.fix_selected_row(self, resolved)
        theme_colours.fix_menu_ticks(self)
        script_fonts.apply_theme_fonts(self)
        theme_colours.apply(self, resolved)
        win_chrome.apply_all(self, resolved)
        if hasattr(self, "live_model_menu"):
            live_tab_theme(self)
        if hasattr(self, "txt") and self.txt is not None:
            apply_console_theme(self.txt, resolved)

    def _sync_system_theme_watch(self, name: str) -> None:
        """Watch the OS light/dark choice only while the theme mode is "system"."""
        watch = getattr(self, "_system_theme_watch", None)
        if watch is None:
            return
        if name == "system":
            watch.start()
        else:
            watch.stop()

    def _on_system_theme_change(self) -> None:
        """The OS switched light/dark: follow it when the mode is "system" (nothing is saved)."""
        if getattr(self, "_closing", False):
            return
        name = self.theme_var.get()
        if name != "system" or _resolve_theme(name) == tokens.current_theme():
            return
        self._restyle(name)

    def apply_theme(self) -> None:
        name = self.theme_var.get()
        self._restyle(name)
        self._sync_system_theme_watch(name)
        self.app_config["theme"] = name
        # Guard the save like every other pref handler (Audit B1 / FB-01): a
        # disk/permissions failure inside this Tk callback must not raise out
        # of the event loop — log it and tell the user, don't crash silently.
        try:
            save_config(self.app_config)
        except Exception as e:  # noqa: BLE001
            logger.exception("Failed to save theme preference")
            self.log(settings_not_saved(e, f"Could not save theme setting: {e}"))

    def _install_quit_handler(self) -> None:
        """macOS: send Cmd+Q, the app-menu Quit and the Dock Quit through the
        same exit path as File -> Exit.

        Tk's Aqua default for ``::tk::mac::Quit`` calls ``exit`` at once, so a
        running transcription was dropped with no question (Windows asks via
        ``on_exit``). Other windowing systems have no such command; Ctrl+Q and
        the window's close button are bound separately.
        """
        try:
            aqua = str(self.tk.call("tk", "windowingsystem")) == "aqua"
        except tk.TclError:
            logger.debug("Could not query the windowing system", exc_info=True)
            return
        if aqua:
            # Deferred: the app-menu Quit item runs this command inside a Core Animation
            # transaction, and opening the "running tasks" alert there made AppKit kill the app
            # ("-[NSAlert runModal] may not be invoked inside of transaction begin/commit pair",
            # SIGILL), leaving the worker running. Cmd+Q from the keyboard was not affected.
            # after_idle still ran inside that transaction (macOS 10.15, 2026-10-26); a short
            # timer runs after it.
            self.createcommand(
                "::tk::mac::Quit", lambda: self.after(_MAC_QUIT_DELAY_MS, self._force_exit))

    def _force_exit(self) -> None:
        """Bypass the minimise-to-tray redirect and exit immediately.

        Called by File → Exit, Ctrl+Q, and the tray menu's Exit item.
        The window's X button (WM_DELETE_WINDOW) continues to honour
        the minimise-to-tray preference.
        """
        self._exit_from_tray = True
        self.on_exit()

    def on_exit(self) -> None:
        # A second Cmd+Q / Ctrl+Q / close press while a question is open must
        # neither stack another dialog nor, first of all, minimise to the tray:
        # hiding the window would take the open question with it.
        if getattr(self, "_exit_prompt_open", False):
            return
        if getattr(self, "_closing", False):
            return

        # Optional minimise-to-tray: when the user has enabled tray
        # support in the Advanced dialog and the tray icon is running,
        # the window's close (X) button hides the window instead of
        # tearing down. File → Exit / Ctrl+Q route through
        # _force_exit() which sets _exit_from_tray=True so they
        # always exit regardless of the preference.
        if (
            not self._exit_from_tray
            and bool(self.app_config.get("minimise_to_tray", False))
            and self.tray is not None
            and self.tray.is_supported()
        ):
            try:
                self.withdraw()
                self.log("Window minimised to tray. Right-click the tray icon to exit.")
            except Exception:  # noqa: BLE001
                pass
            return

        from app.dialogs.translate_subtitles import defer_close, dismiss_pickers

        def waiting_for_translation() -> bool:
            # A failed keep cancels this Exit. Restore the explicit command
            # only in its continuation, which may run before close returns.
            forced = self._exit_from_tray

            def resume() -> None:
                self._exit_from_tray = forced
                self.on_exit()

            self._exit_from_tray = False
            if defer_close(self, resume):
                return True
            self._exit_from_tray = forced
            return False

        if waiting_for_translation():
            return
        service = _inst_attr(self, "download_service")
        if isinstance(service, DownloadService):
            service.flush_pending_queue()
        active = [t for t in self.queue if t.status not in ("finished", "cancelled", "error")]
        active_downloads = [
            t for t in self.download_queue if t.status not in ("finished", "cancelled", "error")
        ]
        from core import burn_subs
        if (active or active_downloads or _inst_attr(self, "_saving_reruns") or _inst_attr(self, "_loading_adds")
                or _inst_attr(self, "_watch_load") or self.__dict__.get("vc_busy")
                or App.active_server_jobs(self) or burn_subs.has_active_burns()):
            self._exit_prompt_open = True
            # Quit on macOS, Exit elsewhere (shortcuts.quit_label), as whole sentences.
            if shortcuts.is_mac():
                title = _("Quit with queued tasks")
                question = _("There are queued or running tasks. Quit anyway?")
            else:
                title = _("Exit with queued tasks")
                question = _("There are queued or running tasks. Exit anyway?")
            transfers = [t for t in active_downloads if t.status in ("waiting", "running", "paused")]
            if transfers:
                service = _inst_attr(self, "download_service")
                if isinstance(service, DownloadService):
                    service.save_before_exit()
                unsaved = [
                    t for t in transfers if not getattr(t, "saved_queue_state", "")
                    or getattr(t, "queue_options_dirty", False)
                    or (t.status == "paused") != (t.saved_queue_state == "paused")
                ]
                if any(t.status == "paused" and getattr(t, "saved_queue_state", "") in ("waiting", "running")
                       for t in unsaved):
                    question = _("The app could not save a pause. That download may start when you restore the queue.") + "\n\n" + question
                if len(unsaved) < len(transfers):
                    question = _("Next time you open the app, you can resume unfinished downloads.") + "\n\n" + question
                waiting = sum(t.status != "running" for t in unsaved)
                if waiting:
                    question = ngettext(
                        "Could not keep {n} waiting or paused download. Add its link again next time.",
                        "Could not keep {n} waiting or paused downloads. Add their links again next time.",
                        waiting,
                    ) + "\n\n" + question
                if len(unsaved) > waiting:
                    question = _("Could not keep the current download. Add its link again next time.") + "\n\n" + question
            try:
                confirmed = messagebox.askyesno(
                    title,
                    question,
                    parent=self,
                    default="no",
                )
            finally:
                self._exit_prompt_open = False
            if not confirmed:
                # Declining must NOT freeze the app. _closing is the sole
                # gate that lets loop()/_drain_main_calls/_drain_watched_paths
                # re-arm their after() callbacks; setting it before this
                # return left it stuck True (it is only reset in __init__),
                # permanently killing the queue pump and the drains.
                #
                # Also reset the one-shot exit override: _force_exit /
                # tray Exit set _exit_from_tray=True to bypass the
                # minimise-to-tray redirect above. If we don't clear it on
                # the decline path, the flag stays True for the rest of the
                # session, so the window's X button no longer honours the
                # minimise-to-tray preference (it falls straight through to
                # teardown). The latch is otherwise only reset in __init__.
                self._exit_from_tray = False
                return

        # Keep exact response discard decisions only for this exit attempt.
        # Transcript edit decisions remain separate from completed AI results.
        result_decisions: dict[tuple[int, str], tuple[object, object, str]] = {}
        discarded_edits: list[tuple[object, object]] = []
        # Unsaved work is asked about after "exit anyway?" and before anything
        # irreversible, in this order: transcript viewers with unsaved edits
        # (Save / Discard / Cancel each; a Save must succeed), then the live
        # transcript. Cancel at any of them keeps the app open untouched. The
        # live question comes last because answering "No" there also marks its
        # text as deliberately dropped (no autosave at teardown).
        self._exit_prompt_open = True
        try:
            try:
                keep_open = not confirm_unsaved_viewers_before_exit(
                    result_decisions=result_decisions, discarded_edits=discarded_edits,
                )
            except Exception:  # noqa: BLE001
                # Edits are at stake: an unexpected failure keeps the app open.
                logger.exception("Transcript viewer exit check failed")
                keep_open = True
            if not keep_open:
                # The live transcript exists only in the Live tab's widget: offer
                # to save it (Cancel, or cancelling the save dialog, keeps the app
                # open; anything that arrives after this is autosaved at teardown).
                try:
                    keep_open = not live_save_before_exit(self)
                except Exception:  # noqa: BLE001
                    logger.exception("Live transcript exit check failed")
                    keep_open = True
        finally:
            self._exit_prompt_open = False
        if keep_open:
            self._exit_from_tray = False
            return

        def cancel_live_exit() -> None:
            # The idle hotkey was paused while the remaining exit checks run.
            session = getattr(_inst_attr(self, "dictation"), "session", None)
            if session is not None:
                session.exit_pending = False

        # The process ends right after the teardown below and kills worker threads, so a
        # transcript viewer's export rebuild (a Word file can take tens of seconds) is
        # waited for first, within a limit, with the window still showing why.
        while True:
            # Include saves made while the wait's timeout warning was open.
            export_revision = _viewer_export_revision()
            _finish_viewer_exports(self)
            # The Live question and export wait both pump Tk. A recovery or a
            # second reading can apply an edit without a keystroke in the viewer.
            decided = [v for v in _dirty_viewers_now()
                       if any(v is owner and v.segments is revision for owner, revision in discarded_edits)]
            self._exit_prompt_open = True
            try:
                if not confirm_unsaved_viewers_before_exit(
                    decided, result_decisions=result_decisions, discarded_edits=discarded_edits,
                ):
                    cancel_live_exit()
                    self._exit_from_tray = False
                    return
            except Exception:  # noqa: BLE001 - edits are at stake: stay open
                logger.exception("Transcript viewer exit check failed")
                cancel_live_exit()
                self._exit_from_tray = False
                return
            finally:
                self._exit_prompt_open = False
            # Give a new export its own bounded wait. A timeout alone does not restart it.
            if export_revision == _viewer_export_revision():
                break

        # A translation can finish opening during a question or an export.
        if waiting_for_translation():
            cancel_live_exit()
            return
        # Confirmation passed (or there was nothing to confirm): flip the
        # closing flag so watcher events / stability-checks in flight
        # short-circuit before touching destroyed widgets.
        self._closing = True
        pending = [(when, group) for when, group, _commit in _inst_attr(self, "_loading_adds", ())]
        for when, enqueue, _timeout in _inst_attr(self, "_watch_load", ()):
            if watched := enqueue(save_only=True):
                pending.append((when, [watched]))
        if pending:
            pending.sort(key=lambda item: item[0])
            _remember_waiting(self, [t for _, group in pending for t in group if not self._same_job_active(t)])
        dismiss_pickers(self)
        # No restyle of windows that are about to be destroyed (getattr: the exit tests use stand-ins).
        theme_watch = getattr(self, "_system_theme_watch", None)
        # No further Cancel is possible. End sharing before any shutdown waits.
        try:
            stop_obs(self)
            close_live_phones(self)
        except Exception:
            logger.exception("Could not stop phone captions before shutdown")
        if theme_watch is not None:
            theme_watch.stop()
        # Persist window size + position so the next launch reopens at
        # the same shape. Runs *before* terminating subprocesses so it
        # never sees a broken state.
        self._save_window_geometry()
        # Hide the window before the teardown below: stopping a busy worker
        # can take several seconds, and a visible window that no longer
        # repaints looks like a hang.
        try:
            self.withdraw()
        except tk.TclError:
            logger.debug("Could not hide the window before exit", exc_info=True)
        # The window is hidden now: whatever fails below, destroy() must
        # still run, or the process lives on with no window to close.
        try:
            if self._folder_watcher is not None:
                try:
                    self._folder_watcher.stop()
                except Exception:  # noqa: BLE001
                    pass
            if self.tray is not None:
                try:
                    self.tray.stop()
                except Exception:  # noqa: BLE001
                    pass
            try:
                # Before the snapshot: a worker between two processes has none to stop,
                # and one whose optional step dies here would go on to the next.
                for task in self.download_queue:
                    task.app_closing = True
                for task in self.download_queue:
                    # Snapshot once (see cancel_download): a worker thread may null
                    # task.process between the test and the poll(), which would raise
                    # AttributeError mid-teardown.
                    proc = task.process
                    if proc is not None and proc.poll() is None:
                        # Tree-kill so yt-dlp's ffmpeg merge child dies too (a bare
                        # terminate() orphans it, holding the .part/output handle).
                        try:
                            kill_download_tree(proc)
                        except Exception:  # noqa: BLE001
                            pass
            except Exception:  # noqa: BLE001
                logger.exception("Could not stop downloads on exit")
            # A running subtitle burn (a chained download's, or the manual
            # "Burn subtitles" one) runs on a daemon thread that dies with the
            # process: stop its ffmpeg and remove the hidden .burn-* partial,
            # the work folder and the empty placeholder it leaves in the
            # user's folder (only files that burn created).
            try:
                burn_subs.abandon_active_burns()
            except Exception:  # noqa: BLE001
                logger.exception("Could not stop the running subtitle burns on exit")
            # Stop the Live tab BEFORE the transcription workers: it owns its
            # own worker subprocess plus a capture thread holding the audio
            # device, and both would outlive the window otherwise.
            try:
                stop_live_session(self)
            except Exception:  # noqa: BLE001
                pass
            # Same reasoning as the Live tab: its own worker subprocess (a
            # separate, independent one -- see core.voice_clone_worker) plus
            # any in-progress mic recording must not outlive the window.
            try:
                if not distribution.is_store_build():
                    stop_voice_clone_worker(self)
            except Exception:  # noqa: BLE001
                pass
            # A pip install (any window's) is stopped like a Cancel, then waited
            # for: its merge phase cannot be interrupted, and the process ends
            # right after this teardown.
            try:
                if not distribution.is_store_build():
                    _stop_installs_on_exit()
            except Exception:  # noqa: BLE001
                logger.exception("Could not stop installs on exit")
            # Stop the in-process web / LAN server so its socket + worker
            # thread don't linger after the window closes.
            try:
                self._shutdown_server_on_exit()
            except Exception:  # noqa: BLE001
                logger.exception("Could not stop LAN server on exit")
            # The user confirmed: record these jobs as closed on purpose, so the
            # next launch does not call them a crash. Their rows are still
            # 'running'; the resume offer and the checkpoint stay as they are.
            # The prompts above pump the event loop, so a job (a watched folder's
            # file) may have started since `active` was taken: it is stopped by
            # this exit too.
            try:
                started_meanwhile = [
                    t for t in self.queue
                    if t.status not in ("finished", "cancelled", "error")
                    and not any(t is known for known in active)
                ]
                _record_exit_interruptions(
                    getattr(self, "history", None), active + started_meanwhile)
            except Exception:  # noqa: BLE001
                logger.exception("Could not record exit interruptions")
            try:
                # Cancel first: the worker then saves its resume checkpoint.
                self.transcription_service.stop_all(cancel_running=True)
            except Exception:  # noqa: BLE001
                logger.exception("Could not stop the transcription workers on exit")
            # A job that finished inside the stop window has its outputs on disk:
            # record it as finished so the next launch does not offer it again.
            try:
                self.transcription_service.settle_done_on_exit()
            except Exception:  # noqa: BLE001
                logger.exception("Could not record jobs that finished during exit")
            # Close the history DB connection (and checkpoint its WAL) on a
            # clean exit — the GUI never did, leaking the connection + the
            # -wal/-shm sidecars until interpreter teardown. Mirrors gui.py.
            history = getattr(self, "history", None)
            if history is not None:
                try:
                    history.close()
                except Exception:  # noqa: BLE001
                    pass
        finally:
            self.destroy()

    def destroy(self) -> None:  # type: ignore[override]
        win_taskbar.shutdown()
        # Stop the tray icon thread on every teardown path, not only
        # on_exit (idempotent there). A live pystray loop keeps its own
        # message thread plus a reference to this App alive after destroy.
        # wait=False: on Linux without a system tray icon.stop() can block,
        # and destroy() must never stall (on_exit already waited if needed).
        tray = getattr(self, "tray", None)
        if tray is not None:
            try:
                tray.stop(wait=False)
            except Exception:  # noqa: BLE001
                logger.exception("Could not stop the tray icon")
        # Cancel every pending after() callback before tearing down the
        # Tcl interpreter. Otherwise the service poll loops fire one last
        # time after destroy() and spam the console with
        #   invalid command name "<id>poll"
        # because their bound-method Tcl command no longer exists. The
        # cancel must not delete other widgets' commands (see the helper).
        cancel_pending_after_callbacks(self)
        try:
            state = getattr(self, "smtv_state", None)
            if state is not None and hasattr(state, "destroy"):
                state.destroy()
            super().destroy()
        except Exception:  # noqa: BLE001 - any failure here must still end mainloop
            # A half-finished teardown leaves the root alive, so mainloop()
            # would keep the process running with nothing left to close.
            logger.exception("Window teardown failed; ending the event loop anyway")
            self.quit()

    # Tabs --------------------------------------------------------------------
    def open_ui_language_chooser(self) -> None:
        """The language chooser: the globe button above the tabs and View > Interface language."""
        ui_language.open_chooser(self)

    def _build_tabs(self) -> None:
        # The language button sits in the top-right corner above the tabs, in every language.
        ui_language.build_button(self, self)
        self.low_memory_banner = ttk.Frame(self)
        self.low_memory_banner_var = tk.StringVar(master=self, value="")
        ttk.Label(
            self.low_memory_banner,
            textvariable=self.low_memory_banner_var,
            foreground=tokens.themed(tokens.DANGER_TEXT),
            wraplength=px(760),
            justify="left",
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(
            self.low_memory_banner,
            text=_("Dismiss"),
            command=lambda: App._dismiss_low_memory_warning(self),
        ).pack(side="right", padx=(8, 0))
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True)
        self.t1 = ttk.Frame(self.nb)
        self.t2 = ttk.Frame(self.nb)
        self.t3 = ttk.Frame(self.nb)
        self.t5 = ttk.Frame(self.nb)
        self.t6 = ttk.Frame(self.nb)
        self.t7 = ttk.Frame(self.nb)
        self.t8 = ttk.Frame(self.nb)
        # Tab order (2026-09-23, owner review): the core transcribe flow
        # first, then the other ways audio comes in (downloads, live
        # capture), then the standalone tools, then settings-like tabs.
        # The Supreme Master TV introduction is ALWAYS the last tab --
        # keep it last when adding a new one.
        self.nb.add(self.t1, text=pgettext("tab", "Transcribe"))
        self.nb.add(self.t2, text=_("Queue"))  # with the number of unfinished jobs: _sync_queue_tab_text
        direct = not distribution.is_store_build()
        self.nb.add(self.t3, text=_("Download"))
        self.nb.add(self.t6, text=pgettext("tab", "Live"))
        # The Voice tab (Clone Your Voice / Text to Voice in the installer) is opt-in at install time
        # (no_voice_clone.flag via voice_clone_tab_enabled); it is simply
        # not added when disabled. The voice-clone worker is spawned
        # lazily on first Generate, so a skipped tab leaves nothing to
        # tear down.
        self._voice_clone_tab_visible = direct and voice_clone_tab_enabled()
        if self._voice_clone_tab_visible:
            self.nb.add(self.t7, text=_("Voice"))
        if direct:
            self.nb.add(self.t5, text=_("Phone access"))
        # The video-site tab stays English-only (never wrapped, never in a catalog).
        self.nb.add(self.t8, text="Supreme Master TV")
        # The taller tabs scroll when the window is shorter than their
        # content (e.g. a 768 px laptop screen) instead of cutting it off;
        # on a big window they fill it exactly as before.
        from app.widgets.tabs import fit_or_scroll

        # Scrolls when the window is shorter than the tab (a long Last result card), so
        # the drop zone keeps its height and the log below the tabs keeps its lines.
        build_transcribe_tab(self, fit_or_scroll(self.t1))
        build_queue_tab(self, self.t2)
        build_live_tab(self, fit_or_scroll(self.t6))
        # A Store build without the link downloader: this tab only takes the video-site tab's picks.
        build_download_tab(self, fit_or_scroll(self.t3))
        self.after_idle(self._restore_download_requests)
        build_smtv_tab(self, self.t8)
        if direct:
            build_server_tab(self, fit_or_scroll(self.t5))
            if self._voice_clone_tab_visible:
                build_voice_clone_tab(self, fit_or_scroll(self.t7))
        # Right-to-left interface (app.rtl_layout): mirror each finished tab once, right-align
        # the tab strip and reverse its order. The video-site tab keeps its English layout.
        # Widgets packed later use rtl_layout.pack_kw at their call site. (Plain function
        # calls: a test runs _build_tabs on a bare Tk host.)
        rtl_layout.keep_ltr(self.t8)
        rtl_layout.mirror_tree(self.low_memory_banner)
        for tab in (self.t1, self.t2, self.t3, self.t5, self.t6, self.t7, self.t8):
            rtl_layout.mirror_tree(tab)
        rtl_layout.mirror_notebook(self.nb)

        def fit_tabs(event: Any) -> None:
            # A small work area can cap the scaled minimum. Use the theme's
            # caption font so long tab names still fit beside the job count.
            compact = event.width < px(920)
            style = "Compact.TNotebook" if compact else ""
            if str(self.nb.cget("style")) != style:
                if compact:
                    ttk.Style(self.nb).configure("Compact.TNotebook.Tab", font=fonts.font(self.nb, "caption"))
                self.nb.configure(style=style)

        self.nb.bind("<Configure>", fit_tabs, add="+")
        self.nb.bind("<<NotebookTabChanged>>", lambda event: App._on_tab_changed(self, event), add="+")

    def _save_auto_transcribe_pref(self) -> None:
        self.app_config["auto_transcribe_after_download"] = bool(self.auto_transcribe_var.get())
        try:
            save_config(self.app_config)
        except Exception as e:
            # Audit B1 / FB-01: config-save failures must NOT be
            # silent. The user has just toggled a preference; if
            # the disk write fails (permission denied, antivirus
            # lock), they need to know — otherwise their choice
            # silently reverts on the next launch.
            logger.exception("Failed to save auto-transcribe preference")
            self.log(settings_not_saved(e))
        self.update_caption_shortcut_state()  # its offer shows only while the box is ticked

    def _on_download_cookies_selected(self) -> None:
        """Download tab "Log-in cookies" pick: save it and re-check the URL.

        Same config key as Advanced › Downloads. A pasted link that failed
        the lookup for want of a log-in is looked up again right away.
        """
        from app.domain.cookies import (
            cookie_browser_choices,
            cookie_browser_label,
            cookie_browser_value,
            file_entry_label,
            forget_cookie_failures,
        )

        var = getattr(self, "download_cookies_var", None)
        if var is None:
            return
        # Picking a setting again is a retry: forget which browsers failed earlier in this run.
        forget_cookie_failures(self)
        if var.get() == file_entry_label():
            # The last entry opens a picker for a Netscape cookies.txt file (browser extension export).
            from tkinter import filedialog

            chosen = filedialog.askopenfilename(
                parent=self,
                title=file_entry_label().rstrip("…"),
                filetypes=[("cookies.txt", "*.txt"), ("*", "*.*")],
            )
            current = str(self.app_config.get("cookies_from_browser") or "")
            if not chosen:
                var.set(cookie_browser_label(current))  # cancelled: back to what was set
                return
            chosen = os.path.normpath(chosen)
            var.set(chosen)
            combo = getattr(self, "download_cookies_combo", None)
            if combo is not None:
                try:
                    combo.configure(values=cookie_browser_choices(chosen, with_file_entry=True))
                except tk.TclError:
                    pass
        value = cookie_browser_value(var.get())
        if value == str(self.app_config.get("cookies_from_browser") or ""):
            return
        self.app_config["cookies_from_browser"] = value
        try:
            save_config(self.app_config)
        except Exception as e:  # noqa: BLE001
            logger.exception("Failed to save cookies-from-browser preference")
            self.log(settings_not_saved(e))
        self.log(
            f"Downloads now use log-in cookies from {value}." if value
            else "Downloads no longer use browser log-in cookies."
        )
        url_var = getattr(self, "download_url_var", None)
        if url_var is not None and url_var.get().strip():
            self.format_service.schedule_lookup()

    def sync_cookies_browser_from_config(self) -> None:
        """Refresh the Download tab's cookies picker after Advanced saved it."""
        from app.domain.cookies import (
            cookie_browser_choices,
            cookie_browser_label,
            forget_cookie_failures,
        )

        forget_cookie_failures(self)  # Advanced saved the setting: try the browser again
        var = getattr(self, "download_cookies_var", None)
        combo = getattr(self, "download_cookies_combo", None)
        if var is None or combo is None:
            return
        current = str(self.app_config.get("cookies_from_browser") or "")
        try:
            combo.configure(values=cookie_browser_choices(current, with_file_entry=True))
            var.set(cookie_browser_label(current))
        except tk.TclError:
            pass

    def _sync_diarization_speakers_option(self) -> None:
        """Show the Speakers count only while speaker detection is on (greyed out it
        still looked like a setting that applies: screenshot review, 2026-10-21)."""
        combo = _inst_attr(self, "diarization_speakers_combo")
        if combo is None:
            return

        try:
            diar_var = _inst_attr(self, "diarization_var")
            if diar_var is None:
                return
            check = _inst_attr(self, "diarization_check")
            diar_enabled = bool(diar_var.get()) and (check is None or not check.instate(["disabled"]))
            if not diar_enabled:
                combo.state(["disabled"])
            else:
                combo.state(["!disabled"])
            label = _inst_attr(self, "diarization_speakers_label")
            if label is None:
                return
            if not diar_enabled:
                label.pack_forget()
                combo.pack_forget()
            elif not combo.winfo_manager():
                # back in front of "Time range", where build_transcribe_tab put it
                anchor = _inst_attr(self, "transcribe_time_range_label")
                where = {"before": anchor} if anchor is not None else {}
                label.pack(**rtl_layout.pack_kw(label, side="left", **where))
                combo.pack(**rtl_layout.pack_kw(combo, side="left", padx=(6, 2), **where))
        except tk.TclError:
            logger.debug("Could not sync the speakers option", exc_info=True)

    def _save_transcribe_prefs(self) -> None:
        # vad_enabled is intentionally NOT written here, same reasoning as
        # hotwords below: vad_enabled_var has no matching widget on this
        # tab (build_transcribe_tab's "vars without a matching widget are
        # simply not packed" note), so it is frozen at whatever
        # config.json held when the tab was built.
        # AdvancedDialog._save_and_close's new "Enable VAD" checkbox
        # (2026-08-15) is the real editor of cfg["vad_enabled"] now —
        # writing the stale var here would silently revert that checkbox
        # the moment the user touched the language dropdown or a checkbox
        # on this tab, the exact same clobbering bug hotwords had.
        self.app_config["word_timestamps"] = bool(self.word_timestamps_var.get())
        translate_var = _inst_attr(self, "translate_var")
        if translate_var is not None:
            self.app_config["translate_to_english"] = bool(translate_var.get())
            self._refresh_model_status()  # the CPU speed hint never suggests turbo for translation
        if _inst_attr(self, "diarization_var") is not None:
            self.app_config["diarization_enabled"] = bool(self.diarization_var.get())

        spk_var = _inst_attr(self, "diarization_speakers_var")
        if spk_var is not None:
            spk_val = spk_var.get().strip()
            if spk_val.lower() == "auto":
                self.app_config["diarization_num_speakers"] = -1
            else:
                # The underlying setting is validated when workers load config.
                # We also reuse the validation bounds configured centrally.
                try:
                    num_speakers = int(spk_val)
                    lower_bound, upper_bound = _PROJECT_KEY_RANGES.get(
                        "diarization_num_speakers", (-1, 100)
                    )
                    if not (lower_bound <= num_speakers <= upper_bound):
                        raise ValueError("Out of bounds")
                    self.app_config["diarization_num_speakers"] = num_speakers
                except ValueError:
                    logger.warning(
                        "Invalid diarization_num_speakers '%s'; falling back to Auto (-1)",
                        spk_val
                    )
                    self.app_config["diarization_num_speakers"] = -1

        # transcribe_language is intentionally NOT persisted: the picker
        # resets to "Auto" every launch (user request). The choice still
        # lives in transcribe_lang_var for the rest of the session.
        self._refresh_language_model_hint()
        # hotwords is intentionally NOT written here. hotwords_var has no
        # matching widget on this tab (see build_transcribe_tab's "vars
        # without a matching widget are simply not packed" note) — it is
        # frozen at whatever config.json held when the tab was built, and
        # AdvancedDialog._save_and_close is the only real editor of
        # cfg["hotwords"]. Writing hotwords_var's stale value here used to
        # silently clobber a hotwords edit made in Advanced the moment the
        # user touched the language dropdown or a checkbox on this tab
        # afterward — a real, confirmed data-loss bug (2026-08-15).
        try:
            save_config(self.app_config)
        except Exception as e:
            logger.exception("Failed to save transcribe preferences")
            self.log(settings_not_saved(e, f"Could not save preferences: {e}"))

    def _on_transcribe_language_changed(self) -> None:
        """The Language picker: save as any option does, then resolve the Accuracy level
        again for the new language (its Balanced or Best may be another model)."""
        self._save_transcribe_prefs()
        self._refresh_accuracy_row(language_changed=True)

    def open_advanced_dialog(self, section: str = "") -> None:
        """``section``: the English name of the "Jump to" entry to open it at."""
        from core import language_models as lm

        tiny_before = lm.startup_language(self.app_config)
        dlg = AdvancedDialog(self)
        if section:
            dlg.show_section(section)
        # Block (nested event loop) until the modal dialog closes, then re-sync
        # the Transcribe-tab engine + model pickers in case the backend,
        # model, or model folder was changed in Advanced settings.
        try:
            self.wait_window(dlg)
        except Exception:  # noqa: BLE001
            pass
        # The exit can run (and destroy the root) inside the wait_window above;
        # the resync below must not touch the destroyed pickers then.
        if getattr(self, "_closing", False):
            return
        self._pick_tinyasr_language(changed=lm.startup_language(self.app_config) != tiny_before)
        self._refresh_engine_selector()
        self._refresh_model_selector()
        self._sync_telemetry_menu()
        self._sync_offline_menu()
        self._apply_update_setting()

    def _pick_tinyasr_language(self, *, changed: bool = False) -> None:
        """Put the small engine's language in the Language box: this engine cannot run on Auto.

        ``changed``: it was just chosen in Advanced settings, so it also replaces another pick."""
        from core.language_models import startup_language

        language = startup_language(self.app_config)
        box = _inst_attr(self, "transcribe_lang_var")
        if box is not None and language != "Auto" and (changed or box.get() == "Auto"):
            box.set(language)

    def open_presets_dialog(self) -> None:
        from app.dialogs.presets import PresetsDialog

        self.wait_window(PresetsDialog(self))

    def _confirm_backend_switch(
        self,
        parent: "tk.Misc | None" = None,
        *,
        kind: str = BACKEND_SWITCH_ENGINE,
    ) -> bool:
        """True if it's safe to stop_all() workers for an engine switch.

        stop_worker() is a hard terminate (shutdown request, then
        terminate/kill), not the cooperative per-task Cancel -- so
        switching engines while a transcription is actually running can
        lose more progress than a normal Cancel would, with no warning.
        Asks first when any worker has an assigned task; returns True with
        no prompt when nothing is actually running.

        ``kind`` names what the caller is about to do (``BACKEND_SWITCH_*``: "engine",
        "model", "hardware"); each has its own whole title and question.
        """
        if kind not in _BACKEND_SWITCH_KINDS:
            raise ValueError(f"unknown backend switch kind: {kind!r}")
        svc = getattr(self, "transcription_service", None)
        if svc is None:
            return True
        busy = [w for w in svc.active_workers() if w.get("task") is not None]
        if not busy:
            return True
        from tkinter import messagebox
        title, question = backend_switch_texts(kind, len(busy))
        return messagebox.askyesno(
            title,
            question,
            parent=parent or self,
            default="no",
        )

    def _on_engine_selected(self) -> None:
        """Persist the Transcribe-tab engine pick and restart the worker so the
        new engine takes effect on the next transcription.

        The live worker snapshots ``transcribe_backend`` at spawn and the
        dispatch prefers that stale value, so a fresh worker is required for a
        switch to take effect — the same mechanism a model change uses.
        """
        from core.backends import availability as _eng

        evar = _inst_attr(self, "transcribe_engine_var")
        if evar is None:
            return
        value = _eng.engine_value_for_label(evar.get()) or _eng.FALLBACK_ENGINE
        old = str(self.app_config.get("transcribe_backend") or "")
        if value != old:
            if not self._confirm_backend_switch():
                evar.set(_eng.VALUE_TO_LABEL.get(old, evar.get()))
                self._refresh_engine_picker_labels()
                return
            changes: dict[str, Any] = {"transcribe_backend": value, "model_choice": "manual"}
            from core.backends import mlx_whisper_be

            if mlx_whisper_be.is_apple_silicon():
                # Picking Faster-Whisper (or any other engine) here is the opt-out from the
                # automatic Apple-silicon engine; picking the Apple-silicon entry opts back in.
                changes["apple_silicon_engine"] = value == "mlx_whisper"
            try:
                _save_selection(self.app_config, **changes)
            except Exception as e:  # noqa: BLE001
                logger.exception("Failed to save engine selection")
                self.log(settings_not_saved(e, f"Could not save engine selection: {e}"))
                evar.set(_eng.VALUE_TO_LABEL.get(old or _eng.FALLBACK_ENGINE, evar.get()))
                self._refresh_engine_picker_labels()
                return
            App._dismiss_low_memory_warning(self)
            try:
                self.transcription_service.stop_all()
            except Exception as e:  # noqa: BLE001
                self.log(f"Could not restart the transcription worker: {e}")
            self.log(
                f"Transcription engine set to {value}. "
                "It will be used on the next transcription."
            )
            self._refresh_network_log_window()
        self._pick_tinyasr_language()
        self._refresh_engine_status()
        self._sync_model_picker_for_engine()
        self._refresh_language_model_hint()

    def _refresh_engine_status(self) -> None:
        """Update the Transcribe-tab engine readiness line for the current pick.

        Paints an immediate cheap/neutral line synchronously (so startup and
        selection never block), then kicks off the REAL readiness probe
        (``deep=True`` — genuinely checks installs, model presence, keys) on
        a short-lived background thread via :meth:`probe_engine_status`. This
        keeps the UI responsive even when a heavy native-lib import is slow.
        """
        var = getattr(self, "engine_status_var", None)
        if var is None:
            return
        try:
            from core.backends import availability as _eng

            evar = _inst_attr(self, "transcribe_engine_var")
            label = evar.get() if evar is not None else ""
            value = _eng.engine_value_for_label(label) or self.app_config.get(
                "transcribe_backend"
            )
            value = _eng.normalise_engine(value)

            # 1) Immediate, cheap, non-blocking paint — "Checking…" so the
            #    user sees something right away while the real probe runs.
            var.set(_("Checking…"))
            lbl = getattr(self, "engine_status_label", None)
            if lbl is not None:
                try:
                    lbl.configure(foreground=tokens.themed(tokens.TEXT_MUTED))
                except Exception:  # noqa: BLE001
                    pass

            # 2) Real probe on a daemon thread — never blocks the UI thread.
            seq = int(getattr(self, "_engine_status_seq", 0)) + 1
            self._engine_status_seq = seq

            def _on_result(st: Any, _seq: int = seq) -> None:
                self._engine_status_answered = _seq
                self._apply_engine_status(value, st)

            self.probe_engine_status(value, _on_result)
            # 3) Report an inconclusive check if the background queue or
            #    child takes too long. A late real result still replaces it.
            self.after(
                self._ENGINE_PROBE_FALLBACK_MS,
                lambda: self._engine_status_fallback(seq, value),
            )
        except Exception:  # noqa: BLE001
            try:
                var.set("")
            except Exception:  # noqa: BLE001
                pass

    # How long the Transcribe-tab status line waits for the deep engine probe
    # before reporting that readiness could not be confirmed.
    _ENGINE_PROBE_FALLBACK_MS = 15000
    _ENGINE_PROBE_UNCONFIRMED = N_("Could not check engine readiness. Reopen the app to try again.")
    # Generation of the last status refresh / of the last probe that answered.
    _engine_status_seq: int = 0
    _engine_status_answered: int = 0

    def _engine_status_fallback(self, seq: int, value: str) -> None:
        """Replace a still-pending "Checking…" with an inconclusive result."""
        if seq != getattr(self, "_engine_status_seq", 0):
            return  # a newer refresh owns the line
        if getattr(self, "_engine_status_answered", 0) >= seq:
            return  # the real probe already answered
        var = getattr(self, "engine_status_var", None)
        if var is None:
            return
        try:
            if var.get() != _("Checking…"):
                return
            from core.backends import availability as _eng

            st = _eng.EngineStatus(value, False, translate(App._ENGINE_PROBE_UNCONFIRMED))
            logger.warning(
                "Engine readiness probe for %s did not answer in %.0f s; "
                "showing an inconclusive result.",
                value, self._ENGINE_PROBE_FALLBACK_MS / 1000,
            )
            var.set(_eng.format_engine_status(st))
            lbl = getattr(self, "engine_status_label", None)
            if lbl is not None:
                lbl.configure(foreground=tokens.themed(tokens.WARNING_TEXT))
        except Exception:  # noqa: BLE001 -- a status line must never raise
            logger.exception("Engine status fallback failed")

    def probe_engine_status(
        self,
        value: str,
        on_result: Callable[[Any], None],
        *,
        cfg: Mapping[str, Any] | None = None,
    ) -> None:
        """Wait for the isolated engine probe off-thread; ``on_result`` runs on Tk.

        Shared by the Transcribe-tab status line and the Advanced dialog's
        warning row so the isolation and fallback logic exist in exactly
        one place. ``on_result`` is always dispatched through
        :meth:`post_to_main` — never called on the probe thread.

        ``cfg`` overrides the snapshot the probe reads (the Advanced dialog
        passes its own live, not-yet-saved field values here so a credential
        typed but not Saved is reflected immediately instead of showing this
        app's last-saved config). Defaults to ``self.app_config`` — the
        Transcribe tab has no separate live-edit layer, so it never needs to
        pass this.
        """
        from core.backends import availability as _eng

        cfg_snapshot = dict(cfg) if cfg is not None else dict(self.app_config)
        ticket_field = "_advanced_engine_probe_ticket" if cfg is not None else "_engine_probe_ticket"
        ticket = object()
        setattr(self, ticket_field, ticket)

        def current() -> bool:
            return getattr(self, ticket_field) is ticket

        def _probe() -> None:
            try:
                st = _eng.isolated_engine_status(value, cfg_snapshot, current=current)
            except Exception:  # noqa: BLE001 - a stalled or crashed probe gives no deep verdict
                if not current():
                    return
                logger.debug("Isolated engine probe did not complete", exc_info=True)
                st = _eng.EngineStatus(value, False, translate(App._ENGINE_PROBE_UNCONFIRMED))
            if current():
                self.post_to_main(lambda: on_result(st) if current() else None)

        threading.Thread(target=_probe, daemon=True).start()

    def _engine_picker_options(self) -> "list[Any]":
        """Readiness-aware engine picker options, cached deep results applied.

        Cheap probes only (never imports a heavy backend on the UI thread);
        any engine that has been deep-probed before contributes its cached
        result so its "unavailable" marker can't flip back.
        """
        from core.backends import availability as _eng

        return _eng.engine_options(
            self.app_config,
            deep=False,
            statuses=_inst_attr(self, "_engine_deep_statuses"),
        )

    def _refresh_engine_picker_labels(self) -> None:
        """Re-render the engine combobox labels with availability markers.

        Keeps the current pick selected by VALUE (never by label text) while
        the labels round-trip through the display/parse helpers, so a label
        gaining or losing its marker can't change which engine is selected.
        Disables the whole control only when no engine has a usable path —
        the documented fallback for a picker whose entries can't be greyed
        individually.
        """
        combo = _inst_attr(self, "transcribe_engine_combo")
        if combo is None:
            return
        try:
            from core.backends import availability as _eng

            options = self._engine_picker_options()
            from app.widgets.tabs import combo_width

            labels = [o.display_label for o in options]
            # The refreshed labels can carry the "⚠" mark: size the box again.
            combo.configure(values=labels, width=combo_width(labels))
            combo.configure(
                state="readonly" if any(not o.blocked for o in options) else "disabled"
            )
            evar = _inst_attr(self, "transcribe_engine_var")
            if evar is None:
                return
            current_value = _eng.engine_value_for_label(evar.get())
            if current_value is None:
                current_value = _eng.normalise_engine(
                    self.app_config.get("transcribe_backend")
                )
            for opt in options:
                if opt.value == current_value:
                    if evar.get() != opt.display_label:
                        evar.set(opt.display_label)
                    break
        except Exception:  # noqa: BLE001
            logger.debug("Could not refresh engine picker labels", exc_info=True)

    def _apply_engine_status(self, probed_value: str, st: Any) -> None:
        """Apply a background-probed ``EngineStatus`` to the status label.

        Runs on the Tk main thread (posted via :meth:`post_to_main`). Drops
        the result if the user switched engines mid-probe (stale-race guard)
        or if the widgets were destroyed in the meantime (shutdown guard).
        Also caches the verdict and refreshes the picker markers, so an
        engine that turns out to be blocked is marked before the user can
        commit to it.
        """
        try:
            from core.backends import availability as _eng

            var = getattr(self, "engine_status_var", None)
            lbl = getattr(self, "engine_status_label", None)
            if var is None:
                return
            if lbl is not None:
                try:
                    if not lbl.winfo_exists():
                        return
                except Exception:  # noqa: BLE001
                    return

            evar = _inst_attr(self, "transcribe_engine_var")
            current_label = evar.get() if evar is not None else ""
            current_value = _eng.normalise_engine(
                _eng.engine_value_for_label(current_label)
                or self.app_config.get("transcribe_backend")
            )
            if current_value != probed_value:
                return  # stale — the user picked a different engine meanwhile

            cache = _inst_attr(self, "_engine_deep_statuses")
            if cache is not None:
                cache[probed_value] = st
            self._refresh_engine_picker_labels()

            if st.ready:
                color = tokens.themed(tokens.SUCCESS_TEXT)
            else:
                color = tokens.themed(tokens.WARNING_TEXT)
            var.set(_eng.format_engine_status(st))
            if lbl is not None:
                try:
                    lbl.configure(foreground=color)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass

    def _refresh_engine_selector(self) -> None:
        """Re-sync the Transcribe-tab engine picker to the saved backend (e.g.
        after the Advanced dialog changed it), then refresh the status line."""
        evar = _inst_attr(self, "transcribe_engine_var")
        if evar is None:
            return
        # The Advanced dialog may have changed credentials or installed a
        # backend, so cached deep verdicts are no longer trustworthy.
        cache = _inst_attr(self, "_engine_deep_statuses")
        if cache is not None:
            cache.clear()
        try:
            from core.backends import availability as _eng

            value = _eng.normalise_engine(self.app_config.get("transcribe_backend"))
            options = self._engine_picker_options()
            label = next(
                (o.display_label for o in options if o.value == value), None
            )
            if label and label != evar.get():
                evar.set(label)
        except Exception:  # noqa: BLE001
            pass
        self._refresh_engine_status()
        self._sync_model_picker_for_engine()

    def _on_model_selected(self, choice: str = "manual") -> None:
        """Persist the Transcribe-tab Whisper-model pick and restart the
        worker so the new model takes effect on the next transcription.

        Mirrors _on_engine_selected: the live worker snapshots the model at
        spawn, so rewriting cfg alone would leave the OLD model loaded until
        the process happened to restart. Same rewrite AdvancedDialog's model
        picker does in _save_and_close (cfg["whisper_model"] + cfg["model"]
        + cfg["model_path"]), just triggered from this tab's combobox
        instead of a Save button.
        """
        from core.model_manager import (
            DEFAULT_MODEL_SLUG,
            catalog_resolve_entry,
            general_whisper_model,
        )

        mvar = getattr(self, "transcribe_model_var", None)
        label_to_slug = getattr(self, "_transcribe_model_label_to_slug", None)
        if mvar is None or not label_to_slug:
            return
        new_slug = label_to_slug.get(mvar.get() or "", DEFAULT_MODEL_SLUG)
        old_slug = str(self.app_config.get("whisper_model") or DEFAULT_MODEL_SLUG)
        if new_slug == old_slug:
            return
        entry = catalog_resolve_entry(self.app_config, new_slug)
        if entry is None:
            self.log(for_details(f"Unknown model slug {new_slug!r}; keeping current model."))
            return
        # stop_all() below is a hard stop: never kill a running transcription
        # without asking (the engine picker already asked; this one did not).
        previous = task_settings.model_selection(self.app_config)
        if not self._confirm_backend_switch(kind=BACKEND_SWITCH_MODEL):
            slug_to_label = {s: lbl for lbl, s in label_to_slug.items()}
            mvar.set(slug_to_label.get(old_slug, mvar.get()))
            return
        # A legacy installation may live outside the standard hub layout.
        # Remember its override across picker changes while files are waiting.
        from core.hub import model_weights_present

        paths = self.__dict__.setdefault("_queue_model_paths", {})
        if any(t.status == "waiting" for t in _inst_attr(self, "queue", ())):
            hub = self.app_config.get("hub_folder")
            old = self.app_config.get("model")
            old_name = old.get("name") if isinstance(old, dict) else None
            old_name = old_name or (catalog_resolve_entry(self.app_config, old_slug) or {}).get("name")
            paths[hub, old_slug, str(old_name)] = self.app_config.get("model_path")
        else:
            paths.clear()
        path = paths.get((self.app_config.get("hub_folder"), new_slug, str(entry.get("name"))))
        try:
            _save_selection(self.app_config, whisper_model=new_slug, model=entry,
                            model_path=path if path and model_weights_present(path) else "",
                            model_choice=choice)
        except Exception as e:  # noqa: BLE001
            logger.exception("Failed to save model selection")
            self.log(settings_not_saved(e, f"Could not save model selection: {e}"))
            mvar.set(next((label for label, slug in label_to_slug.items() if slug == old_slug), mvar.get()))
            return
        # Only a successful local picker change renews approval. Keep the
        # dispatch guard for other engines, restricted models and fixed jobs.
        if (_model_selection(self)[0] == "faster_whisper"
                and all(general_whisper_model(self.app_config, slug) for slug in (old_slug, new_slug))):
            selected = task_settings.model_selection(self.app_config)
            for task in _inst_attr(self, "queue", ()):
                if (task.status == "waiting" and getattr(task, "follows_model_picker", False)
                        and task.queue_selection == previous and not task.resume and task.task_settings is None):
                    task.queue_selection = selected
        App._dismiss_low_memory_warning(self)
        try:
            self.transcription_service.stop_all()
        except Exception as e:  # noqa: BLE001
            self.log(f"Could not restart the transcription worker: {e}")
        self.log(
            f"Whisper model changed to {new_slug}. It will be used on the "
            "next transcription."
        )
        self._refresh_model_status()
        self._sync_translate_option()
        self._refresh_language_model_hint()
        self._refresh_accuracy_row()

    def _sync_model_picker_for_engine(self) -> None:
        """Grey out the Whisper-model picker when the picked engine can't use it.

        The model catalog only drives the Faster-Whisper engine; whisper.cpp,
        NVIDIA Parakeet and the two cloud engines each use their own model.
        Leaving this picker live under those engines invited the user to
        "change" a model the next transcription would silently ignore — the
        unusable-combination class this feature greys out.
        """
        warned = _inst_attr(self, "_low_memory_selection")
        if warned is not None and warned != _model_selection(self):
            self._dismiss_low_memory_warning()
        combo = _inst_attr(self, "transcribe_model_combo")
        if combo is None:
            return
        try:
            active = self._engine_uses_whisper_model()
            combo.configure(state="readonly" if active else "disabled")
            advisor = _inst_attr(self, "transcribe_model_advisor_btn")
            if advisor is not None:
                advisor.state(["!disabled"] if active else ["disabled"])
        except Exception:  # noqa: BLE001
            logger.debug("Could not sync the model picker state", exc_info=True)
        sync_languages = _inst_attr(self, "sync_transcribe_languages")
        if sync_languages is not None:
            sync_languages()
        self._refresh_model_status()
        self._sync_translate_option()
        self._refresh_language_model_hint()
        self._refresh_accuracy_row()

    def _refresh_accuracy_row(self, *, language_changed: bool = False) -> None:
        """Redraw the Transcribe tab's Accuracy row (core/accuracy.py).

        The choice shows the level whose model is the saved one, or "Custom (current
        setting)" when none has it, each with what it costs; the note under More options
        names the model. While another engine is picked (its model is not Whisper's) its
        name stands in place of the choice. After a
        language change the level a person picked in this session is resolved again for
        the new language, which may switch the model (the note says what downloads); a
        level that was only shown, a Custom model and a running job are never touched.
        """
        choices = _inst_attr(self, "transcribe_accuracy_choice")
        var = _inst_attr(self, "transcribe_accuracy_var")
        note_var = _inst_attr(self, "transcribe_accuracy_note_var")
        if choices is None or var is None or note_var is None:
            return
        from core import accuracy as _acc
        from core.backends import availability as _eng
        from core.model_manager import (
            DEFAULT_MODEL_SLUG, approx_download_size_text, model_downloaded, selected_model_downloaded,
        )

        language = self._selected_transcribe_language()
        slug = str(self.app_config.get("whisper_model") or DEFAULT_MODEL_SLUG).strip()
        uses_model = self._engine_uses_whisper_model()
        from core import language_models as _lm
        if uses_model and self.__dict__.get("_accuracy_checking"):
            return  # the row keeps the picked level until the GPU answer comes
        computer = self._this_computer()
        translate = bool(self.app_config.get("translate_to_english"))
        choice = self.__dict__.get("_accuracy_choice")
        picked = self.__dict__.get("_accuracy_picked_level")
        if uses_model and language_changed and picked is not None and not self._transcribing_now():
            wanted = _acc.model_for_level(language, picked, computer, translate=translate)
            if wanted != slug and self._switch_transcribe_model(wanted):
                return  # _on_model_selected redrew the row for the new model
        pick = _inst_attr(self, "transcribe_accuracy_pick")
        link = _inst_attr(self, "transcribe_accuracy_check_link")
        engine_note = _inst_attr(self, "transcribe_engine_note")
        try:
            # A language model names itself on its own line; the engine's name reads like another model.
            named = not uses_model and _lm.active(self.app_config) is not None
            if engine_note is not None and (uses_model or named) and engine_note.winfo_manager():
                engine_note.pack_forget()
            if not uses_model:
                self._accuracy_choice = None
                value = _eng.normalise_engine(self.app_config.get("transcribe_backend"))
                note_var.set("")
                if engine_note is not None and not named:
                    self.transcribe_engine_note_var.set(_(
                        "Engine: {name} (change in Advanced settings)", name=_eng.VALUE_TO_LABEL.get(value, value)))
                    if not engine_note.winfo_manager():
                        engine_note.pack(**rtl_layout.pack_kw(engine_note, side="left"))
                if pick is not None:
                    pick.pack_forget()
                if link is not None:
                    link.pack_forget()
                return
            picks = _acc.models_by_level(language, computer, translate=translate)
            level = choice if choice in picks and picks[choice] == slug else _acc.level_for_model(
                slug, language, computer, translate=translate)
            self._accuracy_choice = level
            if level is None and not language_changed:
                self._accuracy_picked_level = None  # a model picked in Advanced settings
            labels = dict(self.__dict__.get("_transcribe_accuracy_label_to_level") or {})
            level_to_label = {lvl: lbl for lbl, lvl in labels.items()}
            # None of the three: the model's own name, short enough for a radio button.
            custom = short_model_name(self.app_config, slug)
            meaning = {"fast": _("Fastest"), "best": _("Most accurate")}

            def caption(first: str, model_slug: str, ready: bool) -> str:
                if ready:
                    second = _("Already downloaded.")
                elif text := localize_size_text(approx_download_size_text(self.app_config, model_slug)):
                    second = _("Needs a one-time download ({size}).", size=text)
                else:
                    second = _("Needs a one-time download.")
                return display(first + " · " + second) if first else second

            ready = selected_model_downloaded(self.app_config)
            # One model under two names would be a choice between nothing.
            same = "balanced" if picks["balanced"] == picks["best"] else None
            options = [
                (label, caption(meaning.get(name, ""), picks[name],
                                ready if picks[name] == slug else model_downloaded(self.app_config, picks[name])))
                for label, name in labels.items() if name in picks and name != same
            ]
            if level is None:
                options.append((custom, caption(_("Custom (current setting)"), slug, ready)))
            choices.show(options)
            shown = level_to_label.get("best" if same and level == same else level or "", custom)
            if var.get() != shown:
                var.set(shown)
            model = short_model_name(self.app_config, slug)
            size = localize_size_text(approx_download_size_text(self.app_config, slug))
            if ready:
                note = _("{model} model: already downloaded", model=model)
            elif size:
                note = _("{model} model: {size} download on first use", model=model, size=size)
            else:
                note = _("{model} model: downloads on first use", model=model)
            note_var.set(note)
            if pick is not None and not pick.winfo_manager():
                pick.pack(**rtl_layout.pack_kw(pick, side="left"))
            if link is not None and not link.winfo_manager():
                link.pack(**rtl_layout.pack_kw(link, side="left", padx=(12, 8)))
        except Exception:  # noqa: BLE001
            logger.debug("Could not redraw the Accuracy row", exc_info=True)

    def _this_computer(self) -> "_hw.Computer":
        gpu = self._gpu_answer()
        return _hw.Computer(
            float(self.__dict__.get("_accuracy_ram_gb") or 0.0),
            int(self.__dict__.get("_accuracy_cores") or 0),
            # The answer of an earlier session, so that Best still names the model it stood for then.
            self.app_config.get("large_model_gpu") if gpu is None else gpu,
        )

    def _gpu_answer(self) -> bool | None:
        """Whether Large v3 fits the GPU, as far as this session knows; None = nobody looked yet."""
        gpu = _hw.large_model_gpu(None, self.app_config)
        return self.__dict__.get("_accuracy_gpu") if gpu is None else gpu

    def _remember_gpu(self, status: _hw.CudaStatus) -> None:
        """Keep a fresh look at the GPU, so that Best means the same model after a restart."""
        self._accuracy_gpu = _hw.runs_on_gpu("large-v3", status)
        if status.inconclusive or _hw.large_model_gpu(None, self.app_config) is not None:
            return
        try:
            _save_selection(self.app_config, large_model_gpu=self._accuracy_gpu)
        except Exception:  # noqa: BLE001 - it is looked up again in the next session
            logger.warning("Could not save the answer about the GPU", exc_info=True)

    def _check_gpu_for_accuracy(self) -> None:
        """Look at the GPU off the Tk thread, then apply the level picked in the row."""
        if self.__dict__.get("_accuracy_checking"):
            return
        self._accuracy_checking = True
        self.transcribe_accuracy_note_var.set(_("Checking this computer…"))

        def done(status: _hw.CudaStatus) -> None:
            self._accuracy_checking = False
            self._remember_gpu(status)
            if self._engine_uses_whisper_model():
                self._on_accuracy_selected()

        self._run_input_check(_hw.isolated_cuda_status, done)

    def _on_accuracy_selected(self) -> None:
        """Pick the level's model for the current language exactly as the Model picker
        does (config rewrite + worker restart, see _on_model_selected); a declined
        "stop the running job?" leaves the model and the row as they were."""
        var = _inst_attr(self, "transcribe_accuracy_var")
        labels = self.__dict__.get("_transcribe_accuracy_label_to_level") or {}
        if var is None:
            return
        level = labels.get(var.get())
        if level is not None:
            from core import accuracy as _acc
            from core.model_manager import DEFAULT_MODEL_SLUG

            language = self._selected_transcribe_language()
            computer = self._this_computer()
            translate = bool(self.app_config.get("translate_to_english"))
            wanted = _acc.model_for_level(language, level, computer, translate=translate)
            if self._gpu_answer() is None and len({
                    _acc.model_for_level(language, level, replace(computer, gpu=fits), translate=translate)
                    for fits in (True, False)}) > 1:
                self._check_gpu_for_accuracy()
                return
            # Remembered before the switch, so the redraw keeps this level when two
            # levels share a model (a small computer where every level is Small).
            previous_choice = self.__dict__.get("_accuracy_choice")
            previous_pick = self.__dict__.get("_accuracy_picked_level")
            self._accuracy_choice = level
            self._accuracy_picked_level = level
            current = str(self.app_config.get("whisper_model") or DEFAULT_MODEL_SLUG).strip()
            if wanted != current and not self._switch_transcribe_model(wanted):
                self._accuracy_choice = previous_choice
                self._accuracy_picked_level = previous_pick
        self._refresh_accuracy_row()

    def _transcribing_now(self) -> bool:
        """True while any worker has a task: a language change then never asks to stop it."""
        svc = getattr(self, "transcription_service", None)
        try:
            return svc is not None and any(w.get("task") is not None for w in svc.active_workers())
        except Exception:  # noqa: BLE001
            return False

    def open_model_advisor(self) -> None:
        """Transcribe tab "Check this computer": suggest models for this hardware."""
        try:
            from app.dialogs.model_advisor import open_model_advisor

            open_model_advisor(self, self)
        except Exception as e:  # noqa: BLE001
            logger.exception("Model advisor failed to open")
            self.log(f"Could not open the model advisor: {e}")

    def _engine_uses_whisper_model(self) -> bool:
        """True while the picked engine actually uses the Whisper-model
        catalog (Faster-Whisper, and the Apple-silicon engine, which maps the same slugs)."""
        from core.backends import availability as _eng

        evar = _inst_attr(self, "transcribe_engine_var")
        label = evar.get() if evar is not None else ""
        value = _eng.engine_value_for_label(label)
        if value is None:
            value = _eng.normalise_engine(self.app_config.get("transcribe_backend"))
        return _eng.uses_whisper_catalog(value)

    def _model_picker_disabled_reason(self) -> str:
        """Hover text while the model picker is greyed out; "" when active.

        Wired through ``bind_tooltip`` as a callable so it always describes
        the engine that is picked *now*.
        """
        combo = _inst_attr(self, "transcribe_model_combo")
        if combo is None:
            return ""
        try:
            if str(combo.cget("state")) != "disabled":
                return ""
        except Exception:  # noqa: BLE001
            return ""
        from core.backends import availability as _eng

        evar = _inst_attr(self, "transcribe_engine_var")
        label = evar.get() if evar is not None else ""
        value = _eng.engine_value_for_label(label)
        if value is None:
            value = _eng.normalise_engine(self.app_config.get("transcribe_backend"))
        engine_label = _eng.VALUE_TO_LABEL.get(value, value)
        return _(
            "The {engine} engine uses its own model. This picker only "
            "applies to the Faster-Whisper engine, so a change here would "
            "have no effect.", engine=engine_label,
        )

    def _withdraw_model_required(self) -> None:
        """Take "Model is required" off the screen once the picked engine has its model."""
        said = _("Model is required")
        status, bar = _inst_attr(self, "status_var"), _inst_attr(self, "status_bar")
        if (status is None or status.get() != said) and (
                bar is None or (bar.message != said and said not in bar.problems)):
            return
        if not self._model_bytes_present():
            return
        if status is not None and status.get() == said:
            status.set("")
        if bar is not None:
            bar.withdraw(said)

    def _refresh_model_status(self) -> None:
        """Update the Transcribe-tab model-downloaded status line.

        A plain on-disk existence check (core.model_manager.selected_model_downloaded)
        -- cheap and import-free, unlike _refresh_engine_status's deep probe,
        so this runs synchronously on the main thread with no background
        thread needed. While the picker is disabled (non-Faster-Whisper
        engine), says so instead of pretending the model still matters.
        """
        var = _inst_attr(self, "model_status_var")
        if var is None:
            return
        try:
            self._withdraw_model_required()
            if not self._engine_uses_whisper_model():
                var.set(_("Only used by Faster-Whisper"))
                return

            from core.model_manager import DEFAULT_MODEL_SLUG, selected_model_downloaded

            slug = str(self.app_config.get("whisper_model") or DEFAULT_MODEL_SLUG)
            if selected_model_downloaded(self.app_config):
                text = _("✓ Downloaded")
            else:
                text = _("Downloads automatically on first use")
            # The picker's own labels already say "[needs download]", so on a slow
            # CPU the narrow status line carries the speed hint instead.
            var.set(self._cpu_speed_hint(slug) or text)
        except Exception:  # noqa: BLE001
            try:
                var.set("")
            except Exception:  # noqa: BLE001
                pass

    def _cpu_speed_hint(self, slug: str) -> str:
        """"Faster on this CPU: …" once a worker has reported the CPU and ``slug`` has a
        lighter twin (core.hardware.faster_cpu_model); "" otherwise. The log gets the
        full sentence once per model and session."""
        if not self.__dict__.get("_runs_on_cpu"):
            return ""
        from core import hardware as _hw
        from core.model_manager import MODEL_REGISTRY

        pick = _hw.faster_cpu_model(
            slug, translate=bool(self.app_config.get("translate_to_english")),
        )
        if pick is None:
            return ""
        faster, ratio = pick
        name = str(MODEL_REGISTRY[faster]["label"]).split(" — ")[0]
        logged: set[str] = self.__dict__.setdefault("_cpu_speed_hint_logged", set())
        if slug not in logged:
            logged.add(slug)
            self.log(_(
                "Transcription runs on the CPU here, where the {model} model takes about "
                "twice as long as the audio. {faster} is about {ratio}x faster with nearly "
                "the same accuracy: pick it in Advanced settings, or use Check this computer "
                "on the Transcribe tab.",
                model=slug, faster=name, ratio=f"{ratio:.1f}",
            ))
        return _("Faster on this CPU: {model} (about {ratio}x)", model=name, ratio=f"{ratio:.1f}")

    def _translate_unsupported_reason(self) -> str:
        """One-line reason the English-translation option cannot run with the
        engine picked on the Transcribe tab and the saved model; "" when it can."""
        from core.backends import availability as _eng
        from core.translate_task import unsupported_reason

        evar = _inst_attr(self, "transcribe_engine_var")
        label = evar.get() if evar is not None else ""
        value = _eng.engine_value_for_label(label)
        if value is None:
            value = _eng.normalise_engine(self.app_config.get("transcribe_backend"))
        reason = unsupported_reason(dict(self.app_config, transcribe_backend=value))
        return translate(reason) if reason else ""

    def _transcribe_translation_warning(self) -> str:
        if _lan_destination(self):
            # The last known model may have changed. Check the live selection before upload.
            return ""
        return self._translate_unsupported_reason()

    def _sync_translate_option(self) -> None:
        """Grey out the "English translation" checkbox where Whisper cannot
        translate (other engines, turbo and English-only models); the reason
        is its hover text."""
        check = _inst_attr(self, "translate_check")
        if check is None:
            return
        try:
            check.state(["disabled"] if App._transcribe_translation_warning(self) else ["!disabled"])
        except Exception:  # noqa: BLE001
            logger.debug("Could not sync the translate option", exc_info=True)

    def _language_label(self, code: str) -> str:
        """Shown (translated) name of a Whisper language code, e.g. "fa" -> "Persian"."""
        from app.domain.languages import SUBTITLE_LANGUAGES, subtitle_language_label
        from core.language_models import normalize
        name = next((n for n, c in SUBTITLE_LANGUAGES if normalize(c) == code), code)
        return subtitle_language_label(name)

    def _refresh_language_model_hint(self) -> None:
        """Show or hide the Transcribe tab's "a better model for <language>" line (ADR 0015, 0026).

        Offers a one-language model when the picked language (on Auto: the one the last finished
        file turned out to be in) has one that is not in use, and the way back while one is in use.
        """
        if distribution.is_store_build():
            return
        row = _inst_attr(self, "language_model_row")
        var = _inst_attr(self, "language_model_hint_var")
        button = _inst_attr(self, "language_model_button")
        if row is None or var is None or button is None:
            return
        from core import language_models as lm
        from core.language_model_fetch import missing_download_gb
        widgets = [(row, var, button)]
        alternative = _inst_attr(self, "language_model_alternative")
        if alternative:
            widgets.append(alternative)
        anchor = _inst_attr(self, "language_model_anchor")
        # The paired computer uses its own model, and the row this line follows is hidden then.
        actions = [] if _inst_attr(self, "_lan_selected") else self._language_model_suggestions()
        self._language_model_actions = actions
        dismiss_buttons = _inst_attr(self, "language_model_dismiss_buttons") or []
        for slot, (row, var, button) in enumerate(widgets):
            if slot >= len(actions):
                row.pack_forget()
                continue
            kind, model = actions[slot]
            language = self._language_label(model.language)
            if model.engine in lm.SMALL_ENGINES:
                from .dialogs.advanced import kirinki_source, tinyasr_offer, tinyasr_source

                if kind == "offer":
                    kirinki = model.engine == lm.ENGINE_KIRINKI
                    source = kirinki_source if kirinki else tinyasr_source
                    var.set(display(tinyasr_offer(kirinki=kirinki) + "\n" + source(model.language)))
                    button.configure(text=_("Use it"))
                else:
                    name = lm.KIRINKI_LABEL if model.engine == lm.ENGINE_KIRINKI else "TinyASR · Telegram"
                    var.set(display(name + " · " + language))
                    button.configure(text=self._switch_back_text())
            elif kind == "offer":
                var.set(_("A better model for {language} is available: {name} (about {size} GB).",
                          language=language, name=model.name, size=f"{model.size_gb:.1f}"))
                button.configure(text=_("Use it"))
            else:
                text = _("{name} writes {language} only, whatever language is picked.",
                         name=model.name, language=language)
                if missing := missing_download_gb(model):
                    text += " " + _("Needs a one-time download ({size}).",
                                    size=localize_size_text(f"about {missing:.1f} GB"))
                var.set(display(text))
                button.configure(text=self._switch_back_text())
            if slot < len(dismiss_buttons):
                if kind == "offer":
                    dismiss = dismiss_buttons[slot]
                    dismiss.pack(**rtl_layout.pack_kw(dismiss, side="left", padx=(6, 0)))
                else:
                    dismiss_buttons[slot].pack_forget()
            if not row.winfo_manager():
                row.pack(fill="x", pady=(6, 0), after=anchor)
            anchor = row

    def _switch_back_text(self) -> str:
        from core import language_models as lm
        return _("Back to Whisper") if lm.previous_is_whisper(self.app_config) else _("Switch back")

    def _language_model_suggestions(self):
        from core import language_models as lm

        language = self._selected_transcribe_language()
        actions = lm.suggestions(self.app_config, language or _inst_attr(self, "_finished_language"))
        # The small engines require an explicit language. Never offer it on Auto, even after Persian.
        if not language:
            return [(kind, row) for kind, row in actions if kind == "leave" or row.engine not in lm.SMALL_ENGINES]
        current = lm.active(self.app_config)
        if current is not None and current.engine == lm.ENGINE_KIRINKI:
            # The same archive covers every Kirinki language.
            current_pick = lm.KIRINKI_MODELS.get(lm.kirinki_language(language), current)
            return [(kind, current_pick if kind == "leave" else row) for kind, row in actions]
        picked = lm.TINY_MODELS.get(lm.tiny_language(language))
        if picked is not None and current is not None and current.engine == lm.ENGINE_TINY:
            from core.backends import tinyasr

            # The picked language is the one that runs: with its model here there is nothing to offer.
            if (tinyasr.folder() / f"{lm.TINY_LANGUAGES[picked.language].model}.tzf.gz").is_file():
                actions = [action for action in actions if action[1].engine != lm.ENGINE_TINY]
                actions.insert(1, ("leave", picked))
        return actions

    def note_finished_language(self, task: Any) -> None:
        """A finished file turned out to be in a language: offer its better model, if any (ADR 0026)."""
        language = str(getattr(task, "detected_language", "") or "")
        try:
            sure = float(getattr(task, "language_probability", 0.0) or 0.0) >= 0.5
        except (TypeError, ValueError):
            sure = False
        if language and sure and not getattr(task, "no_speech", False) and not getattr(task, "languages", None):
            self._finished_language = language
        # Always: the line may still name a download that this job has made.
        self._refresh_language_model_hint()

    def _dismiss_language_model(self, slot: int = 0) -> None:
        """"Dismiss" on an offer: this model is not offered again; the model list still has it."""
        from core import language_models as lm
        actions = _inst_attr(self, "_language_model_actions") or []
        if 0 <= slot < len(actions) and actions[slot][0] == "offer":
            saved = self.app_config.get(lm.DISMISSED_KEY)
            self.app_config[lm.DISMISSED_KEY] = [
                *(saved if isinstance(saved, list) else []), actions[slot][1].model]
            try:
                save_config(self.app_config)
            except Exception as e:  # noqa: BLE001 - at worst the offer comes back after a restart
                logger.exception("Failed to save the dismissed language model offer")
                self.log(settings_not_saved(e, f"Could not save the dismissed offer: {e}"))
        self._refresh_language_model_hint()

    def _on_language_model_button(self, slot: int = 0, *, prepared: bool = False) -> None:
        """"Use it" / "Back to Whisper" on the language-model line: confirm, rewrite the engine and
        model keys, restart the worker, and re-sync the pickers."""
        from core import language_models as lm
        # Recompute: the config may have changed since the line was drawn (Advanced settings).
        actions = self._language_model_suggestions()
        if actions != _inst_attr(self, "_language_model_actions") or not 0 <= slot < len(actions):
            self._refresh_language_model_hint()
            return
        kind, model = actions[slot]
        language = self._language_label(model.language)
        if kind == "offer" and model.engine in lm.SMALL_ENGINES and not prepared:
            from .dialogs.advanced import tinyasr_files

            def select_download() -> None:
                if actions == _inst_attr(self, "_language_model_actions"):
                    self._on_language_model_button(slot, prepared=True)

            if model.engine == lm.ENGINE_KIRINKI:
                tinyasr_files(self, model.language, select_download, kirinki=True)
            else:
                tinyasr_files(self, model.language, select_download)
            return
        if kind == "offer" and model.engine not in lm.SMALL_ENGINES:
            # Only the first paragraph, the question: the figures, their address and the licence are
            # English expert text and stand in README.md (the table of language models).
            text = _(
                "Use {name} for {language}?\n\n"
                "These results were measured outside this app.\n{claim}\n{source}\n\n"
                "The next transcription downloads about {size} GB from huggingface.co/{repo}. "
                "The licence is {licence}.",
                name=model.name, language=language, claim="", size="", repo="", licence="", source="",
            ).split("\n\n", 1)[0]
            text += "\n\n" + _("Downloads once on first use ({size}).",
                               size=localize_size_text(f"about {model.size_gb:.1f} GB"))
            if model.notices:  # terms of its own: the licence and where they are
                text += "\n" + "\n".join((model.licence, *model.notices))
            text += "\n\n" + _(
                "It writes {language} only, whatever language is picked: pick {button} for "
                "other languages.", language=language, button=self._switch_back_text())
            if model.engine == lm.ENGINE_TRANSFORMERS:
                text += " " + _(
                    "It runs on the local transformers engine, which installs once the first "
                    "time (about 1 GB more), gives no word-level timestamps and ignores the "
                    "Whisper options (hot words, prompt).")
            if not messagebox.askyesno(_("Model for {language}", language=language), display(text),
                                       parent=self):
                return
        if not self._confirm_backend_switch(kind=BACKEND_SWITCH_MODEL):
            return
        # Only top-level keys change. Keep LoadedConfig's merge baseline and
        # leave the live choice and its worker alone until the save succeeds.
        candidate = self.app_config.copy()
        if kind == "offer":
            lm.apply_language_model(candidate, model)
        else:
            lm.restore_previous(candidate)
        try:
            save_config(candidate)
        except Exception as e:
            logger.exception("Failed to save the language model choice")
            show_error(self, _("Settings not saved"), str(e))
            return
        for key in ("transcribe_backend", "whisper_model", "model", "model_path",
                    "nvidia_asr_model_id", lm.TINY_LANGUAGE_KEY, lm.KIRINKI_LANGUAGE_KEY, "model_choice", lm.PREVIOUS_KEY):
            if key in candidate:
                self.app_config[key] = candidate[key]
            else:
                self.app_config.pop(key, None)
        if isinstance(self.app_config, LoadedConfig) and isinstance(candidate, LoadedConfig):
            self.app_config._config_baseline = candidate._config_baseline
        if kind == "offer":
            self.log(f"Using {model.name} ({model.model}) for {model.language}; source: {model.source}")
        else:
            self.log(f"Switched back from {model.name} to the previous engine and model.")
        try:
            self.transcription_service.stop_all()
        except Exception as e:  # noqa: BLE001
            self.log(f"Could not restart the transcription worker: {e}")
        self._refresh_engine_selector()
        self._refresh_model_selector()
        self._refresh_language_model_hint()

    def _refresh_model_selector(self) -> None:
        """Re-sync the Transcribe-tab model picker to the saved slug (e.g.
        after the Advanced dialog changed the model or the model folder),
        then refresh its status line."""
        mvar = getattr(self, "transcribe_model_var", None)
        if mvar is None:
            return
        try:
            from core.model_manager import DEFAULT_MODEL_SLUG, catalog_models

            slug = str(self.app_config.get("whisper_model") or DEFAULT_MODEL_SLUG)
            labeled = catalog_models(self.app_config)
            label_to_slug = {lbl: s for s, lbl in labeled}
            slug_to_label = {s: lbl for s, lbl in labeled}
            self._transcribe_model_label_to_slug = label_to_slug
            label = slug_to_label.get(slug)
            if label and label != mvar.get():
                mvar.set(label)
        except Exception:  # noqa: BLE001
            pass
        self._sync_model_picker_for_engine()

    # Generic helpers ---------------------------------------------------------
    def yt_dlp_path(self) -> str:
        # The newer of the bundled bin/yt-dlp[.exe] and the user-writable copy
        # that updates itself (core.yt_dlp_update); the bare name when neither
        # exists, so Linux/Mac fall back to a yt-dlp on PATH.
        from core.yt_dlp_update import resolve_yt_dlp_path
        return resolve_yt_dlp_path()

    def bin_path(self) -> str:
        # Point yt-dlp's --ffmpeg-location at our bin/ ONLY when a bundled
        # ffmpeg actually lives there. On Linux/Mac with ffmpeg on PATH
        # (no bundled copy) return "" so the flag is omitted and yt-dlp
        # discovers ffmpeg itself instead of failing on an empty bin dir.
        return _resource_bin_dir() if os.path.dirname(_bundled_binary("ffmpeg")) else ""

    def browse(self, *, start_transcription: bool = False, choose_track: bool = False) -> None:
        """Pick one or more files.

        The dialog supports multi-select; if the user picks several
        files we enqueue each. Single-file selection still just
        populates the file-picker entry without auto-enqueueing —
        keeps the muscle-memory of "Browse → Transcribe" intact. The
        first-file action also starts transcription for the chosen file.
        """
        from core.media_types import MEDIA_EXTENSIONS

        types = [(_("Audio and video"), " ".join("*" + ext for ext in MEDIA_EXTENSIONS)),
                 (_("All files"), "*.*")]
        if choose_track:
            path = filedialog.askopenfilename(parent=self, filetypes=types)
            if path and not _inst_attr(self, "_closing", False):
                _show_file_in_box(self, path)
                self.add(choose_track=True)
            return
        chosen = filedialog.askopenfilenames(parent=self, filetypes=types)
        if not chosen or _inst_attr(self, "_closing", False):
            return
        if len(chosen) == 1:
            _show_file_in_box(self, chosen[0])
            if start_transcription:
                self.add()
            return
        # Several files started every one at once without a word (deep review, 2026-10-21):
        # one question first. A drop is a deliberate act and is not asked.
        if not messagebox.askyesno(
            _("Add files"),
            ngettext("Add {n} file to the queue? Each one becomes its own transcription job.",
                     "Add {n} files to the queue? Each one becomes its own transcription job.",
                     len(chosen)),
            parent=self,
        ):
            return
        self._bulk_enqueue(list(chosen))

    def browse_download_folder(self) -> None:
        folder = filedialog.askdirectory()
        if folder:
            self.download_folder_var.set(folder)
            self.app_config["download_folder"] = folder
            # Guard the save like every other pref handler (Audit B1 / FB-01):
            # a disk/permissions failure must not raise out of the Tk callback.
            try:
                save_config(self.app_config)
            except Exception as e:  # noqa: BLE001
                logger.exception("Failed to save download folder preference")
                self.log(f"Could not save download folder setting: {e}")

    def update_download_mode(self) -> None:
        audio_only = self.download_mode_var.get() == "Audio"
        if audio_only:
            self.video_format_combo.configure(state="disabled")
            outputs = ("mp3", "m4a", "aac", "opus", "flac", "wav")
            if self.output_format_var.get() not in outputs:
                self.output_format_var.set("mp3")
        else:
            self.video_format_combo.configure(state="readonly")
            outputs = ("mp4", "mkv", "webm")
            if self.output_format_var.get() not in outputs:
                self.output_format_var.set("mp4")
        self.output_format_combo["values"] = outputs
        # Nothing to choose from before a link is read: no empty box that looks usable.
        for combo in (self.audio_format_combo, self.video_format_combo):
            if not combo["values"]:
                combo.configure(state="disabled")
            elif combo is self.audio_format_combo:
                combo.configure(state="readonly")

    def update_subtitle_state(self) -> None:
        # The caption-only shortcut uses the same language as companion subtitles, but only
        # a video that has subtitles offers it.
        if self.download_subtitles_var.get() or (
                self.auto_transcribe_var.get() and getattr(self, "current_video_caption_langs", None)):
            self.subtitle_lang_combo.configure(state="readonly")
        else:
            self.subtitle_lang_combo.configure(state="disabled")
            self.subtitle_status_var.set("")

    def update_js_runtime_prompt(self, url: str | None = None) -> None:
        """Show "Install YouTube helper" while a YouTube link is loaded and
        yt-dlp has no JavaScript runtime (Deno) to solve YouTube's challenges,
        or after another feature asked for it (:meth:`offer_js_runtime`)."""
        button = getattr(self, "js_runtime_button", None)
        if button is None:
            return
        from core.js_runtime import find_deno, is_youtube_url

        if url is None:
            var = getattr(self, "download_url_var", None)
            url = var.get() if var is not None else ""
        needed = bool(
            (is_youtube_url(url or "") or getattr(self, "_js_runtime_wanted", False))
            and find_deno() is None and not getattr(self, "_js_runtime_installing", False)
        )
        try:
            packed = bool(button.winfo_manager())
            if needed and not packed:
                # Before the status text, so a long error can't push it out.
                label = getattr(self, "format_status_label", None)
                if label is not None:
                    button.pack(**rtl_layout.pack_kw(button, side="left", padx=(0, 10), before=label))
                else:
                    button.pack(**rtl_layout.pack_kw(button, side="left", padx=(0, 10)))
            elif not needed and packed:
                button.pack_forget()
        except tk.TclError:
            pass

    def offer_js_runtime(self) -> None:
        """A feature sent the user to the Download tab for Deno: show its button there."""
        self._js_runtime_wanted = True
        self.update_js_runtime_prompt()

    def install_js_runtime(self) -> None:
        """Download + verify Deno into the user cache, off the Tk thread."""
        if getattr(self, "_js_runtime_installing", False):
            return
        if not self.ensure_online("Installing the YouTube helper"):
            return
        from core.js_runtime import DENO_DOWNLOAD_MB, install_deno

        self._js_runtime_installing = True
        button = getattr(self, "js_runtime_button", None)
        if button is not None:
            try:
                button.state(["disabled"])
            except tk.TclError:
                pass
        self.format_status_var.set(
            _("Installing the YouTube helper (Deno, about {size} MB)…", size=DENO_DOWNLOAD_MB)
        )

        def _progress(pct: int) -> None:
            if pct % 5 == 0:
                self.post_to_main(lambda: self.format_status_var.set(
                    _("Installing the YouTube helper… {percent}%", percent=pct)
                ))

        def _work() -> None:
            try:
                path = install_deno(progress_cb=_progress)
                result, error = path, ""
            except Exception as e:  # noqa: BLE001
                logger.exception("Deno install failed")
                result, error = "", shown_error(e)
            self.post_to_main(lambda: self._js_runtime_install_done(result, error))

        from core._threads import safe_thread
        try:
            safe_thread(_work, name="deno-install")
        except Exception:  # noqa: BLE001 - a failed start must not kill the feature
            # "can't start new thread": _js_runtime_installing would stay True
            # and the button disabled for the whole session.
            logger.exception("Could not start the Deno-install thread")
            self._js_runtime_installing = False
            if button is not None:
                try:
                    button.state(["!disabled"])
                except tk.TclError:
                    pass
            self.format_status_var.set(
                _("Could not install the YouTube helper: {error}",
                  error="No worker thread was available."))
            self.log(for_details("YouTube helper (Deno) install could not start; try again."))

    def _js_runtime_install_done(self, path: str, error: str) -> None:
        self._js_runtime_installing = False
        button = getattr(self, "js_runtime_button", None)
        if button is not None:
            try:
                button.state(["!disabled"])
            except tk.TclError:
                pass
        if error:
            self.format_status_var.set(_("Could not install the YouTube helper: {error}", error=error))
            self.log(for_details(f"YouTube helper (Deno) install failed: {english_error(error)}"))
            return
        self.log(f"YouTube helper installed: {path}")
        self.update_js_runtime_prompt()
        url_var = getattr(self, "download_url_var", None)
        if url_var is not None and url_var.get().strip():
            self.format_service.schedule_lookup()  # look the link up again with Deno
        else:
            self.format_status_var.set(_("YouTube helper installed."))

    def update_caption_bar(self) -> None:
        """Show which subtitles the looked-up video has under the link field.

        Hidden when there are none, and never for an SMTV episode (it writes
        its own transcript with every download).
        """
        var = getattr(self, "caption_bar_var", None)
        label = getattr(self, "caption_bar_label", None)
        if var is None or label is None:
            return
        from app.domain.languages import SUBTITLE_LANGUAGES, caption_availability_text

        text = ""
        if getattr(self, "_smtv_episode", None) is None:
            chosen = self.subtitle_lang_var.get() if hasattr(self, "subtitle_lang_var") else ""
            chosen_codes = next((c for n, c in SUBTITLE_LANGUAGES if n == chosen), "")
            prefer = [c.strip() for c in chosen_codes.split(",")]
            prefer.append(getattr(self, "current_video_language", "") or "")
            text = caption_availability_text(
                getattr(self, "current_video_caption_langs", None) or {}, prefer
            )
        var.set(text)
        if text:
            label.pack(**rtl_layout.pack_kw(label, anchor="w", pady=(2, 0)))
        else:
            label.pack_forget()

    def update_caption_shortcut_state(self) -> None:
        """Show/hide the "Use the subtitles" shortcut.

        Called after every format lookup (see app.services.format_service)
        and whenever the subtitle-language combo changes. Independent of
        the "Subtitles" checkbox above it -- this is a separate
        action, not a modifier of the main Download button. The shortcut
        is yt-dlp-specific (SMTV episodes download from the site's own
        server), so it never applies while an SMTV episode is loaded.
        """
        self.update_caption_bar()
        if hasattr(self, "subtitle_lang_combo"):
            self.update_subtitle_state()  # the language matters once a video has subtitles
        status_var = getattr(self, "caption_shortcut_status_var", None)
        button = getattr(self, "caption_shortcut_button", None)
        if status_var is None or button is None:
            return
        # "Use them instead of transcribing?" makes sense only when the download will be
        # transcribed (deep review, 2026-10-21); _save_auto_transcribe_pref calls this again.
        tick = getattr(self, "auto_transcribe_var", None)
        if (getattr(self, "_smtv_episode", None) is not None
                or (tick is not None and not tick.get()) or not caption_shortcut_allowed(self)):
            status_var.set("")
            button.pack_forget()
            return

        from app.domain.languages import (
            SUBTITLE_LANGUAGES, caption_language_name, resolve_caption_kind, subtitle_language_label,
        )

        sub_lang_name = self.subtitle_lang_var.get() if hasattr(self, "subtitle_lang_var") else ""
        lang_code_csv = next(
            (code for name, code in SUBTITLE_LANGUAGES if name == sub_lang_name), ""
        )
        caption_langs = getattr(self, "current_video_caption_langs", None) or {}
        kind = resolve_caption_kind(
            caption_langs, lang_code_csv, fallback_lang=self.current_video_language
        )
        if not kind:
            status_var.set("")
            button.pack_forget()
            return

        # sub_lang_name is the stored English name: shown translated. The detected
        # language is a caption code ("en"), shown by its name: the bar said "en" (screenshot
        # reviews, 2026-10-21); a code with no known name stays as it is.
        code = self.current_video_language
        label = subtitle_language_label(sub_lang_name) if (
            sub_lang_name and sub_lang_name != "Automatic") else (
            subtitle_language_label(caption_language_name(code)) if code else code
        )
        # Whole sentences: one with the language's name, one for "the detected language".
        if kind == "manual" and label:
            text = _("This video already has {language} subtitles made by the uploader. "
                     "Use them instead of transcribing?", language=label)
        elif kind == "manual":
            text = _("This video already has subtitles made by the uploader. "
                     "Use them instead of transcribing?")
        elif label:
            text = _("This video has automatic {language} subtitles. Use them instead of "
                     "transcribing? (They can be less accurate.)", language=label)
        else:
            text = _("This video has automatic subtitles. Use them instead of "
                     "transcribing? (They can be less accurate.)")
        status_var.set(text)
        button.pack(**rtl_layout.pack_kw(button, side="left", padx=(10, 0)))

    def model_status(self, msg: str) -> None:
        # Display only. Worker readiness is tracked authoritatively via the
        # worker's 'ready' event → TranscriptionService.update_model_state();
        # don't latch model_ready off a log-line substring — any line that
        # merely contained "Model loaded" (an echo, a future diagnostic)
        # could desync the app-global flag from real worker state (P2-30).
        # The log keeps the message as it is; the status bar gets a short plain line, and
        # engine diagnostics leave it unchanged.
        from app.domain.status_line import problem_line, status_line

        line = status_line(msg)
        if line is not None:
            self.status_var.set(line)
        # The row and the Transcribe tab show the progress; only what the engine marked as a
        # warning is told.
        problem = problem_line(msg)
        if problem is None:
            self.log(for_details(msg))
            return
        # The engine names its file without the folder: the running job knows the whole path.
        path = next((t.file_path for t in _inst_attr(self, "queue", ())
                     if t.status == "running" and f"file={os.path.basename(t.file_path)}]" in msg), "")
        self.log(for_person(problem, detail=msg, problem=True, path=path))

    # R3: device badge --------------------------------------------------------
    def register_device_badge_label(self, label: "ttk.Label", tier_label: str = "") -> None:
        """Register a badge Label so apply_device_badge can recolour it.

        Called by tabs.py for each placement (Transcribe header + Queue
        status line). Stores an optional tier label used in the tooltip.
        """
        self.device_badge_labels.append(label)
        if tier_label:
            self.device_badge_tip = tier_label
        self._bind_device_badge_tooltip(label)

    def apply_device_badge(self, text: str, kind: str, worker: dict[str, Any]) -> None:
        """Set the badge text + colour from the worker's effective device.

        ``kind`` is one of ``gpu`` (green), ``cpu`` (grey), ``cpu_downgraded``
        (amber). Colours come through ``tokens.themed`` so each keeps 4.5:1 on
        the current theme's panel. The tooltip is refreshed with the full detail.
        """
        self.device_badge_var.set(text)
        colour = {
            "gpu": tokens.themed(tokens.CHIP_GPU),             # green — running on the GPU
            "cpu": tokens.themed(tokens.TEXT_MUTED),           # grey — nothing to fix on a CPU-only PC
            "cpu_downgraded": tokens.themed(tokens.CHIP_CPU),  # amber — GPU asked, fell back to CPU
        }.get(kind, "")
        req = str(worker.get("requested_device") or "")
        ct = str(worker.get("compute_type") or "")
        dev = str(worker.get("device") or "")
        # The device and its compute type are data ("cuda (float16)"); each hover text is one
        # whole message.
        device = f"{dev or 'cpu'} ({ct})" if ct else (dev or "cpu")
        if distribution.is_store_build():
            tip = _("Transcribing on {device}", device=device)
        elif kind == "cpu_downgraded" and req:
            tip = _(
                "Requested {requested} but it was unavailable. Transcribing on {device}. "
                "CPU is much slower than a GPU. If you have an NVIDIA card, "
                "open Advanced > Re-detect hardware: it says why the GPU is "
                "not used and can install the missing NVIDIA library.",
                requested=req, device=device,
            )
        elif kind in ("cpu", "cpu_downgraded"):
            tip = _(
                "Transcribing on {device}. CPU is much slower than a GPU. If you have an "
                "NVIDIA card, open Advanced > Re-detect hardware: it says why the GPU is "
                "not used and can install the missing NVIDIA library.",
                device=device,
            )
        else:
            tip = _("Transcribing on {device}", device=device)
        self.device_badge_tip = tip
        on_cpu = kind in ("cpu", "cpu_downgraded")
        if on_cpu != bool(self.__dict__.get("_runs_on_cpu")):
            self.__dict__["_runs_on_cpu"] = on_cpu
            refresh = getattr(self, "_refresh_model_status", None)
            if callable(refresh):  # stand-in objects (tests, early startup) may lack it
                refresh()
        for label in self.device_badge_labels:
            try:
                if colour:
                    label.configure(foreground=colour)
                label.configure(text=text)
            except Exception:  # noqa: BLE001
                pass

    def _bind_device_badge_tooltip(self, widget: "ttk.Label") -> None:
        """Lightweight hover tooltip showing the full device detail.

        Uses the shared tooltip helper with a getter (not a plain string)
        since ``device_badge_tip`` is rewritten on every model-state change
        after this is first bound.
        """
        from app.widgets.tooltip import bind_tooltip

        bind_tooltip(widget, lambda: self.device_badge_tip, wraplength=320)

    def show_low_memory_warning(self, model: str, smaller: str) -> None:
        """Show a short, dismissible advisory warning when free RAM looks low."""
        if getattr(self, "_closing", False):
            return
        text = _(
            "Low memory for {model}. Try {smaller} if it fails.",
            model=short_model_name(self.app_config, model),
            smaller=short_model_name(self.app_config, smaller),
        )
        self.log(text)
        banner = _inst_attr(self, "low_memory_banner")
        var = _inst_attr(self, "low_memory_banner_var")
        nb = _inst_attr(self, "nb")
        if banner is None or var is None:
            return
        try:
            # The worker may report a catalog name instead of the picker slug.
            self._low_memory_selection = _model_selection(self)
            var.set(display(text))
            if not banner.winfo_manager():
                if nb is not None:
                    banner.pack(fill="x", padx=10, pady=(4, 0), before=nb)
                else:
                    banner.pack(fill="x", padx=10, pady=(4, 0))
        except tk.TclError:
            pass

    def _dismiss_low_memory_warning(self) -> None:
        self._low_memory_selection = None
        banner = _inst_attr(self, "low_memory_banner")
        if banner is not None:
            try:
                banner.pack_forget()
            except tk.TclError:
                pass

    def warn_cpu_once(self, downgraded: bool, *, dialog: bool = True, reason: str = "") -> None:
        """One-time modal + log warning that transcription is on CPU (slower).

        Only invoked by TranscriptionService when the situation is actionable
        (a CUDA->CPU downgrade, or a GPU detected-but-unusable). Kept short.
        ``dialog=False`` only logs: a worker that fell back to the CPU in the middle of a batch
        must not open a window nobody may be there to close.
        """
        if distribution.is_store_build():
            return
        if downgraded:
            msg = _(
                "Your GPU could not be used, so transcription is running on "
                "the CPU — this is much slower.\n\n"
                "This usually means an NVIDIA library (cuBLAS) is missing or "
                "the GPU needs a newer driver (not a corrupt model). Open "
                "Advanced > Re-detect hardware for the exact reason and a fix."
            )
            # The worker already logged the cause. Do not guess a different one.
            if not dialog or (reason and _hw.classify_cuda_load_failure(reason) != "runtime_libs"):
                msg = msg.partition("\n\n")[0]
        else:
            msg = _(
                "An NVIDIA GPU was detected but cannot be used yet, so "
                "transcription is running on the CPU — this is much slower.\n\n"
                "Open Advanced > Re-detect hardware: it shows the exact reason "
                "and can install the missing NVIDIA library."
            )
        logged = msg.replace("\n\n", " ")
        if not dialog:
            self.log(for_person(_("GPU unavailable, using CPU (slower)"), detail=logged, problem=True))
            return
        self.log(for_details(logged))
        try:
            messagebox.showwarning(_("Running on CPU (slower)"), msg, parent=self)
        except Exception:  # noqa: BLE001
            pass

    # Modal model setup -------------------------------------------------------
    def ensure_model_with_modal(self, mandatory: bool = False) -> bool:
        if self.model_ready:
            self.status_var.set(_("Model loaded"))
            App._settle_model_requests(self, True)
            return True
        return self._open_model_download_modal(mandatory=mandatory)

    def download_model_now(self) -> bool:
        """Force the model-download modal for the CONFIGURED slug.

        Unlike ``ensure_model_with_modal``, this does NOT short-circuit on the
        app-global ``model_ready`` flag. The Advanced "Download now" button
        targets one specific model's bytes; once ANY model was loaded,
        ``model_ready`` was True and the old gate made "Download now" a silent
        no-op. ``ensure_model`` is idempotent (a fast MD5 check when the bytes
        are already present), so opening the modal here is safe even if some
        model is loaded.
        """
        return self._open_model_download_modal(mandatory=False)

    def _open_model_download_modal(self, mandatory: bool = False, *, sample: bool = False) -> bool:
        if self.model_setup_running:
            return False
        self.model_setup_running = True
        self._model_question_open = True  # the download window is modal too
        try:
            dialog = ModelDownloadDialog(self, sample=True) if sample else ModelDownloadDialog(self)
            self.wait_window(dialog)
        finally:
            self._model_question_open = False
            self.model_setup_running = False
        # The exit path (X button, File -> Exit) runs inside the wait_window
        # loop above while no task is queued: the app can be torn down and the
        # root destroyed before this returns. Whatever the dialog reported,
        # the continuation must not touch widgets or report success then.
        if getattr(self, "_closing", False):
            return False
        if sample:
            # These bytes cannot satisfy a pending request for the main model.
            return dialog.success
        App._settle_model_requests(self, dialog.success)
        if dialog.success:
            # v1.0.3 — lazy model load.
            # Used to call ``transcription_service.start_standby()``
            # here to spawn a worker the moment the model bytes
            # finished downloading. We no longer preload — the worker
            # spawns on the first transcribe via
            # ``ensure_worker_ready``, which puts up its own modal.
            # Just log that the bytes are ready.
            slug = str(self.app_config.get("whisper_model") or "")
            self.log(for_person(_("Downloaded: {name}", name=short_model_name(self.app_config, slug)),
                                detail="Model downloaded."))
            # The Transcribe tab's "Model not downloaded yet" / "Downloads
            # automatically on first use" lines were computed before the
            # download; recompute them now.
            self._refresh_model_status()
            self._refresh_engine_status()
            self._refresh_accuracy_row()
            return True
        self.model_ready = False
        cancel = getattr(dialog, "cancel_event", None)
        message = (_("Download cancelled. Try again to continue the model download.")
                   if cancel is not None and cancel.is_set() else _("Model is required"))
        self.status_var.set(message)
        self.log(for_person(message))
        if mandatory:
            self.log(for_details("Model setup was cancelled or failed."))
        return False

    # On-demand optional dependencies (slim build) ---------------------------
    def _offer_optional_install(self, feature: str, friendly: str, size_hint: str) -> bool:
        """If a slim-build optional feature's package is missing, offer a
        one-time download. Returns True if usable (already present or just
        installed), False if declined/failed — the caller then proceeds
        without the feature (the worker skips it gracefully).
        """
        if distribution.is_store_build():
            return False
        import threading

        import core.optional_deps as optional_deps
        if optional_deps.is_available(feature):
            return True
        if not optional_deps.can_install():
            self.log(for_person(_("Unavailable: {reason}", reason=translate(friendly)), problem=True,
                                detail=f"{friendly}: not included in this app -- continuing without it. "
                                       + optional_deps.FROZEN_INSTALL_MESSAGE))
            return False
        # ``friendly`` is an English msgid (N_ at the call); the log lines keep it English.
        name = translate(friendly)
        agreed = messagebox.askyesno(
            _("{feature} needs a download", feature=name),
            _("{feature} needs a one-time download of about {size} "
              "(PyTorch + support files).\n\nDownload and install it now?\n"
              "Choose No to continue this time without it.", feature=name, size=size_hint),
            parent=self,
        )
        if _inst_attr(self, "_closing", False):
            return False
        if not agreed:
            self.log(f"{friendly}: skipped the optional download — continuing without it.")
            return False
        win = tk.Toplevel(self)
        win.title(_("Installing {feature}", feature=name))
        win.transient(self)
        win.resizable(False, False)
        ttk.Label(
            win,
            text=_("Downloading and installing {feature} (~{size}).\n"
                   "This happens once and can take a few minutes…", feature=name, size=size_hint),
            justify="left",
        ).pack(padx=18, pady=(16, 8))
        bar = ttk.Progressbar(win, mode="indeterminate", length=px(340))
        bar.pack(padx=18, pady=(0, 12))
        bar.start(12)
        state = {"ok": False, "done": False}
        cancel_event = threading.Event()

        def _request_cancel() -> None:
            # Set the event so optional_deps.install terminates pip and
            # returns False promptly; the window closes via _poll once the
            # worker thread observes it. Without this, closing the modal
            # left pip running orphaned and the bar could spin forever on a
            # stalled download.
            cancel_event.set()
            try:
                cancel_btn.config(state="disabled", text=_("Cancelling…"))
            except tk.TclError:
                pass

        cancel_btn = ttk.Button(win, text=_("Cancel"), command=_request_cancel)
        cancel_btn.pack(pady=(0, 14))
        win.protocol("WM_DELETE_WINDOW", _request_cancel)
        place_over(win, self)
        from app.widgets.grab import take_grab_over

        take_grab_over(self, win)

        def _work() -> None:
            # self.log writes the Tk text widget directly; this runs off
            # the main thread, so marshal every line through post_to_main.
            def _safe_log(line: str) -> None:
                self.post_to_main(lambda: self.log(for_details(line)))
            try:
                state["ok"] = optional_deps.install(
                    feature, log_cb=_safe_log, cancel_event=cancel_event
                )
            except Exception as e:  # noqa: BLE001
                self.post_to_main(lambda e=e: self.log(f"{friendly} install failed: {e}"))
            finally:
                state["done"] = True

        try:
            threading.Thread(target=_work, name="optdeps-install", daemon=True).start()
        except Exception:  # noqa: BLE001 - a failed start must not orphan the window
            # "can't start new thread": the install window's only close path
            # was the worker observing the cancel event, so without this the
            # window (and its disabled Cancel) could never go away.
            logger.exception("Could not start the optional-install thread")
            try:
                win.destroy()
            except tk.TclError:
                pass
            self.log(f"{friendly} install could not start; continuing without it.")
            return False

        def _poll() -> None:
            if state["done"]:
                try:
                    win.destroy()
                except tk.TclError:
                    pass
                return
            self.after(200, _poll)

        self.after(200, _poll)
        self.wait_window(win)
        return self._finish_optional_install(bool(state["ok"]), friendly)

    def _finish_optional_install(self, ok: bool, friendly: str) -> bool:
        """What follows a finished install; quiet when the app is already closing.

        An exit stops the install (``optional_deps.request_stop_installs``) and destroys the
        window, so the install ends here with the Tk root gone: no log line, no worker
        restart then.
        """
        if getattr(self, "_closing", False):
            return ok
        if ok:
            try:
                self.log(f"{friendly} installed.")
            except tk.TclError:
                logger.debug("The app closed before the install result was logged", exc_info=True)
                return ok
            # A live worker activated its sys.path BEFORE this install, so
            # restart workers to pick up the new package on the next task.
            try:
                if any(w.get("task") is not None for w in getattr(self, "workers", ())):
                    self.transcription_service.restart_when_idle()
                else:
                    self.transcription_service.stop_all()
            except Exception:  # noqa: BLE001
                pass
            return True
        return False

    # Adding tasks ------------------------------------------------------------
    def add(self, *, choose_track: bool = False) -> None:
        text = _clean_pasted_path(self.fv.get())
        if not text:
            # Nothing to transcribe yet: open the file picker instead of a log line the user may
            # not see (click-through test, 2026-10-21).
            self.browse()
            return
        # YouTube / yt-dlp URL detection — if the user pastes a URL
        # into the Transcribe file field, route it through the
        # Download tab with auto-transcribe-after-download on. The
        # download flow is the established way to fetch network
        # media; we just connect the dots.
        if text.startswith(("http://", "https://")):
            if _lan_destination(self):
                show_error(self, _("Speech server"), _("Choose an audio or video file."))
                return
            if distribution.is_store_build():
                self.browse()
                return
            try:
                self.download_url_var.set(text)
                if hasattr(self, "auto_transcribe_var"):
                    self.auto_transcribe_var.set(True)
                    # The download chain reads the saved setting, not the tick box: without
                    # this the file downloaded and was never transcribed (found in a
                    # click-through test, 2026-10-21).
                    self._save_auto_transcribe_pref()
                # The user clicked Transcribe: start the download by itself as soon as the
                # link's formats are listed (FormatService), instead of waiting for a
                # second click on Download.
                from core.integrations import smtv as smtv_mod
                self.pending_link_start = smtv_mod.clean_url(text)
                self.nb.select(self.t3)
                self.log(for_person(
                    _("Link: it downloads first, then transcribes."),
                    detail=f"Link: it downloads first, then transcribes; starting as soon as the "
                           f"link is read: {text[:60]}",
                ))
            except Exception as e:  # noqa: BLE001
                self.log(f"URL handoff failed: {e}")
            return
        # Local-path sanity: a deleted / mistyped path would otherwise
        # enqueue a task that only fails deep in the worker with a cryptic
        # error. Catch it here where we can give a clear message.
        if not os.path.isfile(text):
            self.log(for_details(f"File not found — pick an existing file: {text}"))
            # The red line beside the button already says "File not found"; the click opens the
            # file picker, as with an empty box, instead of doing nothing visible (review, 2026-10-21).
            self.browse()
            return
        # A README picked by mistake used to be queued anyway and fail as a bare "error"
        # row (click-through test, 2026-10-21): turn it away here, with the reason.
        from core.watcher import is_transcribable

        notice = _cloud_advice() if _cloud_placeholder(text) else copy_lock_notice(text)
        if notice:
            show_error(self, _("Cannot transcribe this file"), notice)
            return
        if not is_transcribable(text):
            name = os.path.basename(text)
            self.log(for_details(f"Not queued: {name} is not an audio or video file."))
            show_error(
                self, _("Cannot transcribe this file"),
                _("{name} is not an audio or video file.", name=name) if distribution.is_store_build() else
                _("{name} is not an audio or video file. Choose an audio or video file, "
                  "or paste a video link.", name=name),
            )
            return
        # Per-task language override + optional clip range. The cleaned path,
        # never the raw field: quotes or a leading space would reach the worker.
        from core.media_audio import repair_identity

        task = TranscriptionTask(text)
        try:
            task.source_identity = repair_identity(Path(text))
        except OSError:
            show_error(self, _("Cannot transcribe this file"), changed_source_text(task))
            return
        if self._apply_task_options(task) is False:
            return
        def submit() -> None:
            self._check_task_destinations([task], lambda: self._enqueue_checked_file(task, choose_track=choose_track))

        from app.dialogs.media_audio import offer_subtitles
        offer_subtitles(self, task, submit, lambda: _clean_pasted_path(self.fv.get()) == text)

    def _enqueue_checked_file(self, task: TranscriptionTask, *, choose_track: bool = False) -> None:
        from app.dialogs.media_audio import choose_queued_audio

        if not _set_aside_silent_files(self, [task]):
            return
        selection = _model_selection(self)
        missing = not task.lan_host and App._needs_model_download(self)
        # The questions come before the load: when the model does not load, the row has the answers.
        if not (choose_queued_audio(self, task, explicit=True) if choose_track else choose_queued_audio(self, task)):
            return
        if task.lan_host:
            App._commit_checked_file(self, task, selection, False)
            return
        _offer_saved_parts(self, [task])
        # The picker's wait_window can span the app teardown (the exit runs
        # inside it): queue nothing and touch no widget after that.
        if not _model_still_ready(self, selection):
            return

        def commit() -> None:
            App._commit_checked_file(self, task, selection, missing)

        if missing:
            commit()
        else:
            App._load_for_add(self, [task], commit)

    def _load_for_add(self, tasks: list[TranscriptionTask], commit: Callable[[], None]) -> None:
        # wait_window pumps Tk. Join the first load so Quit sees every accepted
        # file and nested adds cannot commit in reverse order.
        pending = vars(self).setdefault("_loading_adds", [])
        pending.append((time.monotonic(), tasks, commit))
        if len(pending) > 1:
            return
        try:
            ready = self._ensure_transcribe_ready()
        finally:
            del vars(self)["_loading_adds"]
        if not ready:
            _keep_unloaded(self, [t for _, group, _commit in pending for t in group])
            return
        for _, _, finish in pending:
            finish()

    def _commit_checked_file(self, task: TranscriptionTask, selection: tuple[str, str], missing: bool) -> None:
        if not _model_still_ready(self, selection):
            return
        if not source_unchanged(task, quick=True):
            show_error(self, _("Cannot transcribe this file"), changed_source_text(task))
            return
        if self._same_job_active(task):
            # A second click (the button showed no change) queued the same job twice
            # (screenshot reviews, 2026-10-21): show the one that is there. Another part of
            # the same file (a different time range) is a new job and still goes in.
            App._show_queued_job(self)
            self.log(for_person(_("Already in the queue: {name}", name=os.path.basename(task.file_path))))
            return
        if missing:
            App._wait_for_model(self, [task])
            return
        task.follows_model_picker = not task.lan_host
        _queue_approved(self, task)
        self.pb["value"] = 0
        App._show_queued_job(self)
        if not task.lan_host:
            self.log(for_details(f"Queued: {os.path.basename(task.file_path)}"))
        self.refresh()

    def comparison_audio_track(self, media_path: str, source_json: str) -> int | None:
        """Recover the selected track when an empty transcript has no cue metadata."""
        from core.media_audio import audio_ordinal

        history = _inst_attr(self, "history")
        if isinstance(history, HistoryDB):
            try:
                saved = history.matched_run_options(media_path, source_json)
                if saved is not None:
                    return audio_ordinal(saved.get("audio_track"))
            except (sqlite3.Error, ValueError):
                logger.warning("Could not read the original transcription's audio track", exc_info=True)
                return None
        previous = _comparison_source_task(self.queue, media_path, source_json)
        if previous is not None:
            track = audio_ordinal(getattr(previous, "audio_track", None))
            if track is not None:
                return track
        if history is not None and not isinstance(history, HistoryDB):
            try:
                return history.audio_track_for_transcript(media_path, source_json)
            except sqlite3.Error:
                logger.warning("Could not read the original transcription's audio track", exc_info=True)
        return None

    def queue_transcript_comparison(
        self, media_path: str, source_json: str, preset: dict[str, Any], *,
        audio_track: int | None = None, repair_path: str | None = None,
    ) -> bool:
        """Queue an independent rerun without applying a preset to the app."""
        from app.domain.languages import SUBTITLE_LANGUAGES, subtitle_language_label, transcribe_language_names
        from core.presets import capture_settings
        from core.watcher import is_transcribable
        from core.writers import WRITERS

        media_path = os.path.abspath(media_path)
        if not os.path.isfile(media_path) or not is_transcribable(media_path):
            show_error(self, _("File missing"),
                       _("That file is no longer at:\n{path}", path=media_path))
            return False
        options = capture_settings(preset)
        model = options.pop("whisper_model", None)
        if model is not None and model != self.app_config.get("whisper_model"):
            show_error(self, _("Transcribe again"), _("This preset uses a different model."))
            return False
        task = TranscriptionTask(media_path)
        previous = _comparison_source_task(self.queue, media_path, source_json)
        history = _inst_attr(self, "history")
        saved = None
        if history is not None:
            try:
                saved = (history.matched_run_options(media_path, source_json) if isinstance(history, HistoryDB)
                         else history.run_options_for_transcript(media_path, source_json))
            except (sqlite3.Error, ValueError) as exc:
                show_error(self, _("Transcribe again"), _("Could not read comparison history."), detail=str(exc))
                return False
        if saved is not None:
            from core.media_audio import audio_ordinal
            if "audio_track" in saved:
                audio_track = audio_ordinal(saved["audio_track"])
            bounds = {key: saved.get(key) for key in ("clip_start", "clip_end")}
            apply_run_options(task, bounds)
            task.separate_channels = saved.get("separate_channels") is True
            if any(isinstance(value, bool) or getattr(task, key) != value for key, value in bounds.items()):
                show_error(self, _("Transcribe again"), _("Invalid time range"))
                return False
        elif previous is not None:
            task.clip_start, task.clip_end = previous.clip_start, previous.clip_end
            task.separate_channels = previous.separate_channels
        task.audio_track = audio_track
        if repair_path:
            task.repair_name = os.path.basename(repair_path)
            copy = task_repair_path(task)
            if not copy or not _same_file(copy, repair_path):
                show_error(self, _("File missing"),
                           _("That file is no longer at:\n{path}", path=repair_path))
                return False
            from core.media_audio import repair_identity
            try:
                task.repair_identity = repair_identity(Path(copy))
            except OSError:
                return False
            if getattr(previous, "repair_identity", None) not in (None, task.repair_identity):
                return False
        translate = options.get("translate_to_english", self.app_config.get("translate_to_english"))
        if translate:
            task.whisper_task = "translate"
        if self._same_job_active(task):
            show_error(self, _("Transcribe again"), _("This file is already in the queue."))
            return False
        language = options.get("language")
        if language not in (None, "Auto", "Automatic") and language not in transcribe_language_names(
                self.app_config.get("transcribe_backend")):
            reason = (_("Unavailable: {reason}", reason=subtitle_language_label(language))
                      if language in dict(SUBTITLE_LANGUAGES) else _("This preset has an unknown language."))
            show_error(self, _("Transcribe again"), reason)
            return False
        task.language = (dict(SUBTITLE_LANGUAGES).get(language) if language is not None
                         else self._selected_transcribe_language())
        if language is None and _inst_attr(self, "mixed_lang_var") is not None:
            pair, conflict = self._selected_language_pair()
            if pair and options.get("translate_to_english"):
                conflict = _("Mixed-language audio does not combine with English translation.")
            if conflict:
                show_error(self, _("Transcribe again"), conflict)
                return False
            if pair:
                task.languages, task.language = pair, None
        checked_language = next((code for code in task.languages or () if code != "en"), task.language)
        if not self._confirm_english_only_model(language_override=checked_language):
            return False
        if not self._ensure_transcribe_ready():
            _say_unloaded(self, [task], box=_("Transcribe again"))
            return False
        if self._same_job_active(task):
            return False  # another job was queued while readiness showed a dialog
        missing = next((path for path in (media_path, repair_path)
                        if path and not os.path.isfile(path)), None)
        if missing:
            show_error(self, _("File missing"),
                       _("That file is no longer at:\n{path}", path=missing))
            return False
        task.comparison_source = os.path.abspath(source_json)
        configured = options.get("output_formats", self.app_config.get("output_formats"))
        safe_formats = WRITERS.keys() | {"docx", "pdf"}
        task.output_formats = [fmt for fmt in (configured or ["srt"]) if fmt in safe_formats]
        if "json" not in task.output_formats:
            task.output_formats.append("json")
        if translate:
            reason = self._translate_unsupported_reason()
            if reason:
                show_error(self, _("Transcribe again"), reason)
                return False
        baseline = task_settings.stamp(task, self.app_config) or {}
        overrides = task_settings.snapshot({**self.app_config, **options})
        task.task_settings = {**baseline, **{key: val for key, val in overrides.items() if key in options}}
        _queue_approved(self, task)
        self.refresh()
        self.show_task_in_queue(task)
        return True

    def complete_transcript_comparison(self, task: TranscriptionTask) -> None:
        """Link the exact output reported by a successfully persisted run."""
        from app.dialogs.transcript_viewer import show_transcript_comparison

        original = task.comparison_source
        result = task_transcript_json(task, must_exist=True)
        history = self.history
        if history is None or not original or not result or not task.output_paths or _same_file(original, result):
            return
        history.record_transcript_comparison(original, result)
        self.after(50, lambda: show_transcript_comparison(self, original, result, history))  # not while macOS draws

    def add_files_from_queue(self) -> None:
        """The Queue's "Add files": Browse on the Transcribe tab, where the choices are."""
        self.nb.select(self.t1)
        self.browse()

    def _show_queued_job(self) -> None:
        """After a start: the Transcribe tab shows its own job; from elsewhere open the Queue."""
        if not App._on_transcribe_tab(self):
            self.nb.select(self.t2)

    def _on_transcribe_tab(self) -> bool:
        nb, tab = _inst_attr(self, "nb"), _inst_attr(self, "t1")
        return nb is not None and tab is not None and str(nb.select()) == str(tab)

    def show_task_in_queue(self, task: "TranscriptionTask | None") -> None:
        """The Transcribe tab's "Show in Queue": open the Queue with ``task``'s row selected."""
        self.nb.select(self.t2)
        if task is None:
            return
        iids = _iids_for_tasks(self.row_map, [task])
        if iids:
            self.tree.selection_set(iids)
            self.tree.focus(iids[0])
            self.tree.see(iids[0])

    def _same_job_active(self, task: TranscriptionTask) -> bool:
        """True when a waiting, running or paused job already does ``task``: the same
        file, time range, audio track and task (transcribe or translate)."""
        key = job_choices(task)
        for existing in _including_reruns(self):
            if getattr(existing, "status", "") not in ("waiting", "running", "paused"):
                continue
            fid = getattr(task, "queue_file_id", None)
            if job_choices(existing) == key and (
                (fid and fid == getattr(existing, "queue_file_id", None))
                or _same_file(existing.file_path, task.file_path)
            ):
                return True
        return False

    def _needs_model_download(self) -> bool:
        from core.backends.availability import normalise_engine

        cfg = _inst_attr(self, "app_config", {})
        # Quick start intentionally clears model_path. The presence probe
        # resolves that case against the chosen hub and catalog entry.
        return bool(_inst_attr(self, "model_setup_running") is not None and cfg.get("whisper_model")
                    and normalise_engine(cfg.get("transcribe_backend")) == "faster_whisper"
                    and not self._model_bytes_present())

    def _wait_for_model(self, tasks: list[TranscriptionTask], *, sample: bool = False) -> None:
        """Save the accepted input choices before the first network read."""
        from core import live_model, sample_clip

        if self._closing:
            return
        if self.model_setup_running:
            self.log(for_person(_("Downloading required model"),
                                detail="Model download already in progress — please wait."))
            return
        slug = sample_clip.SAMPLE_MODEL if sample else str(self.app_config["whisper_model"])
        selection = task_settings.model_selection(self.app_config)
        available = False
        if sample:
            cfg = live_model.live_model_config(self.app_config, slug)
            available = bool(cfg and live_model.is_downloaded(cfg))
        if not available and not self._ask_model_download(sample=sample):
            if not self._closing:
                self.log(for_person(_("Model is required"),
                                    detail="Transcription cancelled: the Whisper model is required."))
            return
        App._save_model_waits(self, tasks, selection, slug, sample, available)

    def _save_model_waits(self, tasks: list[TranscriptionTask], selection: str, slug: str,
                          sample: bool, available: bool) -> None:
        if (self._closing or self.model_setup_running or selection != task_settings.model_selection(self.app_config)
                or not sample and slug != self.app_config.get("whisper_model")):
            return
        if _index_new_arrivals(self, lambda: App._save_model_waits(
                self, tasks, selection, slug, sample, available), tuple(tasks)):
            return
        pending = []
        active = [t for t in self.queue if t.status in ("waiting", "running", "paused")]
        seen = {(t.folder_source_key, job_choices(t)) for t in active}
        names = {(os.path.normcase(os.path.abspath(t.file_path)), job_choices(t)) for t in active}
        for task in tasks:
            key = task.folder_source_key, job_choices(task)
            name = os.path.normcase(os.path.abspath(task.file_path)), job_choices(task)
            if key in seen or name in names:
                continue
            seen.add(key)
            names.add(name)
            task.waiting_model = slug
            task.follows_model_picker = not sample
            task.sample_model = slug if sample else ""
            task.status = "paused"
            pending.append(task)
        if not pending:
            self.nb.select(self.t2)
            return
        _remember_waiting(self, pending, waiting_model=slug, sample=sample)
        self.queue.extend(pending)
        self.refresh()
        App._continue_model_waits(self, pending, installed=available, checked=True)

    def _restore_model_waits(self) -> None:
        """Offer the queue action, never start a transfer at launch."""
        if not isinstance(self.history, HistoryDB) or _inst_attr(self, "_history_owner", True) is False:
            return
        history = self.history
        known = {t.history_id for t in self.queue}

        def read() -> list[TranscriptionTask]:
            from app.services.folder_scan import source_key
            from core import _checkpoint

            try:
                rows = history.model_waits()
            except sqlite3.Error:
                logger.exception("Could not read files waiting for a model")
                return []
            tasks = []
            for row in rows:
                task = TranscriptionTask(row["file_path"])
                options = row.get("run_options")
                if not isinstance(options, dict) or not options.get("queued_only"):
                    continue
                apply_run_options(task, options)
                dispatch = options.get("checkpoint_dispatch")
                if isinstance(dispatch, dict) and dispatch.get("selected"):
                    task.resume_from_checkpoint = _checkpoint.resume_checkpoint_id(dispatch["selected"])
                    task.resume = bool(task.resume_from_checkpoint)
                task.language = row["language"] or None
                task.whisper_task = row["task"]
                task.waiting_history_id = task.history_id = row["id"]
                task.waiting_model = row["model"]
                task.open_when_done = row["status"] == "sample_wait"
                task.sample_model = task.waiting_model if task.open_when_done else ""
                task.status = "paused"
                task.folder_source_key = source_key(task.file_path)
                tasks.append(task)
            return tasks

        def show(tasks: list[TranscriptionTask]) -> None:
            # A folder batch can finish while the startup check is on disk.
            # Leave a conflicting saved wait in History for a future launch.
            if not tasks or _index_new_arrivals(self, lambda: show(tasks)):
                return
            known.update(t.history_id for t in self.queue)
            active = [t for t in self.queue if t.status in ("waiting", "running", "paused")]
            indexed = {(t.folder_source_key, job_choices(t)) for t in active}
            names = {(t.file_path, job_choices(t)) for t in active}
            pending = []
            for task in tasks:
                key = task.folder_source_key, job_choices(task)
                name = task.file_path, job_choices(task)
                if task.history_id in known or key in indexed or name in names:
                    continue
                indexed.add(key)
                names.add(name)
                pending.append(task)
            if pending:
                self.queue.extend(pending)
                self.refresh()
                self.nb.select(self.t2)

        _restore_check(self, read, show)

    def _continue_model_waits(self, tasks: list[TranscriptionTask] | None = None, *,
                              installed: bool = False, checked: bool = False) -> None:
        from core import live_model, sample_clip
        from core.backends.availability import normalise_engine

        waiting = [t for t in (self.queue if tasks is None else tasks)
                   if t.status == "paused" and t.waiting_model]
        if not waiting or self.model_setup_running or self._closing or _inst_attr(self, "_checking_model_inputs"):
            return
        cfg = self.app_config
        first = next((t for t in waiting if t.sample_model or t.waiting_model == cfg.get("whisper_model")),
                     waiting[0])
        sample = bool(first.sample_model)
        group = [t for t in waiting if (t.waiting_model, t.sample_model) == (first.waiting_model, first.sample_model)]
        remaining = [t for t in waiting if (t.waiting_model, t.sample_model) != (first.waiting_model, first.sample_model)]
        slug = sample_clip.SAMPLE_MODEL if sample else cfg.get("whisper_model")
        if (normalise_engine(cfg.get("transcribe_backend")) != "faster_whisper" or slug != first.waiting_model):
            self.status_var.set(_("Choose {model} to continue.", model=first.waiting_model))
            return
        selection = task_settings.model_selection(cfg)

        def start(valid: list[TranscriptionTask]) -> None:
            self._checking_model_inputs = False
            if (self._closing or selection != task_settings.model_selection(self.app_config)
                    or not any(t.waiting_model and t.status == "paused" for t in valid)):
                return
            target = live_model.live_model_config(cfg, sample_clip.SAMPLE_MODEL) if sample else cfg
            ready = (installed or bool(target and live_model.is_downloaded(target))
                     if sample else self._model_bytes_present())
            if not ready:
                ready = self._open_model_download_modal(sample=sample)
            if (ready and not sample and not self._closing
                    and selection == task_settings.model_selection(self.app_config)):
                # Real files keep the usual optional-alignment and model-load prompts.
                ready = self._ensure_transcribe_ready()
                if not ready and _inst_attr(self, "_load_end"):
                    _keep_unloaded(self, [t for t in valid if t.waiting_model and t.status == "paused"])
                    return
            if self._closing:
                return
            if not ready or selection != task_settings.model_selection(self.app_config):
                self.nb.select(self.t2)
                self.status_var.set(_("Waiting for model"))
                return
            for task in valid:
                if task.status == "paused" and task.waiting_model:
                    task.queue_selection = selection
                    task.waiting_model = ""
                    task.status = "waiting"
            if sample:
                self.status_var.set(_("Loading Whisper model…"))
            self.refresh()

        def finish_group(valid: list[TranscriptionTask]) -> None:
            start(valid)
            if len(valid) < len(group) and not self._closing:
                self.status_var.set(_("The selected file changed. Choose it again."))
            if remaining and not self._closing and selection == task_settings.model_selection(self.app_config):
                App._continue_model_waits(self, remaining)

        if checked:
            finish_group(group)
        else:
            def unchanged() -> list[TranscriptionTask]:
                valid = []
                for task in group:
                    try:
                        if task.source_identity and source_unchanged(task):
                            valid.append(task)
                    except OSError:
                        continue
                return valid

            self._checking_model_inputs = True
            self._run_input_check(unchanged, finish_group)

    def try_sample_clip(self) -> None:
        """"Try it now": transcribe the bundled sample clip with the chosen model.

        Goes through the same gates as Transcribe (model download prompt, worker load);
        the transcript opens in the viewer when the task finishes (``open_sample_result``).
        """
        from core import sample_clip

        try:
            path = sample_clip.prepare_working_copy()
        except OSError as e:
            self.log(for_details(f"Could not prepare the sample clip: {e}"))
            show_error(
                self, _("Sample clip unavailable"),
                _("Could not copy the sample clip into your data folder."), detail=str(e),
            )
            return
        if path is None:
            self.log(for_details("The sample clip is missing from this install."))
            show_error(
                self, _("Sample clip missing"),
                _("The sample clip could not be found in this install.")
            )
            return
        if any(
            t.file_path == path and t.status in ("waiting", "running", "paused")
            for t in self.queue
        ):
            self.log(for_person(_("Already in the queue: {name}", name=os.path.basename(path)),
                                detail="The sample clip is already in the queue."))
            App._show_queued_job(self)
            return
        if App._needs_model_download(self):
            from core.media_audio import repair_identity
            task = TranscriptionTask(path)
            task.open_when_done = True
            task.language = sample_clip.SAMPLE_CLIP_LANGUAGE
            try:
                task.source_identity = repair_identity(Path(path))
            except OSError:
                self.log(for_person(_("Sample clip unavailable"), problem=True))
                return
            App._wait_for_model(self, [task], sample=True)
            return
        if not self._ensure_transcribe_ready():
            _say_unloaded(self, [TranscriptionTask(path)])
            return
        # The gate can pump events for minutes (the model-download modal,
        # the worker load): re-check before appending, like add(),
        # _rerun_task and queue_transcript_comparison do after their
        # dialogs — a copy queued meanwhile (a viewer comparison rerun of
        # the sample, a watched folder on the data folder) would otherwise
        # get a second task and two workers would race on its outputs.
        if any(
            t.file_path == path and t.status in ("waiting", "running", "paused")
            for t in self.queue
        ):
            self.log(for_person(_("Already in the queue: {name}", name=os.path.basename(path)),
                                detail="The sample clip is already in the queue."))
            App._show_queued_job(self)
            return
        task = TranscriptionTask(path)
        task.language = sample_clip.SAMPLE_CLIP_LANGUAGE
        task.open_when_done = True
        _queue_approved(self, task)
        self.pb["value"] = 0
        App._show_queued_job(self)
        self.log("Queued the sample clip; its transcript opens when it is done.")
        self.refresh()

    def open_sample_result(self, task: TranscriptionTask, *, automatic: bool = False) -> None:
        """Show a finished transcript in the viewer or open its first transcript file."""
        json_path = self._task_json_output(task)
        if automatic:
            # A completed sample must not activate a window or launch another app.
            if json_path and os.path.isfile(json_path):
                _open_transcript_viewer(
                    self, json_path, language=task_transcript_language(task),
                    media_path=task.file_path, output_paths=task.output_paths, activate=False,
                )
            return
        if json_path and os.path.isfile(json_path):
            self.open_transcript_viewer_for(
                task.file_path, json_path, task_transcript_language(task), output_paths=task.output_paths,
            )
            return
        for out in task.output_paths or ():
            if not is_sidecar_json(out) and os.path.isfile(out):
                self._open_file(out)
                return
        self.log(for_person(
            _("Finished, but no output files were found: {name}", name=os.path.basename(task.file_path)),
            detail="The job finished but no transcript file was found.", problem=True))

    def _ensure_transcribe_ready(self) -> bool:
        """Run the one-time transcribe gates; True if a task may be enqueued.

        Shared by add() and _bulk_enqueue so the model-download modal,
        the optional-alignment offer, and the worker spawn happen exactly
        ONCE per user action — not once per file in a multi-file batch.

        First-transcribe gating:
          1. If the model bytes are not on disk → download dialog.
          2. Then call ensure_worker_ready to lazy-load the model into a
             worker subprocess. v1.0.3: was previously preloaded at startup;
             deferring it here saves ~1.5 GB of idle RAM in sessions where the
             user never clicks Transcribe.
        """
        self._load_end = None
        # The dialogs below pump the Tk loop. A shortcut can re-enter while
        # the optional install is pending, and shutdown may finish in a dialog.
        if _inst_attr(self, "_closing", False) or _inst_attr(self, "_alignment_offer_active", False):
            return False
        # Independent engines load their own weights or call a cloud service.
        from core.backends.availability import normalise_engine

        engine = normalise_engine(self.app_config.get("transcribe_backend"))
        if engine in ("faster_whisper", "mlx_whisper") and not self._model_bytes_present():
            if self.model_setup_running:
                self.log(for_person(_("Downloading required model"),
                                    detail="Model download already in progress — please wait."))
                return False
            agreed = self._ask_model_download()
            if _inst_attr(self, "_closing", False):
                return False
            if not agreed:
                self.log(for_person(_("Model is required"),
                                    detail="Transcription cancelled: the Whisper model is required."))
                return False
            downloaded = self.ensure_model_with_modal()
            if _inst_attr(self, "_closing", False):
                return False
            if not downloaded:
                # Keep the download window's retry guidance on the status bar.
                self.log(for_details("Transcription cancelled: the Whisper model is not ready."))
                return False
        # Slim build: if word-alignment is enabled but its (large, optional)
        # package isn't installed, offer the one-time download BEFORE the
        # worker spawns so the worker activates with it present. Declining
        # is fine — the worker skips alignment gracefully.
        if self.app_config.get("alignment") == "stable_ts":
            self._alignment_offer_active = True
            try:
                self._offer_optional_install("alignment", N_("Word-timestamp alignment"), "700 MB")
            finally:
                self._alignment_offer_active = False
        if _inst_attr(self, "_closing", False):
            return False
        return App._load_worker(self, "Transcription") and not _inst_attr(self, "_closing", False)

    def _load_worker(self, what: str) -> bool:
        """Load the model behind its dialog. When it did not load, ``_load_end`` is empty after a Cancel
        and else names the dead worker: then the caller tells it, with :func:`_say_unloaded`."""
        self._load_end = None
        service = self.transcription_service
        if service.ensure_worker_ready(self):
            return True
        if _inst_attr(self, "_closing", False):
            return False
        self._load_end = getattr(service, "load_failure", None) or {}
        if not self._load_end:
            self.log(for_person(_("Cancelled."), detail=f"{what} cancelled: model load was cancelled"))
        return False

    def _ask_model_download(self, slug: str | None = None, *, sample: bool = False) -> bool:
        """Show the "Whisper model required" question; True when the user agrees to download."""
        # The first-run language suggestion waits on this flag (see
        # app.dialogs.language_suggestion), so it never opens over the question.
        self._model_question_open = True
        try:
            if sample:
                chosen = str(self.app_config.get("whisper_model") or "")
                question = _("Download Tiny (about 75 MB) for a quick try? Your files use {model}.",
                             model=short_model_name(self.app_config, chosen))
            else:
                question = self._model_download_question(slug) if slug else self._model_download_question()
            return bool(messagebox.askyesno(
                _("Whisper model required"), question,
                parent=self,
            ))
        finally:
            self._model_question_open = False

    def _model_download_size_hint(self) -> str:
        """Return e.g. "about 500 MB, " for the configured model ("" if unknown)."""
        try:
            from core.model_manager import (
                DEFAULT_MODEL_SLUG,
                approx_download_size_text,
            )
            slug = str(self.app_config.get("whisper_model") or DEFAULT_MODEL_SLUG)
            text = localize_size_text(approx_download_size_text(self.app_config, slug))
        except Exception:  # noqa: BLE001 -- a size hint must never block the prompt
            text = ""
        return f"{text}, " if text else ""

    def _model_download_question(self, slug: str | None = None) -> str:
        """The "Whisper model required" question, with the download size when it is known."""
        if slug:
            from core.model_manager import approx_download_size_text
            size = localize_size_text(approx_download_size_text(self.app_config, slug))
        else:
            size = self._model_download_size_hint().rstrip(", ")
        if size:
            return _("The Whisper model must be downloaded before the first transcription. "
                     "Download it now? ({size}, one time only)", size=size)
        return _("The Whisper model must be downloaded before the first transcription. "
                 "Download it now? (one time only)")

    def _selected_transcribe_language(self) -> str | None:
        """The Transcribe-tab language as a code, or None for auto-detect."""
        lang_choice = getattr(self, "transcribe_lang_var", None)
        if lang_choice is None:
            return None
        choice = lang_choice.get().strip()
        if not choice or choice.lower() == "auto":
            return None
        from app.domain.languages import SUBTITLE_LANGUAGES
        code = next((c for name, c in SUBTITLE_LANGUAGES if name == choice), "")
        return code or None

    def _selected_language_pair(self) -> tuple[tuple[str, str] | None, str]:
        """Mixed-language audio: (the two codes, "") when it applies, else (None, why not).

        The reason is "" when the option is simply off; otherwise it says why
        this file falls back to one language.
        """
        var = self.__dict__.get("mixed_lang_var")
        if var is None or not var.get():
            return None, ""
        first = self._selected_transcribe_language()
        if not first:
            return None, _("Mixed-language audio needs the first language picked in Language (not Auto).")
        from app.domain.languages import SUBTITLE_LANGUAGES
        name = self.transcribe_lang2_var.get().strip()
        second = next((c for n, c in SUBTITLE_LANGUAGES if n == name), "")
        # Whisper's own codes: "zh-Hans,zh-CN" and "zh-Hant,zh-TW" are one spoken
        # language to it, and some picker languages (Irish, Zulu, ...) it does not know.
        from core.language_prior import normalize_whisper_language
        w_first, w_second = normalize_whisper_language(first), normalize_whisper_language(second)
        if not w_first or not w_second:
            return None, _("Mixed-language audio supports only languages Whisper knows; "
                           "{language} is not one of them.",
                           language=self.transcribe_lang2_var.get().strip() if not w_second
                           else self.transcribe_lang_var.get().strip())
        if w_second == w_first:
            return None, _("Mixed-language audio needs two different languages.")
        backend = str(self.app_config.get("transcribe_backend") or "faster_whisper").strip().lower()
        if backend != "faster_whisper":
            return None, _("Mixed-language audio works with the faster-whisper engine only.")
        if bool(self.app_config.get("translate_to_english", False)):
            return None, _("Mixed-language audio does not combine with English translation.")
        return (first, second), ""

    def _note_mixed_not_applied(self, name: str) -> None:
        """Downloads and the watched folder keep one language: say so while the tick box is on."""
        var = self.__dict__.get("mixed_lang_var")
        if var is not None and var.get():
            self.log(for_person(
                _("Mixed-language audio applies to files added on the Transcribe tab; "
                  "{name} uses one language.", name=name), problem=True))

    def _confirm_english_only_model(self, *, language_override: str | None = "") -> bool:
        """Before queueing: guide the user off an English-only model when the
        language is not English (auto-detect included).

        An English-only model turns other speech into wrong English text
        without any error, so the same dialog as the Live tab offers the
        model's multilingual twin. True when queueing may go ahead.
        """
        try:
            if not self._engine_uses_whisper_model():
                return True
        except Exception:  # noqa: BLE001
            return True
        from core.model_manager import (
            DEFAULT_MODEL_SLUG,
            approx_download_size_text,
            english_only_mismatch,
            model_downloaded,
            multilingual_counterpart,
        )

        language = self._selected_transcribe_language() if language_override == "" else language_override
        slug = str(self.app_config.get("whisper_model") or DEFAULT_MODEL_SLUG).strip()
        if not english_only_mismatch(self.app_config, slug, language):
            return True
        kept: set[tuple[str, str]] = self.__dict__.setdefault("_english_only_kept", set())
        if (slug, language or "") in kept:
            return True
        if self.__dict__.get("_english_only_asking"):
            return False  # a second drop while the question is open
        from app.dialogs import english_only_model as dlg

        alt = multilingual_counterpart(self.app_config, slug)
        name = ""
        lang_var = _inst_attr(self, "transcribe_lang_var")
        if language:
            # The variable keeps the English name (the stored value); show it translated.
            from app.domain.languages import SUBTITLE_LANGUAGES, subtitle_language_label
            if language_override == "" and lang_var is not None:
                stored_name = lang_var.get().strip()
            else:
                stored_name = next((name for name, code in SUBTITLE_LANGUAGES if code == language), language)
            name = subtitle_language_label(stored_name)
        prompt = dlg.EnglishOnlyPrompt(
            model=slug, language=name, alternative=alt,
            reason=(_("About the same size and speed, and it understands {language}.",
                      language=name) if name
                    else _("About the same size and speed, and it understands other languages.")),
            size_text=localize_size_text(approx_download_size_text(self.app_config, alt)),
            downloaded=model_downloaded(self.app_config, alt),
        )
        self.__dict__["_english_only_asking"] = True
        selection = _model_selection(self)
        try:
            choice = dlg.ask_english_only(self, prompt)
        finally:
            self.__dict__["_english_only_asking"] = False
        if not _model_still_ready(self, selection):
            return False
        if choice == dlg.CHOICE_SWITCH:
            if self._switch_transcribe_model(alt):
                return True
            self.log(for_person(_("Cancelled."), detail="Not queued: the Whisper model was not changed."))
            return False
        if choice == dlg.CHOICE_KEEP:
            kept.add((slug, language or ""))
            return True
        if choice == dlg.CHOICE_CHOOSE:
            # The full model list is the Advanced dialog's picker (the tab's own Model
            # combo is built but never shown since the Accuracy row replaced it).
            try:
                self.after(50, self.open_advanced_dialog)
            except Exception:  # noqa: BLE001
                logger.debug("Could not open the model picker", exc_info=True)
        self.log(for_person(_("Cancelled."), detail="Not queued: the Whisper model understands English only."))
        return False

    def _warn_english_only(self, language: str | None, name: str) -> None:
        """Queueing nobody watches (watched folder, transcribe after download)
        cannot ask, so an English-only model with another language is said
        in the log instead."""
        try:
            if not self._engine_uses_whisper_model():
                return
            from core.model_manager import (
                DEFAULT_MODEL_SLUG,
                english_only_mismatch,
                multilingual_counterpart,
            )

            slug = str(self.app_config.get("whisper_model") or DEFAULT_MODEL_SLUG).strip()
            if not english_only_mismatch(self.app_config, slug, language):
                return
            alt = multilingual_counterpart(self.app_config, slug)
        except Exception:  # noqa: BLE001 -- a warning must never block queueing
            logger.debug("English-only check failed", exc_info=True)
            return
        self.log(for_person(
            about_file(name, _("{model} understands English only.", model=short_model_name(self.app_config, slug))),
            detail=f"Warning: {name} will be transcribed with the '{slug}' model, which "
                   "understands English only; speech in another language comes out as "
                   f"wrong English text. Pick '{alt}' or another multilingual model in "
                   "the Transcribe tab.",
            problem=True,
        ))

    def _switch_transcribe_model(self, slug: str) -> bool:
        """Point the Transcribe-tab picker at ``slug`` the way a user pick does."""
        mvar = getattr(self, "transcribe_model_var", None)
        label_to_slug = getattr(self, "_transcribe_model_label_to_slug", None) or {}
        label = next((lbl for lbl, s in label_to_slug.items() if s == slug), None)
        if mvar is None or label is None:
            self.log(f"Could not switch to the '{slug}' model; pick it in Advanced settings.")
            return False
        mvar.set(label)
        self._on_model_selected()
        return str(self.app_config.get("whisper_model") or "") == slug

    def _apply_task_options(self, task: TranscriptionTask, choices: BatchChoices | None = None) -> bool:
        """Apply the Transcribe-tab language + clip-range options to a task.

        Shared by add() and _bulk_enqueue so a bulk-enqueued file gets the
        same per-task language override and optional time-slice as a single
        file enqueued through Transcribe. False refuses invalid bounds;
        the entry variables remain untouched.
        """
        choices = choices or batch_choices(self)
        if choices is None:
            return True
        if choices.lan_destination is not None:
            epoch, host, _cached_model = choices.lan_destination
            model = vars(self).get("_lan_model", "")
            code = vars(self).get("_lan_code", "")
            if (not code or not host or not model or distribution.is_store_build()
                    or (epoch, host, model) != _lan_destination(self)):
                show_error(self, _("Speech server"), _("Check the private code."))
                return False
            if choices.translation_warning or choices.pair_warning:
                show_error(self, _("Speech server"), choices.translation_warning or choices.pair_warning)
                return False
            task.lan_code, task.lan_host, task.lan_model, task.lan_epoch = code, host, model, epoch
        if choices.bounds is not None:
            from app.services.download_service import _parse_time_range

            try:
                start, end = _parse_time_range(*choices.bounds)
            except ValueError as exc:
                show_error(self, _("Invalid time range"), str(exc))
                return False
            task.clip_start, task.clip_end = start, end
        # Per-task language override. The picker shows "Auto" for the
        # default Whisper auto-detect; any other value is a language
        # name that maps to a known code via app.domain.languages.
        code = choices.language
        pair, why_not = choices.pair, choices.pair_warning
        if pair:
            task.languages = pair
        else:
            if why_not:
                self.log(for_person(display(why_not + " " + _("This file uses one language.")), problem=True))
            if code:
                task.language = code
        App._apply_translation_option(self, task, choices)
        return True

    def _apply_translation_option(self, task: TranscriptionTask, choices: BatchChoices | None = None) -> None:
        # "English translation" option: Whisper's own translate task, only
        # where the engine and model can do it (the checkbox is disabled
        # otherwise, and the worker refuses an unsupported combination).
        if (choices.translate if choices else bool(self.app_config.get("translate_to_english", False))):
            reason = choices.translation_warning if choices else self._translate_unsupported_reason()
            if reason:
                self.log(for_person(about_file(task.file_path, reason), problem=True,
                                    detail=f"English translation skipped for this file: {reason}"))
            else:
                task.whisper_task = "translate"

    def _run_input_check(
        self, work: Callable[[], _CheckResult], done: Callable[[_CheckResult], None],
    ) -> None:
        """Run a filesystem or media check without entering a nested Tk loop."""
        def report_failure(message: str = "") -> None:
            if not self._closing:
                show_error(self, _("Error"), message or _("Could not check the files or folders."))

        def work_then_post() -> None:
            try:
                result = work()
            except PermissionError as exc:
                if exc.filename:
                    path = Path(os.fsdecode(exc.filename))
                    data = user_data_dir()
                    folder = data if path.is_relative_to(data) else path
                    # Mark the shared core.config diagnostic for catalog extraction.
                    N_("You do not have permission to access {folder}.")
                    message = report_permission_error(folder, translate)
                    self.post_to_main(lambda: report_failure(message))
                else:
                    self.post_to_main(report_failure)
                return
            except Exception:
                self.post_to_main(report_failure)
                return
            self.post_to_main(lambda: done(result) if not self._closing else None)

        if self._closing:
            return
        try:
            threading.Thread(target=work_then_post, name="input-check", daemon=True).start()
        except RuntimeError:
            report_failure()

    def browse_folder(self) -> None:
        from app.dialogs.add_folder import add_folder

        folder = filedialog.askdirectory(parent=self, title=_("Add a folder"), mustexist=True)
        if folder:
            add_folder(self, [folder])

    def _bulk_enqueue(self, paths: list[str], *, folder: bool = False,
                      choices: BatchChoices | None = None,
                      still_selected: Callable[[str], bool] | None = None) -> None:
        """Validate and prepare the Browse or drop batch before starting a worker."""
        from core.watcher import is_transcribable

        if not paths or self._closing:
            return
        if still_selected is not None and choices is None:
            # Library scans are independent of the Transcribe tab's destination.
            choices = batch_choices(self, manual=False)
        if choices and not _model_still_ready(self, choices.model):
            return
        # Read the controls before returning to the event loop. While the
        # files are checked the user can prepare a different selection.
        pending = []
        for path in paths:
            task = TranscriptionTask(path)
            applied = (App._apply_task_options(self, task, choices) if choices else self._apply_task_options(task))
            if applied is False:
                return
            formats = choices.formats if choices else self.app_config.get("output_formats")
            task.output_formats = output_formats_for(task, formats, project={})
            if folder and choices:
                task.checked_output_template = choices.template
            pending.append(task)

        unavailable: list[tuple[str, str]] = []

        def collect() -> tuple[list[TranscriptionTask], list[str], list[str], list[str]]:
            from app.services.folder_scan import is_local_file
            from core.media_audio import repair_identity
            tasks, skipped, unreadable, too_long = [], [], [], []
            for task in pending:
                path = task.file_path
                # Library selection checks resident cloud items and the whole ancestry.
                if still_selected is not None and not still_selected(path):
                    skipped.append(path)
                    continue
                if folder and still_selected is None and not is_local_file(path):
                    unreadable.append(path)
                    continue
                if path and os.path.isfile(path):
                    notice = _cloud_advice() if _cloud_placeholder(path) else copy_lock_notice(path)
                    if notice:
                        unavailable.append((path, notice))
                    elif is_transcribable(path):
                        try:
                            task.source_identity = repair_identity(Path(path))
                        except OSError:
                            pass  # A temporary share failure is not evidence of a swap.
                        tasks.append(task)
                    else:
                        skipped.append(path)
                elif path and _path_too_long(path):
                    too_long.append(path)
                else:
                    unreadable.append(path)
            return tasks, skipped, unreadable, too_long

        selection = _model_selection(self)

        def collected(result: tuple[list[TranscriptionTask], list[str], list[str], list[str]]) -> None:
            # A file check can outlive an engine change. Never infer permission
            # to upload the submitted recordings from a later settings save.
            if selection[0] != _model_selection(self)[0] or (choices and selection != _model_selection(self)):
                _model_still_ready(self, selection)
                return
            if folder:
                for task in result[0]:
                    task.from_folder = True
            for path, notice in unavailable:
                self.log(for_person(about_file(path, notice), problem=True, path=path))
            self._prepare_batch(*result)

        self._run_input_check(collect, collected)

    def _prepare_batch(
        self, tasks: list[TranscriptionTask], skipped: list[str], unreadable: list[str], too_long: list[str],
    ) -> None:
        _report_unreadable(self, unreadable)
        _report_too_long(self, too_long)
        if self._closing:
            return
        if skipped:
            names = ", ".join(os.path.basename(p) for p in skipped[:5])
            more = f" (+{len(skipped) - 5} more)" if len(skipped) > 5 else ""
            told = bool(tasks or unreadable or too_long)  # else the box below says it
            line = f"Not queued, not audio or video: {names}{more}"
            self.log(for_person(display(_("Cannot transcribe these files") + f": {names}{more}"),
                                detail=line, problem=True) if told else for_details(line))
            if not told:
                show_error(
                    self, _("Cannot transcribe these files"),
                    _("None of the chosen files is audio or video."),
                    detail="\n".join(os.path.basename(p) for p in skipped),
                )
        if not tasks or self._closing:
            return
        self._check_task_destinations(tasks, lambda: self._enqueue_checked_batch(tasks))

    def _check_task_destinations(
        self, tasks: list[TranscriptionTask], on_success: Callable[[], None],
        *, validate_source: Callable[[], bool] | None = None,
    ) -> None:
        # Each submitted batch shares the language selection. A model
        # switch here is allowed before we prepare a worker.
        if not tasks[0].lan_host and not _confirm_task_model(self, tasks[0]):
            return
        selection = _model_selection(self)
        cfg = dict(self.app_config)
        active: list[TranscriptionTask] = []
        folder_batch = bool(tasks and getattr(tasks[0], "from_folder", False))
        index_batch = folder_batch or len(tasks) > 1
        if sys.platform == "darwin" or index_batch:
            active = [t for t in self.queue if t.status in ("waiting", "running", "paused")
                      and (index_batch or getattr(t, "queue_file_id", None) is None)]

        def check() -> tuple[bool, str, str] | None:
            from core.media_audio import check_added_files, start_recording_samples
            from core.task import cache_queue_identity
            start_recording_samples(tasks)
            for source in [*active, *tasks]:
                cache_queue_identity(source)
                if index_batch:
                    from app.services.folder_scan import source_key
                    source.folder_source_key = source_key(source.file_path)
            if validate_source is not None and not validate_source():
                return None
            # A checked template and format list must still apply at dispatch,
            # even if the user changes the selection while this batch waits.
            first = tasks[0]
            settings = first.task_settings or {}
            if folder_batch and getattr(first, "checked_output_template", None):
                template = str(first.checked_output_template)
            elif "output_filename_template" in settings:
                template = str(settings["output_filename_template"] or "{base}.{ext}")
            else:
                template = task_settings.output_template_for_preflight(cfg)
            from core.config import load_project_overrides
            folders: dict[str, str] = {}
            chapters = settings.get("auto_chapters_enabled", cfg.get("auto_chapters_enabled", True))
            projects = {}
            for task in tasks:
                project = load_project_overrides(task.file_path)
                projects[task.file_path] = project
                formats = output_formats_for(task, cfg.get("output_formats"), project=project)
                task.checked_output_template = template
                task.output_formats = formats
                for folder in output_folders_for_paths(
                    [task.file_path], template, formats=formats,
                    translated=task.whisper_task == "translate",
                    language=None if task.languages else task.language,
                    chapters=bool(project.get("auto_chapters_enabled", chapters)),
                ):
                    folders.setdefault(os.path.normcase(folder), folder)
            result = check_output_folders_writable(list(folders.values()))
            if result[0]:
                check_added_files(tasks)
                for task in tasks:
                    if not task.lan_host:
                        _find_saved_part(task, cfg, projects[task.file_path])
            if result[0] and validate_source is not None and not validate_source():
                return None
            return result

        def checked(result: tuple[bool, str, str] | None) -> None:
            if result is None:
                show_error(self, _("Cannot transcribe this file"),
                           _("The selected file changed. Choose it again."))
                return
            ok, folder, detail = result
            if not ok:
                show_error(
                    self, _("Output folder not writable"),
                    _("The disk is full.") + "\n" + folder if isinstance(detail, DiskFullDetail) else
                    _("Cannot write to {folder}. Move or copy the file to a writable folder, or check folder permissions.",
                      folder=folder),
                    detail=detail,
                )
                return
            if selection[0] != _model_selection(self)[0]:
                _model_still_ready(self, selection)
                return
            if not tasks[0].lan_host and selection != _model_selection(self) and not _confirm_task_model(self, tasks[0]):
                return
            on_success()

        self._run_input_check(check, checked)

    def _enqueue_checked_batch(self, tasks: list[TranscriptionTask]) -> None:
        from app.dialogs.media_audio import choose_queued_audio

        tasks = _set_aside_silent_files(self, tasks)
        if not tasks:
            return
        selection = _model_selection(self)
        remote = bool(tasks[0].lan_host)
        missing = not remote and App._needs_model_download(self)
        # The track picker runs the event loop. Keep the whole batch out of the live queue
        # until every selection is settled and the model is loaded: a load that fails keeps the answers.
        multi = [t for t in tasks if t.audio_check and len(t.audio_check[1]) > 1]
        shared = (len(multi) > 1 and all(getattr(t, "from_folder", False) for t in tasks)
                  and all(t.audio_check == multi[0].audio_check for t in multi))
        track = None
        if shared:
            from app.dialogs.media_audio import choose_audio_track

            checked = multi[0].audio_check
            assert checked is not None
            label = ngettext("Choose a track for {n} recording", "Choose a track for {n} recordings", len(multi))
            track = choose_audio_track(self, label, checked[1])
            if not _model_still_ready(self, selection):
                return
        selected = []
        for task in tasks:
            if shared and task.audio_check and len(task.audio_check[1]) > 1:
                task.audio_track = track
                accepted = track is not None
            else:
                accepted = choose_queued_audio(self, task)
            if not _model_still_ready(self, selection):
                return
            if accepted:
                selected.append(task)
        if remote:
            if selected:
                App._commit_checked_batch(self, selected, selection)
            return
        _offer_saved_parts(self, selected)
        if not _model_still_ready(self, selection):
            return
        if not selected:
            return
        if missing:
            App._wait_for_model(self, selected)
            return
        App._load_for_add(self, selected, lambda: App._commit_checked_batch(self, selected, selection))

    def _commit_checked_batch(self, selected: list[TranscriptionTask], selection: tuple[str, str]) -> None:
        # A restore or another addition may have landed during a picker or
        # model load. Index only new arrivals, then check the live queue again.
        if not _model_still_ready(self, selection):
            return
        if (any(getattr(t, "folder_source_key", None) is not None for t in selected)
                and _index_new_arrivals(self, lambda: App._commit_checked_batch(self, selected, selection))):
            return
        count = 0
        # A thousand paths would otherwise mean half a million same-file
        # comparisons on the event thread, each statting both files.
        active_keys = {(getattr(t, "folder_source_key", None), job_choices(t))
                       for t in _including_reruns(self) if t.status in ("waiting", "running", "paused")}
        # Another addition may have completed during the scan or model load.
        active_paths = {(os.path.normcase(os.path.abspath(t.file_path)), job_choices(t))
                        for t in _including_reruns(self) if t.status in ("waiting", "running", "paused")}
        for task in selected:
            key = getattr(task, "folder_source_key", None)
            identity = (key, job_choices(task))
            name = (os.path.normcase(os.path.abspath(task.file_path)), job_choices(task))
            duplicate = (identity in active_keys or name in active_paths
                         if key is not None else self._same_job_active(task))
            if duplicate:
                self.log(for_person(_("Already in the queue: {name}", name=os.path.basename(task.file_path))))
                continue
            active_keys.add(identity)
            active_paths.add(name)
            task.follows_model_picker = not task.lan_host
            _queue_approved(self, task, persist=False)
            count += 1
        if count and not self._closing:
            _remember_waiting(self, self.queue[-count:])
            self.pb["value"] = 0
            self.nb.select(self.t2)
            self.log(f"Enqueued {count} files")
            self.refresh()

    def _model_bytes_present(self) -> bool:
        """True when no Whisper model download is needed for this engine.

        Cheap probe used by the lazy-load enqueue gate to decide
        whether to surface the model download dialog. The resolved model
        folder must hold its ``model.bin``: a folder alone can be a
        killed download, which the worker then fails to load. Deeper
        corruption still surfaces via the worker's ``startup_error``.
        """
        from core.backends.availability import _faster_whisper_model_present, uses_whisper_catalog

        engine = str(self.app_config.get("transcribe_backend") or "").strip().lower()
        if not uses_whisper_catalog(engine):
            return True
        if engine == "mlx_whisper":
            # The Apple-silicon engine keeps its own copy of the model.
            from core.backends import mlx_whisper_be

            return mlx_whisper_be.model_present(self.app_config)
        return _faster_whisper_model_present(self.app_config)

    def _restore_download_requests(self) -> None:
        if not self.history:
            return
        try:
            for record in reversed(self.history.pending_downloads()):
                if any(t.history_id == record["id"] for t in self.download_queue):
                    continue
                row = self.download_service._saved_row(record)
                if row:
                    row.transcript_error = "paused"
                    self.download_queue.append(row)
            self.refresh_download_queue()
        except Exception:
            logger.exception("Could not restore pending transcripts")

    def _settle_model_requests(self, success: bool) -> None:
        # Consume before invoking. Modal nested event loops can deliver another
        # completion or Cancel while the worker starts.
        for row in list(_inst_attr(self, "download_queue", ())):
            resume = getattr(row, "model_continuation", None)
            if resume and not (success and row.model_retried):
                row.model_continuation = None
                resume(success)

    def enqueue_transcription_from_download(
        self, file_path: str, language: str, source_download: "Any" = None
    ) -> None:
        """Auto-transcribe-after-download wiring: push a task without freezing.

        Runs on the Tk main thread (the download-complete handler). A
        cold Whisper-model load takes 10–60 s, and the old code waited
        for the worker's ``ready`` event synchronously here — which
        froze the whole UI after every download with the checkbox on
        (the "Transcribe after download freezes the app" bug).

        Instead we spawn a worker if none is alive yet and poll for
        readiness with ``after()`` so the event loop keeps running; the
        task is enqueued the moment a worker reports ready. Model setup
        owns one retry. A failed request stays available on the saved row.
        """
        base = os.path.basename(file_path)
        task = TranscriptionTask(file_path)
        task.missing_parts = getattr(source_download, "missing_parts", 0)
        if source_download is not None:
            from core import download_guard
            from core.media_audio import repair_identity

            completed = getattr(source_download, "completed_media", None) or {}
            if completed:
                # Reuse the transfer's stamp. A model probe or log callback
                # may have allowed the path to change before this handoff.
                stamp = completed.get(download_guard.norm(file_path))
                if stamp is not None:
                    task.source_identity = stamp[2], stamp[3], stamp[1]
                    evidence = getattr(source_download, "completed_sample", None)
                    if evidence and evidence[:2] == (download_guard.norm(file_path), tuple(stamp)):
                        task.source_digest = evidence[2]
            else:
                try:
                    task.source_identity = repair_identity(Path(file_path))
                except OSError:
                    # A missing download cannot be identified by a later stat.
                    pass

        ordinary = source_download is not None and not getattr(source_download, "make_subbed_video", False)
        if ordinary and source_download is not None:
            source_download.transcript_paths = []
            source_download.transcript_error = ""
            source_download.model_retried = False
            history = _inst_attr(self, "history")
            row_id = getattr(source_download, "history_id", 0)
            if type(row_id) is int:
                task.download_id = row_id
            if row_id and hasattr(history, "set_transcript_pending"):
                try:
                    history.set_transcript_pending(row_id, True)
                except Exception:
                    logger.exception("Could not record pending transcript")

        def _enqueue() -> None:
            # The model-load wait can run up to ~120 s. If the user cancelled
            # or removed this download during that window, don't resurrect it
            # — re-stamping 'transcribing' and enqueuing a transcription for a
            # download they explicitly cancelled (Audit P2-3).
            if source_download is not None and getattr(
                source_download, "status", None
            ) in ("cancelled", "error"):
                return
            # That wait can last minutes: the file may have been queued by
            # hand meanwhile (or an earlier copy of it is still in the
            # queue). Transcribing it twice would race on the same output
            # files, so a still-active job blocks the auto enqueue — the
            # same guard the watched folder and Re-run use — and the
            # download row is handed back instead of mirroring a run that
            # will never happen.
            changed = source_download is not None and (
                task.source_identity is None or not source_unchanged(task, quick=True)
            )
            if getattr(source_download, "translate_to_english", False):
                # The worker checks the actual model again if it changed
                # during the download, before writing or burning subtitles.
                task.whisper_task = "translate"
            if changed or App._same_job_active(self, task):
                reason = "changed or disappeared" if changed else "is already in the queue"
                self.log(for_person(
                    about_file(base, _("The selected file changed. Choose it again.")) if changed
                    else _("Already in the queue: {name}", name=base),
                    detail=f"Auto-transcribe skipped: {base} {reason}.", problem=changed, path=file_path))
                if source_download is not None:
                    source_download.transcription_task = None
                    if getattr(source_download, "make_subbed_video", False):
                        from app.services.subbed_video import end_chain

                        end_chain(
                            self, source_download, "error",
                            error=("The downloaded file changed; no subtitled video was made."
                                   if changed else "The file was already queued for transcription; "
                                   "no subtitled video was made."),
                        )
                        return
                    source_download.transcript_error = "changed" if changed else "duplicate"
                    source_download.status = "finished"
                    if getattr(source_download, "end_time", None) is None:
                        source_download.end_time = time.time()
                    self.refresh_download_queue()
                return
            # A track picked by hand can be a dub in another language than the page.
            spoken = getattr(source_download, "audio_language", None)
            task.language = (getattr(source_download, "transcribe_language", None)
                             or (language if spoken is None else spoken))
            task.implicit_language = bool(task.language and not getattr(source_download, "transcribe_language", None))
            # Link the originating download row to this transcription so
            # the Download tab shows "transcribing" + live progress, then
            # flips back to "finished" when the transcription ends.
            if source_download is not None:
                task.source_download = source_download
                source_download.transcription_task = task
                source_download.status = "transcribing"
                source_download.end_time = None  # the Time column keeps counting while it transcribes
                self.refresh_download_queue()
            _queue_approved(self, task)
            self._warn_english_only(task.language or None, base)
            App._note_mixed_not_applied(self, base)  # a class call: test stand-ins lack it
            self.refresh()

        def _on_timeout() -> None:
            self.log(_model_did_not_load(self, file_path, f"Auto-transcribe skipped: the model did not load for {base}"))
            if source_download is None:
                return
            source_download.transcription_task = None
            if getattr(source_download, "status", None) in ("cancelled", "error"):
                pass  # the user's Cancel (or an error) stands
            elif getattr(source_download, "make_subbed_video", False):
                from app.services.subbed_video import end_chain
                end_chain(
                    self, source_download, "error",
                    error="The Whisper model did not load in time; no subtitled video was made.",
                )
                return
            else:
                source_download.transcript_error = "model"
                source_download.status = "finished"
                if getattr(source_download, "end_time", None) is None:
                    source_download.end_time = time.time()
            self.refresh_download_queue()

        def _wait(retry: bool = False) -> None:
            def _resume(success: bool) -> None:
                if source_download is None or source_download.status != "transcribing":
                    return
                if success and not retry:
                    source_download.model_retried = True
                    _wait(True)
                else:
                    _on_timeout()

            def _complete(ready: bool) -> None:
                if ordinary and source_download is not None:
                    if source_download.model_continuation is not _resume:
                        return
                    if not ready and not retry and (_inst_attr(self, "model_setup_running")
                                      or _inst_attr(self, "_model_setup_scheduled")):
                        return  # The setup window now owns this continuation.
                    source_download.model_continuation = None
                if ready:
                    _enqueue()
                else:
                    _on_timeout()

            if ordinary and source_download is not None:
                source_download.model_continuation = _resume
                if _inst_attr(self, "model_setup_running") or _inst_attr(self, "_model_setup_scheduled"):
                    return
            try:
                self._when_worker_ready(
                    lambda: _complete(True), on_timeout=lambda: _complete(False),
                    loading_label=f"will transcribe {base} when ready.",
                )
            except Exception:
                if ordinary and source_download is not None:
                    source_download.model_continuation = None
                if not retry:
                    raise
                logger.exception("Could not restart model after setup")
                _on_timeout()

        _wait()

    def _when_worker_ready(
        self,
        on_ready: Callable[[], None],
        *,
        on_timeout: Callable[[], None] | None = None,
        loading_label: str = "",
        deadline: float | None = None,
    ) -> None:
        """Run ``on_ready`` on the Tk main thread once a transcription
        worker is loaded, without blocking the event loop.

        Every main-thread enqueue path (auto-transcribe-after-download,
        crash-resume, watched-folder) used to call
        ``ensure_worker_ready(headless=True)``, which blocks on a
        ``threading.Event.wait`` for up to the model-load timeout. Those
        handlers run on the Tk main thread, so a cold model load froze
        the whole UI. This starts a worker when no model load is pending and polls
        for readiness with ``after()`` instead; ``on_timeout`` (if
        given) runs when the load doesn't finish within the timeout.
        """
        svc = self.transcription_service
        if svc.ready_workers():
            on_ready()
            return
        # Reuse a healthy load or a replacement that is already scheduled.
        if not svc.model_load_pending():
            svc.start_worker(temporary=False)
            if loading_label:
                self.log(f"Loading Whisper model — {loading_label}")
        started = time.monotonic()
        hard_deadline = deadline if deadline is not None else started + HEADLESS_LOAD_CAP_S

        def _await_ready() -> None:
            if svc.ready_workers():
                on_ready()
                return
            now = time.monotonic()
            # A healthy load or a scheduled restart can still become ready.
            # Give up once the remaining processes are only shutting down.
            if not svc.model_load_pending():
                # The reader posts startup_error before worker_exit. A dead
                # process is still registered until the event poll drains it.
                if now < hard_deadline and any(
                    not w.get("ready") and (proc := w.get("process")) is not None
                    and w.get("shutdown_process") is not proc and proc.poll() is not None
                    for w in _inst_attr(self, "workers", ())
                ):
                    self.after(400, _await_ready)
                    return
                # Say what happened: "timed out" here sent people looking for a slow disk.
                # on_timeout names the file it could not transcribe.
                self.log(for_details("The transcription engine stopped while loading the Whisper model."))
                if on_timeout is not None:
                    on_timeout()
                return
            if now >= hard_deadline:
                self.log(for_details(f"The Whisper model did not finish loading within "
                                     f"{HEADLESS_LOAD_CAP_S / 60:.0f} minutes."))
                if on_timeout is not None:
                    on_timeout()
                return
            self.after(400, _await_ready)

        self.after(400, _await_ready)

    current_video_key: tuple[str, str] | None = None
    current_video_key_url = ""

    def open_playlist_dialog(self, url: str, title: str, entries: list[Entry]) -> None:
        from app.dialogs.playlist_dialog import PlaylistDialog

        PlaylistDialog(self, title, entries)

    def add_download(self) -> None:
        self.download_service.enqueue_from_form()

    # Right-click context menus -----------------------------------------------
    def menu_row(self, e: tk.Event) -> None:
        request = object()
        self._task_menu_request = request
        item = self.tree.identify_row(e.y)
        if not item:
            return
        sel = self.tree.selection()
        # If the right-clicked row is part of a multi-row selection, act
        # on the whole selection (bulk) rather than resetting to one row.
        if item in sel and len(sel) > 1:
            tasks = [t for t in (self.row_map.get(i) for i in sel) if t]
            if tasks:
                self._bulk_task_menu(tasks, e)
            return
        self.tree.selection_set(item)
        task = self.row_map.get(item)
        if not task:
            return
        x, y = e.x_root, e.y_root
        if task.status == "error":
            path = task.file_path

            def checked(missing: bool) -> None:
                if (self._task_menu_request is request and self.row_map.get(item) is task
                        and self.tree.selection() == (item,)):
                    self._post_task_menu(task, x, y, missing and task.file_path == path)

            self._run_input_check(lambda: missing_input_file(path), checked)
        else:
            self._post_task_menu(task, x, y, False)

    def _post_task_menu(self, task: TranscriptionTask, x: int, y: int, missing: bool) -> None:
        # Drive the menu entries from the SAME pure helper the always-visible
        # action bar uses (button_states_for_status), so the two can never
        # disagree about which actions a status offers.
        from app.widgets.tabs import button_states_for_status, should_offer_locate
        states = button_states_for_status(task.status, self._task_has_checkpoint(task))
        m = _context_menu(self)
        if task.status in ("running", "paused", "cancelled", "error") and getattr(task, "draft_cues", None):
            from app.widgets.read_along import open_draft
            m.add_command(label=_("Read along"), command=lambda: open_draft(self, task))
        if states["pause"] and not getattr(task, "lan_host", ""):
            m.add_command(label=_("Pause"), command=lambda: self.pause(task))
        if states["resume"] and task.status == "paused":
            m.add_command(label=_("Resume"), command=lambda: self.resume(task))
        if states["cancel"]:
            m.add_command(label=_("Cancel"), command=lambda: self.cancel(task))
            if getattr(task, "lan_host", "") and task.lan_waiting:
                m.add_command(label=_("Retry locally"), command=lambda: self._retry_locally(task))
        if task.status == "waiting":
            m.add_command(label=_("Do next"), command=lambda: self.move_waiting(0, task))
        if task.status == "waiting" and states["remove"]:
            m.add_command(label=_("Remove"), command=lambda: self.remove_task(task))
        if task.status in ("finished", "cancelled", "error"):
            if task.status == "finished":
                # Nothing was recognised: there is no text to view, export or draw into a video.
                has_text = not getattr(task, "no_speech", False)
                if has_text:
                    m.add_command(
                        label=_("Open transcript"),
                        command=lambda: self.open_transcript_viewer_for(
                            task.file_path, self._task_json_output(task),
                            task_transcript_language(task),
                            allow_guess=getattr(task, "output_paths", None) is None,
                            output_paths=getattr(task, "output_paths", None),
                            **({"playback_path": p} if (p := task_repair_path(task)) else {}),
                        ),
                    )
                out_file = task_output_file(task)
                m.add_command(
                    label=folder_action_label(
                        _("Open output folder"), _("Open Output Folder in Finder"), out_file),
                    command=lambda: self._open_folder(task_output_folder(task), select=out_file),
                )
                if has_text:
                    m.add_command(
                        label=_("Export → oTranscribe (.otr)"),
                        command=lambda: self.integrations_service.export_task_to_otr(task),
                    )
                    m.add_command(
                        label=_("Burn subtitles into video..."),
                        command=lambda: self._burn_subs_for(task),
                    )
                    if (task.file_path.lower().endswith(".mp4") and not missing
                            and getattr(task, "output_paths", None) and task_srt_output(task)):
                        m.add_command(label=_("Save video with switchable subtitles…"),
                                      command=lambda: self._burn_subs_for(task, switchable=True))
                m.add_separator()
            if states["resume"]:
                m.add_command(label=_("Resume"), command=lambda: self.resume_task(task))
            if should_offer_locate(task.status, not missing):
                m.add_command(label=_("Locate file…"), command=lambda: self._locate_task_file(task))
            if task.status == "error":
                from app.services.transcription_service import plan_smaller_model_retry

                if plan_smaller_model_retry(task, self.app_config) is not None:
                    m.add_command(
                        label=_("Retry with a smaller model"),
                        command=lambda: self._retry_with_smaller_model(task),
                    )
            if states["rerun"]:
                if getattr(task, "lan_host", "") and task.status in ("cancelled", "error"):
                    m.add_command(label=_("Retry locally"), command=lambda: self._retry_locally(task))
                else:
                    m.add_command(label=_("Re-run"), command=lambda: self._rerun_task(task))
            if states["remove"]:
                m.add_command(label=_("Remove"), command=lambda: self.remove_task(task))
        m.tk_popup(x, y)

    def _task_has_checkpoint(self, task: TranscriptionTask) -> bool:
        """Use the worker's checkpoint report on each Queue refresh."""
        from app.widgets.tabs import can_resume

        return can_resume(task)

    def download_menu_row(self, e: tk.Event) -> None:
        item = self.download_tree.identify_row(e.y)
        if not item:
            return
        sel = self.download_tree.selection()
        if item in sel and len(sel) > 1:
            tasks = [t for t in (self.download_row_map.get(i) for i in sel) if t]
            if tasks:
                self._bulk_download_menu(tasks, e)
            return
        task = self.download_row_map.get(item)
        if not task:
            return
        from app.services.download_service import _is_smtv_task
        from app.widgets.tabs import download_button_states_for_status
        result = App._download_result_file(task)
        dstates = download_button_states_for_status(
            task.status, is_smtv=_is_smtv_task(task), has_saved_file=result is not None
        )
        m = _context_menu(self)
        if task.status in ("waiting", "running", "transcribing", "burning"):
            # "transcribing" = the download finished and handed off to an
            # auto-transcribe; Cancel here stops that linked task too
            # (cancel_download unlinks + cancels transcription_task).
            # "burning" = the subtitled-video burn; Cancel kills its ffmpeg.
            if dstates["pause"]:
                m.add_command(label=_("Pause"), command=lambda: self.pause_download(task))
            m.add_command(label=_("Cancel"), command=lambda: self.cancel_download(task))
        elif task.status == "paused":
            m.add_command(label=_("Resume"), command=lambda: self.resume_download(task))
            m.add_command(label=_("Cancel"), command=lambda: self.cancel_download(task))
        elif task.status in ("finished", "cancelled", "error"):
            if result:
                m.add_command(
                    label=_("Open file"),
                    command=lambda: App._open_checked_download(self, task, result),
                )
            transcript_file = App._download_transcript_file(task) if task.status == "finished" else None
            if transcript_file:
                m.add_command(
                    label=_("Open transcript"),
                    command=lambda p=transcript_file: self._open_download_result(task, p),
                )
            if App._can_transcribe_saved(task):
                m.add_command(
                    label=pgettext("button", "Transcribe"),
                    command=lambda: self._transcribe_saved_download(task),
                )
            m.add_command(
                label=folder_action_label(
                    _("Open download folder"), _("Open Download Folder in Finder"), result),
                command=lambda: self._open_folder(task.folder, select=result),
            )
            m.add_command(label=_("Re-run"), command=lambda: self._rerun_download(task))
            m.add_command(label=_("Remove"), command=lambda: self.remove_download(task))
        m.tk_popup(e.x_root, e.y_root)

    # --- bulk (multi-select) queue actions -----------------------------------
    def _bulk_apply(self, tasks: list[Any], fn: Callable[[Any], Any]) -> None:
        for t in list(tasks):
            try:
                fn(t)
            except Exception:  # noqa: BLE001
                pass

    def _resumable_tasks(self, tasks: list[Any]) -> list[Any]:
        return [task for task in tasks if self._task_has_checkpoint(task)]

    def _active_dup_in_queue(self, file_path: str, *, rerun: TranscriptionTask | None = None) -> bool:
        """True if a non-terminal queue task already targets ``file_path``.

        Re-run / Resume re-enqueue a fresh task from a terminal (finished /
        cancelled / error) row. Without this guard, double-clicking Re-run
        (or re-running while a previous re-run of the same file is still
        waiting / running) enqueues a SECOND concurrent transcription of the
        same file — wasted work and confusing duplicate rows. Mirrors the
        watched-folder dedup in :meth:`_enqueue_watched_file`: skip only when
        a same-path task is still pending; a finished/cancelled/error row
        does not block a fresh re-run.
        """
        for existing in _including_reruns(self):
            try:
                # Status first: a finished row costs no filesystem calls (this
                # runs on the Tk thread, once per queue row, per candidate).
                if getattr(existing, "status", "") in ("finished", "cancelled", "error"):
                    continue
                if rerun is not None and job_choices(existing) != job_choices(rerun):
                    continue
                if _same_file(os.path.abspath(existing.file_path), os.path.abspath(file_path)):
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _bulk_rerun(self, tasks: list[Any]) -> None:
        # Check the current take, not the previous run's stamp. Independent
        # drives must not wait for a disconnected share to time out.
        drives: dict[str, list[Any]] = {}
        for task in tasks:
            drives.setdefault(os.path.normcase(os.path.splitdrive(task.file_path)[0]), []).append(task)
        for drive, group in drives.items():
            App._check_reruns(self, group, drive, single=len(tasks) == 1)

    def _check_reruns(self, tasks: list[Any], drive: str, *, single: bool) -> None:
        downloads = {r.history_id: r.saved_path for r in _inst_attr(self, "download_queue", []) or []
                     if getattr(r, "history_id", 0) and getattr(r, "saved_path", "")}
        linked = {id(t): downloads.get(getattr(t, "download_id", 0), "") for t in tasks}
        candidates = {id(t) for t in tasks if not getattr(t, "repair_name", None)}
        strict = {id(t) for t in tasks if t.status == "error" or getattr(t, "live_marks", None)}
        keys: dict[int, tuple[int, int] | str] = {}
        request = object()
        for t in tasks:
            t._rerun_request = request
        # A headless queue without an input checker can only stage jobs.
        if "app_config" not in vars(self) or not getattr(self, "_run_input_check", None):
            App._start_reruns(self, tasks)
            return
        selected = [(t, t.file_path, t.status) for t in tasks]
        selection = task_settings.model_selection(self.app_config)

        def inspect_inputs() -> dict[int, tuple[int, int, int] | None]:
            from core.media_audio import repair_identity
            from app.services.folder_scan import source_key

            checked_files: dict[int, tuple[int, int, int] | None] = {}
            for task, path, _status in selected:
                key = id(task)
                if linked[key] and not _same_file(linked[key], path):
                    linked[key] = ""
                if key not in candidates:
                    keys[key] = source_key(path)
                    continue
                try:
                    if key in strict:
                        checked_files[key] = repair_identity(Path(path))
                        keys[key] = source_key(path)
                    else:
                        info = os.stat(path)
                        checked_files[key] = info.st_size, info.st_mtime_ns, info.st_ino
                        keys[key] = ((info.st_dev, info.st_ino) if info.st_ino
                                     else os.path.normcase(os.path.abspath(path)))
                except (FileNotFoundError, NotADirectoryError):
                    checked_files[key] = None
                except (OSError, ValueError):
                    # Unknown is distinct from missing. Only skip this row.
                    continue
            return checked_files

        def checked(identities: dict[int, tuple[int, int, int] | None]) -> None:
            if selection != task_settings.model_selection(self.app_config):
                self.log(for_person(_("Cancelled.")))
                return
            if _index_new_arrivals(self, lambda: checked(identities), drive=drive):
                return
            queued = {id(t) for t in self.queue}
            ready = []
            for task, path, status in selected:
                if (id(task) not in queued or task.file_path != path or task.status != status
                        or task._rerun_request is not request):
                    continue
                if id(task) in candidates and id(task) not in identities:
                    self.log(for_person(f"{path}: " + _("Could not check the files or folders."), problem=True))
                elif id(task) in identities and identities[id(task)] is None:
                    if single and status == "error":
                        self._locate_task_file(task)
                        return
                    self.log(for_person(_("That file is no longer at:\n{path}", path=path), problem=True))
                else:
                    ready.append(task)
            if ready:
                App._start_reruns(self, ready, identities, keys, linked)

        self._run_input_check(inspect_inputs, checked)

    def _start_reruns(self, tasks: list[Any],
                      identities: dict[int, tuple[int, int, int] | None] | None = None,
                      keys: dict[int, tuple[int, int] | str] | None = None,
                      linked: dict[int, str] | None = None) -> None:
        if not all(_confirm_task_model(self, task) for task in tasks):
            return
        selection = _model_selection(self)
        paired = any(getattr(t, "lan_host", "") for t in tasks)
        if paired and not all(_allow_local_retry(self, t) for t in tasks):
            return
        if paired and App._needs_model_download(self):
            if not App._ensure_transcribe_ready(self):
                return
        elif not App._load_worker(self, "Re-run"):
            _say_unloaded(self, tasks)
            return
        if not _model_still_ready(self, selection):
            return
        pending = vars(self).setdefault("_saving_reruns", {})
        accepted: list[tuple[Any, TranscriptionTask]] = []
        approved = task_settings.model_selection(_inst_attr(self, "app_config", {}) or {})
        active = [row for row in _including_reruns(self)
                  if row.status not in ("finished", "cancelled", "error")]
        names = {(os.path.normcase(os.path.abspath(row.file_path)), job_choices(row)) for row in active}
        sources = {(getattr(row, "folder_source_key", None), job_choices(row)) for row in active}
        for t in tasks:
            key = keys.get(id(t)) if keys else None
            name = os.path.normcase(os.path.abspath(t.file_path)), job_choices(t)
            source = key, job_choices(t)
            if (name in names or source in sources if key is not None
                    else App._active_dup_in_queue(self, t.file_path, rerun=t)):
                self.log(for_person(
                    _("Already in the queue: {name}", name=os.path.basename(t.file_path)),
                    detail=f"Re-run skipped: {os.path.basename(t.file_path)} is already in the queue."))
                continue
            names.add(name)
            sources.add(source)
            nt = TranscriptionTask(t.file_path)
            nt.folder_source_key = key
            if identities is not None:
                nt.source_identity = identities.get(id(t))
            nt.open_when_done = bool(getattr(t, "open_when_done", False))
            nt.missing_parts = getattr(t, "missing_parts", 0)
            nt.download_id = getattr(t, "download_id", 0)
            nt.audio_track = getattr(t, "audio_track", None)
            nt.separate_channels = getattr(t, "separate_channels", False)
            nt.repair_name = getattr(t, "repair_name", None)
            nt.repair_identity = getattr(t, "repair_identity", None)
            nt.repair_digest = getattr(t, "repair_digest", "")
            if nt.repair_name:
                nt.source_identity = getattr(t, "source_identity", None)
                nt.source_digest = getattr(t, "source_digest", "")
            if (getattr(t, "live_marks", None) and nt.source_identity is not None
                    and nt.source_identity == t.source_identity):
                nt.live_marks = list(t.live_marks)
                nt.source_digest = t.source_digest
            if getattr(t, "language", None):
                nt.language = t.language
                nt.implicit_language = getattr(t, "implicit_language", False)
            nt.languages = getattr(t, "languages", None)
            # Preserve the time-range slice across re-run (mirrors the Download
            # tab's _rerun_download fix) — without this a clipped row re-runs
            # the WHOLE file instead of the slice the user picked.
            nt.clip_start = getattr(t, "clip_start", None)
            nt.clip_end = getattr(t, "clip_end", None)
            nt.whisper_task = getattr(t, "whisper_task", "transcribe")
            if getattr(t, "lan_host", ""):
                nt.output_formats = t.output_formats
                nt.checked_output_template = t.checked_output_template
            pending[id(t)] = nt
            accepted.append((t, nt))

        batch = [new for old, new in accepted if not (
            old in self.queue and old.status in ("error", "cancelled")
            and (getattr(old, "waiting_history_id", 0) or getattr(old, "resume_interrupted_ids", ()))
        )]
        warnings: list[str] = []
        writer = threading.Thread(target=_remember_waiting, args=(self, batch, warnings.append),
                                  name="remember-reruns", daemon=False)

        def publish() -> None:
            if writer.is_alive():
                self.after(30, publish)
                return
            for message in warnings:
                self.log(message)
            for old, new in accepted:
                del pending[id(old)]
                _drop_replaced_row(self, old, new)
                _queue_approved(self, new, sample=False, persist=False,
                                checked_download=linked.get(id(old), "") if linked else None)
                new.queue_selection = approved
            _sample_sources(self.queue)
            self.refresh()

        if batch and isinstance(_inst_attr(self, "history"), HistoryDB):
            try:
                writer.start()
            except RuntimeError:
                for old, new in accepted:
                    del pending[id(old)]
                self.log(for_person(_("Could not check the files or folders."), problem=True))
                return
        publish()

    def _bulk_resume(self, tasks: list[Any]) -> None:
        from core.task import RESUME_REFUSED

        # Only an incomplete checkpoint needs the same decoder. Let the
        # worker decide when the checkpoint metadata isn't known here.
        cfg = _inst_attr(self, "app_config", {})
        model = cfg.get("model")
        current = model.get("name") if isinstance(model, dict) else None
        compatible = []
        for t in tasks:
            saved = getattr(t, "partial_model", "")
            if (saved and current and saved != current
                    and (t.status == "cancelled" or (t.status == "error" and getattr(t, "resume", False)))
                    and _model_selection(self)[0] == "faster_whisper"):
                notice = _("Choose {model} to resume, or choose Re-run to start again.", model=saved)
                if t.status == "cancelled":
                    t.error_reason = RESUME_REFUSED
                self.log(for_person(about_file(t.file_path, notice), problem=True, path=t.file_path,
                                    detail=f"{notice} {_('Model:')} {current}. {translate(RESUME_REFUSED)}"))
            else:
                compatible.append(t)
        if not compatible:
            return
        if not App._load_worker(self, "Resume"):
            _say_unloaded(self, compatible)
            return
        for t in compatible:
            if t.status == "error" and not self._task_has_checkpoint(t):
                continue
            if self._active_dup_in_queue(t.file_path) and not _only_other_kind_active(_including_reruns(self), t):
                self.log(for_person(
                    _("Already in the queue: {name}", name=os.path.basename(t.file_path)),
                    detail=f"Resume skipped: {os.path.basename(t.file_path)} is already in the queue."))
                continue
            nt = TranscriptionTask(t.file_path)
            nt.audio_track = getattr(t, "audio_track", None)
            nt.separate_channels = getattr(t, "separate_channels", False)
            nt.repair_name = getattr(t, "repair_name", None)
            nt.repair_identity = getattr(t, "repair_identity", None)
            nt.repair_digest = getattr(t, "repair_digest", "")
            nt.source_identity = getattr(t, "source_identity", None)
            nt.source_digest = getattr(t, "source_digest", "")
            nt.source_sample = getattr(t, "source_sample", "")
            nt.missing_parts = getattr(t, "missing_parts", 0)
            nt.download_id = getattr(t, "download_id", 0)
            nt.live_marks = list(getattr(t, "live_marks", ()) or ())
            if getattr(t, "language", None):
                nt.language = t.language
                nt.implicit_language = getattr(t, "implicit_language", False)
            nt.languages = getattr(t, "languages", None)
            nt.clip_start = getattr(t, "clip_start", None)
            nt.clip_end = getattr(t, "clip_end", None)
            nt.whisper_task = getattr(t, "whisper_task", "transcribe")
            # Continue with the options the interrupted run started with.
            task_settings.inherit(nt, t)
            nt.resume = True
            nt.resume_draft = (getattr(t, "progress", 0), getattr(t, "draft_cues", None) or [])
            nt.media_seconds = getattr(t, "media_seconds", None)
            nt.retry_output_id = getattr(t, "retry_output_id", "")
            nt.preserve_existing_run = getattr(t, "preserve_existing_run", False)
            nt.open_when_done = getattr(t, "open_when_done", False)
            nt.comparison_source = getattr(t, "comparison_source", None)
            formats = getattr(t, "output_formats", None)
            if nt.comparison_source:
                nt.output_formats = list(formats or [])
                if "json" not in nt.output_formats:
                    nt.output_formats.append("json")
            elif formats is not None:
                nt.output_formats = list(formats)
            nt.resume_from_checkpoint = getattr(t, "resume_checkpoint_id", "")
            nt.partial_model = getattr(t, "partial_model", "")
            if not nt.resume_from_checkpoint:
                nt.resume_offer_token = getattr(t, "resume_legacy_digest", "")
            nt.cancelled = False
            _drop_replaced_row(self, t, nt)
            _queue_approved(self, nt, sample=False)
        _sample_sources(self.queue)
        self.refresh()

    def _bulk_task_menu(self, tasks: list[Any], e: tk.Event) -> None:
        active = [t for t in tasks if t.status in ("waiting", "running", "paused")]
        terminal = [t for t in tasks if t.status in ("finished", "cancelled", "error")]
        if not active and not terminal:
            return
        m = _context_menu(self)
        if active:
            m.add_command(label=_("Cancel selected ({count})", count=len(active)),
                          command=lambda ts=active: self._bulk_apply(ts, self.cancel))
        if terminal:
            m.add_command(label=_("Re-run selected ({count})", count=len(terminal)),
                          command=lambda ts=terminal: self._bulk_rerun(ts))
            if resumable := self._resumable_tasks(terminal):
                m.add_command(label=_("Resume"),
                              command=lambda ts=resumable: self._bulk_resume(ts))
            m.add_command(label=_("Remove selected ({count})", count=len(terminal)),
                          command=lambda ts=terminal: self._bulk_apply(ts, self.remove_task))
        waiting = [t for t in tasks if t.status == "waiting"]
        if waiting:
            # Not-yet-started rows leave the list too, as the Remove button does.
            m.add_command(label=_("Remove waiting ({count})", count=len(waiting)),
                          command=lambda ts=waiting: self._bulk_apply(ts, self.remove_task))
        m.tk_popup(e.x_root, e.y_root)

    def _bulk_download_menu(self, tasks: list[Any], e: tk.Event) -> None:
        active = [t for t in tasks if t.status in ("waiting", "running", "transcribing", "burning")]
        terminal = [t for t in tasks if t.status in ("finished", "cancelled", "error")]
        if not active and not terminal:
            return
        m = _context_menu(self)
        if active:
            m.add_command(label=_("Cancel selected ({count})", count=len(active)),
                          command=lambda ts=active: self._bulk_apply(ts, self.cancel_download))
        failed = {id(t): (t, getattr(t, "_run_generation", 0)) for t in terminal if t.status == "error"}
        if failed:
            from app.services.download_service import _is_smtv_task, _same_media, _speech_choice
            from core import download_guard

            def eligible(task: VideoDownloadTask) -> bool:
                if (task.status != "error" or getattr(task, "_run_generation", 0) != failed[id(task)][1]
                        or offline.is_offline() or _inst_attr(self, "_closing", False)
                        or not any(t is task for t in self.download_queue)):
                    return False
                distribution.require_link_download(task.url if task.format_info and _is_smtv_task(task) else "")
                return not any(t.status not in ("finished", "error", "cancelled")
                               and download_guard.norm(t.folder) == download_guard.norm(task.folder)
                               and t.caption_only == task.caption_only
                               and t.make_subbed_video == task.make_subbed_video
                               and t.subtitles_enabled == task.subtitles_enabled
                               and bool(t.auto_transcribe) == bool(task.auto_transcribe)
                               and t.captions_first == task.captions_first
                               and (not (task.auto_transcribe or task.captions_first)
                                    or _speech_choice(task) == _speech_choice(t))
                               and t.subtitle_lang == task.subtitle_lang and t.caption_kind == task.caption_kind
                               and t.caption_langs == task.caption_langs and t.audio_language == task.audio_language
                               and t.format_info.get("caption_formats") == task.format_info.get("caption_formats")
                               and _same_media(task, t) for t in self.download_queue)

            def submit(task: VideoDownloadTask) -> None:
                if eligible(task):
                    selected = any(t is task for t in self._selected_downloads())
                    self._rerun_download(task, check=lambda: eligible(task) and (
                        not selected or any(t is task for t in self._selected_downloads())))

            dispatched = False

            def retry() -> None:
                nonlocal dispatched
                if dispatched:
                    return
                dispatched = True
                if index is not None:
                    m.entryconfigure(index, state="disabled")
                # Starting the first row or using a saved file can move the tree selection.
                selected = {id(t) for t in self._selected_downloads()}
                self._bulk_apply([t for key, (t, _) in failed.items() if key in selected], submit)

            m.add_command(label=_("Retry failed downloads ({count})", count=len(failed)), command=retry)
            index = m.index("end")
        if any(t.status != "error" for t in tasks) and terminal:
            m.add_command(label=_("Re-run selected ({count})", count=len(terminal)),
                          command=lambda ts=terminal: self._bulk_apply(ts, self._rerun_download))
        if terminal:
            m.add_command(label=_("Remove selected ({count})", count=len(terminal)),
                          command=lambda ts=terminal: self._bulk_apply(ts, self.remove_download))
        m.tk_popup(e.x_root, e.y_root)

    def _open_folder(self, folder: str, select: str | None = None) -> None:
        _open_folder_helper(folder, parent=self, select=select)

    def _retry_locally(self, task: TranscriptionTask) -> None:
        if task not in self.queue or not task.lan_host:
            return
        if task.status == "running" and task.lan_waiting:
            # Wait for the worker to acknowledge cancellation before rerunning.
            if not _allow_local_retry(self, task):
                return
            task.lan_retry_local = True
            self.cancel(task)
        elif task.status in ("cancelled", "error"):
            self._rerun_task(task)

    def _rerun_task(self, task: TranscriptionTask) -> None:
        App._bulk_rerun(self, [task])

    def _locate_task_file(self, task: TranscriptionTask) -> None:
        """Let the user pick a replacement for a failed task's missing input."""
        from core.media_audio import probe_replacement_audio, repair_identity
        from core.media_types import MEDIA_EXTENSIONS

        if self._closing or task.status != "error" or not _allow_local_retry(self, task):
            return
        chosen = filedialog.askopenfilename(
            parent=self,
            title=_("Locate file…"),
            filetypes=[
                (_("Audio and video"), " ".join("*" + ext for ext in MEDIA_EXTENSIONS)),
                (_("All files"), "*.*"),
            ],
        )
        if not chosen or self._closing or task not in self.queue:
            return
        fresh = relocate_task(task, chosen)
        old_path = task.file_path
        candidate = Path(chosen)

        def probe() -> tuple[tuple[int, int, int] | _LocateIssue, float | None]:
            try:
                if not missing_input_file(old_path):
                    return ("restored" if os.path.isfile(old_path) else "original_unreadable"), None
                if os.path.abspath(chosen) == os.path.abspath(old_path):
                    return "changed", None
                identity = repair_identity(candidate)
                status, duration = probe_replacement_audio(chosen, fresh.audio_track)
                if status != "ok":
                    return status, None
                if not missing_input_file(old_path):
                    return ("restored" if os.path.isfile(old_path) else "original_unreadable"), None
                if repair_identity(candidate) != identity:
                    return "changed", None
                return identity, duration
            except OSError:
                return "unreadable", None

        self._run_input_check(
            probe,
            lambda result: self._confirm_and_start_relocated_task(task, fresh, *result),
        )

    def _confirm_and_start_relocated_task(
        self, task: TranscriptionTask, fresh: TranscriptionTask,
        identity: tuple[int, int, int] | _LocateIssue, duration: float | None,
    ) -> None:
        from app.widgets.tabs import format_locate_confirmation

        if task not in self.queue or task.status != "error":
            return
        name = os.path.basename(fresh.file_path)
        if isinstance(identity, str):
            if identity == "restored":
                message = _("The original file is available again. Retry it from the queue.")
            elif identity == "changed":
                message = _("The selected file changed. Choose it again.")
            elif identity == "missing_track":
                message = _("Cannot open the selected audio track in {name}.", name=name)
            else:
                unreadable = os.path.basename(task.file_path) if identity == "original_unreadable" else name
                message = _("Cannot read audio in {name}.", name=unreadable)
            show_error(self, _("Cannot transcribe this file"), message)
            return

        def current() -> bool:
            if self._closing or task.status != "error" or task not in self.queue or not _allow_local_retry(self, task):
                return False
            if self._same_job_active(fresh):
                show_error(self, _("Locate file…"), _("Already in the queue: {name}", name=name))
                return False
            return True

        if not current():
            return
        if not messagebox.askyesno(
            _("Locate file…"), format_locate_confirmation(fresh.file_path, duration),
            parent=self,
        ) or self._closing:
            return

        fresh.source_identity = identity

        def enqueue_if_unchanged(valid: bool, selection: tuple[str, str]) -> None:
            if not current() or not _model_still_ready(self, selection):
                return
            if valid and missing_input_file(task.file_path) and source_unchanged(fresh, quick=True):
                _queue_approved(self, fresh)
                self.refresh()
            else:
                show_error(self, _("Cannot transcribe this file"),
                           _("The selected file changed. Choose it again."))

        def unchanged() -> bool:
            return missing_input_file(task.file_path) and source_unchanged(fresh)

        def enqueue() -> None:
            selection = _model_selection(self)
            if not current():
                return
            if not self._ensure_transcribe_ready():
                _say_unloaded(self, [fresh])
            elif current():
                self._run_input_check(unchanged, lambda valid: enqueue_if_unchanged(valid, selection))

        if current():
            self._check_task_destinations([fresh], enqueue, validate_source=unchanged)

    def resume_task(self, task: TranscriptionTask) -> None:
        """Re-enqueue a terminal task to resume from its checkpoint.

        We don't try to revive the original task object in place: the
        cancel path tore down its worker and the row is in a terminal
        state. A fresh TranscriptionTask carrying ``resume=True`` is
        clearer for the user (a new Queue row appears) and matches
        the existing ``_rerun_task`` pattern.

        A failed or cancelled job can resume only its own saved checkpoint.
        """
        if task.status == "error" and not self._task_has_checkpoint(task):
            return
        App._bulk_resume(self, [task])

    def _rerun_download(self, task: VideoDownloadTask, *, check: Callable[[], bool] | None = None) -> None:
        from app.domain.tasks import VideoDownloadTask as VDT
        service = _inst_attr(self, "download_service")
        if service and hasattr(service, "offer_saved") and service.offer_saved(task):
            return
        if check and not check():  # The saved-file prompt may have run a nested event loop.
            return
        copy = VDT(
            task.url, task.folder, task.format_label, task.format_info, task.title,
            subtitles_enabled=task.subtitles_enabled,
            subtitle_lang=task.subtitle_lang,
            detected_language=task.detected_language,
            # Preserve the time-range slice — without this a re-run silently
            # fetched the full video instead of the slice the user picked.
            section_start=task.section_start,
            section_end=task.section_end,
            # Preserve the caption-only shortcut — without this a retry of
            # a failed "use captions instead" task would silently fall
            # back to a full media download.
            caption_only=task.caption_only,
            caption_kind=task.caption_kind,
            caption_langs=getattr(task, "caption_langs", None),
            download_rate_limit_kib=getattr(task, "download_rate_limit_kib", 0),
            make_subbed_video=getattr(task, "make_subbed_video", False),
        )
        if task.status == "error":
            # Reuse only outputs that still pass the subtitle phase's stamp and content checks.
            copy.subtitle_receipts = dict(getattr(task, "subtitle_receipts", {}))
        if task.caption_only or task.status == "error":
            # Only live install snapshots can follow the media to a numbered name.
            copy.subtitle_files = dict(getattr(task, "subtitle_files", {}))
        copy.video_key = getattr(task, "video_key", None)
        copy.from_playlist = getattr(task, "from_playlist", False)
        copy.captions_first = getattr(task, "captions_first", False)
        copy.transcribe_language = getattr(task, "transcribe_language", None)
        copy.audio_language = getattr(task, "audio_language", None)
        copy.auto_transcribe = getattr(task, "auto_transcribe", None)
        copy.translate_to_english = getattr(task, "translate_to_english", False)
        # The unfinished files of a failed run are that run's own: the re-run continues them
        # instead of refusing them as someone else's (ADR 0019).
        copy.created_paths = list(getattr(task, "created_paths", None) or [])
        copy.partial_paths = list(getattr(task, "partial_paths", None) or [])
        copy.partial_stamps = getattr(task, "partial_stamps", None)
        copy.pending_sources = list(getattr(task, "pending_sources", None) or [])
        copy.source_snapshots = dict(getattr(task, "source_snapshots", {}))
        copy.merge_temps = set(getattr(task, "merge_temps", ()))
        copy.missing_pieces = set(getattr(task, "missing_pieces", ()))
        copy.media_source = getattr(task, "media_source", None)
        copy.stream_format_ids = set(getattr(task, "stream_format_ids", ()))
        copy._start_listing = getattr(task, "_start_listing", frozenset())
        self.download_queue.append(copy)
        # The files now belong to the new row: Cancel on the old failed row must not delete the
        # partial the new row is about to continue.
        task.partial_paths = []
        task.partial_stamps = None
        task.created_paths = []
        task.pending_sources = []
        task.source_snapshots = {}
        task.merge_temps = set()
        task.stream_format_ids = set()
        self.refresh_download_queue()
        self.download_service.process_queue()

    def set_download_duration(self, seconds: float) -> None:
        """Point the Download-tab position sliders at the probed video
        length. seconds <= 0 (live / unknown / SMTV) leaves them disabled."""
        dur = max(0.0, float(seconds or 0.0))
        self._download_duration = dur
        start = getattr(self, "download_start_scale", None)
        end = getattr(self, "download_end_scale", None)
        if start is None or end is None:
            return
        from app.services.download_service import _parse_timecode

        # A range may already have been typed while the probe was running.
        # Position the knobs without writing rounded values back to the fields.
        self._suppress_scale_cb = True
        try:
            for sc, field in ((start, "download_start_time_var"), (end, "download_end_time_var")):
                sc.configure(to=dur if dur > 0 else 1.0)
                var = _inst_attr(self, field)
                bound = _parse_timecode(var.get()) if var is not None else None
                if dur > 0:
                    sc.state(["!disabled"])
                sc.set(min(dur, bound or 0.0))
                if dur <= 0:
                    sc.state(["disabled"])
                    sc.grid_remove()  # no length, nothing to drag along
                else:
                    sc.grid()
        finally:
            self._suppress_scale_cb = False
        if getattr(self, "download_duration_var", None) is not None:
            from app.services.download_service import _fmt_timecode
            self.download_duration_var.set(
                _("video length {length} — drag to set the range", length=_fmt_timecode(dur))
                if dur > 0 else ""
            )

    def _sync_download_scale_from_text(self, which: str) -> None:
        """Move the position slider to match its Start/End field after a
        direct edit (typing, not dragging).

        _on_download_scale only writes slider -> field. Without this, typing
        a value directly left the slider at its old (usually 0:00:00)
        position -- invisible until the user later touched EITHER slider,
        at which point that slider's stale position silently overwrote the
        just-typed value back to wherever the knob visually still sat.
        """
        if getattr(self, "_suppress_scale_cb", False):
            return
        dur = getattr(self, "_download_duration", 0.0)
        if dur <= 0:
            return
        scale = getattr(
            self, "download_start_scale" if which == "start" else "download_end_scale",
            None,
        )
        if scale is None:
            return
        var = self.download_start_time_var if which == "start" else self.download_end_time_var
        try:
            raw = var.get()
        except Exception:  # noqa: BLE001
            return
        from app.services.download_service import _parse_timecode
        secs = _parse_timecode(raw)
        if secs is None:
            # Mid-typing (e.g. "0:0") or garbled -- leave the slider alone
            # rather than snapping it to a meaningless position.
            return
        secs = max(0.0, min(dur, secs))
        self._suppress_scale_cb = True
        try:
            scale.set(secs)
        finally:
            self._suppress_scale_cb = False

    def _on_download_scale(self, which: str, value: str) -> None:
        """A position slider moved — write its timecode into the matching
        Start/End field (0:00:00 stays the 'unset' sentinel).

        If the user drags one knob past the other, keep the visible range
        non-crossing by snapping the other knob to the same point. That keeps
        the UI readable even though the backend also sanitises invalid ranges.
        """
        if getattr(self, "_suppress_scale_cb", False):
            return
        # No probed video length → ignore stray drags (a disabled ttk.Scale
        # still accepts the mouse, and the range would be a useless 0..1s).
        if getattr(self, "_download_duration", 0.0) <= 0:
            return
        from app.services.download_service import _fmt_timecode, _parse_timecode
        try:
            secs = float(value)
        except (TypeError, ValueError):
            return
        tc = _fmt_timecode(secs)
        if which == "start":
            self.download_start_time_var.set(tc)
            end_raw = ""
            try:
                end_raw = self.download_end_time_var.get()
            except Exception:  # noqa: BLE001
                end_raw = ""
            end_secs = _parse_timecode(end_raw)
            if end_secs is not None and end_secs > 0 and secs > end_secs:
                end_scale = getattr(self, "download_end_scale", None)
                self._suppress_scale_cb = True
                try:
                    self.download_end_time_var.set(tc)
                    if end_scale is not None:
                        end_scale.set(secs)
                finally:
                    self._suppress_scale_cb = False
        else:
            self.download_end_time_var.set(tc)
            start_raw = ""
            try:
                start_raw = self.download_start_time_var.get()
            except Exception:  # noqa: BLE001
                start_raw = ""
            start_secs = _parse_timecode(start_raw)
            # A displayed zero means through the end, even after rounding.
            end_secs = _parse_timecode(tc)
            if start_secs is not None and end_secs is not None and 0 < end_secs < start_secs:
                start_scale = getattr(self, "download_start_scale", None)
                self._suppress_scale_cb = True
                try:
                    self.download_start_time_var.set(tc)
                    if start_scale is not None:
                        start_scale.set(secs)
                finally:
                    self._suppress_scale_cb = False

    def cancel_download(self, task: VideoDownloadTask) -> None:
        # Terminal-status guard (mirrors cancel()): the Esc question or a
        # context menu can still be open when the download ends, and a late
        # "yes" would turn a finished download into a cancelled one and
        # cancel the transcription that follows it.
        if getattr(task, "status", "") in ("finished", "cancelled", "error"):
            return
        # Paused, or waiting to start again: no worker runs that would clean
        # up after the cancel, so do its part (partial files, history row).
        no_worker = task.status in ("paused", "waiting")
        cancel_chain = task.status == "transcribing" and getattr(task, "make_subbed_video", False)
        if task.status == "transcribing" and not cancel_chain:
            task.model_continuation = None
            task.transcript_error = "cancelled"
        task.cancelled = True
        # Clear any pause hold so the (now cancelled) task can't be mistaken
        # for resumable, and a stale torn-down "paused" event can't resurrect
        # it (the _finish stale-pause guard only spares running/waiting).
        task.paused = False
        task.status = "cancelled"
        # Freeze the Elapsed column at the cancel moment.
        if task.end_time is None:
            task.end_time = time.time()
        # Snapshot task.process ONCE: the download worker thread can null it
        # (in _run_task's finally / _media_phase / _subtitle_phase) between
        # the truthiness test and the .poll() call, which on the shared
        # attribute would dereference None -> AttributeError on the Tk thread.
        proc = task.process
        if proc is not None and proc.poll() is None:
            # Tree-kill so the ffmpeg merge/extract child dies with yt-dlp;
            # otherwise it keeps the .part/output handle open and the
            # follow-up unlink/replace can fail with PermissionError.
            try:
                kill_download_tree(proc)
            except Exception:  # noqa: BLE001
                pass
        # If the download had already handed off to auto-transcribe, stop
        # that too and unlink it — otherwise the transcription keeps running
        # and finish_task would later overwrite this "cancelled" status.
        tr = getattr(task, "transcription_task", None)
        if cancel_chain:
            # Disconnecting the transcription also removes its completion
            # callback. Settle the download even during the model wait.
            from app.services.subbed_video import end_chain
            try:
                end_chain(self, task, "cancelled",
                          error="The transcription was cancelled; no subtitled video was made.")
            except Exception:
                logger.exception("Could not report subtitle cancellation")
        if tr is not None:
            task.transcription_task = None
            try:
                tr.source_download = None
                self.cancel(tr)
            except Exception:  # noqa: BLE001
                pass
        cancel_stopped = getattr(_inst_attr(self, "download_service"), "cancel_stopped", None)
        if no_worker and callable(cancel_stopped):
            cancel_stopped(task)
        App._star_queue_end(self)
        self.refresh_download_queue()

    def remove_download(self, task: VideoDownloadTask) -> None:
        task.model_continuation = None
        if getattr(task, "saved_queue_state", "") and task.status in ("waiting", "paused"):
            self.download_service._finish_history(task, "cancelled", [])
        # The person's decision: the next launch must not bring this row back.
        drop_download_request(self, getattr(task, "history_id", 0))
        if task in self.download_queue:
            self.download_queue.remove(task)
        App._star_queue_end(self)
        self.refresh_download_queue()

    def pause_download(self, task: VideoDownloadTask) -> None:
        """R2 "pause" for a download = STOP-AND-CONTINUE (not a true freeze).

        yt-dlp has no live pause signal, so we tear the process down the
        same way ``cancel_download`` does (reusing kill_process_tree) BUT:
          * land on status "paused" (not "cancelled"),
          * KEEP the partial .part file so resume can continue it,
          * only HOLD a linked auto-transcribe (don't cancel it permanently).

        SMTV downloads can't be paused (no HTTP Range on the CDN stream), so
        the action bar disables Pause for them; this method also guards.
        """
        from app.services.download_service import _is_smtv_task
        # Only a RUNNING download can be paused. A not-yet-started "waiting"
        # download has no process to stop-and-continue, and pausing it would
        # just strand it in "paused" (the action bar offers Cancel for waiting
        # rows, not Pause). Mirrors download_button_states_for_status.
        if task.status != "running":
            return
        if _is_smtv_task(task):
            self.log(for_details("Pause is unavailable for SMTV downloads (no resume point)."))
            return
        task.paused = True
        task.status = "paused"
        App._star_queue_end(self)
        # During the updater wait there may be no process to report a
        # pause. Close the open download row even in that case.
        if getattr(task, "history_id", 0):
            self.download_service._finish_history(task, "paused", [])
        if task.end_time is None:
            task.end_time = time.time()
        # Snapshot once (see cancel_download): the worker thread may null
        # task.process between the test and the .poll(), which would raise
        # AttributeError on the Tk thread and skip the tree-kill.
        proc = task.process
        if proc is not None and proc.poll() is None:
            # Same tree-kill as cancel so the ffmpeg child dies with yt-dlp
            # and releases the .part handle — but we do NOT delete the .part.
            try:
                kill_download_tree(proc)
            except Exception:  # noqa: BLE001
                pass
        # Hold (don't cancel) any linked auto-transcribe: keep it referenced
        # so a resume can re-establish the hand-off. The download row stops
        # mirroring its progress because the status is no longer "transcribing".
        if self.download_current is task:
            self.download_current = None
        self.refresh_download_queue()
        # Let the next waiting download (if any) start now that this one
        # released the single-download slot.
        self.download_service.process_queue()

    def resume_download(self, task: VideoDownloadTask) -> None:
        """Re-enqueue a paused download so yt-dlp continues its .part.

        build_download_command passes ``-c``/``--continue``, so re-running
        the SAME task resumes from the existing fragment instead of
        restarting at zero. We don't build a fresh task (unlike _rerun_
        download) precisely so the partial keeps its identity.
        """
        if task.status != "paused":
            return
        hold = getattr(task, "playlist_hold", None)
        if hold is not None:
            # These rows never started. One Resume releases only this automatic hold.
            for row in self.download_queue:
                if row.status == "paused" and getattr(row, "playlist_hold", None) is hold:
                    row.playlist_hold = None
                    row.paused = False
                    row.status = "waiting"
            self.refresh_download_queue()
            self.download_service.process_queue()
            return
        # Invalidate the old worker before clearing its stop flag, even
        # when another download owns the slot and dispatch must wait.
        task._run_generation = getattr(task, "_run_generation", 0) + 1
        task.queued_generation = task._run_generation
        task.paused = False
        task.cancelled = False
        task.status = "waiting"
        task.end_time = None
        if task not in self.download_queue:
            self.download_queue.append(task)
        self.refresh_download_queue()
        self.download_service.process_queue()

    # --- R2: always-visible Download action bar ------------------------------
    def _selected_downloads(self) -> list[VideoDownloadTask]:
        tree = getattr(self, "download_tree", None)
        if tree is None:
            return []
        return [
            t for t in (self.download_row_map.get(i) for i in tree.selection()) if t
        ]

    def _download_button_states(self, task: VideoDownloadTask) -> dict[str, bool]:
        """Which action-bar buttons ``task`` allows (the pure helper, fed the
        facts it needs); shared by the bar's enabled state and its dispatcher."""
        from app.services.download_service import _is_smtv_task
        from app.widgets.tabs import download_button_states_for_status

        return download_button_states_for_status(
            getattr(task, "status", ""),
            is_smtv=_is_smtv_task(task),
            has_saved_file=App._download_result_file(task) is not None,
            has_transcript=App._download_transcript_file(task) is not None,  # class call: test stand-ins lack it
        )

    @staticmethod
    def _download_transcript_file(task: Any) -> str | None:
        """The transcript file to open for a download row, or None (checked on disk every time)."""
        from app.domain.task_outputs import pick_openable_transcript, pick_transcript_json
        paths = getattr(task, "transcript_paths", None)
        return pick_openable_transcript(paths) or pick_transcript_json(paths, must_exist=True)

    def _open_download_result(self, task: VideoDownloadTask, target: str) -> None:
        if target.lower().endswith(".json"):
            self.open_transcript_viewer_for(
                task.saved_path or "", target, task.transcript_language,
                allow_guess=False, output_paths=task.transcript_paths,
            )
        else:
            self._open_file(target)

    @staticmethod
    def _can_transcribe_saved(task: Any) -> bool:
        from app.services.download_service import _changed_download
        path = getattr(task, "saved_path", None)
        return bool(path and (task.status == "finished" or (
            task.status in ("error", "cancelled") and getattr(task, "transcript_error", "")))
            and not getattr(task, "caption_only", False)
            and not getattr(task, "make_subbed_video", False)
            and not App._download_transcript_file(task)
            and os.path.isfile(path) and not _changed_download(task, path))

    def _transcribe_saved_download(self, t: VideoDownloadTask) -> None:
        """Transcribe the file a download row already saved (button and right-click menu)."""
        if not App._can_transcribe_saved(t):  # the file or the row changed since the menu opened
            self._update_download_action_bar()
            return
        t.status = "transcribing"
        t.cancelled = False
        t.end_time = None
        try:
            self.enqueue_transcription_from_download(str(t.saved_path), t.detected_language, t)
        except Exception:
            logger.exception("Could not start saved transcript")
            t.status = "finished"
            t.end_time = time.time()
            t.transcript_error = "error"
        self.refresh_download_queue()

    def _download_action_open_transcript(self) -> None:
        """Transcript button: open the transcript of each selected row; say so when the file is gone."""
        selected = list(self._selected_downloads())
        for t in selected:
            if _inst_attr(self, "_speech_action_row") is t:
                if len(selected) != 1:
                    self._update_download_action_bar()
                    return
                App._transcribe_saved_download(self, t)  # a class call: test stand-ins lack it
                return
            target = App._download_transcript_file(t)
            if target:
                App._open_download_result(self, t, target)
            elif getattr(t, "transcript_paths", None):
                messagebox.showinfo(
                    _("Transcript"),
                    _("The transcript file is no longer where it was saved. It may have been moved or deleted."),
                    parent=self,
                )
        self._update_download_action_bar()

    def _download_action_apply(
        self, fn: "Callable[[VideoDownloadTask], Any]", key: str,
    ) -> None:
        """Run a per-download handler over the selected rows that allow the
        action ``key``, then refresh the action-bar enabled state.

        A mixed selection enables a button when ANY selected row allows it,
        so the dispatcher filters by the same rule (like the Queue tab's
        bar): Remove and Re-run have no status guard of their own, and
        applied to every row they hid a running download (its process and
        download slot stayed active, its Pause/Cancel controls were gone)
        and queued a copy of it.
        """
        for t in list(self._selected_downloads()):
            if not self._download_button_states(t).get(key):
                continue
            try:
                fn(t)
            except Exception:  # noqa: BLE001
                pass
        self._update_download_action_bar()

    @staticmethod
    def _download_result_file(task: Any) -> str | None:
        """The file a finished download row opens: the subtitled video when one was made, else
        the saved file; None when neither is on disk any more."""
        if getattr(task, "status", "") != "finished":
            return None
        for path in (getattr(task, "burned_path", None), getattr(task, "saved_path", None)):
            if path and os.path.isfile(path):
                return str(path)
        return None

    def _open_checked_download(self, task: Any, path: str) -> None:
        from app.services.download_service import _changed_download

        if path == str(getattr(task, "saved_path", "")) and _changed_download(task, path):
            show_error(self, _("Open file"), _("The selected file changed. Choose it again."))
            return
        self._open_file(path)

    def _download_action_open(self) -> None:
        """Open button — opens the result file of a finished download, else
        falls back to its download folder."""
        for t in list(self._selected_downloads()):
            result = App._download_result_file(t)
            if result:
                App._open_checked_download(self, t, result)
            elif getattr(t, "folder", ""):
                self._open_folder(t.folder)

    def _update_download_action_bar(self) -> None:
        """Enable/disable Download action-bar buttons for the selection.

        Recomputed on <<TreeviewSelect>> and inside refresh_download_queue
        (which rebuilds the tree each tick) so a row whose status flipped
        never leaves a stale button enabled. Uses the same pure helper
        (download_button_states_for_status) as the design contract."""
        buttons = getattr(self, "download_action_buttons", None)
        if not buttons:
            return
        from app.widgets.tabs import DOWNLOAD_ACTION_KEYS

        merged = {k: False for k in DOWNLOAD_ACTION_KEYS}
        selected = list(self._selected_downloads())
        retry = len(selected) == 1 and App._can_transcribe_saved(selected[0])
        self._speech_action_row = selected[0] if retry else None
        for t in selected:
            for k, v in self._download_button_states(t).items():
                if v:
                    merged[k] = True
        for key, btn in buttons.items():
            if key == "transcript":
                btn.configure(text=pgettext("button", "Transcribe") if retry else _("Open transcript"))
                merged[key] = merged[key] or retry
            _set_enabled(btn, bool(merged.get(key)))

    def pause(self, t: TranscriptionTask) -> None:
        # Only a task actually running on a worker can be paused.
        # Pausing a still-"waiting" task would flip it to "paused", and
        # dispatch_waiting only picks up "waiting" — it would never run.
        if t.status != "running" or getattr(t, "lan_host", ""):
            return
        t.paused = True
        t.status = "paused"
        # Cooperative: the worker's reader thread flips its task.paused
        # and the transcriber waits between segments.
        self.transcription_service.send_control(t, "pause")
        self.refresh()

    def resume(self, t: TranscriptionTask) -> None:
        if t.status != "paused":
            return
        if getattr(t, "waiting_model", ""):
            App._continue_model_waits(self, [t])
            return
        t.paused = False
        t.status = "running"
        self.transcription_service.send_control(t, "resume")
        self.refresh()

    def _dismiss_waiting_resume(self, task: TranscriptionTask, retries: int = 2, *,
                                waiting_only: bool = False) -> None:
        ids = getattr(task, "resume_interrupted_ids", ())
        waiting_id = getattr(task, "waiting_history_id", 0)
        failed_id = getattr(task, "pending_failed_resume_id", 0)
        if (ids or failed_id or waiting_id) and self.history is not None:
            try:
                if waiting_id:
                    if task.status == "cancelled" and getattr(task, "output_paths", None):
                        self.history.cancel_waiting_transcription(waiting_id, output_paths=task.output_paths)
                    else:
                        self.history.cancel_waiting_transcription(waiting_id)
                    task.waiting_history_id = 0
                if waiting_only:
                    return
                if ids:
                    self.history.dismiss_interrupted_transcriptions(ids)
                    task.resume_interrupted_ids = ()
                if failed_id:
                    self.history.dismiss_failed_resume_offers(
                        [failed_id], expected_receipt=task.resume_from_checkpoint or task.resume_offer_token,
                    )
                    task.pending_failed_resume_id = 0
            except Exception:
                logger.warning("Could not dismiss cancelled resume", exc_info=True)
                if retries and not _inst_attr(self, "_closing", False):
                    self.after(1000, lambda: App._dismiss_waiting_resume(
                        self, task, retries - 1, waiting_only=waiting_only))

    def cancel(self, t: TranscriptionTask) -> None:
        # Terminal-status guard (mirrors pause()/resume()): a right-click menu
        # left open while the task finished could otherwise flip a just-
        # completed task back to "cancelled".
        if getattr(t, "status", "") in ("finished", "cancelling", "cancelled", "error"):
            return
        # A run that never started has saved nothing: the row it replaced comes back, with its
        # Resume. A waiting Resume keeps its own.
        restored = t.status == "waiting" and not getattr(t, "resume", False) and bring_back_replaced(self, t)
        # When dispatch could not write History, its queued row still belongs to the worker's
        # eventual result. A complete export can win the race with Cancel.
        if not (t.status in ("running", "paused") and getattr(t, "waiting_history_id", 0)
                and not getattr(t, "history_id", 0)):
            App._dismiss_waiting_resume(self, t, waiting_only=restored)
        t.cancelled = True
        t.status = "cancelled"
        self._just_cancelled = (t, [q for q in _inst_attr(self, "queue") or [] if q.status in ("waiting", "running")])
        # An attached worker owns the final status until it acknowledges
        # the stop or exits after saving the checkpoint.
        cancelled = _("{name}: cancelled at {percent}%",
                      name=os.path.basename(t.file_path), percent=int(getattr(t, "progress", 0) or 0))
        if not self.transcription_service.send_control(t, "cancel"):
            self.log(for_person(cancelled, detail="Cancelled (task was not yet running on a worker)."))
            # Not on a worker: a Resume keeps its receipt. One on a worker saves anew, and
            # finish_task reads that receipt from the disk.
            keep_unused_resume(t)
            # No worker will report this task, so finish_task never runs:
            # release the Download row that waits on it here.
            self._release_waiting_download(t)
            desktop_alert.job_ended(self, t)
        else:
            if t.status == "cancelling":
                cancelled = _("Cancelling…")
            self.log(for_person(cancelled, detail="Cancelling task; saving a resume checkpoint..."))
        if t.status == "cancelled" and getattr(t, "end_time", None) is None:
            t.end_time = time.time()
        App._star_queue_end(self)
        # The status line kept "<name>: 7% done — <last words>" and the overall bar its value
        # after a Cancel (screenshot reviews, 2026-10-21): say it was cancelled.
        status = _inst_attr(self, "status_var")  # stand-in objects (tests) may lack these
        if status is not None:
            status.set(cancelled)
        if _inst_attr(self, "pb") is not None:
            self.update_overall_progress()
        self.refresh()

    def _release_waiting_download(self, t: TranscriptionTask) -> None:
        dl = getattr(t, "source_download", None)
        if dl is None or getattr(dl, "status", None) != "transcribing":
            return
        t.source_download = None
        dl.transcription_task = None
        if getattr(dl, "make_subbed_video", False):
            from app.services.subbed_video import after_transcription
            after_transcription(self, dl, t, False)
            return
        dl.transcript_error = "error" if t.status == "error" else "cancelled"
        dl.status = "finished"
        # The hand-off set end_time = None so the Time column ran while the
        # row said "transcribing"; it is finished now, so freeze it here like
        # every other release path does (cancel_download, pause_download, the
        # hand-off timeout), or the finished row's Elapsed keeps counting.
        if getattr(dl, "end_time", None) is None:
            dl.end_time = time.time()
        self.refresh_download_queue()

    def remove_task(self, t: TranscriptionTask) -> None:
        if id(t) in _inst_attr(self, "_saving_reruns", {}):
            return
        # Status guard (mirrors cancel()/pause()/resume()): the right-click
        # menus pick their entries from the status at popup time and tk_popup
        # keeps the poll loop — dispatch included — running while the menu is
        # up, so a row that read "waiting" then can already be "running" on a
        # worker when its Remove item is clicked. Removing a task a live
        # worker holds would drop its row while the run continues, with no
        # way left to cancel it.
        if getattr(t, "status", "") in ("running", "paused"):
            self.log(for_details(
                f"Remove skipped: {os.path.basename(t.file_path)} already "
                f"started running; cancel it instead."
            ))
            return
        if t.status in ("error", "cancelled") and getattr(t, "waiting_history_id", 0):
            App._dismiss_waiting_resume(self, t, waiting_only=True)
        if t.status == "waiting":
            App._dismiss_waiting_resume(self, t, waiting_only=bring_back_replaced(self, t))
            # Never started, so no worker reports it: release the Download row that waits on
            # it, as cancel() does, or that row stays "transcribing" for good (review, 2026-10-21).
            t.cancelled = True  # the person took it off: not a failure to report
            self._release_waiting_download(t)
            desktop_alert.job_ended(self, t)
        if t in self.queue:
            self.queue.remove(t)
        App._dismiss_repaired_audio(self, t)
        self.refresh()

    # --- R2: always-visible Queue action bar ---------------------------------
    def _selected_tasks(self) -> list[TranscriptionTask]:
        """Tasks currently selected in the Queue Treeview (may be empty)."""
        tree = getattr(self, "tree", None)
        if tree is None:
            return []
        return [t for t in (self.row_map.get(i) for i in tree.selection()) if t]

    def _action_bar_apply(
        self, fn: "Callable[[TranscriptionTask], Any]", *, active_only: bool,
        also_waiting: bool = False,
    ) -> None:
        """Run a per-task handler over the current Queue selection.

        ``active_only`` restricts Pause/Cancel to waiting/running/paused
        rows; Remove (active_only=False) applies to terminal rows, and
        Remove (``also_waiting``) to not-yet-started rows too.
        Shared by the action-bar buttons; mirrors the bulk context menu.
        """
        active = {"waiting", "running", "paused"}
        terminal = {"finished", "cancelled", "error"}
        wanted = active if active_only else terminal | ({"waiting"} if also_waiting else set())
        for t in list(self._selected_tasks()):
            if getattr(t, "status", "") in wanted:
                try:
                    fn(t)
                except Exception:  # noqa: BLE001
                    pass
        self._update_queue_action_bar()

    def _action_bar_resume(self) -> None:
        """Resume paused tasks in place and queue failed tasks with a checkpoint."""
        tasks = list(self._selected_tasks())
        waits = []
        for t in tasks:
            if getattr(t, "status", "") == "paused":
                if getattr(t, "waiting_model", ""):
                    waits.append(t)
                else:
                    self.resume(t)
        if waits:
            App._continue_model_waits(self, waits)
        if resumable := self._resumable_tasks(tasks):
            self._bulk_resume(resumable)
        self._update_queue_action_bar()

    def _action_bar_rerun(self) -> None:
        tasks = [t for t in self._selected_tasks()
                 if t.status in ("finished", "cancelled", "error")]
        if tasks:
            self._bulk_rerun(tasks)
        self._update_queue_action_bar()

    def move_waiting(self, direction: int, task: TranscriptionTask | None = None) -> str:
        from app.domain.queue_estimate import move_waiting

        if task is None:
            selected = self._selected_tasks()
            if len(selected) != 1:
                return "break"
            task = selected[0]
        if move_waiting(self.queue, task, direction):
            history = _inst_attr(self, "history")
            if isinstance(history, HistoryDB):
                try:
                    history.reorder_waiting([t.waiting_history_id for t in self.queue
                                             if t.status == "waiting" and t.waiting_history_id])
                except sqlite3.Error:
                    self.log(for_person(_("The waiting files are not remembered after a restart."), problem=True))
            self.refresh()
            self.show_task_in_queue(task)
        return "break"

    def _update_queue_action_bar(self) -> None:
        """Enable/disable the Queue action-bar buttons for the selection.

        Recomputed on <<TreeviewSelect>> AND inside refresh() (which
        rebuilds the tree every tick), so the buttons never reflect a
        stale row. Uses the same button_states_for_status helper as
        menu_row. With a multi-row selection a button is enabled when it
        is valid for ANY selected row (matching the bulk menu).
        """
        buttons = getattr(self, "queue_action_buttons", None)
        if not buttons:
            return
        from app.widgets.tabs import QUEUE_ACTION_KEYS, button_states_for_status

        merged = {k: False for k in QUEUE_ACTION_KEYS}
        for t in self._selected_tasks():
            states = button_states_for_status(getattr(t, "status", ""), self._task_has_checkpoint(t))
            if getattr(t, "lan_host", ""):
                states["pause"] = False
            for k, v in states.items():
                if v:
                    merged[k] = True
        from app.widgets.tabs import queue_result_task, resume_pending, show_in_order

        order: list[tuple[Any, bool]] = []
        model_button = _inst_attr(self, "continue_model_btn")
        if model_button is not None:
            order.append((model_button, any(t.status == "paused" and getattr(t, "waiting_model", "")
                                            for t in self.queue)))
        next_button = _inst_attr(self, "queue_next_btn")
        if next_button is not None:
            chosen = self._selected_tasks()
            order.append((next_button, len(chosen) == 1 and chosen[0].status == "waiting"))
        hint = _inst_attr(self, "queue_select_hint")
        if hint is not None:
            order.append((hint, not self._selected_tasks()))
        task = queue_result_task(list(self._selected_tasks()))
        result_buttons = getattr(self, "queue_result_buttons", {})
        if "view" in result_buttons:
            # The viewer opens a transcript .json only; a run without that format would get a
            # "choose a .json yourself?" question instead (review, 2026-10-21).
            # No speech: the transcript is empty, so the result card shows no viewer either.
            order.append((result_buttons["view"],
                          task is not None and not getattr(task, "no_speech", False)
                          and task_transcript_json(task, must_exist=True) is not None))
        if "folder" in result_buttons:
            order.append((result_buttons["folder"], task is not None))
            # The context menu's name for the same action ("Reveal in Finder" on macOS).
            text = folder_action_label(_("Open output folder"), _("Open Output Folder in Finder"),
                                       task_output_file(task) if task is not None else None)
            if str(result_buttons["folder"].cget("text")) != text:
                result_buttons["folder"].configure(text=text)
        # Right after Cancel the worker is still saving: Resume stands there grey until it can be
        # used, or Re-run would be the only way on and start at 0 again.
        pending = not merged["resume"] and any(
            resume_pending(t, _inst_attr(self, "workers") or []) for t in self._selected_tasks())
        order.extend((btn, bool(merged.get(key)) or (key == "resume" and pending)) for key, btn in buttons.items())
        show_in_order(order)
        if "resume" in buttons:
            _set_enabled(buttons["resume"], not pending)
        self._sync_queue_failure_line()
        self._sync_queue_details()

    def _sync_queue_details(self) -> None:
        """The quiet lines under the Queue list and "Remove ended jobs": each only while it
        says something. Every 500 ms, so nothing is written or packed unchanged."""
        from app.widgets.tabs import queue_detail_line, show_in_slot

        var = _inst_attr(self, "queue_detail_var")
        if var is None:
            return  # absent on test doubles
        estimate_var = _inst_attr(self, "queue_estimate_var")
        if estimate_var is not None:
            from datetime import datetime
            from app.domain.queue_estimate import summary
            try:
                estimate = summary(self.queue, _inst_attr(self, "_queue_rates", {}),
                                   self.transcription_service.worker_limit(), datetime.now(),
                                   bool(self.app_config.get("diarization_enabled")))
            except Exception:
                logger.debug("Queue estimate unavailable", exc_info=True)
                estimate = ""
            if estimate_var.get() != estimate:
                estimate_var.set(estimate)
                show_in_slot(self.queue_estimate_label, bool(estimate), fill="x")
        line = queue_detail_line(self._selected_tasks(), _inst_attr(self, "workers"))
        if var.get() != line:
            var.set(line)
        running = any(t.status in ("running", "paused") for t in self.queue)
        ended = any(t.status in ("finished", "cancelled", "error") for t in self.queue)
        for widget, wanted in ((self.queue_detail_label, bool(line)), (self.queue_status_line, running),
                               (self.queue_clear_btn, ended)):
            show_in_slot(widget, wanted, fill="x")

    def _action_bar_view_transcript(self) -> None:
        """"Open transcript" under the Queue: the selected finished job's transcript."""
        from app.widgets.tabs import queue_result_task

        task = queue_result_task(list(self._selected_tasks()))
        if task is not None:
            self.open_transcript_viewer_for(
                task.file_path, self._task_json_output(task), task_transcript_language(task),
                allow_guess=getattr(task, "output_paths", None) is None,
                output_paths=getattr(task, "output_paths", None),
                **({"playback_path": p} if (p := task_repair_path(task)) else {}),
            )

    def _action_bar_open_folder(self) -> None:
        """"Open output folder" under the Queue: where the selected finished job's files are."""
        from app.widgets.tabs import queue_result_task

        task = queue_result_task(list(self._selected_tasks()))
        if task is not None:
            self._open_task_output_folder(task)

    def _open_task_output_folder(self, task: "TranscriptionTask") -> None:
        self._open_folder(task_output_folder(task), select=task_output_file(task))

    def _sync_queue_failure_line(self) -> None:
        """Show why the selected failed job failed under the action bar, or hide the line."""
        var = getattr(self, "queue_failure_var", None)
        label = getattr(self, "queue_failure_label", None)
        if var is None or label is None:
            return
        from app.widgets.tabs import queue_failure_line

        line = queue_failure_line(list(self._selected_tasks()))
        if var.get() != line:
            var.set(line)
        shown = bool(label.winfo_manager())
        if line and not shown:
            label.pack(**rtl_layout.pack_kw(label, fill="x", pady=(6, 0)))
        elif not line and shown:
            label.pack_forget()
        row = _inst_attr(self, "queue_repair_row")
        repair = _inst_attr(self, "queue_repair_button")
        smaller = _inst_attr(self, "queue_smaller_model_button")
        if row is None or repair is None or smaller is None:
            return
        from app.services.transcription_service import plan_smaller_model_retry
        from app.widgets.tabs import show_in_order

        tasks = self._selected_tasks()
        failed = tasks[0] if line and len(tasks) == 1 else None
        can_repair = (failed is not None and bool(getattr(failed, "can_repair_audio", False))
                      and not getattr(failed, "separate_channels", False))
        can_shrink = failed is not None and plan_smaller_model_retry(failed, self.app_config) is not None
        show_in_order([(repair, can_repair), (smaller, can_shrink)])
        if (can_repair or can_shrink) != bool(row.winfo_manager()):
            row.pack(fill="x", pady=(6, 0)) if can_repair or can_shrink else row.pack_forget()
        if shown and not line:
            row.master.configure(height=1)  # an emptied frame keeps its height

    def _retry_with_smaller_model_selected(self) -> None:
        tasks = self._selected_tasks()
        if len(tasks) == 1:
            self._retry_with_smaller_model(tasks[0])

    def _retry_with_smaller_model(self, failed: TranscriptionTask) -> None:
        """Confirm a model switch and queue a fresh retry after the model loads."""
        from app.services.transcription_service import (
            plan_smaller_model_retry,
            prepare_smaller_model_retry_task,
        )

        if getattr(self, "_closing", False):
            return
        plan = plan_smaller_model_retry(failed, self.app_config)
        if plan is None:
            return
        title = _("Retry with a smaller model")
        if any(task.status in ("waiting", "running", "paused") for task in _including_reruns(self)):
            show_error(self, title, _("Wait for the queue to finish before switching models."))
            return
        confirmed = messagebox.askyesno(
            title,
            _("Switch to {model} and start a new run? Saved text will be kept.",
              model=short_model_name(self.app_config, plan.smaller_model)),
            parent=self,
            default="no",
        )
        if (not confirmed or getattr(self, "_closing", False) or failed not in self.queue
                or any(task.status in ("waiting", "running", "paused") for task in _including_reruns(self))
                or plan_smaller_model_retry(failed, self.app_config) != plan):
            return
        if not self._switch_transcribe_model(plan.smaller_model):
            return
        if not self._ensure_transcribe_ready():
            if _say_unloaded(self, [failed]) == OUT_OF_MEMORY_NOTE:
                failed.failed_model = plan.model_name  # the next offer is smaller still
            return
        if (getattr(self, "_closing", False) or failed not in self.queue
                or any(task.status in ("waiting", "running", "paused") for task in _including_reruns(self))
                or plan_smaller_model_retry(failed, self.app_config) != plan
                or self.app_config.get("whisper_model") != plan.smaller_model):
            return
        retry = prepare_smaller_model_retry_task(failed, plan)
        _drop_replaced_row(self, failed, retry)
        _queue_approved(self, retry)
        self.refresh()

    def _repair_selected_task(self) -> None:
        from app.dialogs.media_audio import _discard_copy, offer_repaired_audio
        from core._checkpoint import partials_dir

        tasks = self._selected_tasks()
        if len(tasks) != 1:
            return
        failed = tasks[0]
        if (failed.status != "error" or not failed.can_repair_audio or getattr(failed, "separate_channels", False)
                or self._active_dup_in_queue(failed.file_path)
                and not _only_other_kind_active(_including_reruns(self), failed)):
            return
        repaired = offer_repaired_audio(self, failed, partials_dir())
        if repaired is None or not repaired.unchanged():
            return
        if self._active_dup_in_queue(failed.file_path) and not _only_other_kind_active(_including_reruns(self), failed):
            _discard_copy(repaired)
            return
        # A previous retry can already own a saved marks receipt. Copy the
        # settings in memory and decide about its marks only after repair.
        retry = relocate_task(failed, failed.file_path)
        retry.preserve_existing_run = failed.preserve_existing_run
        retry.retry_output_id = failed.retry_output_id
        retry.comparison_source = failed.comparison_source
        retry.source_identity = failed.source_identity or repaired.original
        retry.source_digest = failed.source_digest
        retry.source_sample = getattr(failed, "source_sample", "")
        retry.missing_parts = getattr(failed, "missing_parts", 0)
        retry.download_id = getattr(failed, "download_id", 0)
        retry.repair_name = repaired.path.name
        retry.repair_identity = repaired.identity
        retry.repair_digest = repaired.digest
        if failed.live_marks:
            # Live recordings use the source clock. A repair decodes onto
            # that clock at 16 kHz, but can stop early or lose the timing.
            expected = getattr(repaired, "expected", None)
            complete = (abs(repaired.recovered - expected) <= 1 / 16000
                        and max(failed.live_marks) <= repaired.recovered) if expected else (
                failed.source_digest and failed.source_digest == repaired.digest
            )
            if failed.source_identity and failed.source_identity == repaired.original and complete:
                retry.live_marks = list(failed.live_marks)
            else:
                self.log(for_details(f"Live marks left out of the repair of {failed.file_path}: "
                                     "the original timing could not be verified."))
        _drop_replaced_row(self, failed, retry)
        _queue_approved(self, retry)
        self.refresh()

    def clear_completed(self) -> None:
        previous = list(self.queue)
        saving = _inst_attr(self, "_saving_reruns", {})
        ended = ("finished", "cancelled", "error")
        self.queue[:] = [t for t in previous if t.status not in ended or id(t) in saving]
        for task in previous:
            if task.status in ended and id(task) not in saving:
                if getattr(task, "waiting_history_id", 0):
                    App._dismiss_waiting_resume(self, task, waiting_only=True)
                App._dismiss_repaired_audio(self, task)
        self.refresh()

    def _dismiss_repaired_audio(self, task: TranscriptionTask) -> None:
        from core._checkpoint import discard_unused_repair

        name = getattr(task, "repair_name", None)
        if not name or any(getattr(other, "repair_name", None) == name for other in self.queue):
            return
        if any(getattr(worker.get("task"), "repair_name", None) == name for worker in self.workers):
            return
        path = task_repair_path(task)
        identity = getattr(task, "repair_identity", None)
        if path and identity is not None:
            try:
                discard_unused_repair(Path(path), identity)
            except FileNotFoundError:
                pass
            except OSError as error:
                logger.warning("Could not remove the repaired audio copy: %s", error)

    def clear_completed_downloads(self) -> None:
        """Download-tab counterpart to clear_completed() above -- the
        Queue tab has always had this; the Download tab didn't."""
        ended = ("finished", "cancelled", "error")
        for t in self.download_queue:
            if t.status in ended:
                t.model_continuation = None
                drop_download_request(self, getattr(t, "history_id", 0))
        self.download_queue[:] = [t for t in self.download_queue if t.status not in ended]
        self.refresh_download_queue()

    # Web / LAN access server -------------------------------------------------
    @staticmethod
    def _read_server_port(port_var: tk.StringVar) -> int | None:
        try:
            text = str(port_var.get()).strip()
            port = int(text) if text.isdecimal() else 0
        except (tk.TclError, ValueError, OverflowError):
            return None
        return port if 1 <= port <= 65535 else None

    def _selected_server_port(self) -> int:
        port = App._read_server_port(self.server_port_var)
        if port is not None:
            return port
        try:
            saved_port = int(self.app_config.get("server_port", 8765))
        except (TypeError, ValueError, OverflowError):
            return 8765
        return saved_port if 1 <= saved_port <= 65535 else 8765

    def _save_server_port(self) -> None:
        """Commit an edited port when it is valid."""
        port = App._read_server_port(self.server_port_var)
        if port is None or port == self.app_config.get("server_port"):
            return
        self.app_config["server_port"] = port
        App._write_server_prefs(self)

    def _save_server_prefs(self) -> None:
        """Persist the port / share-on-LAN / token choices."""
        port = App._read_server_port(self.server_port_var)
        if port is not None:
            self.app_config["server_port"] = port
        else:
            self.app_config.setdefault("server_port", 8765)
        self.app_config["server_share_lan"] = bool(self.server_share_lan_var.get())
        self.app_config["server_token"] = self.server_token_var.get().strip()
        self.app_config["server_https_enabled"] = bool(
            self.server_https_enabled_var.get())
        self.app_config["server_webhook_url"] = (
            self.server_webhook_url_var.get().strip())
        # The field trims the spaces around what was typed (a pasted secret
        # often carries one) and nothing else. The trimmed value must be a
        # usable header value, else it is not saved and the old one stays.
        typed_secret = webhook_secret_from_input(
            self.server_webhook_secret_var.get())
        if not typed_secret or webhook_secret_valid(typed_secret):
            self.app_config["server_webhook_secret"] = typed_secret
        else:
            self.log(for_person(
                _("Settings not saved"), problem=True,
                detail="The webhook secret was not saved: it has a character that "
                       "cannot be used in an HTTP header (a line break, a tab or a "
                       "character outside Latin-1)."))
        App._write_server_prefs(self)

    def _write_server_prefs(self) -> None:
        try:
            save_config(self.app_config)
        except Exception as e:  # noqa: BLE001
            logger.exception("Failed to save web/LAN server preferences")
            self.log(settings_not_saved(e, f"Could not save Web / LAN settings: {e}"))

    def _server_is_running(self) -> bool:
        h = self._server_handle
        return h is not None and h.is_running()

    def toggle_server(self) -> None:
        """One-click Start/Stop for the web / LAN server (idempotent).

        The bind + (first-time) model load happen on a daemon thread so
        the UI never freezes; the result is marshalled back onto the Tk
        main thread via post_to_main. Re-entrancy is guarded by
        ``_server_busy`` so a double-click can't start two servers.
        """
        if self._server_busy:
            return
        self._save_server_prefs()
        if self._server_is_running():
            # Stopping the listener also cancels the shared queue. These jobs
            # do not appear in the desktop transcription queue.
            active = self._server_handle.prepare_stop()
            if active != 0:
                self._server_busy = True
                try:
                    detail = (ngettext("{n} job", "{n} jobs", active)
                              if active is not None else _("Phone access"))
                    if not messagebox.askyesno(
                        _("Stop web access"),
                        detail + "\n\n" + _("Cancel transcription?"),
                        parent=self, default="no",
                    ):
                        return
                finally:
                    self._server_busy = False
            self._stop_server_async()
        elif self._server_model_agreed():
            self._start_server_async()

    def _server_model_agreed(self) -> bool:
        """True when the server may start: the model is on disk, or the user agreed to download it.

        The GUI handles downloads here using the transcription dialog and its
        disk space check. The server thread only loads installed Whisper models.
        """
        if self._model_bytes_present():
            return True
        if self.model_setup_running:
            self.log(for_person(_("Downloading required model"),
                                detail="Model download already in progress — please wait."))
            return False
        if not self._ask_model_download():
            self.log(for_person(_("Model is required"),
                                detail="The server was not started: the Whisper model is required."))
            return False
        # download_model_now, not ensure_model_with_modal: that one returns at once when ANY model
        # was loaded, even if the currently selected one is missing.
        if not self.download_model_now():
            self.log(for_person(_("Model is required"),
                                detail="The server was not started: the Whisper model is not ready."))
            return False
        return True

    def _lock_server_settings(self, locked: bool) -> None:
        """Grey the fields the server read at its start: a change would do nothing until the next one."""
        for widget in self.__dict__.get("server_setting_widgets", ()):
            widget.state(["disabled" if locked else "!disabled"])
        if refresh := _inst_attr(self, "refresh_server_speech"):
            if not locked:
                self.server_speech_var.set(False)
            refresh()

    def _start_server_async(self) -> None:
        import threading as _t

        port = App._selected_server_port(self)
        share_lan = bool(self.server_share_lan_var.get())
        token = self.server_token_var.get().strip()
        # The password the server runs with: the phone link must carry this
        # one, not whatever is typed into the field later.
        self._server_token_in_use = token
        https = bool(self.server_https_enabled_var.get())
        speech = bool(_inst_attr(self, "server_speech_var") and self.server_speech_var.get())
        keep = speech and self.server_keep_var.get()
        webhook_url = self.server_webhook_url_var.get().strip()
        webhook_secret = str(self.app_config.get("server_webhook_secret") or "")
        webhook_header = str(
            self.app_config.get("server_webhook_header_name", "") or "")
        max_upload_mb = int(self.app_config.get("server_max_upload_mb", 512))

        self._server_busy = True
        self.server_toggle_btn.config(state="disabled")
        self.server_status_var.set(_("Starting..."))
        self.server_url_var.set("")
        App._lock_server_settings(self, True)

        def _work() -> None:
            try:
                from core.server import HOST_LAN, HOST_LOOPBACK, ServerHandle
                host = HOST_LAN if share_lan else HOST_LOOPBACK
                # The GUI already handled downloads with consent. The saved
                # model may have changed in another window since that check.
                from app.widgets.tabs import local_queue_busy

                handle = ServerHandle(allow_model_download=False)
                handle.desktop_busy = lambda: bool(
                    local_queue_busy(self) or vars(self).get("live_session") or vars(self).get("_live_startup")
                )
                if speech:
                    handle.configure_speech(True, keep)
                # Register the handle BEFORE start(). start() can block on a
                # model load ("Starting…"); if the user quits during that
                # window, _shutdown_server_on_exit must already see the handle
                # so it can stop it. The handle is start-idempotent and
                # is_running() stays False until the serve thread is alive, so
                # an early stop() on a not-yet-started handle is a safe no-op.
                self._server_handle = handle
                # auto_port: if the chosen port is busy the handle falls
                # back to a free one rather than failing — we report what
                # it actually bound.
                handle.start(host, port, token, max_upload_mb=max_upload_mb,
                             https=https, webhook_url=webhook_url,
                             webhook_secret=webhook_secret,
                             webhook_header=webhook_header)
                if not handle.is_running():
                    # stop() cancelled the start (the app is exiting).
                    logger.info("Web / LAN server start was cancelled")
                    return
                urls = handle.urls()
                bound_port = handle.port
                self.post_to_main(
                    lambda: self._on_server_started(urls, bound_port, share_lan)
                )
            except Exception as e:  # noqa: BLE001
                logger.exception("Web / LAN server failed to start")
                msg = str(e)
                self.post_to_main(lambda: self._on_server_failed(msg))

        try:
            _t.Thread(target=_work, name="server-start", daemon=True).start()
        except Exception:  # noqa: BLE001 - a failed start must not wedge the toggle
            # "can't start new thread" (thread/handle exhaustion): without
            # this the toggle stays disabled and _server_busy stays True for
            # the whole session. Same guard as tabs.py / live_tab.py.
            logger.exception("Could not start the server-start thread")
            self._server_busy = False
            self.server_toggle_btn.config(text=_("Start web access"), state="normal")
            self.server_open_btn.config(state="disabled")
            self.server_status_var.set(pgettext("web access status", "Off"))
            self.server_url_var.set("")
            App._lock_server_settings(self, False)
            self.log(for_person(_("Could not start web access"), problem=True,
                                detail="Could not start web access (no worker thread available)."))

    def _stop_server_async(self) -> None:
        import threading as _t

        handle = self._server_handle
        self._server_busy = True
        self.server_toggle_btn.config(state="disabled")
        self.server_status_var.set(_("Stopping..."))
        App._lock_server_settings(self, True)

        def _still_running() -> None:
            self._server_busy = False
            App._lock_server_settings(self, True)
            self.server_toggle_btn.config(text=_("Stop web access"), state="normal")
            self.server_open_btn.config(state="normal")
            self.server_status_var.set(_("Running on this computer."))
            self.log("Could not stop web access. It is still running. Try again.")

        def _work() -> None:
            try:
                if handle is not None:
                    handle.stop()
            except Exception:  # noqa: BLE001
                logger.exception("Web / LAN server failed to stop cleanly")
                if handle is not None and handle.is_running():
                    self.post_to_main(_still_running)
                    return
            self._server_handle = None
            self.post_to_main(self._on_server_stopped)

        try:
            _t.Thread(target=_work, name="server-stop", daemon=True).start()
        except Exception:  # noqa: BLE001 - a failed start must not wedge the toggle
            # The stop never happened: the server is still running, so restore
            # the toggle instead of leaving it disabled on "Stopping...".
            logger.exception("Could not start the server-stop thread")
            if handle is not None:
                handle.abandon_stop()
            self._server_busy = False
            running = handle is not None and handle.is_running()
            self.server_toggle_btn.config(
                text=_("Stop web access") if running else _("Start web access"),
                state="normal")
            self.server_open_btn.config(state="normal" if running else "disabled")
            App._lock_server_settings(self, running)
            self.server_status_var.set(
                _("Running on this computer.") if running
                else pgettext("web access status", "Off"))
            self.log("Could not stop web access (no worker thread available); try again.")

    def _on_server_started(
        self, urls: list[str], port: int, share_lan: bool
    ) -> None:
        self._server_busy = False
        App._lock_server_settings(self, True)
        # Reflect the port the server actually bound (auto-port fallback).
        # save_config can raise OSError/PermissionError (disk full, an
        # antivirus lock on config.json, a read-only profile); that must NOT
        # skip the button-re-enable / status / url updates below — otherwise
        # the server is live but its only toggle stays greyed out and the
        # status is stuck "Starting...". So catch OSError too AND persist
        # only after the UI is restored.
        try:
            if App._read_server_port(self.server_port_var) != port:
                self.server_port_var.set(str(port))
                if self.app_config.get("server_port") != port:
                    self.app_config["server_port"] = port
                    try:
                        save_config(self.app_config)
                    except OSError:
                        logger.exception("Failed to persist auto-bound server port")
        except (tk.TclError, ValueError):
            pass
        self.server_toggle_btn.config(
            text=_("Stop web access"), state="normal")
        self.server_open_btn.config(state="normal")
        primary = urls[0] if urls else f"http://127.0.0.1:{port}/"
        if share_lan and len(urls) > 1:
            self.server_status_var.set(
                _("Running. On this PC and on your network."))
            self.server_url_var.set(
                _("This PC:  {local_url}\nNetwork:  {network_url}",
                  local_url=urls[0], network_url=urls[1]))
            self._show_phone_link(urls[1], self.__dict__.get("_server_token_in_use", ""))
        elif share_lan:
            # LAN sharing was requested but the network address could not be
            # determined (LAN-IP detection failed — no active network
            # interface, VPN-only, etc.). The server is bound on all
            # interfaces and IS reachable from the network if you know this
            # PC's IP; we just can't display it. Say so distinctly instead of
            # the misleading "Running on this computer." (local-only) line.
            self.server_status_var.set(
                _("Running. Network sharing on, but your network address "
                  "couldn't be detected."))
            self.server_url_var.set(primary)
            self._hide_phone_link()
        else:
            self.server_status_var.set(_("Running on this computer."))
            self.server_url_var.set(primary)
            self._hide_phone_link()
        self.log(f"Phone access started: {primary}")

    def _on_server_failed(self, message: str) -> None:
        self._server_busy = False
        self._server_handle = None
        self.server_toggle_btn.config(text=_("Start web access"), state="normal")
        self.server_open_btn.config(state="disabled")
        self.server_status_var.set(pgettext("web access status", "Off"))
        self.server_url_var.set("")
        self._hide_phone_link()
        App._lock_server_settings(self, False)
        messagebox.showerror(
            _("Could not start web access"),
            _("The web / LAN server could not start.\n\n{error}", error=message),
            parent=self,
        )

    def _on_server_stopped(self) -> None:
        self._server_busy = False
        self.server_toggle_btn.config(text=_("Start web access"), state="normal")
        self.server_open_btn.config(state="disabled")
        self.server_status_var.set(pgettext("web access status", "Off"))
        self.server_url_var.set("")
        self._hide_phone_link()
        App._lock_server_settings(self, False)
        self.log("Phone access stopped.")

    def _show_phone_link(self, network_url: str, token: str) -> None:
        """Show the QR code of the network address (plus password) under it."""
        from core.phone_link import phone_url, qr_png_base64

        self._phone_link = phone_url(network_url, token)
        # __dict__, not getattr: on a widget-less App (tests) Tk.__getattr__ recurses
        frame = self.__dict__.get("server_qr_frame")
        if frame is None:
            return
        data = qr_png_base64(self._phone_link, scale=max(3, px(4)))
        if data:
            self._phone_qr_image = tk.PhotoImage(data=data)  # keep a reference
            self.server_qr_label.config(image=self._phone_qr_image)
        else:
            self._phone_qr_image = None
            self.server_qr_label.config(image="")
        steps = (_("Scan this code with your phone's camera, or open the network address in its "
                   "browser. The phone must be on the same Wi-Fi network as this PC.")
                 if data else
                 _("Open the network address in your phone's browser. The phone must be on the "
                   "same Wi-Fi network as this PC."))
        if network_url.startswith("https:"):
            steps += " " + _("With HTTPS on, the phone first warns about the certificate: this "
                             "app made it itself, so continue to the page.")
        if token:
            steps += " " + _("The code and the copied link include your access password: show "
                             "them only to people who may use this page.")
        self.server_qr_note_var.set(display(steps))
        frame.pack(**rtl_layout.pack_kw(frame, anchor="w", pady=(0, 12), after=self.server_url_label))

    def _hide_phone_link(self) -> None:
        self._phone_link = ""
        self._phone_qr_image = None
        frame = self.__dict__.get("server_qr_frame")
        if frame is not None:
            self.server_qr_label.config(image="")
            frame.pack_forget()

    def copy_phone_link(self) -> None:
        """Put the phone link (network address, plus the password if set) on the clipboard."""
        link = self.__dict__.get("_phone_link", "")
        if not link:
            return
        self.clipboard_clear()
        self.clipboard_append(link)
        self.log(for_person(_("Phone link copied.")))

    def copy_mcp_setup(self) -> None:
        """Copy the ``claude mcp add`` command for this app's MCP endpoint.

        The port is the one the server is bound to while it runs (a free
        port the app picked because the chosen one was busy), else the port
        chosen on the Phone access tab. The password stays a placeholder: the
        clipboard must never carry the real access password.
        """
        # __dict__, not getattr: on a widget-less App (tests) Tk.__getattr__ recurses
        handle = self.__dict__.get("_server_handle")
        if handle is not None and handle.is_running():
            port = int(handle.port or 0)
            scheme = "https" if handle.https else "http"
        else:
            port = App._selected_server_port(self)
            scheme = "https" if bool(self.server_https_enabled_var.get()) else "http"
        port = port if 1 <= port <= 65535 else 8765
        command = (
            f"claude mcp add --transport http whisper "
            f"{scheme}://127.0.0.1:{port}/mcp "
            '--header "Authorization: Bearer <access password>"')
        self.clipboard_clear()
        self.clipboard_append(command)
        notify(self, _("MCP setup command copied."))
        self.log(for_details(_("MCP setup command copied.")))

    def open_server_in_browser(self) -> None:
        """Open the loopback URL in the default browser."""
        handle = self._server_handle
        if handle is None or not handle.is_running():
            return
        import webbrowser
        urls = handle.urls()
        if urls:
            try:
                webbrowser.open(urls[0])
            except Exception:  # noqa: BLE001
                logger.exception("Could not open browser")

    def active_server_jobs(self) -> int:
        """Waiting or running jobs that came in through the built-in server (0 without one)."""
        handle = self.__dict__.get("_server_handle")
        sharing = vars(self).get("_lan_sharing")
        incoming = 0
        try:
            if sharing is not None:
                incoming = int(sharing.active())
            return incoming + (int(handle.active_jobs()) if handle is not None else 0)
        except Exception:  # noqa: BLE001 - a failed probe must not block the exit
            logger.exception("Could not count the active server jobs")
            return incoming

    def _shutdown_server_on_exit(self) -> None:
        """Best-effort synchronous stop of the server during app exit."""
        if (sharing := vars(self).get("_lan_sharing")) is not None:
            try:
                sharing.close()
            except Exception:  # noqa: BLE001
                logger.exception("Error stopping speech server on exit")
        handle = self._server_handle
        if handle is None:
            return
        try:
            handle.stop(timeout=3.0)
        except Exception:  # noqa: BLE001
            logger.exception("Error stopping web / LAN server on exit")
        self._server_handle = None

    # Rendering ---------------------------------------------------------------
    def fmt_time(self, t: Any) -> str:
        if not getattr(t, "start_time", None):
            return ""
        # Freeze at end_time once the task is in a terminal state
        # (finished / cancelled / error). Before this, the Elapsed
        # column kept incrementing forever — the user never saw
        # "this file took 1m 22s", just a number that grew while
        # they were doing something else.
        end = getattr(t, "end_time", None)
        if end is not None:
            s = end - t.start_time
        else:
            s = time.time() - t.start_time
        s = max(0.0, s)
        h = int(s // 3600)
        m = int((s % 3600) // 60)
        sec = int(s % 60)
        return f"{h:02}:{m:02}:{sec:02}"

    def _download_row_progress(self, task: Any) -> float:
        # While an auto-transcribe runs, the download row mirrors the
        # linked transcription's live progress (else it sits at 100%).
        tr = getattr(task, "transcription_task", None)
        if getattr(task, "make_subbed_video", False):
            from app.services.subbed_video import rising_chain_progress
            stage = tr.progress if task.status == "transcribing" and tr is not None else (
                getattr(task, "burn_progress", 0.0) if task.status == "burning" else task.progress
            )
            return rising_chain_progress(task, stage)
        if task.status == "transcribing" and tr is not None:
            return tr.progress
        return task.progress

    def _row_progress_text(self, status: str, progress: float) -> str:
        """Progress text for a queue row: the real bar, or an indeterminate
        marquee while the row is working but has no percentage yet (e.g.
        during the model load before the first segment)."""
        from app.widgets.tabs import marquee_cell, progress_cell

        if status in ("running", "transcribing", "burning") and (progress or 0) <= 0:
            return marquee_cell(getattr(self, "_anim_frame", 0), progress)
        return progress_cell(progress)

    def _ensure_animation(self) -> None:
        """Start the marquee loop if any row is working without a real %."""
        if getattr(self, "_anim_running", False):
            return
        needs = any(
            d.status in ("running", "transcribing", "burning")
            and (self._download_row_progress(d) or 0) <= 0
            for d in self.download_queue
        )
        if needs:
            self._anim_running = True
            self._animate_tick()

    def _animate_tick(self) -> None:
        from app.widgets.tabs import marquee_cell

        self._anim_frame = getattr(self, "_anim_frame", 0) + 1
        bar = marquee_cell(self._anim_frame)
        active = False
        for item_id, d in list(getattr(self, "download_row_map", {}).items()):
            if d.status in ("running", "transcribing", "burning") and (self._download_row_progress(d) or 0) <= 0:
                active = True
                try:
                    self.download_tree.set(item_id, "progress", bar)
                except tk.TclError:
                    pass
        if active:
            self.after(250, self._animate_tick)
        else:
            self._anim_running = False

    def refresh(self) -> None:
        App._star_queue_end(self)
        from app.widgets.tabs import fit_tree_cell, queue_language_cell, queue_status_cell, sync_queue_empty_state

        # An unrelated save, including one on a worker thread, can discover
        # stricter preferences. Refresh their controls on the Tk thread.
        prefs = _inst_attr(self, "app_config")
        if isinstance(prefs, LoadedConfig):
            offline_var = _inst_attr(self, "work_offline_var")
            stats_var = _inst_attr(self, "telemetry_opt_in_var")
            if offline_var is not None and prefs.get("work_offline") is True and not offline_var.get():
                self._sync_offline_menu()
            if stats_var is not None and prefs.get("telemetry_opt_in") is False and stats_var.get():
                self._sync_telemetry_menu()
                self._refresh_network_log_window()

        # Snapshot the SELECTED tasks (by identity) before we tear the tree
        # down: refresh() runs every 500ms via loop(), and a plain
        # delete()+re-insert() assigns brand-new iids, wiping the Treeview
        # selection. With the selection gone _update_queue_action_bar() below
        # would see nothing selected and disable every Pause/Resume/Cancel/
        # Re-run/Remove button ~0.5s after the user clicks a row — making the
        # action bar unusable. We restore the selection onto the new iids so
        # it survives the rebuild.
        prev_selected = self._selected_tasks()
        # The keyboard-focus row is lost the same way: Up/Down would restart from the top.
        prev_focused = self.row_map.get(self.tree.focus())
        rows: list[tuple[Any, tuple[str, ...], tuple[str, ...]]] = []
        # Measuring every name in Tk dominates refresh for large additions.
        # Keep only this queue's names, refitting on width or theme changes.
        cache: dict[tuple[str, str], tuple[str, tuple[str, ...]]] = {}
        previous_names = {}
        budget = 0.010
        measured = 0
        first_visible = 0
        if len(self.queue) >= 50 and isinstance(self.tree, ttk.Treeview):
            first_visible = int(self.tree.yview()[0] * len(self.queue))
            layout = (self.tree.column("file", "width"), ttk.Style(self.tree).theme_use(),
                      self.tree.cget("style"), self.tree.winfo_fpixels("1i"))
            if layout == _inst_attr(self, "_queue_layout"):
                previous_names = _inst_attr(self, "_queue_names", {})
            self._queue_layout = layout
        for index, t in enumerate(self.queue):
            lang = getattr(t, "detected_language", "") or ""
            # No speech: the detection guessed from noise ("English (not sure)" for a horse);
            # the history row drops it the same way.
            lang_str = ("" if getattr(t, "no_speech", False)
                        else queue_language_cell(lang, getattr(t, "language_probability", None)))
            host = getattr(t, "lan_host", "")
            prefix = f"[{host}] " if host else ""
            key = (prefix + t.file_path, t.language or lang)
            if key in previous_names:
                fitted, tags = previous_names[key]
                cache[key] = fitted, tags
            elif len(self.queue) >= 50 and (measured >= 80 or budget <= 0 or
                                           (index < first_visible and measured >= 4)):
                # Shape a screenful immediately, even before measurement.
                # Four rows above the viewport may already have been fitted.
                fitted, tags = prefix + os.path.basename(t.file_path), ()
                if first_visible <= index < first_visible + 96:
                    fitted = ltr_base(fitted)
            else:
                started = time.perf_counter()
                name = prefix + os.path.basename(t.file_path)
                tags = tuple(script_fonts.tree_row_tags(self.tree, name, language=t.language or lang))
                fitted = ltr_base(fit_tree_cell(self.tree, "file", name, tags))
                cache[key] = fitted, tags
                measured += 1
                budget -= time.perf_counter() - started
            values = (
                fitted,
                queue_status_cell(t),
                lang_str,
                self.fmt_time(t),
            )
            rows.append((t, values, tuple(tags)))
        self._queue_names = cache
        # Rebuild only when a row, its text or its tags changed. delete()+insert() on a
        # visible Treeview repaints it, so doing it every 500 ms kept an idle Queue tab
        # busy (about 36% of a core on macOS, measured). ``_queue_rows_sig`` is what the
        # tree currently shows; the child count guards against the tree having been emptied.
        old = _inst_attr(self, "_queue_rows_sig")
        children = self.tree.get_children()
        if (old and len(children) == len(rows) == len(old) and isinstance(self.tree, ttk.Treeview)
                and all(a[0] is b[0] for a, b in zip(old, rows))):
            for iid, before, after in zip(children, old, rows):
                if before[1:] != after[1:]:
                    self.tree.item(iid, values=after[1], tags=after[2])
            self._queue_rows_sig = rows
        elif not _same_rows(old, rows) or len(children) != len(rows):
            self.tree.delete(*self.tree.get_children())
            self.row_map = {}
            for t, values, tags in rows:
                item_id = self.tree.insert("", "end", values=values, tags=tags)
                self.row_map[item_id] = t
            self._queue_rows_sig = rows
            # Re-select the same task objects on their new iids (no-op when the
            # selection was empty or its tasks left the queue).
            restore = _iids_for_tasks(self.row_map, prev_selected)
            if restore:
                self.tree.selection_set(restore)
            if prev_focused is not None:
                focus_iids = _iids_for_tasks(self.row_map, [prev_focused])
                if focus_iids:
                    self.tree.focus(focus_iids[0])
        self._auto_select_running_row()
        # Empty-state hint visibility — show when the queue is empty,
        # hide once there is at least one task. Kept here (rather than
        # in tabs.py) because refresh is the choke point for queue
        # changes, so the placeholder can't drift out of sync.
        sync_queue_empty_state(self)
        App._sync_queue_tab_text(self)
        sync_transcribe_empty_state(self)
        sync_ready = _inst_attr(self, "sync_transcribe_ready")  # absent on test doubles
        if sync_ready is not None:
            sync_ready()
        # Reflect work-in-progress in the window title so users with
        # the app minimised see "Whisper — 34% transcribing foo.mp4"
        # in their taskbar / Alt-Tab.
        self._refresh_window_title()
        win_taskbar.sync(self)   # Windows taskbar progress/badge/flash (no-op elsewhere)
        self._ensure_animation()
        # Recompute the action-bar enabled state AFTER the selection is
        # restored: refresh rebuilds the tree every tick, so a row whose
        # status flipped (e.g. running->finished) must not leave the buttons
        # reflecting the old status, and a still-selected row must keep them
        # enabled.
        self._update_queue_action_bar()

    def _sync_queue_tab_text(self) -> None:
        """"Queue (2)": the tab's name with the number of jobs that have not ended yet."""
        nb = _inst_attr(self, "nb")
        tab = _inst_attr(self, "t2")
        if nb is None or tab is None:
            return
        waiting = sum(t.status in ("waiting", "running", "paused") for t in self.queue)
        if waiting == self.__dict__.get("_queue_tab_count", 0):
            return
        self._queue_tab_count = waiting
        nb.tab(tab, text=_("Queue") if not waiting else display(_("Queue") + f" ({waiting})"))

    def _auto_select_running_row(self) -> None:
        """Select a job when it starts, so Pause and Cancel work without finding the row first.

        The action bar follows the selection only, and nothing selected a running job, so
        both buttons stayed grey while it ran (click-through test, 2026-10-21). Only when
        nothing is selected, or only ended rows (a finished row left selected kept Pause and
        Cancel grey for the next job: screenshot review, 2026-10-21), and exactly one job
        runs, once per job: a waiting/running/paused row the user picked, or a selection the
        user cleared, is left alone. So is a row the person has just cancelled, while only
        jobs that waited at that moment follow it: with the next one selected a second,
        impatient click on Cancel ended the wrong file, and Resume was out of reach.
        """
        cancelled, waited = self.__dict__.get("_just_cancelled") or (None, [])
        if (cancelled is not None and cancelled.status == "cancelled"
                and any(t is cancelled for t in self._selected_tasks())
                and all(any(t is w for w in waited) for t in self.queue if t.status == "running")):
            return
        picked = _select_the_running_task(self.tree, self.row_map, self.queue,
                                          getattr(self, "_auto_selected_task", None))
        if picked is not None:
            self._auto_selected_task = picked
            return
        # A job that failed says why only while its row is selected: once nothing runs, select
        # the newest failed one, once, unless the user picked another job.
        if any(t.status in ("waiting", "running", "paused") for t in self.queue):
            return
        failed = next((t for t in reversed(self.queue) if t.status == "error"), None)
        if failed is None or failed is self.__dict__.get("_auto_selected_failure"):
            return
        selected = self._selected_tasks()
        if selected and selected != [self.__dict__.get("_auto_selected_task")]:
            return
        self._auto_selected_failure = failed
        self._auto_selected_task = failed  # the app's own pick: the next job that runs may take over
        iids = _iids_for_tasks(self.row_map, [failed])
        if iids:
            self.tree.selection_set(iids)
            self.tree.see(iids[0])

    def _auto_select_running_download(self) -> None:
        """The Download tab's copy of _auto_select_running_row: Pause, Cancel and Open stayed
        grey while a download ran until the user found its row (round-2 screenshot critics,
        2026-10-21). The row stays selected when it finishes, so Open works at once."""
        picked = _select_the_running_task(self.download_tree, self.download_row_map,
                                          self.download_queue,
                                          getattr(self, "_auto_selected_download", None))
        if picked is not None:
            self._auto_selected_download = picked

    def refresh_download_queue(self) -> None:
        service = _inst_attr(self, "download_service")
        if isinstance(service, DownloadService):
            service.save_queue(wait=False)
        from app.widgets.tabs import download_status_label, missing_parts_text, task_status_label

        from app.i18n import current_language

        # Keep Tk item ids, scroll position and extended selection on progress ticks.
        rows = list(getattr(self, "download_row_map", {}).items())
        rebuild = "_download_cells" not in self.__dict__ or len(rows) != len(self.download_queue) or any(
            old is not task for (_, old), task in zip(rows, self.download_queue)
        )
        prev_selected = self._selected_downloads() if rebuild else []
        if rebuild:
            self.download_tree.delete(*self.download_tree.get_children())
            self.download_row_map = {}
            self._download_cells: dict[str, tuple[Any, ...]] = {}
        language = current_language()
        for index, task in enumerate(self.download_queue):
            # While auto-transcribe runs, mirror the linked transcription's
            # live progress on the download row (otherwise a finished
            # download would sit at 100% and look idle while it transcribes).
            prog = self._download_row_progress(task)
            reason = getattr(task, "transcript_error", "")
            elapsed = self.fmt_time(task)
            linked = bool(getattr(task, "transcription_task", None))
            seconds = service.wait_seconds(task) if isinstance(service, DownloadService) else 0
            signature = (language, task.status, prog, elapsed, task.title, task.url, task.format_label, seconds,
                         task.subtitle_lang, task.detected_language, reason, linked,
                         getattr(task, "subtitle_note", ""), getattr(task, "missing_parts", 0))
            if not rebuild and self._download_cells.get(rows[index][0]) == signature:
                continue
            status = _("Waiting {seconds} s", seconds=seconds) if seconds else download_status_label(task.status)
            if task.status == "transcribing" and not linked:
                status = download_status_label("waiting")
                prog = 0
            subtitle_note = getattr(task, "subtitle_note", "")
            if subtitle_note and task.status == "finished":
                # Ticked, but none came: "finished" alone hid that (the reason was in the log).
                status = f"{status} · {pgettext('download form', 'Subtitles')}: {subtitle_note}"
            detail = {
                "model": _("Model is required"),
                "duplicate": _("Already queued"),
                "changed": _("File changed"),
            }.get(reason) or download_status_label(reason)
            progress = detail if reason else self._row_progress_text(task.status, prog)
            missing = getattr(task, "missing_parts", 0)
            if missing and task.status == "finished":
                status = task_status_label(task)
                progress = f"{detail} · {missing_parts_text(missing)}" if reason else missing_parts_text(missing)
            values = (ltr_base(task.title), task.url, task.format_label,
                      _("Video saved · No transcript") if reason else status, progress, elapsed)
            tags = script_fonts.tree_row_tags(
                self.download_tree, task.title, language=task.subtitle_lang or task.detected_language,
            )
            if rebuild:
                item_id = self.download_tree.insert("", "end", values=values, tags=tags)
                self.download_row_map[item_id] = task
            else:
                item_id = rows[index][0]
                self.download_tree.item(item_id, values=values, tags=tags)
            self._download_cells[item_id] = signature
        restore = _iids_for_tasks(self.download_row_map, prev_selected)
        if restore:
            self.download_tree.selection_set(restore)
        self._auto_select_running_download()
        self._refresh_window_title()
        self._ensure_animation()
        self._update_download_action_bar()

    # -- UX helpers (Phase v0.7.1 — user-friendly result surfacing) ----------

    def _refresh_window_title(self) -> None:
        """Update the Tk window title so the taskbar / Alt-Tab reflects state.

        Idle: "Whisper Transcriber Suite".
        One running task: "Whisper Transcriber Suite — 34% transcribing foo.mp4".
        Multiple running: "Whisper Transcriber Suite — 2 tasks (avg 41%)".
        While Work offline is on, the base ends in "— Work offline".
        """
        base = self._base_title
        if offline.is_offline():
            base = _("{title} — Work offline", title=base)
        running = [t for t in self.queue if t.status == "running"]
        running_dl = [
            d for d in self.download_queue if d.status == "running"
        ]
        # Sync the tray icon colour to current activity.
        if self.tray is not None:
            try:
                self.tray.set_active(bool(running or running_dl))
            except Exception:  # noqa: BLE001
                pass
        if not running and not running_dl:
            self.title(base)
            return
        if running and not running_dl and len(running) == 1:
            t = running[0]
            self.title(_("{title} — {percent}% transcribing {name}", title=base,
                         percent=t.progress, name=os.path.basename(t.file_path)))
            return
        if running_dl and not running and len(running_dl) == 1:
            d = running_dl[0]
            self.title(_("{title} — {percent}% downloading {name}", title=base,
                         percent=d.progress, name=d.title[:40] if d.title else d.url[:40]))
            return
        total = len(running) + len(running_dl)
        all_p = [t.progress for t in running] + [d.progress for d in running_dl]
        avg = sum(all_p) // len(all_p) if all_p else 0
        self.title(ngettext("{title} — {n} job running ({percent}%)",
                            "{title} — {n} jobs running ({percent}%)", total,
                            title=base, percent=avg))

    def show_last_result(self, task: "TranscriptionTask") -> None:
        """Populate the Transcribe-tab Last Result card.

        Called by TranscriptionService.finish_task when a job
        completes successfully: draws the card, then tells the person.
        """
        from app.widgets.tabs import scroll_into_view

        if not hasattr(self, "last_result_frame"):
            return
        existing, shown = App._draw_last_result(self, task)
        # After a restart the card shows an older job (_restore_last_result): not this one's source.
        self._last_result_source = task.file_path
        App._show_last_result_card(self)
        if _inst_attr(self, "sync_transcribe_ready") is not None:
            frame = self.last_result_frame
            more = _inst_attr(self, "transcribe_more_options")
            # Not while the person sets options for the next file: the page moved under the mouse.
            if App._on_transcribe_tab(self) and not (more is not None and more.is_open):
                frame.after_idle(lambda: scroll_into_view(frame))
        App._announce_last_result(self, task, existing, shown)

    def _show_last_result_card(self) -> None:
        sync_ready = _inst_attr(self, "sync_transcribe_ready")  # absent on test doubles
        if sync_ready is None:
            return
        if not self.last_result_frame.winfo_manager():
            self.last_result_frame.grid()  # hidden until there is a result (tabs.build_transcribe_tab)
        sync_ready()

    def _look_for_last_result(self) -> None:
        from core._threads import safe_thread

        try:
            safe_thread(self._load_last_result, name="last-result")
        except RuntimeError:
            logger.exception("Could not start the look for the last result")

    def _load_last_result(self) -> None:
        """Startup, off the Tk thread: hand the newest finished job whose transcript is still
        there to :meth:`_restore_last_result`. Nothing at all when there is none."""
        from app.domain.last_result import newest_result

        history = _inst_attr(self, "history")
        if history is None:
            return
        try:
            cleared = self.app_config.get("recent_files_dismissed_through")  # "Clear list" hides them here too
            found = newest_result(row for row in history.list_transcriptions(limit=_LAST_RESULT_ROWS)
                                  if type(cleared) is not int or row["id"] > cleared)
        except Exception:  # noqa: BLE001 - a convenience: the History file reports its own trouble
            logger.info("Could not look up the last result", exc_info=True)
            return
        if found is not None:
            self.post_to_main(lambda: App._restore_last_result(self, *found))

    def _restore_last_result(self, task: "TranscriptionTask", existing: list[str]) -> None:
        """Show an earlier session's result in the card: no sound, no message, no job counted."""
        if (self._closing or not hasattr(self, "last_result_frame")
                or _inst_attr(self, "_last_result_source") is not None):  # this session has its own
            return
        App._draw_last_result(self, task, existing)
        App._show_last_result_card(self)

    def _draw_last_result(self, task: "TranscriptionTask", existing: "list[str] | None" = None,
                          ) -> tuple[list[str], int]:
        """Build the card for ``task``; returns its files on disk and the number it names.

        ``existing``: the files known to be there (a restored result; looked up off the Tk thread).
        "Open transcript" and "Open folder" first, then the files, folded, with "Open" buttons.
        """
        from app.widgets.tabs import _fmt_bytes, capped_rows, empty_result_detail, missing_parts_text, queue_language_cell

        restored = existing is not None
        # Wipe any previous result card body and rebuild from scratch
        # — simpler than diff-updating a handful of widgets.
        for child in list(self.last_result_body.winfo_children()):
            child.destroy()
        try:
            self.last_result_body.pack_forget()
        except Exception:  # noqa: BLE001
            pass

        base, _unused = os.path.splitext(task.file_path)
        # The outputs' folder, not the source's: an output template can
        # write somewhere else, and "Open folder" must show the new files.
        folder = os.path.dirname(os.path.abspath(existing[0])) if existing else task_output_folder(task)
        # Prefer the exact files the worker reported writing — that
        # covers docx/pdf/md and the de-duped "name (1).srt" form the
        # hard-coded candidate list below would miss (a docx-only run
        # used to show "no output files found" despite a clean write).
        written = getattr(task, "output_paths", None)
        no_speech = bool(getattr(task, "no_speech", False))
        # No speech: the worker wrote nothing and says so with an empty list; the guess below
        # would list files an earlier run left next to the recording.
        if existing is not None:
            pass
        elif written or (written is not None and no_speech):
            existing = [p for p in written if os.path.isfile(p)]
        else:
            candidates = [
                f"{base}.{ext}"
                for ext in ("srt", "json", "vtt", "tsv", "txt", "lrc", "docx", "pdf", "md")
            ]
            existing = [p for p in candidates if os.path.isfile(p)]

        ttk.Label(
            self.last_result_body,
            # A tick read as success over empty files (round-2 screenshot critics, 2026-10-21).
            text=ltr_base(f"{'⚠' if no_speech else '✓'} {os.path.basename(task.file_path)}"),
            font=fonts.font(self.last_result_body, "strong"),
        ).pack(anchor="w")
        # With the language: a wrong pick writes nonsense under a green tick, and only its name
        # tells why. The picked one, else the detected one.
        picked = getattr(task, "language", None)
        spoken = "" if no_speech else queue_language_cell(
            picked or getattr(task, "detected_language", "") or "",
            None if picked else getattr(task, "language_probability", None))
        if spoken:  # the speed and the device stand in the Queue and in the details
            ttk.Label(
                self.last_result_body,
                text=spoken,
                foreground=tokens.themed(tokens.TEXT_MUTED),
            ).pack(anchor="w", pady=(2, 0))
        if no_speech and (detail := empty_result_detail(task)):
            ttk.Label(
                self.last_result_body, text=detail, foreground=tokens.themed(tokens.WARNING_TEXT),
            ).pack(anchor="w", pady=(2, 0))
        elif no_speech:
            ttk.Label(
                self.last_result_body,
                text=_("No speech was found in {name}", name=os.path.basename(task.file_path)),
                foreground=tokens.themed(tokens.WARNING_TEXT),
            ).pack(anchor="w", pady=(2, 0))
            ttk.Label(
                self.last_result_body,
                text=_("Check that the recording has sound. If the speech is quiet or in "
                       "another language, choose that language and transcribe it again."),
                foreground=tokens.themed(tokens.WARNING_TEXT),
            ).pack(anchor="w")
        if missing := getattr(task, "missing_parts", 0):
            ttk.Label(
                self.last_result_body, text=with_mark("⚠", missing_parts_text(missing)),
                foreground=tokens.themed(tokens.WARNING_TEXT),
            ).pack(anchor="w", pady=(2, 0))
        if getattr(task, "not_in_history", False) and not no_speech:
            ttk.Label(
                self.last_result_body,
                text=with_mark("⚠", _("The transcript is saved, but not listed in History.")),
                foreground=tokens.themed(tokens.WARNING_TEXT),
            ).pack(anchor="w", pady=(2, 0))
        speakers_missing = not no_speech and bool(
            getattr(task, "speaker_labels_failed", False) or getattr(task, "speaker_labels_missing", False))
        if speakers_missing:
            ttk.Label(
                self.last_result_body,
                text=_("Speaker detection failed — the transcript was saved without speaker labels."),
                foreground=tokens.themed(tokens.WARNING_TEXT),
            ).pack(anchor="w", pady=(2, 0))
        elif not no_speech and (counts := getattr(task, "speaker_shortfall", None)):
            ttk.Label(
                self.last_result_body,
                text=speaker_shortfall_text(counts),
                foreground=tokens.themed(tokens.WARNING_TEXT),
            ).pack(anchor="w", pady=(2, 0))
        if not existing and not no_speech:  # older no-speech workers deliberately skipped exports
            ttk.Label(
                self.last_result_body,
                text=_("(no output files were found on disk — re-run the task?)"),
                foreground=tokens.themed(tokens.DANGER_TEXT),
            ).pack(anchor="w")

        # The buttons before the files: below the list they fell out of sight.
        button_row = ttk.Frame(self.last_result_body)
        button_row.pack(anchor="w", pady=(8, 0))
        # Nothing to open, share or time when no speech was found: the files are empty.
        json_output = None if no_speech else pick_transcript_json(existing, task.file_path)
        text_output = None if no_speech or json_output is not None else pick_openable_transcript(existing)
        self.last_result_open_btn = None
        if json_output is not None or text_output is not None:
            def _open_result() -> None:
                if json_output is None:
                    App._end_first_file_result(self)
                    self._open_file(str(text_output))
                    return
                self.open_transcript_viewer_for(
                    task.file_path, json_output, task_transcript_language(task),
                    allow_guess=False,
                    output_paths=getattr(task, "output_paths", None),
                    **({"playback_path": p} if (p := task_repair_path(task)) else {}),
                )

            self.last_result_open_btn = ttk.Button(
                button_row, text=_("Open transcript"), command=_open_result,
                # An older result is there to be found; the next step at start is a new file.
                style="TButton" if restored else "Accent.TButton")
            self.last_result_open_btn.pack(side="left", padx=(0, 8))
        ttk.Button(
            button_row,
            text=folder_action_label(
                _("Open folder"), _("Open Folder in Finder"), existing[0] if existing else None),
            command=lambda: self._open_folder(
                folder, select=existing[0] if existing else None),
        ).pack(side="left")
        if json_output is not None:
            ttk.Button(
                button_row, text=translate(share_page.BUTTON_TEXT),
                command=lambda jp=json_output: self._save_shareable_page_for(
                    task.file_path, jp, task_transcript_language(task), task=task
                ),
            ).pack(side="left", padx=(8, 0))
        from core.media_types import VIDEO_EXTENSIONS
        if (not no_speech and os.path.splitext(task.file_path)[1].lower() in VIDEO_EXTENSIONS
                and task_srt_output(task) is not None):
            ttk.Button(
                button_row, text=_("Make subtitled video"), command=lambda: self._burn_subs_for(task),
            ).pack(side="left", padx=(8, 0))
        # Windows only: open the best subtitle file in Subtitle Edit
        # (waveform editor) for fine timing work.
        subtitle_output = None if no_speech else subtitle_edit.pick_subtitle_file(existing)
        if subtitle_output is not None and not distribution.is_store_build() and subtitle_edit.is_supported():
            ttk.Button(
                button_row, text=translate(subtitle_edit_ui.BUTTON_TEXT),
                command=lambda outputs=list(existing): open_result_subtitle(
                    self, self.app_config, outputs
                ),
            ).pack(side="left", padx=(8, 0))

        # Only offer a direct handoff for outputs recorded by this job.
        if written and not no_speech:
            timed = [p for p in existing if p in written and p.lower().endswith((".srt", ".vtt"))]
            track = json_output if json_output in written else (timed[0] if len(timed) == 1 else None)
            if track:
                from app.dialogs.translate_subtitles import open_translation
                ttk.Button(self.last_result_body, text=_("Translate subtitles…"),
                           command=lambda: open_translation(self, track, source=task_transcript_language(task))
                           ).pack(anchor="w", pady=(8, 0))

        # The files themselves, folded. A .json is for programs: it stays in the folder, but has
        # no row here and is not counted. The empty files of a silent recording have none either.
        counted = [p for p in existing if not p.lower().endswith(".json")]
        listed = [] if no_speech else counted
        shown = len(counted) or len(existing)
        saved_line = ngettext("Saved {n} output file in {folder}",
                              "Saved {n} output files in {folder}", shown, folder=folder)
        if no_speech and not any(os.path.getsize(p) for p in counted):
            pass  # empty files only: "Saved 1 output file" beside "no speech" reads like a result
        elif existing and not listed:
            ttk.Label(
                self.last_result_body, text=saved_line, foreground=tokens.themed(tokens.TEXT_MUTED),
            ).pack(anchor="w", pady=(8, 0))
        elif listed:
            files = Disclosure(
                self.last_result_body, saved_line,
                config=self.__dict__.setdefault("_last_result_view", {}), key="files_open",
            )
            files.pack(fill="x", pady=(8, 0))

            def _fill_rows(rows_parent: "ttk.Frame") -> None:
                from app.widgets.tabs import elide_middle

                for path in listed:
                    row = ttk.Frame(rows_parent)
                    row.pack(fill="x", pady=1)
                    size = _fmt_bytes(os.path.getsize(path))
                    # Open sits right after its file (it was at the far right edge, ~1700 px
                    # away), and a long name is cut in the middle so the button and the
                    # extension stay in sight (screenshot reviews, 2026-10-21).
                    ttk.Label(
                        row, text=ltr_base(f"• {elide_middle(os.path.basename(path), 64)}  ({size})")
                    ).pack(side="left")
                    ttk.Button(
                        row, text=pgettext("file", "Open"),
                        command=lambda p=path: self._open_file(p),
                    ).pack(side="left", padx=(10, 0))

            # A long list scrolls inside the card.
            capped_rows(files.body, len(listed), _fill_rows)

        rtl_layout.mirror_tree(self.last_result_body)  # built fresh above, so exactly once
        self.last_result_body.pack(fill="both", expand=True)
        return existing, shown

    def _announce_last_result(self, task: "TranscriptionTask", existing: list[str], shown: int) -> None:
        """Sound, notification and status line for a job that has just finished; ``shown`` files."""
        no_speech = bool(getattr(task, "no_speech", False))
        speakers_missing = not no_speech and bool(
            getattr(task, "speaker_labels_failed", False) or getattr(task, "speaker_labels_missing", False))
        folder = task_output_folder(task)
        # Chime + log so the user notices even if they're on another
        # tab. The bell is one short cross-platform beep; suppressed
        # when the View > Chime on completion toggle is off.
        if getattr(self, "chime_on_complete_var", None) is not None:
            try:
                if self.chime_on_complete_var.get():
                    self.bell()
            except Exception:  # noqa: BLE001
                pass
        # Native toast via the tray controller — visible even when the
        # window is minimised. Falls through silently if pystray /
        # Pillow aren't installed (tray controller is None) or the
        # user disabled tray support. Linux needs no icon for it.
        without_icon = self.tray is None and sys.platform.startswith("linux") and not _inst_attr(self, "_closing")
        batch = False
        if sys.platform.startswith("linux") and not _inst_attr(self, "_closing"):
            batch = desktop_alert.linux_batch(self, task)
        if not batch and (self.tray is not None or without_icon):
            if no_speech:  # not "Wrote 2 output files" over empty files
                body = _("No speech was found in {name}", name=os.path.basename(task.file_path))
            else:
                body = ngettext("Wrote {n} output file for {name}", "Wrote {n} output files for {name}",
                                shown, name=os.path.basename(task.file_path))
            title = _("Whisper Transcriber Suite — transcription done")
            try:
                if self.tray is not None:
                    self.tray.notify(title, body)
                else:
                    desktop_alert.post_linux(rtl_shaping.to_logical(body), rtl_shaping.to_logical(title))
            except Exception:  # noqa: BLE001
                pass
        # macOS has no tray: a desktop notification while the window is in the background.
        desktop_alert.job_done(self, task, shown)
        name = os.path.basename(task.file_path)
        done = f"Done: {name} → {len(existing)} file(s) in {folder}"
        if speed := task_summary_line(task):
            done += f"; {speed}"
        if no_speech:
            self.log(for_person(_("Finished, but no speech was recognised: {name}", name=name),
                                detail=done, problem=True))
        elif not existing:
            self.log(for_person(_("Finished, but no output files were found: {name}", name=name),
                                detail=done, problem=True))
        else:
            bar = _inst_attr(self, "status_bar")
            if bar is not None:
                bar.settle(task.file_path, task.start_time)
            self.log(for_person(ngettext("Saved {n} output file in {folder}", "Saved {n} output files in {folder}",
                                         shown, folder=folder), detail=done))
            if speakers_missing:
                self.log(for_person(about_file(name, _(
                    "Speaker detection failed — the transcript was saved without speaker labels.")), problem=True, path=task.file_path))
        # No jump to the Transcribe tab: from the Queue it took the tab away from a user who had
        # just clicked a row (deep review, 2026-10-21). The notification above says it is done.

    def _open_file(self, path: str) -> None:
        """Open a single file with the OS default handler.

        The outcome is checked on every platform: with no app set for the file type the file is
        shown in its folder with a notice (see ``app.widgets.platform.open_file``); any other
        failure shows an error.
        """
        _open_file_helper(path, parent=self)

    def _install_tray(self) -> None:
        """Bring up the system-tray icon if pystray + Pillow are present.

        The icon's right-click menu offers Show/Hide/Exit; the icon
        colour mirrors active/idle state. Failing imports silently
        leave ``self.tray = None`` so the rest of the app still
        boots in environments without tray support.
        """
        try:
            tray = TrayController(self)
            if not tray.is_supported():
                logger.info("Tray icon unavailable: pystray or Pillow missing")
                self.tray = None
                return
            tray.start()
            self.tray = tray
            logger.info("Tray icon installed")
        except Exception as e:  # noqa: BLE001
            logger.warning("Tray icon failed to install: %s", e)
            self.tray = None

    def _restart_watched_folder(self) -> None:
        """(Re)start the watched-folder watcher from current config.

        The watcher class lives in ``core.watcher``; if the
        ``watchdog`` Python package isn't installed the call no-ops.
        Files dropped into the watched folder are auto-enqueued onto
        the transcription queue via a Tk-safe ``after()`` hop.
        """
        # Tear down any previous watcher so we don't leak observer
        # threads when the user picks a new folder in Advanced.
        if self._folder_watcher is not None:
            try:
                self._folder_watcher.stop()
            except Exception:  # noqa: BLE001
                pass
            self._folder_watcher = None

        # A stopped observer can still have queued paths, stability timers
        # and model-ready callbacks. Give each session its own queue and set.
        # Unbounded: a folder that comes back reports all its new files at once.
        paths = self._watched_path_queue = Queue()
        self._watched_pending = set()
        self._watch_load: list[tuple[float, Callable[..., TranscriptionTask | None], Callable[[], None]]] = []
        self._watched_taken: dict[str, tuple[int, int]] = {}
        self._watched_after_ids = {}
        if not bool(self.app_config.get("watched_folder_enabled", False)):
            return
        folder = str(self.app_config.get("watched_folder") or "").strip()
        # A relative name saved by an earlier version would be looked up in the start folder.
        def _cannot_open() -> None:
            self.log(for_person(
                _("Could not open: {folder}", folder=folder) if folder else _("Could not open: (empty)"),
                detail=f"Watched folder ignored — not a directory: {folder!r}", problem=True))

        if not os.path.isabs(folder):
            _cannot_open()
            return
        if not os.path.isdir(folder):
            _cannot_open()  # a removable or network drive: watched once it is back

        def _on_lost() -> None:
            self.post_to_main(_cannot_open)

        def _on_replaced(count: int) -> None:
            self.post_to_main(lambda: self.log(for_person(
                _("The files already in the watched folder are not transcribed automatically."),
                detail=f"{count} media file(s) came with the watched folder and were not queued: {folder}",
                problem=True)))

        def _on_new_file(path: str) -> None:
            # watchdog calls back from its own thread — DON'T touch Tk
            # from here. Calling self.after() off-thread raises
            # RuntimeError on Python 3.14 (and is undefined behaviour
            # on earlier 3.x). Instead push the path into a
            # thread-safe queue that the Tk main loop drains via
            # _drain_watched_paths.
            if self._closing:
                return
            try:
                paths.put_nowait(path)
            except Exception:  # noqa: BLE001
                pass

        try:
            watcher = FolderWatcher(folder, _on_new_file, on_lost=_on_lost, on_replaced=_on_replaced)
            watcher.on_vacant = lambda path: paths.put_nowait((path,))
            watcher.start()
        except Exception as e:  # noqa: BLE001
            self.log(for_person(_("Could not open: {folder}", folder=folder),
                                detail=f"Could not start folder watcher: {e}", problem=True))
            return
        self._folder_watcher = watcher
        # A fresh observer treats existing files as its baseline. Resume only
        # the exact recordings still waiting in this folder.
        for key, (path, signature, _since) in list(vars(self).get("_watched_downloads", {}).items()):
            if _path_key(os.path.dirname(path)) == _path_key(folder) and _file_signature(path) == signature:
                self._enqueue_watched_file(path)
            else:
                self._watched_downloads.pop(key)
        self.log(for_details(f"Watching folder for new media: {folder}"))

    def _drain_watched_paths(self) -> None:
        """Drain the cross-thread queue of watched-folder paths.

        Runs on the Tk main thread (scheduled via after()). watchdog
        callbacks push into ``_watched_path_queue`` from their worker
        thread; this method dequeues + hands each path to
        ``_enqueue_watched_file`` (which is now safe because we're
        on the Tk thread). Re-arms itself every 250 ms while the
        app is alive.

        ``_enqueue_watched_file`` is wrapped in its own try/except so
        one path that keeps raising (e.g. a file the OS holds locked)
        can't stall every other path queued behind it on every single
        250 ms tick -- it used to share one try/except with the
        ``get_nowait()`` loop, so any exception from the enqueue call
        was caught the same way as the intended ``Empty``-means-stop
        signal, ending that tick's drain early.
        """
        if self._closing:
            return
        while True:
            try:
                path = self._watched_path_queue.get_nowait()
            except Empty:
                break
            try:
                if isinstance(path, tuple):  # Vacancy, ordered with arrivals.
                    key = os.path.normcase(os.path.abspath(path[0]))
                    if self._watched_taken.pop(key, None) is not None and self._active_dup_in_queue(path[0]):
                        self._watched_taken[key] = (-1, -1)  # Retry after the running job.
                    continue
                self._enqueue_watched_file(path)
            except Exception:  # noqa: BLE001
                logger.exception("Watched-folder enqueue failed for %r", path)
        if not self._closing:
            try:
                self.after(250, self._drain_watched_paths)
            except Exception:  # noqa: BLE001
                pass

    # Update check ------------------------------------------------------------
    def _maybe_quiet_update_check(self) -> None:
        """Fire the silent launch-time GitHub update check, if eligible.

        Runs on the Tk main thread (scheduled via ``after``). Gated by
        ``update_check_enabled`` (and the ``WTS_DISABLE_UPDATER`` variable)
        and a once-per-day throttle keyed on ``last_update_check`` (an ISO
        date). When eligible, the date is stamped immediately (so a second
        launch the same day won't re-check) and the network call runs on a
        daemon thread. A found update shows the quiet bar at most once per
        launch — NOTHING appears when up to date, offline, or on a private
        repo. Each call books the next one a day later, so an app left open
        for days still hears about a new version.
        """
        if self._closing:
            return
        if self._quick_start_open:
            # The quick start window promises no network traffic while it is
            # open; check again once it has closed.
            self.after(4000, self._maybe_quiet_update_check)
            return
        try:
            self.after(_UPDATE_RECHECK_MS, self._maybe_quiet_update_check)
        except Exception:  # noqa: BLE001
            logger.debug("Could not book the next update check", exc_info=True)
        try:
            from core import updates as _updates
            if not _updates.automatic_check_enabled(self.app_config):
                return
            if offline.is_offline():
                offline.skipped("the automatic update check")
                return  # not stamped: the next daily call (or a restart) checks
            today = _today().isoformat()
            if (self.app_config.get("last_update_check") or "") == today:
                return  # already checked today
            # Stamp the date up-front so we throttle even if the check
            # races / fails; persist via save_config so it survives a
            # restart.
            self.app_config["last_update_check"] = today
            try:
                save_config(self.app_config)
            except Exception:  # noqa: BLE001
                logger.debug("Could not persist last_update_check", exc_info=True)
        except Exception:  # noqa: BLE001
            logger.debug("Quiet update-check gate failed", exc_info=True)
            return
        self._run_update_check(manual=False)

    def _check_for_updates_manual(self) -> None:
        """Help-menu "Check for updates..." — always runs, reports all cases."""
        if not self.ensure_online("Checking for updates"):
            return
        self._run_update_check(manual=True)

    def _run_update_check(self, *, manual: bool) -> None:
        """Run core.updates.check_for_update on a daemon thread.

        The network call happens off the Tk thread (it can block for up
        to the urllib timeout); the result is marshalled back via
        :meth:`post_to_main` so all widget work stays on the main
        thread. ``manual`` controls whether the "up to date" /
        "couldn't reach the server" cases are surfaced (manual) or
        swallowed (the quiet launch check).
        """

        def _worker() -> None:
            from core import updates as _updates
            info = _updates.check_for_update()
            self.post_to_main(lambda: self._on_update_result(info, manual=manual))

        from core._threads import safe_thread
        safe_thread(_worker, name="update-check")

    def _on_update_result(self, info: object, *, manual: bool) -> None:
        """Act on an update-check result (main thread).

        ``info`` is a ``core.updates.UpdateInfo`` or ``None`` (typed as
        ``object`` here to keep this glue free of a hard import at the
        annotation site). A newer release shows the quiet bar (never a
        dialog) when ``core.updates.notice_level`` allows it, at most once
        per launch; otherwise only the passive signs change. A manual check
        always shows the bar for a newer release (asking first when the user
        skipped that version) and also reports up-to-date / unreachable; the
        quiet launch check stays silent in those cases.
        """
        if self._closing:
            return
        from core import updates as _updates

        if distribution.is_store_build():
            if manual:
                notify(self, _("Check Microsoft Store for updates to this app."), "info")
            return

        if info is None:
            if manual:
                notify(
                    self,
                    _("Could not reach the update server. Please check your "
                      "internet connection and try again later."),
                    "warning",
                )
            return

        if not isinstance(info, _updates.UpdateInfo):  # defensive; never expected
            return

        if not info.is_newer:
            # A newer release seen earlier may have been withdrawn: remember
            # the release that really is the latest, so the Help-menu dot and
            # the bar stop pointing at the withdrawn one.
            seen = str(self.app_config.get("update_latest_seen") or "")
            if (
                seen
                and _updates.is_newer(seen, info.latest_tag)
                and _updates.note_latest(self.app_config, info.latest_tag)
            ):
                # Nothing to update to any more: drop the withdrawn release
                # and its bar, so no button acts on it.
                self._latest_update = None
                if self._update_bar is not None and self._update_bar.visible:
                    self._hide_update_bar()
                self._save_update_prefs()
                self._refresh_update_signs()
            if manual:
                notify(
                    self,
                    _("You're on the latest version ({version}).",
                      version=_updates.version_label(_APP_VERSION)),
                    "success",
                )
            return

        if not manual:
            kind = self._install_kind()
            if (
                _updates.kind_has_a_release_file(kind)
                and _updates.pick_asset(kind, info.assets) is None
            ):
                # The file for this kind of install is not uploaded yet (the
                # macOS files sometimes follow the Windows ones): stay silent
                # until a later check finds it.
                logger.info("Update %s found, but not its file for %s yet", info.latest_tag, kind)
                return

        self._latest_update = info
        changed = _updates.note_latest(self.app_config, info.latest_tag)
        version = _updates.version_label(info.latest_tag)
        if manual:
            if _updates.is_skipped(self.app_config, info.latest_tag):
                if messagebox.askyesno(
                    _("Check for updates"),
                    _("Version {version} is available. You chose to skip it.\n\n"
                      "Show it again?", version=version),
                    parent=self,
                ):
                    _updates.stop_skipping(self.app_config)
                    changed = True
                else:
                    if changed:
                        self._save_update_prefs()
                    return
            if changed:
                self._save_update_prefs()
            self._show_update_bar(info)
        else:
            if changed:
                self._save_update_prefs()
            level = _updates.notice_level(
                self.app_config, _APP_VERSION, _today(),
            )
            bar_visible = self._update_bar is not None and self._update_bar.visible
            # Once per launch; a bar still on screen is refreshed instead, so
            # its text names the version its buttons now act on.
            if level == _updates.NOTICE_BAR and (
                bar_visible or not self._update_bar_shown_this_launch
            ):
                if bar_visible or not self._jobs_active():
                    self._show_update_bar(info)
                else:
                    # Never while a transcription or download runs: the bar
                    # waits for an idle queue (the Help-menu dot shows now).
                    self._book_update_bar_retry()
        self._refresh_update_signs()

    # Update notice: bar, buttons and passive signs ----------------------------
    def _install_kind(self) -> str:
        from core import updates as _updates
        from core.hub import resolve_app_dir
        return _updates.detect_install_kind(resolve_app_dir())

    def _save_update_prefs(self) -> None:
        try:
            save_config(self.app_config)
        except Exception as e:  # noqa: BLE001
            logger.exception("Failed to save the update-notice state")
            self.log(settings_not_saved(e, f"Could not save the update-notice choice: {e}"))

    def _show_update_bar(self, info: Any) -> None:
        """Show (or refresh) the quiet bar above the tabs. Never moves the focus."""
        from app.i18n import current_language
        from core import updates as _updates

        bar = self._update_bar
        if bar is None:
            from app.widgets.update_bar import UpdateBar
            bar = UpdateBar(
                self,
                on_whats_new=self._update_whats_new,
                on_download=self._update_download,
                on_later=self._update_later,
                on_skip=self._update_skip,
            )
            rtl_layout.mirror_tree(bar)
            self._update_bar = bar
        current = _updates.version_label(_APP_VERSION)
        if _updates.is_major_jump(info.latest_tag, _APP_VERSION):
            text = _("Major update {new} · You have {current}",
                     new=_updates.short_version_label(info.latest_tag), current=current)
        else:
            text = _("Version {new} available · You have {current}",
                     new=_updates.version_label(info.latest_tag), current=current)
        bar.show(text, before=self.nb, headline=info.headline if current_language() == "en" else "")
        self._update_bar_shown_this_launch = True

    def _hide_update_bar(self) -> None:
        if self._update_bar is not None:
            self._update_bar.hide()

    def _book_update_bar_retry(self) -> None:
        """Look again for an idle queue later (one timer at a time)."""
        if _inst_attr(self, "_update_bar_retry_id") is not None:
            return
        self._update_bar_retry_id = self.after(_UPDATE_BAR_RETRY_MS, self._retry_update_bar)

    def _retry_update_bar(self) -> None:
        """Show the bar a running job held back, once no job is queued or running.

        Every rule is checked again, because the user may have turned the check
        off, gone offline, skipped or snoozed the version (Help menu) or seen
        the bar through a manual check in the meantime.
        """
        self._update_bar_retry_id = None
        if self._closing or self._update_bar_shown_this_launch:
            return
        info = self._latest_update
        if info is None:
            return
        from core import updates as _updates
        if not _updates.automatic_check_enabled(self.app_config) or offline.is_offline():
            return
        if _updates.notice_level(self.app_config, _APP_VERSION, _today()) != _updates.NOTICE_BAR:
            return
        if self._jobs_active():
            self._book_update_bar_retry()
            return
        self._show_update_bar(info)

    # Gentle star invitation (core.star_invite) -------------------------------
    def _star_save(self) -> None:
        try:
            save_config(self.app_config)
        except Exception as e:  # noqa: BLE001
            logger.exception("Failed to save the star-invitation state")
            self.log(for_details(f"Could not save the star-invitation choice: {e}"))

    def _star_stamp_first_run(self) -> None:
        from core import star_invite
        if star_invite.ensure_first_run(self.app_config, _today()):
            self._star_save()

    def _jobs_active(self) -> bool:
        """True while a transcription or download is queued or running."""
        return any(
            t.status in ("running", "waiting") for t in self.queue
        ) or any(
            d.status in ("running", "transcribing", "burning", "waiting")
            for d in self.download_queue
        )

    def note_job_success(self, *, media_seconds: float = 0.0) -> None:
        """One transcription finished well: count it, maybe show the star bar.

        Called from the task-done handler (main thread) after the queue rows
        are final, so the finished job itself is no longer "running".
        """
        App._star_check(self, media_seconds, count=True)

    def _star_queue_end(self, successful: bool = False) -> None:
        """Settle a pending batch when no transcription success will do it."""
        if not _inst_attr(self, "_star_longest"):
            return
        try:
            if not self._jobs_active():
                if successful:
                    App._star_check(self, 0.0, count=False)
                else:
                    self._star_longest = 0.0
        except Exception:
            self._star_longest = 0.0
            logger.exception("Star batch check failed")

    def _star_check(self, media_seconds: float, *, count: bool) -> None:
        from math import isfinite
        from core import star_invite

        # Consume before checking policy or writing counters. A refusal or
        # exception at idle must never carry this duration into another batch.
        longest = _inst_attr(self, "_star_longest", 0.0)
        self._star_longest = 0.0
        try:
            if distribution.is_store_build() or self._closing:
                return
            today = _today()
            if count:
                star_invite.record_success(self.app_config, today)
            if isfinite(media_seconds):
                longest = max(longest, media_seconds)
            if self._jobs_active():
                if longest >= star_invite.LONG_JOB_SECONDS:
                    self._star_longest = longest
            elif star_invite.should_invite(
                self.app_config, today,
                job_running=False, offline=offline.is_offline(),
                media_seconds=longest,
            ):
                star_invite.mark_shown(self.app_config, today)
                self._show_star_bar()
            self._star_save()
        except Exception:  # noqa: BLE001 - a counter must never break a finished job
            logger.exception("Star invitation check failed")

    def _show_star_bar(self) -> None:
        """Show the quiet bar above the tabs. Never moves the focus."""
        bar = self._star_bar
        if bar is None:
            from app.widgets.update_bar import StarBar
            bar = StarBar(
                self,
                on_open=self._star_open,
                on_not_now=self._hide_star_bar,
                on_never=self._star_never,
            )
            rtl_layout.mirror_tree(bar)
            self._star_bar = bar
        bar.show(translate(_STAR_BAR_TEXT), before=self.nb)

    def _hide_star_bar(self) -> None:
        bar = _inst_attr(self, "_star_bar")
        if bar is not None:
            bar.hide()

    def _star_open_page(self) -> None:
        import webbrowser

        from core import star_invite
        webbrowser.open(star_invite.REPO_URL)

    def _star_open(self) -> None:
        """"Open GitHub page": the repo page, then no more invitations."""
        from core import star_invite
        self._star_open_page()
        star_invite.decline(self.app_config)
        self._star_save()
        self._hide_star_bar()

    def _star_never(self) -> None:
        from core import star_invite
        star_invite.decline(self.app_config)
        self._star_save()
        self._hide_star_bar()

    # One-time first-file guidance after Quick start -------------------------
    def _has_finished_transcript(self) -> bool:
        """Suppress onboarding when history is unavailable or a transcript already exists."""
        history = getattr(self, "history", None)
        if history is None:
            return True
        try:
            return bool(history.has_finished_transcription(before=getattr(self, "_first_file_history_before", None)))
        except Exception:  # noqa: BLE001
            logger.debug("Could not check finished transcription history", exc_info=True)
            return True

    def _check_first_file_history(self) -> None:
        # A redirected profile can put history on a slow drive. The read
        # runs off Tk and only the existing main-thread queue may show the bar.
        has_finished_history = self._has_finished_transcript()
        self.post_to_main(lambda: self._show_first_file_guidance(has_finished_history))

    def _show_first_file_guidance(self, has_finished_history: bool) -> None:
        if self._closing:
            return
        if has_finished_history:
            self._awaiting_first_result = False
            self._first_file_result_task = None
            return
        bar = self._ensure_first_file_bar()
        queue_tab = _inst_attr(self, "t2")
        if App._on_transcribe_tab(self) or (queue_tab is not None and str(self.nb.select()) == str(queue_tab)):
            # Both say the same themselves: the drop area and the result card, the empty Queue and its rows.
            bar.hide()
        elif self._first_file_result_task is None:
            bar.show_pick(_("Choose an audio or video file."), before=self.nb)
        else:
            bar.show_result(_("Your first transcript is ready."), before=self.nb)

    def _on_tab_changed(self, _event: object = None) -> None:
        """The first-file bar is for the other tabs (_show_first_file_guidance)."""
        if _inst_attr(self, "_first_file_bar") is not None and (
                getattr(self, "_awaiting_first_result", False) or self._first_file_result_task is not None):
            self._show_first_file_guidance(False)

    def _ensure_first_file_bar(self) -> FirstFileBar:
        bar = _inst_attr(self, "_first_file_bar")
        if bar is None:
            bar = FirstFileBar(
                self,
                on_pick=self._first_file_pick,
                on_open_result=self._first_file_open_result,
                on_dismiss=self._first_file_dismiss,
            )
            rtl_layout.mirror_tree(bar)
            self._first_file_bar = bar
        return bar

    def _first_file_pick(self) -> None:
        """Open the Transcribe file picker and start the chosen job."""
        if getattr(self, "_closing", False):
            return
        nb = _inst_attr(self, "nb")
        t1 = _inst_attr(self, "t1")
        if nb is not None and t1 is not None:
            nb.select(t1)
        self.browse(start_transcription=True)

    def _first_file_dismiss(self) -> None:
        self._awaiting_first_result = False
        self._first_file_result_task = None
        self._hide_first_file_bar()

    def _end_first_file_result(self) -> None:
        """Take "Your first transcript is ready" away: the person knows where transcripts are."""
        if _inst_attr(self, "_first_file_result_task") is not None:
            self._first_file_result_task = None
            App._hide_first_file_bar(self)

    def _hide_first_file_bar(self) -> None:
        bar = _inst_attr(self, "_first_file_bar")
        if bar is not None:
            bar.hide()

    def offer_first_file_result(self, task: TranscriptionTask) -> None:
        """Offer "Open result" once when a new user's first real transcription finishes."""
        App._end_first_file_result(self)  # a second job is done: "your first transcript" is old news
        if not getattr(self, "_awaiting_first_result", False) or getattr(self, "_closing", False):
            return
        nb = _inst_attr(self, "nb")
        if nb is None or not (
            self._task_json_output(task)
            or any(out and not is_sidecar_json(out) for out in task.output_paths or ())
        ):
            return
        self._first_file_result_task = task
        self._awaiting_first_result = False
        # The eligibility read may still be pending. Keep this result until
        # that read confirms the user has no earlier finished transcript.
        if _inst_attr(self, "_first_file_bar") is not None:
            self._show_first_file_guidance(False)

    def _first_file_open_result(self) -> None:
        """"Open result": open the finished first transcript the way the sample flow does."""
        if getattr(self, "_closing", False):
            return
        task = getattr(self, "_first_file_result_task", None)
        if task is None:
            return

        def open_available(available: bool) -> None:
            if self._first_file_result_task is not task:
                return
            if not available:
                show_error(self, _("Error"), _("Could not check the files or folders."))
                return
            self._first_file_result_task = None
            self._hide_first_file_bar()
            self.open_sample_result(task)

        outputs = tuple(task.output_paths or ())
        transcript = self._task_json_output(task)
        self._run_input_check(
            lambda: any(out and (out == transcript or not is_sidecar_json(out)) and os.path.isfile(out)
                        for out in outputs),
            open_available,
        )

    # yt-dlp update bar (core.yt_dlp_update) ---------------------------------
    def _refresh_yt_dlp_versions(self) -> None:
        if self._closing:
            return

        def _work() -> None:
            try:
                from core import yt_dlp_update
                yt_dlp_update.refresh_state_if_stale()
            except Exception:  # noqa: BLE001
                logger.exception("Could not refresh the yt-dlp versions")

        from core._threads import safe_thread
        safe_thread(_work, name="yt-dlp-versions")

    def _ensure_yt_dlp_bar(self) -> Any:
        bar = self._yt_dlp_bar
        if bar is None:
            from app.widgets.update_bar import DownloaderUpdateBar
            bar = DownloaderUpdateBar(
                self, on_update=self._yt_dlp_update_now, on_dismiss=self._yt_dlp_bar_dismiss,
            )
            rtl_layout.mirror_tree(bar)
            self._yt_dlp_bar = bar
        return bar

    def offer_yt_dlp_update(self, reason: str = "") -> None:
        """Offer to update the video downloader (main thread).

        Called after a download or a format lookup failed in a way an
        outdated yt-dlp fails (core.yt_dlp_update.should_offer_update). Not
        in mode "never", not when this copy of the app cannot update yt-dlp
        (no single-file build to copy or download: a Mac older than 10.15, or
        a source run without a bundled yt-dlp), not again after "Not now" in
        this launch, and not while an update runs. The macOS app installs
        yt-dlp's folder build from the latest release on "Update it".
        """
        if self._closing or self._yt_dlp_bar_dismissed or self._yt_dlp_updating:
            return
        from core import yt_dlp_update
        if yt_dlp_update.update_mode(self.app_config) == yt_dlp_update.MODE_NEVER:
            return
        if not yt_dlp_update.can_self_update():
            # No bar to offer; say once per launch what does help (a failed
            # download's own message carries the same advice, with the app's
            # download page).
            if not _inst_attr(self, "_yt_dlp_outdated_hint_shown") and yt_dlp_update.looks_outdated(reason):
                self._yt_dlp_outdated_hint_shown = True
                self.log(for_details("Note: " + yt_dlp_update.outdated_hint()))
            return
        logger.info("Offering a yt-dlp update after: %s", reason)
        self._yt_dlp_offer_open = True
        self._ensure_yt_dlp_bar().show_offer(
            _("The video downloader may be out of date. An update (about "
              "{size} MB) often fixes failing YouTube downloads.",
              size=yt_dlp_update.download_mb()),
            before=self.nb,
        )

    def hide_yt_dlp_offer(self) -> None:
        """Take the "may be out of date" offer down after a format lookup or a
        download worked (main thread). Only the plain offer: never an update's
        progress or result. Not "Not now", so a later failure can offer again."""
        if not _inst_attr(self, "_yt_dlp_offer_open", False):
            return
        self._yt_dlp_offer_open = False
        if self._yt_dlp_bar is not None and not self._yt_dlp_updating:
            self._yt_dlp_bar.hide()

    def _yt_dlp_bar_dismiss(self) -> None:
        self._yt_dlp_offer_open = False
        self._yt_dlp_bar_dismissed = True
        if self._yt_dlp_bar is not None:
            self._yt_dlp_bar.hide()

    def _yt_dlp_update_now(self) -> None:
        """"Update it": update the user-writable copy off the Tk thread."""
        if self._yt_dlp_updating or self._closing:
            return
        self._yt_dlp_offer_open = False
        if not self.ensure_online("Updating the video downloader"):
            return
        from core import yt_dlp_update
        bar = self._ensure_yt_dlp_bar()
        if yt_dlp_update.downloads_running():
            bar.show_result(
                _("A download is running. Click Update it again when it has finished."),
                before=self.nb, can_retry=True,
            )
            return
        self._yt_dlp_updating = True
        bar.show_progress(_("Updating the video downloader…"), before=self.nb)
        self.log("Updating the video downloader (yt-dlp)…")

        def _work() -> None:
            result = yt_dlp_update.update_cached_copy(
                log=lambda line: logger.info("yt-dlp update: %s", line),
            )
            self.post_to_main(lambda: self._yt_dlp_update_done(result))

        from core._threads import safe_thread
        try:
            safe_thread(_work, name="yt-dlp-update")
        except Exception:  # noqa: BLE001 - a failed start must not wedge the bar
            # "can't start new thread": _yt_dlp_updating would stay True —
            # blocking offer_yt_dlp_update for the whole session — and the
            # bar would sit in its progress mode, whose only close path was
            # this worker's done-callback. Same guard as the server
            # start/stop and installer paths.
            logger.exception("Could not start the yt-dlp update thread")
            self._yt_dlp_updating = False
            bar.show_result(
                "Could not start the video downloader update. No worker thread was available.",
                before=self.nb, can_retry=True,
            )
            self.log(for_details("Could not update the video downloader (no worker thread available)."))

    def _yt_dlp_update_done(self, result: Any) -> None:
        self._yt_dlp_updating = False
        from core import yt_dlp_update
        text = yt_dlp_update.result_text(result)
        self.log(for_details(text))  # the bar above the tabs shows it
        if self._closing or self._yt_dlp_bar is None:
            return
        self._yt_dlp_bar.show_result(
            refusal_text(text) if result.status == "offline" else text, before=self.nb, can_retry=result.status in ("failed", "busy"),
        )

    def _update_whats_new(self) -> None:
        """"What's new": a small non-modal window with the release highlights."""
        info = self._latest_update
        if info is None:
            return
        window = _inst_attr(self, "_whats_new_window")
        if window is not None and window.winfo_exists():
            window.destroy()  # one window, showing the latest release
        from app.widgets.update_bar import show_whats_new
        from core import updates as _updates
        page = _updates.release_page_url(info.latest_tag)
        self._whats_new_window = show_whats_new(
            self,
            version=_updates.version_label(info.latest_tag),
            headline=info.headline,
            highlights=info.highlights,
            on_full_notes=lambda: _open_update_url(self._whats_new_window, page),
        )

    def _update_download(self) -> None:
        """"Download": the file for this kind of install, in the browser.

        A source checkout gets the update command instead (Linux and
        developers); an unknown install, or a release without the matching
        file, gets the release page.
        """
        info = self._latest_update
        if info is None:
            return
        from core import updates as _updates
        version = _updates.version_label(info.latest_tag)
        kind = self._install_kind()
        if kind == _updates.INSTALL_SOURCE:
            from app.widgets.update_bar import show_update_command
            from core.hub import resolve_app_dir
            show_update_command(
                self, version=version, command=_updates.update_command(resolve_app_dir()),
            )
            return
        page = _updates.release_page_url(info.latest_tag)
        name = _updates.pick_asset(kind, info.assets)
        if not name or page == _updates.RELEASES_PAGE_URL:
            if _open_update_url(self, page):
                self._hide_update_bar()
            return
        if not _open_update_url(self, _updates.asset_download_url(info.latest_tag, name)):
            return
        self._hide_update_bar()
        if kind == _updates.INSTALL_APPIMAGE:
            return  # Standalone file. There is no installation step to offer.
        if kind == _updates.INSTALL_WINDOWS_INSTALLER:
            guidance = _("Once downloaded, close the app and run the installer.")
        elif kind == _updates.INSTALL_WINDOWS_PORTABLE:
            guidance = _("Once downloaded, close the app and unzip to a new folder.")
        else:
            guidance = _("Once downloaded, quit the app and drag it from the DMG to Applications.")
        notify(self, guidance, "info")

    def _update_later(self) -> None:
        """"Later": hide the bar for 3, 7, then 14 days, then 30 days each time."""
        info = self._latest_update
        from core import updates as _updates
        until = _updates.snooze(self.app_config, _today())
        self._save_update_prefs()
        self._hide_update_bar()
        self._refresh_update_signs()
        version = _updates.version_label(info.latest_tag) if info is not None else "the new version"
        message = f"Update reminder for version {version} again on {until.isoformat()}"
        if _updates.is_monthly_reminder(self.app_config):
            message += " (about once a month from now on; Skip this version stops it)"
        self.log(message + ".")

    def _update_skip(self) -> None:
        """"Skip this version": silent until a newer version appears."""
        info = self._latest_update
        if info is None:
            return
        from core import updates as _updates
        _updates.skip_version(self.app_config, info.latest_tag)
        self._save_update_prefs()
        self._hide_update_bar()
        self._refresh_update_signs()
        self.log(
            f"Version {_updates.version_label(info.latest_tag)} skipped; you will hear "
            "about the next one."
        )

    def _apply_update_setting(self) -> None:
        """After Advanced closes: "Don't check for updates" also hides the bar."""
        from core import updates as _updates
        if not _updates.automatic_check_enabled(self.app_config):
            self._hide_update_bar()
        self._refresh_update_signs()

    def _refresh_update_signs(self) -> None:
        """The passive signs: a dot in the Help menu, on "Check for updates...".

        Off macOS the "Help" title carries a dot too; on macOS the title stays exactly
        "Help" (macOS adds its search field only to that title).

        Shown while a newer, unskipped version is known (stored, no network)
        and automatic checks are on; cleared otherwise.
        """
        from core import updates as _updates
        menubar = _inst_attr(self, "_menubar")
        help_menu = _inst_attr(self, "_help_menu")
        if menubar is None or help_menu is None:
            return
        try:
            version = _updates.passive_sign_version(self.app_config, _APP_VERSION)
            if version:
                help_label = _help_label_with_dot()
                item_label = _("Check for updates...  ● {version} available", version=version)
            else:
                help_label = translate(_HELP_MENU_LABEL)
                item_label = translate(_CHECK_FOR_UPDATES_LABEL)
            if not mac_native.is_aqua(self):
                # On macOS the Help title must stay exactly "Help": macOS adds
                # its search field only to a menu with that title, so the dot
                # stays on the "Check for updates" item alone.
                menubar.entryconfigure(self._help_cascade_index, label=help_label)
            help_menu.entryconfigure(self._check_updates_index, label=item_label)
        except Exception:  # noqa: BLE001
            logger.debug("Could not refresh the update signs", exc_info=True)

    def _drain_main_calls(self) -> None:
        """Drain the cross-thread queue of main-thread callables.

        Runs on the Tk main thread (scheduled via after()). Any
        background thread that needs to touch widgets pushes a
        zero-arg callable into ``_main_thread_calls`` via
        :meth:`post_to_main`; this method dequeues and runs each on
        the Tk thread. Bounded to 64 calls per tick so a flood from
        a misbehaving thread can't stall the Tk loop.

        The next tick is scheduled BEFORE the callables run: one of them may
        enter a nested Tk loop (a modal dialog, or a Transcribe continued
        after an input check that then waits for the model to load). Scheduled
        afterwards, the queue stayed frozen for the whole nested loop, so the
        loading dialog's own close call, posted here, never ran.
        """
        if self._closing:
            return
        try:
            self.after(50, self._drain_main_calls)
        except Exception:  # noqa: BLE001
            pass
        drained = 0
        while drained < 64:  # bound to keep the Tk loop responsive
            if self._closing:
                # A call began the shutdown: the rest would touch a closing
                # window, as no later tick runs them either.
                break
            try:
                fn = self._main_thread_calls.get_nowait()
            except Empty:
                fn = self.__dict__.pop("_pending_voice_completion", None)
                if fn is None:
                    break
            # Requeue at the tail so older progress cannot overwrite Done.
            pending = self.__dict__.get("_pending_voice_completion")
            if pending is not None:
                try:
                    self._main_thread_calls.put_nowait(pending)
                except Full:
                    pass  # Another producer took this slot. Retry on the next call.
                else:
                    del self.__dict__["_pending_voice_completion"]
            try:
                fn()
            except Exception:  # noqa: BLE001
                logger.exception("Main-thread call raised")
            drained += 1

    def post_to_main(self, fn: Callable[[], None]) -> None:
        """Schedule ``fn`` on the Tk main thread from any thread.

        Safe to call from worker / background threads where
        ``self.after(0, fn)`` would either raise (Python 3.14) or
        silently no-op (older 3.x with off-thread Tk calls). The
        callable is drained by :meth:`_drain_main_calls` on the
        next Tk tick (≤ 50 ms).
        """
        try:
            self._main_thread_calls.put_nowait(fn)
        except Full:
            if not distribution.is_store_build() and isinstance(fn, VoiceCompletion):
                # Only one voice operation runs at a time. The next step
                # cannot post its result until this handoff has run.
                self.__dict__["_pending_voice_completion"] = fn
                return
            logger.warning("Main-thread call queue full; dropping callback")

    def _enqueue_watched_file(self, path: str) -> None:
        """Auto-enqueue a media file dropped into the watched folder.

        Mirrors the bookkeeping of App.add(): builds a
        TranscriptionTask, appends to the queue, refreshes the
        Treeview. Skips when the file is still being written (size
        keeps growing for a few seconds after the first detect on
        Windows).

        Deduplicated by path: Windows fires both ``on_created`` and
        ``on_modified`` for the same file (sometimes several of the
        latter as the writer flushes). Each invocation cancels any
        in-flight stability-check ladder for the same path before
        scheduling a fresh one, so we never enqueue the same file
        twice.
        """
        if self._closing:
            return
        if not os.path.isfile(path):
            return
        first = _file_signature(path)
        if first is None:
            return

        norm = os.path.normcase(os.path.abspath(path))
        pending = self._watched_pending
        taken = vars(self).setdefault("_watched_taken", {})
        if norm in pending:
            # Already stable and waiting for the model to load.
            return
        # Cancel any prior stability-check ladder for this path so
        # we don't double-enqueue under rapid event bursts.
        prior = self._watched_after_ids.pop(norm, None)
        if prior is not None:
            try:
                self.after_cancel(prior)
            except Exception:  # noqa: BLE001
                pass

        possible_download = is_download_intermediate(path)
        downloads = vars(self).setdefault("_watched_downloads", {})
        if possible_download and (norm not in downloads or downloads[norm][1] != first):
            downloads[norm] = (path, first, time.monotonic())

        def _schedule(prev: tuple[int, int, int], same_checks: int, delay: int = _WATCH_CHECK_MS) -> None:
            # Track the id so a later event can cancel us cleanly.
            try:
                aid = self.after(
                    delay, lambda: _check_stable_then_enqueue(prev, same_checks)
                )
                self._watched_after_ids[norm] = aid
            except Exception:  # noqa: BLE001
                pass

        def _check_stable_then_enqueue(prev: tuple[int, int, int], same_checks: int) -> None:
            if pending is not self._watched_pending:
                return
            self._watched_after_ids.pop(norm, None)
            if self._closing:
                return
            now = _file_signature(path)
            if now is None:
                downloads.pop(norm, None)
                return
            verdict, same_checks = _watch_stability_step(prev, now, same_checks)
            if possible_download:
                if now != prev:
                    downloads[norm] = (path, now, time.monotonic())
                remaining = 600 - (time.monotonic() - downloads[norm][2])
                if remaining > 0:
                    _schedule(now, same_checks, min(30000, max(1, int(remaining * 1000))))
                    return
                if _download_busy():
                    _schedule(now, same_checks, 30000)
                    return
            # A file locked for two unchanged minutes is queued: the job says why it failed.
            if verdict == "wait" or (
                    verdict == "ready" and same_checks < _WATCH_EMPTY_CHECKS and _held_by_writer(path)):
                _schedule(now, same_checks)
                return
            base = os.path.basename(path)
            if verdict == "empty":
                downloads.pop(norm, None)
                self.log(for_person(about_file(base, _("Cannot transcribe this file")), problem=True, path=path,
                                    detail=f"Watched: skipped {base} — the file stayed empty."))
                return
            # An empty .ts file was provisionally accepted at creation.
            if not is_media_file(path):
                downloads.pop(norm, None)
                return
            # Don't re-enqueue a file that is already waiting or running;
            # a finished/cancelled/error row does not block a new copy.
            version = (now[0], now[2])
            if taken.get(norm) == version:
                downloads.pop(norm, None)
                return
            if self._active_dup_in_queue(path):
                if norm in taken:
                    _schedule(now, same_checks, 30000 if possible_download else _WATCH_CHECK_MS)
                else:
                    downloads.pop(norm, None)
                return
            # Lazy model load without freezing the UI. The watched-folder
            # tick runs on the Tk main thread, so a synchronous wait for
            # the model would freeze the app; spawn + await the worker via
            # after()-polling instead and enqueue once it's ready.
            pending.add(norm)
            stable = now
            since = downloads[norm][2] if possible_download else 0.0

            def _do_enqueue(*, save_only: bool = False) -> TranscriptionTask | None:
                if pending is not self._watched_pending:
                    return
                downloads.pop(norm, None)
                pending.discard(norm)
                if (self._closing and not save_only) or self._active_dup_in_queue(path):
                    return
                current = _file_signature(path)
                if save_only and (current != stable or (possible_download and _download_busy())):
                    return
                if current is None:
                    self.log(for_person(_("That file is no longer at:\n{path}", path=path), problem=True,
                                        detail=f"Watched: skipped {base} — it was moved or deleted."))
                    return
                if current != stable:
                    # Written to again while the model loaded: wait until it
                    # settles once more.
                    self._enqueue_watched_file(path)
                    return
                if possible_download and _download_busy():
                    downloads[norm] = (path, stable, since)
                    _schedule(stable, same_checks, 30000)
                    return
                if not is_media_file(path):
                    return
                task = TranscriptionTask(path)
                # A watched file uses one language and the whole recording.
                task.language = self._selected_transcribe_language()
                App._apply_translation_option(self, task)
                if save_only:
                    task.source_identity = stable
                    return task
                _queue_approved(self, task)
                taken[norm] = version
                self.refresh()
                self.log(for_details(f"Watched: enqueued {base}"))
                self._warn_english_only(task.language, base)
                App._note_mixed_not_applied(self, base)  # a class call: test stand-ins lack it

            def _on_timeout() -> None:
                if pending is not self._watched_pending:
                    return
                downloads.pop(norm, None)
                pending.discard(norm)
                self.log(_model_did_not_load(self, path, f"Watched: skipped {base} — the model did not load"))

            # One readiness timer per watch session. Independent timers can
            # observe the same ready worker in a different order.
            callbacks = vars(self).setdefault("_watch_load", [])
            callbacks.append((time.monotonic(), _do_enqueue, _on_timeout))
            if len(callbacks) > 1:
                return

            def settle(success: bool) -> None:
                batch = callbacks[:]
                callbacks.clear()
                now = time.monotonic()
                loading = (not success and pending is self._watched_pending and batch
                           and now >= batch[0][0] + HEADLESS_LOAD_CAP_S
                           and self.transcription_service.model_load_pending())
                for arrived, enqueue, timeout in batch:
                    if loading and now < arrived + HEADLESS_LOAD_CAP_S:
                        callbacks.append((arrived, enqueue, timeout))
                    else:
                        (enqueue if success else timeout)()
                if loading and callbacks:
                    self._when_worker_ready(lambda: settle(True), on_timeout=lambda: settle(False),
                                            deadline=callbacks[0][0] + HEADLESS_LOAD_CAP_S)

            try:
                self._when_worker_ready(
                    lambda: settle(True),
                    on_timeout=lambda: settle(False),
                    loading_label=f"will transcribe {base} when ready.",
                )
            except Exception:
                callbacks.clear()
                # The worker could not start: a later event must not find the
                # file still marked as waiting.
                downloads.pop(norm, None)
                pending.discard(norm)
                raise

        siblings: dict[str, tuple[int, int, int]] = {}
        last_activity = time.monotonic()

        def _download_busy() -> bool:
            nonlocal last_activity
            if any(task.status == "running" and _path_key(task.folder) == _path_key(os.path.dirname(path))
                   for task in vars(self).get("download_queue", ())) or has_download_sibling(path, siblings):
                last_activity = time.monotonic()
                return True
            return bool(siblings) and time.monotonic() - last_activity < 900

        _schedule(first, 0, 30000 if possible_download else _WATCH_CHECK_MS)

    def _maybe_offer_crash_resume(self) -> None:
        """Offer to resume interrupted jobs and failures with saved checkpoints."""
        def staged(row: dict[str, Any]) -> bool:
            if distribution.is_store_build():
                return False
            from core.server.jobs import is_staged_history_row
            return is_staged_history_row(row)

        def bounds(row: dict[str, Any]) -> tuple[float, float]:
            options = row.get("run_options")
            if not isinstance(options, dict):
                return (0.0, 0.0)
            return _clip_bounds(options.get("clip_start"), options.get("clip_end"))

        def separate_channels(row: dict[str, Any]) -> bool:
            options = row.get("run_options")
            return isinstance(options, dict) and options.get("separate_channels") is True

        def independent_progress(row: dict[str, Any]) -> bool:
            return any(bounds(row)) or separate_channels(row)

        def kind(row: dict[str, Any]) -> str:
            return "translate" if row.get("task") == "translate" else "transcribe"

        def recovery_key(row: dict[str, Any]) -> _RecoveryKey:
            from core.media_audio import audio_ordinal

            options = row.get("run_options")
            track = audio_ordinal(options.get("audio_track")) if isinstance(options, dict) else None
            return os.path.normcase(os.path.abspath(row["file_path"])), bounds(row), (track, separate_channels(row)), ""

        def waiting_order(row: dict[str, Any]) -> int:
            options = row.get("run_options")
            if not isinstance(options, dict) or options.get("queued_only") is not True:
                return 0
            rank = options.get("waiting_order")
            return rank if type(rank) is int and rank > 0 else row["id"]

        def warn_missing_selection(row: dict[str, Any], *, accepted: bool = False) -> None:
            waiting = waiting_order(row)
            if not waiting and not accepted:
                return
            dispatch = row["run_options"].get("checkpoint_dispatch") if waiting else None
            # After a yes, a job that does not start is always named.
            if not waiting or isinstance(dispatch, dict) and (dispatch.get("selected") or dispatch.get("offer")):
                path = row["file_path"]
                self.log(for_person(
                    about_file(path, _("Could not resume the saved part. Add the file again.")),
                    problem=True, path=path,
                ))

        if _inst_attr(self, "_accepted_crash_resume", False):
            return
        history = getattr(self, "history", None)
        if history is None or getattr(self, "_history_owner", True) is False:
            return

        from core import _checkpoint

        unique: list[dict[str, Any]] = []
        interrupted_ids: dict[int, list[int]] = {}
        offered_tokens: dict[int, str | None] = {}
        warnings: list[dict[str, Any]] = []

        def still_solo() -> bool:
            # Another window may start before, during or after the prompt.
            return _inst_attr(self, "_history_owner") is not True or history.claim_instance_lock()

        def discover() -> bool:
            try:
                from core import output_receipt

                rows = history.list_interrupted_transcriptions() or []
                settled = set()
                for row in rows:
                    if row.get("status") == "interrupted" and row.get("file_path") and not staged(row):
                        if paths := output_receipt.retained(row):
                            settled.add(row["id"])
                            try:
                                history.mark_transcription_finished_after_exit(row["id"], paths, 0.0, 0)
                                output_receipt.discard(output_receipt.receipt_of(row))
                            except Exception:
                                logger.warning("Could not settle verified export", exc_info=True)
                if settled:  # Recompute which earlier attempts now have a matching finished run.
                    rows = [r for r in history.list_interrupted_transcriptions() if r["id"] not in settled]
            except Exception:  # noqa: BLE001
                logger.warning("Could not read interrupted transcriptions", exc_info=True)
                rows = []
            try:
                failed = [
                    r for r in history.list_resumable_transcription_failures()
                    if not staged(r) and not independent_progress(r) and _failed_checkpoint(r) is not None
                ]
            except Exception:
                failed = []
                logger.debug("Could not look up failed jobs with checkpoints", exc_info=True)
            interrupted = [
                r for r in rows
                if r.get("status") == "interrupted"
                and r.get("file_path")
                and not staged(r)
                and os.path.isfile(r["file_path"])
            ]
            try:
                eligible = []
                for r in interrupted:
                    try:
                        receipt = "" if independent_progress(r) else _interrupted_checkpoint(r)
                    except OSError:
                        logger.warning("Cannot verify the interrupted run yet", exc_info=True)
                        warnings.append(r)
                        continue
                    if r.get("has_matching_finished_run") and not (
                        receipt or (receipt is None and _checkpoint.has_checkpoint(r["file_path"]))
                    ):
                        continue
                    # A verified saved run wins over a later dispatch that never
                    # wrote. Leave the different, unserved attempt in History.
                    r["_verified_selection"] = receipt
                    eligible.append(r)
                interrupted = sorted(eligible, key=lambda row: not row["_verified_selection"])
            except Exception:
                logger.debug("Could not check for remaining interrupted work", exc_info=True)
            # The failed row identifies the saved generation. An older interrupted
            # row for that file must not claim or quarantine the same checkpoint.
            candidates = [r for r in failed if os.path.isfile(r["file_path"])] + sorted(interrupted, key=independent_progress)
            by_source: dict[_RecoveryKey, dict[str, Any]] = {}
            for r in candidates:
                key = recovery_key(r)
                # Whole-file progress takes priority. Leave distinct settings and
                # unoffered ranges pending, including when the offer is declined.
                whole = by_source.get((key[0], (0.0, 0.0), key[2], ""))
                if any(key[1]) and whole and not (waiting_order(r) or waiting_order(whole)):
                    continue
                # A translation that waited beside the transcription (or the reverse) is its own job.
                other = by_source.get(key)
                if other and kind(other) != kind(r) and (waiting_order(r) or waiting_order(other)):
                    key = key[0], key[1], key[2], kind(r)
                choice = by_source.setdefault(key, r)
                if r["status"] == "interrupted" and choice["status"] == "interrupted" and all(
                    r.get(key) == choice.get(key) for key in ("task", "language", "model", "run_options")
                ):
                    interrupted_ids.setdefault(choice["id"], []).append(r["id"])
            unique.extend(sorted(by_source.values(), key=waiting_order))
            # An intervening run may replace the checkpoint while the prompt is
            # open, even when this is again the only window by the time it closes.
            offered_tokens.update({
                r["id"]: _checkpoint.checkpoint_offer_token(r["file_path"])
                for r in unique if r["status"] == "interrupted" and not independent_progress(r)
            })
            return still_solo()

        def offer(solo: bool) -> None:
            for row in warnings:
                warn_missing_selection(row)
            warnings.clear()
            if not solo or _inst_attr(self, "_accepted_crash_resume", False):
                return
            downloads = []
            try:
                eligible = _inst_attr(self, "_launch_download_ids")
                if isinstance(history, HistoryDB) and (eligible is None or eligible):
                    live = {t.history_id for t in self.download_queue}
                    downloads = [row for row in self.download_service.recovery_candidates()
                                 if row["id"] not in live and (eligible is None or row["id"] in eligible)]
            except Exception:
                logger.warning("Could not read interrupted downloads")
            if not unique and not downloads:
                return
            prompt = _resume_prompt_text(unique) if unique else ""
            if downloads:
                prompt = (prompt + "\n\n" if prompt else "") + ngettext(
                    "Restore {n} unfinished download?", "Restore {n} unfinished downloads?", len(downloads),
                ) + "\n" + _("Waiting downloads will start. Paused downloads will stay paused.")
                accepted = messagebox.askyesno(_("Resume unfinished work?"), prompt, parent=self)
            else:
                accepted = messagebox.askyesno(_("Resume interrupted transcriptions?"), prompt, parent=self)
            _restore_check(self, still_solo, lambda alone: answer(alone, downloads, accepted))

        def current_loader() -> tuple[tuple[str, str], str]:
            return _model_selection(self), task_settings.model_selection(_inst_attr(self, "app_config", {}) or {})

        approved_loader = None

        def answer(solo: bool, downloads: list[dict[str, Any]], accepted: bool) -> None:
            nonlocal approved_loader
            if not solo:
                return
            if downloads:
                try:
                    self.download_service.restore_queue(downloads, accepted)
                except Exception:
                    logger.warning("Could not restore downloads")
                if not unique:
                    return
            if not accepted:
                # The startup dialog runs a nested event loop. A newer Resume
                # may already be waiting for a worker when this offer is declined.
                claimed = {
                    (_checkpoint.source_key(t.file_path), t.resume_from_checkpoint or t.resume_offer_token)
                    for t in _inst_attr(self, "queue", [])
                    if t.status not in ("finished", "cancelled", "error") and getattr(t, "resume", False)
                }
                _restore_check(self, lambda: dismiss(claimed), show_copies)
                return
            # Keep this loader across both worker startup and late-arrival checks.
            approved_loader = current_loader()
            # Leave History eligible until worker dispatch.
            self._accepted_crash_resume = True
            self._when_worker_ready(
                prepare, on_timeout=_timeout,
                loading_label=f"resuming {len(unique)} interrupted transcription(s) when ready.",
            )

        def forget_receipt(row: dict[str, Any]) -> None:
            """The offer is answered, so a receipt that no longer matches its files has no use."""
            from core import output_receipt

            output_receipt.discard(output_receipt.receipt_of(row))

        def dismiss(claimed: set[tuple[str, str]]) -> list[str]:
            copies: list[str] = []
            # User declined — clear the interrupted flag on the rows we
            # offered so this prompt doesn't reappear on every launch.
            try:
                history.dismiss_interrupted_transcriptions(
                    [row_id for ids in interrupted_ids.values() for row_id in ids]
                )
            except Exception:  # noqa: BLE001
                logger.debug("Failed to dismiss interrupted rows", exc_info=True)
            if any(r["status"] == "error" for r in unique):
                try:
                    offered = {r["id"] for r in unique if r["status"] == "error"}
                    history.dismiss_failed_resume_offers(offered)
                except Exception:
                    logger.debug("Failed to dismiss resume offers for failed jobs", exc_info=True)
            # Declining means "don't resume", not "throw the text away": set
            # each partial checkpoint aside in the data folder (with a readable
            # .txt copy) instead of deleting it. The kept files are not swept
            # by the age-based startup sweep; the user removes them by hand.
            for r in unique:
                forget_receipt(r)
                if r["status"] == "error" or independent_progress(r):
                    continue
                try:
                    if not _checkpoint.has_checkpoint(r["file_path"]):
                        continue
                    offered_token = offered_tokens.get(r["id"])
                    if not offered_token or (_checkpoint.source_key(r["file_path"]), offered_token) in claimed:
                        continue
                    receipt = _interrupted_checkpoint(r)
                    if receipt is not None and receipt != offered_token:
                        continue
                    kept = _checkpoint.quarantine_checkpoint(
                        r["file_path"], "resume declined by the user", expected_offer=offered_token,
                    )
                    if kept is not None:
                        copies.append(str(kept))
                except Exception:  # noqa: BLE001
                    # Includes a checkpoint held by another process (a copy was
                    # kept); never delete in that case.
                    logger.warning("Could not set the declined checkpoint aside", exc_info=True)
            return copies

        def show_copies(copies: list[str]) -> None:
            for kept in copies:
                self.log(for_person(_("Recovery copy: {path}", path=kept),
                                    detail=f"Resume declined: partial transcript kept at {kept}"))

        def finished_jobs() -> set[int]:
            return {id(t) for t in self.queue if t.status == "finished"}

        def prepare() -> None:
            # Only the UI reads the live queues. The worker verifies immutable paths.
            finished = finished_jobs()
            paths = {t.file_path for t in self.queue if t.status not in ("finished", "cancelled", "error")}
            downloads = {row.history_id: row.saved_path for row in _inst_attr(self, "download_queue", []) or []
                         if getattr(row, "saved_path", None)}
            _restore_check(self, lambda: verify(paths, downloads), lambda result: publish(result, finished))

        def verify(paths: set[str], downloads: dict[int, str]) -> _CheckedResume | None:
            paths.update(r["file_path"] for r in unique)
            sources = {path: (_resume_source_name(path), _resume_source_id(path)) for path in paths}
            checked: list[tuple[TranscriptionTask, str]] = []
            # A second start can complete the waiting job during the question.
            covered = set()
            if any(waiting_order(r) for r in unique):
                try:
                    covered = {r["id"] for r in history.list_interrupted_transcriptions()
                               if r.get("has_matching_finished_run")}
                except Exception:
                    logger.warning("Could not recheck completed jobs", exc_info=True)
            for r in unique:
                forget_receipt(r)
                if waiting_order(r) and r["id"] in covered and r.get("_verified_selection") == "":
                    continue
                # A failed job was offered specifically because it had
                # saved work. The checkpoint may have gone while we waited
                # for model readiness.
                task = TranscriptionTask(r["file_path"])
                apply_run_options(task, r.get("run_options"))
                try:
                    if r["status"] == "error":
                        failed_selection = _failed_checkpoint(r)
                        if failed_selection is None:
                            warnings.append(r)
                            continue
                        selected, task.resume_offer_token = failed_selection
                        has_checkpoint = True
                    else:
                        offered_token = offered_tokens.get(r["id"], "")
                        if not independent_progress(r) and (
                            offered_token is None or _checkpoint.checkpoint_offer_token(r["file_path"]) != offered_token
                        ) and not _same_run_saved_again(r):
                            warnings.append(r)
                            continue
                        # Also restores settings for separate runs, even
                        # when a clip must start without a checkpoint.
                        receipt = _interrupted_checkpoint(r, task)
                        if independent_progress(r):
                            receipt = ""
                        selected = receipt or ""
                        has_checkpoint = (_checkpoint.has_checkpoint(r["file_path"])
                                          if receipt is None else bool(receipt))
                        if receipt is None and has_checkpoint and offered_token:
                            task.resume_offer_token = offered_token
                except Exception:
                    logger.warning("Could not verify saved progress for restart", exc_info=True)
                    warnings.append(r)
                    continue
                lang = r.get("language") or ""
                if lang and hasattr(task, "language"):
                    task.language = lang  # type: ignore[attr-defined]
                # Keep the Whisper task of the interrupted run (history row).
                if r.get("task") == "translate":
                    task.whisper_task = "translate"
                task.resume_from_checkpoint = selected
                if r["status"] == "error":
                    task.pending_failed_resume_id = r["id"]
                    task.language = r["run_options"].get("resume_language") or None
                    settings = r["run_options"].get("resume_settings")
                    if isinstance(settings, dict):
                        task.task_settings = task_settings.history_snapshot(settings) or None
                ids = interrupted_ids.get(r["id"], [])
                if has_checkpoint:
                    task.resume = True
                else:
                    _restore_pending_retry(task, r.get("run_options"))
                # Keep even a fresh clip's range until dispatch commits the
                # replacement. A waiting row is promoted in place instead.
                if waiting_order(r):
                    task.waiting_history_id = task.history_id = r["id"]
                else:
                    task.resume_interrupted_ids = tuple(ids)
                task.folder_source_key = sources[task.file_path][1] or os.path.normcase(os.path.abspath(task.file_path))
                path = downloads.get(task.download_id, "")
                checked.append((task, path if path and _same_file(path, task.file_path) else ""))
            return (sources, checked) if still_solo() else None

        def publish(result: _CheckedResume | None, finished: set[int]) -> None:
            if result is None:
                self._accepted_crash_resume = False
                return
            if approved_loader != current_loader():
                self._accepted_crash_resume = False
                self.log(for_person(_("Cancelled."), problem=True,
                                    detail="Model changed while restoring interrupted transcriptions."))
                return
            sources, checked = result
            active = [t for t in self.queue if t.status not in ("finished", "cancelled", "error")]
            if finished_jobs() - finished or any(t.file_path not in sources for t in active):
                # Another batch arrived or completed during verification.
                warnings.clear()
                prepare()
                return
            for row in warnings:
                warn_missing_selection(row, accepted=True)
            active_ids: set[tuple[tuple[int, int], tuple[tuple[float, float], Any, str]]] = set()
            active_names: set[tuple[str, tuple[tuple[float, float], Any, str]]] = set()
            unknown_names: set[tuple[str, tuple[tuple[float, float], Any, str]]] = set()

            def remember(name: str, identity: tuple[int, int] | None,
                         span: tuple[tuple[float, float], Any, str]) -> None:
                active_names.add((name, span))
                if identity is None:
                    unknown_names.add((name, span))
                else:
                    active_ids.add((identity, span))

            for existing in active:
                name, identity = sources[existing.file_path]
                remember(name, identity, job_choices(existing))

            enqueued = resumed = 0
            for task, download in checked:
                name, identity = sources[task.file_path]
                span = job_choices(task)
                if ((name, span) in active_names if identity is None else
                        (identity, span) in active_ids or (name, span) in unknown_names):
                    continue
                if task.resume:
                    resumed += 1
                else:
                    if task.languages and _model_selection(self)[0] != "faster_whisper":
                        self.log(for_person(
                            about_file(task.file_path, _("Mixed-language audio works with the faster-whisper engine only.")),
                            problem=True))
                        continue
                    # An interruption is not permission to upload the full
                    # recording. Require an explicit new job for that.
                    if _inst_attr(self, "app_config", {}).get("transcribe_backend") in (
                        "google_cloud_stt", "cloud_stt", "scribe",
                    ):
                        self.log(for_person(
                            about_file(task.file_path, _("Not started: this engine uploads the audio.")), problem=True,
                            path=task.file_path,
                            detail="An interrupted job needs an explicit restart to use a cloud engine."))
                        continue
                _queue_approved(self, task, checked_download=download, sample=False, persist=False)
                remember(name, identity, span)
                enqueued += 1
            _sample_sources(self.queue)
            if enqueued and _inst_attr(self, "queue_estimate_var") is not None:
                from app.domain.queue_estimate import restore_lengths
                restored = self.queue[-enqueued:]
                self._run_input_check(lambda: restore_lengths(restored), lambda result: None)
            self.refresh()
            line = f"Re-enqueued {enqueued} interrupted transcription(s)"
            self.log(for_details(line + (f" ({resumed} will resume from checkpoint)" if resumed else "")))

        def _timeout() -> None:
            self._accepted_crash_resume = False
            self.log(_model_did_not_load(
                self, "", f"Crash-resume skipped: the model did not load ({len(unique)} task(s) not re-enqueued)"))

        _restore_check(self, discover, offer)

    _CLIPBOARD_VK = {86: "paste", 67: "copy", 88: "cut", 65: "selectall"}

    @staticmethod
    def _clipboard_action(keysym: str, keycode: int) -> str | None:
        """Map a Ctrl+key press to a clipboard action, layout-independently.

        Returns None when Tk's own Latin-keysym binding already handles
        the key (English layout) — so we don't act twice — or when it
        isn't a clipboard key. Otherwise it dispatches by the physical
        key's keycode, which is identical whatever the active keyboard
        layout. This fixes paste / copy / cut / select-all under a
        non-Latin layout (Persian, Arabic, Russian, …), where Tk's
        built-in ``<Control-v>`` keysym binding never fires because the
        layout doesn't produce the Latin 'v' keysym.
        """
        if (keysym or "").lower() in ("a", "c", "v", "x"):
            return None
        return App._CLIPBOARD_VK.get(keycode)

    def _install_clipboard_keys(self) -> None:
        if sys.platform != "win32":
            # This fallback uses Windows virtual-key codes. On X11 the same
            # numbers identify unrelated keys; other platforms keep Tk's bindings.
            return
        virt = {"paste": "<<Paste>>", "copy": "<<Copy>>", "cut": "<<Cut>>"}

        def _on_ctrl_key(event: tk.Event) -> str | None:
            # Leave Ctrl+Alt chords that produce no text to Tk's bindings.
            # Windows ALT_MASK is 1 << 17; Mod1 (0x0008) is NumLock.
            state = getattr(event, "state", 0)
            if isinstance(state, int) and state & 0x20000:
                return None
            action = self._clipboard_action(
                event.keysym or "", getattr(event, "keycode", -1)
            )
            if action is None:
                return None
            w = event.widget
            if isinstance(w, str):
                # Tkinter passes a path string for widgets it did not create,
                # such as the open list of a combobox or a cloned menu.
                return None
            if action == "selectall":
                try:
                    w.select_range(0, "end")  # type: ignore[attr-defined]
                    w.icursor("end")  # type: ignore[attr-defined]
                    return "break"
                except (tk.TclError, AttributeError):
                    pass
                try:
                    select_all(w)  # type: ignore[arg-type]
                    return "break"
                except (tk.TclError, AttributeError):
                    pass
                return None
            try:
                w.event_generate(virt[action])
                return "break"
            except tk.TclError:
                return None

        self.bind_all("<Control-KeyPress>", _on_ctrl_key, add="+")

    def _install_text_context_menu(self) -> None:
        """Right-click Copy / Cut / Paste / Select all on every text field.

        A mouse-driven, keyboard-layout-independent way to use the
        clipboard. The keyboard shortcuts also work (see
        _install_clipboard_keys), but a right-click menu is what a
        non-technical user reaches for and it never depends on the active
        layout — e.g. selecting + copying the download-folder path. Bound
        on the Entry / Text widget classes so it covers every field; the
        Treeview queue menus use a different class and are unaffected.
        """
        def _popup(event: tk.Event) -> str:
            w = event.widget

            def _select_all() -> None:
                try:
                    w.select_range(0, "end")  # type: ignore[attr-defined]
                    w.icursor("end")  # type: ignore[attr-defined]
                except (tk.TclError, AttributeError):
                    try:
                        select_all(w)  # type: ignore[arg-type]
                    except (tk.TclError, AttributeError):
                        pass

            menu = _context_menu(w)
            menu.add_command(label=_("Cut"), command=lambda: w.event_generate("<<Cut>>"))
            menu.add_command(label=_("Copy"), command=lambda: w.event_generate("<<Copy>>"))
            menu.add_command(label=_("Paste"), command=lambda: w.event_generate("<<Paste>>"))
            menu.add_separator()
            menu.add_command(label=_("Select all"), command=_select_all)
            try:
                w.focus_set()
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
            return "break"

        for cls in ("TEntry", "Entry", "Text"):
            self.bind_class(cls, "<Button-3>", _popup, add="+")
            if sys.platform == "darwin":
                # macOS Tk reports right-click as Button-2, not Button-3.
                self.bind_class(cls, "<Button-2>", _popup, add="+")
                self.bind_class(cls, "<Control-Button-1>", _popup, add="+")

    def _install_icon(self) -> None:
        """Set the window-title-bar + taskbar icon from ``assets/whisper.ico``.

        Cosmetic — silently no-ops when the file is missing so a
        damaged install never blocks launch.
        """
        if getattr(sys, "frozen", False):
            assets = os.path.join(
                os.path.dirname(os.path.abspath(sys.executable)), "assets")
        else:
            assets = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "assets")
        if sys.platform == "darwin":
            # iconbitmap(default=...) is not supported on macOS/Tk and
            # throws "wrong # args: should be 'wm iconbitmap window ?bitmap?'"
            return
        if sys.platform != "win32":
            # X11 Tk reads a bitmap, not an .ico (``wm iconbitmap`` with the
            # .ico fails there); a PNG goes through iconphoto instead.
            png = os.path.join(assets, "whisper.png")
            if not os.path.isfile(png):
                return
            try:
                self._icon_photo = tk.PhotoImage(file=png)  # keep a reference
                self.iconphoto(True, self._icon_photo)
            except tk.TclError as exc:
                logger.warning("Could not set window icon (%s): %s", png, exc)
            return
        ico = os.path.join(assets, "whisper.ico")
        if not os.path.isfile(ico):
            return
        try:
            self.iconbitmap(default=ico)
        except tk.TclError as exc:
            logger.warning("Could not set window icon (%s): %s", ico, exc)

    def _apply_hidpi_scaling(self) -> None:
        """Bump Tk's pt→px scaling on high-DPI displays.

        Tk default is 72 dpi (1.0). Most modern Windows machines
        report 96 dpi (1.33). Computing from ``self.winfo_fpixels``
        gives the right factor on 125 % / 150 % Windows scaling, so
        the app's fonts and widget paddings keep their physical
        size rather than shrinking to the size of a 1 cm icon.
        """
        try:
            dpi = float(self.winfo_fpixels("1i"))
            if dpi <= 0:
                return
            scale = max(1.0, dpi / 72.0)
            self.tk.call("tk", "scaling", scale)
            logger.info("Tk scaling set to %.2f (%.0f dpi)", scale, dpi)
        except Exception as e:  # noqa: BLE001
            logger.info("Could not apply HiDPI scaling: %s", e)

    def _install_drag_drop(self) -> None:
        """Wire tkinterdnd2 if available, no-op otherwise.

        ``TkinterDnD._require(self)`` loads the Tcl ``tkdnd`` package
        into the interpreter but DOES NOT add the
        ``drop_target_register`` / ``dnd_bind`` methods to a plain
        ``tk.Tk`` instance — those live on ``TkinterDnD.DnDWrapper``.
        Mix the wrapper into our App's class so the methods become
        bound. Without this graft, drag-and-drop silently never
        registered in v0.7.1.
        """
        try:
            from tkinterdnd2 import DND_FILES, TkinterDnD  # type: ignore[import-not-found]
        except ImportError:
            logger.info("tkinterdnd2 not present; drag-and-drop disabled")
            return
        try:
            TkinterDnD._require(self)
            # Graft DnDWrapper's methods onto our class so this
            # instance gains drop_target_register / dnd_bind.
            wrapper = getattr(TkinterDnD, "DnDWrapper", None)
            if wrapper is not None and wrapper not in self.__class__.__mro__:
                self.__class__ = type(
                    self.__class__.__name__,
                    (self.__class__, wrapper),
                    {},
                )
            if not hasattr(self, "drop_target_register"):
                logger.warning(
                    "tkinterdnd2 imported but drop_target_register "
                    "is still missing; drag-and-drop disabled"
                )
                return
            self.drop_target_register(DND_FILES)  # type: ignore[attr-defined]
            self.dnd_bind("<<Drop>>", self._on_drop)  # type: ignore[attr-defined]
            logger.info("Drag-and-drop enabled (tkinterdnd2)")
            self._dnd_ready = True
            sync_transcribe_empty_state(self)  # the headline may now promise a drop
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not initialise drag-and-drop: %s", e)

    def _on_drop(self, event: tk.Event) -> None:
        """Handle a drag-and-drop onto the window.

        tkinterdnd2 packs all dropped paths into a single string with
        space-or-brace separation. We split it with ``_split_dnd_paths``
        rather than ``self.tk.splitlist`` because Tcl's list parser
        collapses a UNC path's leading double-backslash down to a single
        one, which then fails the ``os.path.isfile`` gate and silently
        drops network-share files. ``self.tk.splitlist`` is kept as a
        fallback for any unexpected token shape, so behaviour is
        otherwise unchanged.
        Behaviour:
          - one file dropped → populate the Transcribe tab's file
            field
          - multiple files   → enqueue each as a Transcription task
            without further prompts
          - folder dropped   → scan it and offer subfolders and skipped files
          - URL dropped      → if it's a known download URL, paste
            into the Download tab's URL field
          - anything else    → reported in the log; a drop is never a
            silent no-op
        """
        raw = getattr(event, "data", "") or ""
        items = _split_dnd_paths(raw)
        if not items and raw.strip():
            # Helper found nothing in a non-empty payload — fall back to
            # Tcl's own splitter so we don't regress on an odd token shape.
            try:
                items = list(self.tk.splitlist(raw))
            except Exception:  # noqa: BLE001
                items = [raw]
        if _lan_destination(self):
            self.open_paths(items, empty_payload=not raw.strip(), manual=True)
        else:
            self.open_paths(items, empty_payload=not raw.strip())

    def show_again(self, paths: list[str]) -> None:
        """The app was started a second time: come to the front, also out of the tray."""
        if self.state() in ("withdrawn", "iconic"):
            self.deiconify()
        self.lift()
        self.focus_force()
        if sys.platform.startswith("linux"):
            from app.widgets import tray_linux
            self.update_idletasks()
            tray_linux.activate_window(self.winfo_id())
        if paths:
            self.open_paths(paths)

    def open_paths(
        self, items: list[str], *, empty_payload: bool = False, require_media: bool = False, manual: bool = False,
    ) -> None:
        """Handle dropped items, or files passed on the command line.

        ``require_media``: files that are not audio or video (``core.watcher.is_transcribable``)
        are reported like any unusable item instead of being picked. Off for drops and the
        command line (Transcribe and the multi-file queue check them later); macOS turns it on
        for files Finder hands over ("Open With" lists the app for any file type).

        One file is picked in the Transcribe tab, several files (or a
        folder's media files) are queued, a URL goes to the Download tab,
        and anything unusable is reported in the log.
        """
        if not _inst_attr(self, "_start_ran", True) or _inst_attr(self, "_quick_start_open"):
            # Capture the selected model and language only after Quick start settles.
            if not self._closing:
                self.after(mac_native.DRAIN_POLL_MS, lambda: self.open_paths(
                    items, empty_payload=empty_payload, require_media=require_media, manual=manual))
            return
        choices = batch_choices(self, manual=manual)
        # A batch queues independently and cannot supersede a pending single pick.
        local_count = sum(1 for item in map(str.strip, items)
                          if item and not item.startswith(("http://", "https://")))
        batch = local_count > 1
        pick = _inst_attr(self, "_pending_pick")
        if local_count == 1:
            pick = self._pending_pick = object()
        field = _inst_attr(self, "fv")
        initial = field.get() if field is not None else None

        def current() -> bool:
            return _inst_attr(self, "_pending_pick") is pick and (field is None or field.get() == initial)

        if require_media:
            def deliver(result: _OpenedPaths) -> None:
                if self._closing:
                    return
                if not mac_native.ready_for_documents(self):
                    self.after(mac_native.DRAIN_POLL_MS, lambda: deliver(result))
                    return
                App._accept_paths(self, result, empty_payload, choices, current, batch=batch)

            self._run_input_check(lambda: App._collect_paths(items, True, expand=False), deliver)
            return
        if _inst_attr(self, "app_config") is not None and callable(getattr(self, "_run_input_check", None)):
            backend = _model_selection(self)[0]

            def checked(result: _OpenedPaths) -> None:
                if backend != _model_selection(self)[0]:
                    self.log(for_person(_("Could not check the files or folders."), problem=True))
                    return
                App._accept_paths(self, result, empty_payload, choices, current, batch=batch)

            self._run_input_check(lambda: App._collect_paths(items, False, expand=False), checked)
            return
        # Without a loaded profile there is no output policy for a recursive scan.
        App._accept_paths(self, App._collect_paths(items, False), empty_payload)

    @staticmethod
    def _collect_paths(items: list[str], require_media: bool, *, expand: bool = True) -> _OpenedPaths:
        from core.watcher import is_transcribable

        paths: list[str] = []
        urls: list[str] = []
        folders: list[str] = []
        unsupported: list[str] = []
        messages: list[str] = []
        unreadable: list[str] = []
        too_long: list[str] = []
        for item in items:
            s = item.strip()
            if not s:
                continue
            if s.startswith(("http://", "https://")):
                urls.append(s)
                continue
            local = _file_uri_to_path(s) if s.startswith("file://") else s
            if local and os.path.isfile(local):
                if require_media and _cloud_placeholder(local):
                    messages.append(for_person(about_file(local, _cloud_advice()), problem=True, path=local))
                elif require_media and not is_transcribable(local):
                    unsupported.append(s)
                else:
                    paths.append(local)
            elif local and os.path.isdir(local):
                folders.append(local)
            elif local and _path_too_long(local):
                too_long.append(local)
            elif require_media and local and os.path.isabs(local):
                unreadable.append(local)
            else:
                # An unsupported scheme (ftp:, magnet:, smb:, …), a path
                # that no longer exists, or plain text. Don't pretend it
                # worked — note it so the drop isn't a silent no-op.
                unsupported.append(s)

        if not expand:
            return _OpenedPaths(paths, urls, folders, unsupported, unreadable, too_long, messages)
        for folder in folders:
            left_out = len(too_long)
            found = _media_files_in_folder(folder, unreadable, too_long)
            if folder in unreadable or (not found and len(too_long) > left_out):
                continue
            display = os.path.basename(folder.rstrip("\\/")) or folder
            if found:
                paths.extend(found)
                messages.append(
                    f"Dropped folder {display}: queueing its "
                    f"{len(found)} media file(s)."
                )
            else:
                messages.append(for_person(
                    about_file(folder.rstrip("\\/"), _("None of the chosen files is audio or video.")),
                    detail=f"Dropped folder {display} has no media files at its "
                           f"top level; nothing to queue."))

        return _OpenedPaths(paths, urls, [], unsupported, unreadable, too_long, messages)

    def _accept_paths(self, result: _OpenedPaths, empty_payload: bool, choices: BatchChoices | None = None,
                      current: Callable[[], bool] = lambda: True, *, batch: bool = False) -> None:
        paths, urls, folders, unsupported, unreadable, too_long, messages = result
        for message in messages:
            self.log(message)
        _report_unreadable(self, unreadable)
        if unreadable and self._closing:
            return
        if urls and distribution.is_store_build():
            self.log(for_person(_("Choose an audio or video file."),
                                detail="Only local audio and video files can be added."))
        elif urls and hasattr(self, "download_url_var"):
            self.download_url_var.set(urls[0])
            self.nb.select(self.t3)
            self.log(for_details(f"Pasted URL into Download tab: {urls[0]}"))
            if len(urls) > 1:
                # The Download tab takes one URL at a time; the rest of a
                # multi-URL drop would otherwise vanish without a trace.
                self.log(for_person(
                    _("Only the first link was used."), problem=True,
                    detail=f"Only the first of {len(urls)} dropped URLs was used; "
                           f"drop the others one at a time."))
        if folders:
            from app.dialogs.add_folder import add_folder
            # Only a single pick can overwrite the field. Independent batches
            # must still get their own review and queue entries.
            if len(folders) == 1 and not paths:
                add_folder(self, folders, dropped=True, choices=choices, current=current)
            elif choices:
                add_folder(self, folders, dropped=True, files=paths, choices=choices)
            else:
                add_folder(self, folders, dropped=True, files=paths)
        elif paths:
            # A rejected member must not turn a batch into a competing field update.
            if len(paths) == 1 and not batch:
                if current():
                    _pick_dropped_file(self, paths[0])
            else:
                if choices is None:
                    self._bulk_enqueue(paths)
                else:
                    self._bulk_enqueue(paths, choices=choices)
        if too_long:
            self.log(for_person(
                path_too_long_text(too_long[0]),
                detail=f"Left out {len(too_long)} item(s): Windows cannot open a path this long: "
                       + "; ".join(too_long[:5])))
        if distribution.is_store_build() and (unsupported or (
            not paths and not urls and not folders and not unreadable and not too_long and not empty_payload
        )):
            self.log(for_person(_("Choose an audio or video file."),
                                detail="Drop a media file or a folder of media files."))
        elif unsupported:
            self.log(for_person(
                about_file(unsupported[0], _("Cannot transcribe this file")),
                detail=f"Ignored {len(unsupported)} dropped item(s) that aren't "
                       f"usable (e.g. {unsupported[0]}). Drop a media file, a "
                       f"folder of media files, or an http(s) URL."))
        elif not (paths or urls or folders or unreadable or too_long or messages or empty_payload):
            # A non-empty payload that produced nothing actionable — e.g.
            # an empty selection. Without this the drop is a silent no-op
            # and the user can't tell what went wrong.
            self.log(for_person(
                _("Choose an audio or video file."),
                detail="Nothing to do with that drop — drop a media file, a "
                       "folder of media files, or an http(s) URL."))

    def _cancel_running(self) -> None:
        """Esc handler — cancel whichever single running task is most relevant.

        Confirms first: Esc is an easy accidental keystroke and the
        running task can be a long transcription, not something to
        drop with zero recovery on one stray tap.
        """
        # Aqua gives focus back to the main window after a caption drag.
        captions = _inst_attr(self, "_live_captions")
        if sys.platform == "darwin" and captions is not None and captions.escape_pending:
            captions.close()
            return
        for t in self.queue:
            if t.status == "running":
                if messagebox.askyesno(
                    _("Cancel transcription?"),
                    _("A transcription is running ({name}). Cancel it?",
                      name=os.path.basename(t.file_path)),
                    parent=self,
                    default="no",
                ):
                    self.cancel(t)
                return
        for d in self.download_queue:
            if d.status == "running":
                if messagebox.askyesno(
                    _("Cancel download?"),
                    _("A download is running. Cancel it?"),
                    parent=self,
                    default="no",
                ):
                    self.cancel_download(d)
                return

    def _apply_saved_geometry(self, saved_geom: Any) -> None:
        """Open as the window was closed, or with the default size when that is not usable."""
        if saved_geom == _MAXIMISED:  # first: the word has an "x" too, like a size
            self._apply_default_geometry(maximised=True)
            return
        if sys.platform == "win32" and isinstance(saved_geom, str) and (
                corner := _MAXIMISED_AT_RE.match(saved_geom)):
            x, y = int(corner[1]) + 40, int(corner[2]) + 40
            # The size and place it gets when it is made smaller again, on the same monitor.
            self._apply_default_geometry(area=work_area_at(x, y) if _point_on_a_monitor(x, y) else None)
            try:
                self.state("zoomed")
            except tk.TclError:
                pass
            return
        def visible(x: int, y: int) -> bool:
            if sys.platform == "win32":
                return _point_on_a_monitor(x, y)
            try:
                width, height = self.winfo_vrootwidth(), self.winfo_vrootheight()
                if width > 0 and height > 0:
                    return (0 <= x - self.winfo_vrootx() < width
                            and 0 <= y - self.winfo_vrooty() < height)
            except (AttributeError, tk.TclError):
                pass
            return True

        # "960x640..." was the old fixed default, not a size the user chose;
        # the tabs have outgrown it (labels were truncated, lists cut off),
        # so treat it like "no saved size" and fit the screen instead.
        if (
            isinstance(saved_geom, str) and saved_geom.count("x") == 1
            and not saved_geom.startswith("960x640")
            # Saved on a monitor that is gone (a laptop undocked): the window
            # would open where nobody can see or reach it.
            and _saved_geometry_visible(saved_geom, visible)
        ):
            try:
                self.geometry(saved_geom)
            except Exception:  # noqa: BLE001
                self._apply_default_geometry()
        else:
            self._apply_default_geometry()

    def _apply_default_geometry(
        self, *, maximised: bool = False, area: tuple[int, int, int, int] | None = None,
    ) -> None:
        """First-run window size: as large as the layout wants (1320x900),
        shrunk to fit the usable screen area (the work area of the monitor
        on Windows, so the taskbar never covers the bottom), centred in it.
        On a small screen (1366x768 laptops) Windows also maximises it, and Linux
        does when it was closed ``maximised``. ``area``: the work area of another monitor."""
        try:
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        except Exception:  # noqa: BLE001
            sw, sh = 1366, 768
        place = (*area, True) if area else work_area(self)
        w, h = scaled_size(self, 1320, 900, menu=_MENU_BAR, area=place)
        ax, ay, aw, ah, exact = place
        if aw <= 0 or ah <= 0:
            ax, ay, aw, ah = 0, 0, sw, sh
        # geometry() places the frame (8 pixels on each side), the size is that of the client area.
        title = dpi_scaled(self, 48 + _MENU_BAR if exact else 32)
        x = ax + max(0, (aw - w - (dpi_scaled(self, 16) if exact else 0)) // 2)
        y = ay + max(0, (ah - h - title) // 3)
        try:
            self.geometry(f"{w}x{h}+{x}+{y}")
            if sys.platform == "win32" and (sw < 1440 or sh < 900):
                self.state("zoomed")
            elif maximised and sys.platform.startswith("linux"):
                self.attributes("-zoomed", True)
        except Exception:  # noqa: BLE001
            self.geometry("960x640")

    def withdraw(self) -> None:
        """Hide the window. A hidden window no longer says that it was maximised, and
        Exit in the tray menu saves the size after hiding: remember it here."""
        try:
            if sys.platform.startswith("linux"):
                if self.state() != "withdrawn":
                    self._hidden_maximised = _MAXIMISED if self.attributes("-zoomed") else ""
            elif sys.platform == "win32" and (state := self.state()) != "withdrawn":
                self._hidden_maximised = App._maximised_place(self) if state == "zoomed" else ""
        except tk.TclError:
            pass
        super().withdraw()

    def deiconify(self) -> None:
        """Show the window. Windows forgets that a hidden one was maximised."""
        maximised = (sys.platform == "win32" and self.state() == "withdrawn"
                     and _inst_attr(self, "_hidden_maximised"))
        super().deiconify()
        if maximised:
            self.state("zoomed")

    def _maximised_place(self) -> str:
        return f"{_MAXIMISED}+{self.winfo_rootx()}+{self.winfo_rooty()}"

    def _save_window_geometry(self) -> None:
        """Persist the window geometry and any valid port still in the spinbox."""
        try:
            geom = self.geometry()
            # The size of a maximised window is no size to open with: the desktop maximises that one
            # at once, Tk hears of no change and leaves its menu bar one pixel high (Ubuntu 22.04).
            if sys.platform.startswith("linux") and self.attributes("-zoomed"):
                geom = _MAXIMISED
            # On Windows it comes with the place of the smaller window, and opens partly off the screen.
            elif sys.platform == "win32" and self.state() == "zoomed":
                geom = App._maximised_place(self)
            elif _inst_attr(self, "_hidden_maximised") and self.state() == "withdrawn":
                geom = self._hidden_maximised
        except Exception:  # noqa: BLE001
            return
        if not geom:
            return
        try:
            self.app_config["window_geometry"] = geom
            # Closing the window does not always deliver FocusOut to the spinbox.
            port_var = _inst_attr(self, "server_port_var")
            if port_var is not None and (port := App._read_server_port(port_var)) is not None:
                self.app_config["server_port"] = port
            save_config(self.app_config)
        except Exception:  # noqa: BLE001
            pass

    def queue_row_double_click(self, event: tk.Event) -> None:
        """Double-click on a finished Queue row opens its transcript in the viewer, as
        "Open transcript" does; the folder made the user find and open the file (deep review,
        2026-10-21). Without a transcript .json (other formats only, or no speech) it opens
        the output folder, which an output-folder setting can put away from the source.

        During transcription, show the draft as soon as text is available.
        """
        item = self.tree.identify_row(event.y)
        if not item:
            return
        task = self.row_map.get(item)
        if task and task.status in ("running", "paused") and getattr(task, "draft_cues", None):
            from app.widgets.read_along import open_draft
            open_draft(self, task)
            return
        if not task or task.status != "finished":
            return
        if getattr(task, "draft_window", None) and not getattr(task, "no_speech", False):
            App._open_completed_draft(self, task)
            return
        if not getattr(task, "no_speech", False) and task_transcript_json(task, must_exist=True):
            self.open_transcript_viewer_for(
                task.file_path, self._task_json_output(task), task_transcript_language(task),
                allow_guess=False,
                output_paths=getattr(task, "output_paths", None),
                **({"playback_path": p} if (p := task_repair_path(task)) else {}),
            )
            return
        self._open_task_output_folder(task)

    def _open_completed_draft(self, task: TranscriptionTask) -> None:
        """Read a finished draft's output once, off Tk, and only for this reader."""
        from app.dialogs.transcript_viewer import PreparedTranscript, prepare_transcript

        window = getattr(task, "draft_window", None)
        if window is None or getattr(window, "_opening", False) or task.status != "finished":
            return
        run_id = getattr(task, "run_id", None)
        paths = list(task.output_paths or ())
        source = task.file_path
        path = task_transcript_json(task)
        result: Queue[PreparedTranscript | str | Exception | None] = Queue()

        def read() -> None:
            try:
                result.put(prepare_transcript(path, task) if path else pick_openable_transcript(paths))
            except Exception as exc:  # A removed share must not disable the button permanently.
                result.put(exc)

        def deliver() -> None:
            if (self._closing or getattr(task, "draft_window", None) is not window
                    or window.job is not task or task.status != "finished" or task.file_path != source
                    or getattr(task, "run_id", None) != run_id or list(task.output_paths or ()) != paths):
                window._opening = False
                return
            try:
                ready = result.get_nowait()
            except Empty:
                self.after(40, deliver)
                return
            window._opening = False
            if isinstance(ready, PreparedTranscript):
                App._end_first_file_result(self)
                _open_transcript_viewer(
                    self, path, prepared=ready, allow_media_guess=False,
                    media_path=source if ready.linked else None, playback_path=ready.repair,
                    language=task_transcript_language(task) if ready.linked else None,
                    output_paths=paths if ready.linked else [],
                )
            elif isinstance(ready, str):
                self._open_file(ready)
            elif isinstance(ready, Exception):
                messagebox.showerror(_("Failed to load transcript"),
                                     _("Could not read {path}:\n{error}", path=path or source, error=ready),
                                     parent=window)
            else:
                messagebox.showerror(_("Transcript missing"), _("Could not find the transcript. Check the output folder."), parent=window)

        threading.Thread(target=read, daemon=True, name="read-draft-output").start()
        window._opening = True
        self.after(40, deliver)

    def log(self, msg: str) -> None:
        """Write ``msg`` to the log file and the details pane, and show on the status line what
        a person needs of it (``app.domain.log_line``: ``for_person``, ``detail``)."""
        # The log file gets the text without the right-to-left marks; the panel keeps them.
        self._ui_logger.info(plain(msg) if isinstance(msg, str) else msg)
        if not isinstance(msg, str):
            msg = str(msg)  # an exception
        if is_logger_line(msg):
            return  # a library's own log line, for the file only
        try:
            if hasattr(self, "txt") and self.txt is not None:
                insert_log_line(self.txt, msg)
            bar = _inst_attr(self, "status_bar")
            told = to_person(msg)
            if bar is not None and told is not None:
                bar.say(told[0], problem=told[1] == "problem", path=getattr(msg, "path", ""))
        except tk.TclError:
            try:
                there = self.winfo_exists()
            except tk.TclError:
                there = False
            if there:
                raise
            # The program was closed while a question was open; the file has the line.

    def _save_log_details_pref(self, open_: bool) -> None:
        self.app_config["log_details_open"] = open_
        if open_:
            self.txt.see("end")
        try:
            save_config(self.app_config)
        except Exception as e:  # noqa: BLE001
            logger.exception("Failed to save the details pane choice")
            self.log(settings_not_saved(e))

    def log_threadsafe(self, msg: str) -> None:
        """Thread-safe wrapper around :meth:`log` for background threads.

        log() writes the console Text widget directly, and Tk is not
        thread-safe, so any background-thread caller (e.g. the Advanced
        dialog's install / model-download / cloud-key / gcloud-test workers)
        must marshal through here. Mirrors the post_to_main pattern already
        used by _offer_optional_install."""
        self.post_to_main(lambda: self.log(msg))

    # Driver loops ------------------------------------------------------------
    def update_overall_progress(self) -> None:
        App._star_queue_end(self)
        running = [t for t in self.queue if t.status == "running"]
        value = sum(t.progress for t in running) / len(running) if running else 0
        self.pb["value"] = value
        row = _inst_attr(self, "overall_row")  # absent on bare test doubles
        if row is None:
            return
        # winfo_manager, not winfo_ismapped: a row on a tab that is not shown is packed but not
        # mapped, and packing it again every 500 ms kept the window busy (review, 2026-10-21).
        if len(running) < 2:
            # One job: its row bar and the window title already show it.
            if row.winfo_manager():
                row.pack_forget()
            return
        self.overall_var.set(_("{count} jobs running: {percent}% done in all",
                               count=len(running), percent=int(value)))
        if not row.winfo_manager():
            row.pack(fill="x", pady=(6, 4))

    def loop(self) -> None:
        # Once shutdown starts, don't begin new subprocess work (a nested
        # "exit with queued tasks?" modal pumps the event loop, so this
        # after()-chain keeps firing during teardown otherwise). Audit P2-5.
        if self._closing:
            return
        try:
            App._loop_once(self)
        finally:
            if not self._closing:
                self.after(500, self.loop)

    def _loop_once(self) -> None:
        """The steps of :meth:`loop`, not again while one of them waits for an answer."""
        if _inst_attr(self, "_in_loop"):
            return
        steps: tuple[tuple[str, Callable[[], None]], ...] = (
            ("refresh", self.refresh),
            ("dispatch", self.transcription_service.dispatch_waiting),
            ("downloads", self.download_service.process_queue),
        )
        if getattr(self, "_exit_waiting", False):
            # The app is finishing viewer exports before it closes: no job may start now.
            steps = steps[:1]
        self._in_loop = True
        try:
            # One failing step (e.g. Popen blocked by an antivirus inside
            # start_worker) must not skip the others or stop the pump.
            for name, step in steps:
                try:
                    step()
                except Exception as e:  # noqa: BLE001
                    self._log_loop_error(name, e)
                else:
                    self._loop_errors.pop(name, None)
        finally:
            self._in_loop = False

    def work_behind_native_window(self) -> None:
        """macOS: keep the queues going while a question or a file window is open.

        Tk's timers stand still then, unlike on Windows and Linux (``mac_native``
        ``run_behind_native_windows`` calls this instead). What may open a window itself waits
        in its queue until the open one is closed, as do the calls of :meth:`post_to_main`.
        """
        if self._closing:
            return
        self.transcription_service.poll_behind_window()
        self.download_service.poll_behind_window()
        App._loop_once(self)
        if not self._closing:
            self.update_idletasks()  # draw it

    def _log_loop_error(self, step: str, error: Exception) -> None:
        """Log a queue-pump failure once per distinct error, not every 500 ms."""
        text = f"{type(error).__name__}: {error}"
        if self._loop_errors.get(step) == text:
            logger.debug("Queue pump step %r still failing: %s", step, text)
            return
        self._loop_errors[step] = text
        logger.error("Queue pump step %r failed; retrying every 500 ms",
                     step, exc_info=error)

    def report_callback_exception(
        self, exc: type[BaseException], val: BaseException, tb: Any
    ) -> None:
        """Route an error raised inside any Tk callback to the app log.

        Tk's default prints the traceback to stderr, which is None under
        pythonw (the installed app), so such errors used to vanish. The
        same error raised again in a row (a failing after() loop re-arms
        every 100 ms) is logged once with its traceback, not on every tick.
        """
        text = f"{exc.__name__}: {val}"
        if getattr(self, "_last_callback_error", "") == text:
            logger.debug("Tk callback error repeated: %s", text)
            return
        self._last_callback_error = text
        logger.error("Unhandled error in a Tk callback", exc_info=(exc, val, tb))
        try:
            details = " (details are in the log file)" if active_log_file() else ""
            self.log(for_person(_("Something went wrong."), detail=f"Unexpected error: {text}{details}",
                                problem=True))
        except Exception:  # noqa: BLE001 - the error is already in the log
            logger.debug("Could not show the error in the console", exc_info=True)
