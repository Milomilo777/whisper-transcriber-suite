"""yt-dlp format lookup service.

Runs ``yt-dlp --dump-single-json`` in a daemon thread and posts the parsed
info dict back to the App via ``app.format_events``.

For Supreme Master TV URLs the yt-dlp probe is bypassed entirely; the
``core.integrations.smtv`` module scrapes the page once and we
populate the dropdowns from the SmtvEpisode it returns.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from queue import Empty
from typing import TYPE_CHECKING, Any, Callable

from app.i18n import _
from app.domain.log_line import for_details, for_person
from app.offline_text import RefusalText, english_error, refusal_text, shown_error
from app.domain.cookies import (
    cookies_failed_before,
    cookies_from_browser_args,
    cookies_unreadable_for_good,
    is_cookie_extraction_error,
    login_required_hint,
    looks_like_login_wall,
    private_cookies_copy,
    remember_cookie_failure,
    usable_cookie_value,
)
from core import distribution, offline, yt_dlp_update
from core.integrations import smtv as smtv_mod
from core.playlist import MAX_SHOWN, entries_from_probe, is_watch_link, single_video, video_key
from core.js_runtime import (
    mentions_missing_js_runtime,
    missing_js_runtime_hint,
    yt_dlp_js_args,
)

if TYPE_CHECKING:
    from app.app import App

logger = logging.getLogger(__name__)

# Pseudo-language keys yt-dlp's ``subtitles`` / ``automatic_captions`` dicts
# can carry that are not a real caption track (e.g. a live stream's chat
# replay) -- excluded so they never look like an available caption language.
_NON_LANGUAGE_CAPTION_KEYS = frozenset({"live_chat"})
_LOOKUP_TIMEOUT_S = 120.0
_NO_LANGUAGE = frozenset({"", "und", "mul", "mis", "zxx", "none", "unknown"})


def _track_language(fmt: dict[str, Any]) -> dict[str, str]:
    """The language the site gives for this one format's sound, for the format map."""
    code = str(fmt.get("language") or "").strip()
    return {} if code.lower() in _NO_LANGUAGE else {"language": code}


def caption_lang_map(payload: dict) -> dict[str, str]:
    """Map caption language code -> ``"manual"`` or ``"auto"`` from a yt-dlp info dict.

    Reads the ``subtitles`` (creator-provided) and ``automatic_captions``
    (ASR) keys already present in the JSON the format lookup fetches, so
    checking "is language X available as a caption" needs no extra network
    call. A code present in both wins as ``"manual"`` -- matching yt-dlp's
    own behaviour when both ``--write-subs`` and ``--write-auto-subs`` are
    requested together for the same language (see the decision log in
    ``docs/auto-subtitles-feature.md``).
    """
    result: dict[str, str] = {}
    auto_caps = payload.get("automatic_captions")
    if isinstance(auto_caps, dict):
        for code in auto_caps:
            if code not in _NON_LANGUAGE_CAPTION_KEYS:
                result[code] = "auto"
    manual_subs = payload.get("subtitles")
    if isinstance(manual_subs, dict):
        for code in manual_subs:
            if code not in _NON_LANGUAGE_CAPTION_KEYS:
                result[code] = "manual"
    return result


_LINK_RE = re.compile(
    r"^(?!file:)(?:[a-z][a-z0-9+.-]*://\S+"  # https://..., ftp://...; a local file is no video link
    r"|www\.\S+"                              # www.example.com/...
    r"|[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?:[/?#]\S*)?"  # youtu.be/x, example.com
    r"|[A-Za-z0-9_-]{11}"                     # a bare YouTube video id
    r"|ytsearch\d*:.+)$",                     # a yt-dlp search
    re.IGNORECASE,
)


def looks_like_link(text: str) -> bool:
    """True when ``text`` can be a video link: an address with a scheme, a "www." or
    "site.tld/..." address, a bare 11-character YouTube id or a yt-dlp search. Plain words
    ("hello world") are not looked up. No Tk."""
    return bool(_LINK_RE.match((text or "").strip()))


_PAGE_GONE = re.compile(r"\bHTTP Error (?:404|410)\b", re.IGNORECASE)


# The site has the page but gives nobody, or nobody in this country, the video. Not "Requested
# format is not available": the YouTube helper can cure that one.
_VIDEO_GONE = re.compile(
    r"\bvideo (?:is )?(?:currently )?(?:unavailable|not available|no longer available)\b"
    r"|\bvideo has been removed\b"
    r"|\bnot made this video available\b"
    r"|\bnot available (?:in|from) your (?:country|location|region)\b",
    re.IGNORECASE,
)
# The site says "video unavailable" also while it holds this computer back for an hour.
_FOR_NOW = re.compile(r"try again later|rate.?limit", re.IGNORECASE)
_PROGRAM_PREFIX = re.compile(r"^(?:ERROR: )?(?:\[[^\]]+\] )?(?:[\w-]+: )?")


def _video_gone(message: str) -> bool:
    return bool(_VIDEO_GONE.search(message)) and not _FOR_NOW.search(message)


# The log-in hint says all of it; the site's own English sentence below it adds nothing.
_VIDEO_LOCKED = re.compile(r"\bprivate video\b|members-only|this channel.s members|confirm your age", re.IGNORECASE)


def helper_cannot_cure(message: str) -> bool:
    """True when "Install YouTube helper" is no remedy: the video is gone or blocked, or the site
    wants a log-in."""
    if mentions_missing_js_runtime(message):
        return False
    return bool(_PAGE_GONE.search(message)) or _video_gone(message) or looks_like_login_wall(message)


def plain_lookup_error(message: str) -> str:
    """What to show for a failed lookup: words for the cases yt-dlp answers with program text
    (no connection, a page without a video, a video that is gone or blocked, with the site's
    reason), else ``message`` as it is."""
    from app.dialogs.model_download import (
        ERROR_KIND_NETWORK, ERROR_KIND_TLS, classify_model_download_error, model_download_next_step,
    )

    kind = classify_model_download_error(message)
    if kind in (ERROR_KIND_NETWORK, ERROR_KIND_TLS):
        return model_download_next_step(kind)
    if ("unsupported url" in message.lower() or "redirect loop" in message.lower()
            or _PAGE_GONE.search(message)):
        return _("Could not read formats for this URL")
    if _VIDEO_GONE.search(message):  # with the site's own reason: removed, blocked here, or only for now
        return _("Could not read formats for this URL") + "\n" + _PROGRAM_PREFIX.sub("", message, count=1)
    return message


def not_a_link_text() -> str:
    return _("That is not a video link. Copy the full address (it starts with https://) "
             "from your browser and paste it here.")


class _LookupEvent(tuple):
    """Keep the three-field result and identify the probe that produced it."""

    request: object

    def __new__(cls, request: object, kind: str, url: str, payload: Any) -> "_LookupEvent":
        event = super().__new__(cls, (kind, url, payload))
        event.request = request
        return event


def video_language(payload: dict[str, Any]) -> str:
    """Prefer the original spoken language when only auto captions identify it."""
    lang = payload.get("language") or ""
    if not lang:
        auto_caps = payload.get("automatic_captions")
        if isinstance(auto_caps, dict):
            codes = [c for c in auto_caps if isinstance(c, str) and c not in _NON_LANGUAGE_CAPTION_KEYS]
            originals = [c.removesuffix("-orig") for c in codes if c.endswith("-orig")]
            if originals:
                lang = originals[0] if len(originals) == 1 else ""
            elif codes:
                lang = codes[0]
    return str(lang)


def probe_video(
    app: "App", url: str, extra: list[str], *, collection: bool = False,
    stopped: Callable[[], bool] | None = None,
    on_start: Callable[[subprocess.Popen[str]], None] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Probe on a worker. Only the paste-time lookup may list a collection."""
    distribution.require_link_download(url)
    offline.require_online("looking up this link")
    # Resolved here, on the lookup thread, after any running update of
    # the user-writable yt-dlp copy has finished (core.yt_dlp_update).
    yt_dlp_update.wait_while_updating()
    yt_dlp = app.yt_dlp_path()
    # A command-line yt-dlp's own configuration stays out, as in the download.
    cmd = [yt_dlp, "--ignore-config"]
    # Deno for YouTube's JS challenges (core.js_runtime); [] when
    # absent. Resolved here, on the lookup thread: the first call
    # asks yt-dlp for its version.
    js_args = yt_dlp_js_args(yt_dlp)
    # Only pass --ffmpeg-location when a bundled ffmpeg dir is
    # known; an empty value points yt-dlp at the cwd instead of
    # letting it discover ffmpeg on PATH (Linux/macOS without a
    # bundled binary). Mirrors download_service's guard.
    bin_path = app.bin_path()
    if bin_path:
        cmd += ["--ffmpeg-location", bin_path]
    if collection and not is_watch_link(url):
        cmd += ["--flat-playlist", "--playlist-items", f"1:{MAX_SHOWN}"]
    cmd += [
        *js_args,
        *extra,
        "--dump-single-json",
        "--no-playlist",
        "--no-warnings",
        # End-of-options: this probe auto-fires on paste, so a
        # "URL" starting with '-' must not be read as a flag
        # (e.g. --exec → arbitrary command execution).
        "--",
        url,
    ]
    # The whole tree ends at the limit: the onefile yt-dlp runs as a child of its loader
    # and would keep the lookup (and the pipes) open.
    # The update wait and runtime discovery can outlast an offline switch or a pause.
    offline.require_online("looking up this link")
    if stopped is not None and stopped():
        return subprocess.CompletedProcess(cmd, 1, "", "")
    return yt_dlp_update.run_killing_tree(
        cmd, on_start=on_start,
        cwd=os.path.dirname(os.path.abspath(app.entry_file)),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        # One probe took ~30 s on a macOS 10.15 machine (onefile
        # yt-dlp unpacking + Deno solving YouTube's challenge).
        # The runner opens no console window: from the windowed app every lookup popped
        # a black yt-dlp window over it (click-through test, 2026-10-21).
        timeout=_LOOKUP_TIMEOUT_S,
    )

class FormatService:
    def __init__(self, app: "App") -> None:
        self.app = app
        self._lookup_revision = 0
        self._picker_request: object | None = None
        self._found_status = ""
        self._request = object()

    def _store_lookup_blocked(self) -> bool:
        url = smtv_mod.clean_url(self.app.download_url_var.get())
        try:
            distribution.require_link_download(url)
        except (distribution.StoreBuildError, distribution.StoreFeatureUnavailable) as exc:
            app = self.app
            if app.format_lookup_after:
                app.after_cancel(app.format_lookup_after)
            app.format_lookup_after = None
            app.audio_format_map = {}
            app.video_format_map = {}
            app.audio_format_combo["values"] = []
            app.video_format_combo["values"] = []
            app.audio_format_var.set("")
            app.video_format_var.set("")
            if hasattr(app, "update_download_mode"):
                app.update_download_mode()
            app.current_video_title = ""
            app.current_video_id = ""
            app.current_video_key = None
            app.current_video_language = ""
            app.current_video_caption_langs = {}
            app.pending_link_start = ""
            app.format_lookup_error = str(exc) if url else ""  # an emptied box is no error
            app.format_status_var.set(app.format_lookup_error)
            if hasattr(app, "update_caption_shortcut_state"):
                app.update_caption_shortcut_state()
            return True
        return False

    def schedule_lookup(self) -> None:
        self._lookup_revision += 1
        self._request = object()
        pending = getattr(self.app, "pending_link_start", "")
        if pending and pending != smtv_mod.clean_url(self.app.download_url_var.get()):
            self.app.pending_link_start = ""
        if self._store_lookup_blocked():
            return
        if self.app.format_lookup_after:
            self.app.after_cancel(self.app.format_lookup_after)
        # The link changed: the previous link's formats and error no longer apply. Without this,
        # Download (or Enter) within the 800 ms wait queued the new link with the old link's
        # formats (review, 2026-10-21); now it says the formats are still loading.
        self.app.audio_format_map = {}
        self.app.video_format_map = {}
        self.app.format_lookup_error = ""
        # The helper installer also writes this label. Clear only our previous
        # result, before continuous typing can defer the next lookup indefinitely.
        if self._found_status and self.app.format_status_var.get() == self._found_status:
            self.app.format_status_var.set("")
        self._found_status = ""
        # The previous link's title, language and caption tracks go with its formats: the
        # "Use the subtitles" button built from them stayed on and queued the new link under
        # the old link's title, language and caption kind within the same wait.
        self.app.current_video_title = ""
        self.app.current_video_id = ""
        self.app.current_video_key = None
        self.app.current_video_language = ""
        self.app.current_video_caption_langs = {}
        subtitle_status = getattr(self.app, "__dict__", {}).get("subtitle_status_var")
        if subtitle_status is not None:
            subtitle_status.set("")
        self.app.format_lookup_after = self.app.after(800, self.lookup_formats)
        if hasattr(self.app, "update_caption_shortcut_state"):
            self.app.update_caption_shortcut_state()

    def lookup_formats(self) -> None:
        request = self._request = object()
        if self._store_lookup_blocked():
            return
        url = smtv_mod.clean_url(self.app.download_url_var.get())
        self.app.format_lookup_after = None
        self.app.audio_format_map = {}
        self.app.video_format_map = {}
        self.app.current_video_title = ""
        self.app.current_video_id = ""
        self.app.current_video_key = None
        self.app.current_video_language = ""
        self.app.current_video_caption_langs = {}
        self.app.format_lookup_error = ""
        if hasattr(self.app, "update_caption_shortcut_state"):
            self.app.update_caption_shortcut_state()
        self.app.audio_format_combo["values"] = []
        self.app.video_format_combo["values"] = []
        self.app.audio_format_var.set("")
        self.app.video_format_var.set("")
        if hasattr(self.app, "update_download_mode"):
            self.app.update_download_mode()  # the empty quality boxes go grey
        # Always drop the previous SMTV episode and hide the series
        # toggle. _apply_smtv_formats will re-stash and re-show them
        # if (and only if) the new lookup is an SMTV URL with
        # siblings; without this reset, a YouTube URL pasted after an
        # SMTV URL would still trigger the "Download all parts"
        # checkbox.
        self.app._smtv_episode = None  # type: ignore[attr-defined]
        toggle = getattr(self.app, "_smtv_series_toggle", None)
        if toggle is not None:
            try:
                toggle(visible=False)
            except Exception:  # noqa: BLE001
                pass
        # Offer the Deno install for a YouTube link when yt-dlp has no JS
        # runtime (hides the button again for any other / empty URL).
        prompt = getattr(self.app, "update_js_runtime_prompt", None)
        if callable(prompt):
            prompt(url)
        # The previous link's "video length 0:00:19" and sliders stayed after an emptied link,
        # plain words or a failed lookup (review, 2026-10-21); a read link sets them again.
        try:
            self.app.set_download_duration(0.0)
        except AttributeError:
            pass
        if not url:
            self.app.format_status_var.set(_("Paste a video link above to load its formats"))
            return
        if not looks_like_link(url):
            # Plain text ("hello world") went to yt-dlp, whose raw "ERROR: [generic] ..." came back
            # twice (review, 2026-10-21): say it in words, without a lookup.
            text = not_a_link_text()
            self.app.format_status_var.set(text)
            self.app.format_lookup_error = text
            return
        if offline.is_offline():
            # The lookup runs yt-dlp (or SMTV) against the site at once.
            text = refusal_text(offline.refused("looking up this link"))
            self.app.format_status_var.set(text)
            self.app.format_lookup_error = text
            return

        if smtv_mod.parse_episode_id(url) is not None:
            self._lookup_smtv(url)
            return

        self.app.format_status_var.set(_("Loading formats..."))
        # Read on the Tk thread; the lookup thread only uses the copy.
        cookie_setting = str(self.app.app_config.get("cookies_from_browser", "") or "").strip()
        # "" once this run found the browser's cookies unreadable (the download service notes it).
        cookie_value = usable_cookie_value(self.app, cookie_setting)

        def run() -> None:
            try:
                cookie_args = cookies_from_browser_args(private_cookies_copy(cookie_value))
                # Same browser cookies the download itself uses: without
                # them a login-walled link (Instagram, Facebook, age-gated
                # YouTube) failed the lookup even with cookies configured.
                r = probe_video(self.app, url, cookie_args, collection=True)
                if (
                    r.returncode
                    and cookie_args
                    and is_cookie_extraction_error(r.stderr or r.stdout or "")
                ):
                    # The browser's cookie jar could not be read (Chrome/Edge
                    # still open on Windows, DPAPI). Public links don't need
                    # it -- same fallback as the download service.
                    if cookies_unreadable_for_good(cookie_setting, r.stderr or r.stdout or ""):
                        remember_cookie_failure(self.app, cookie_setting)
                    r = probe_video(self.app, url, [], collection=True)
                if r.returncode:
                    # Strip before choosing: a stderr of only blank lines must
                    # not hide the stdout text or the fallback.
                    reason = (r.stderr or "").strip() or (r.stdout or "").strip()
                    raise RuntimeError(reason or "yt-dlp could not read this URL")
                info = json.loads(r.stdout)
                # Some extractors / a captive-portal or proxy body can decode
                # to a non-object (null / list / number). The poll() handler
                # calls info.get(...), which would raise AttributeError on the
                # Tk thread and (before the self-healing reschedule) kill all
                # future format lookups. Reject it here as a normal error.
                if not isinstance(info, dict):
                    raise RuntimeError("yt-dlp returned unexpected (non-object) JSON")
                self.app.format_events.put(_LookupEvent(request, "formats", url, info))
            except Exception as e:  # noqa: BLE001
                self.app.format_events.put(_LookupEvent(request, "error", url, shown_error(e)))

        from core._threads import safe_thread
        safe_thread(run, name="format-lookup")

    def _apply_smtv_formats(self, episode: smtv_mod.SmtvEpisode) -> None:
        """Populate the Download tab dropdowns from a parsed SMTV episode."""
        app = self.app
        # SMTV ignores time-range slicing, so disable the position sliders.
        try:
            app.set_download_duration(0.0)
        except AttributeError:
            pass
        audio_map: dict[str, dict[str, object]] = {}
        video_map: dict[str, dict[str, object]] = {}

        quality_labels = {
            "1080p": ("HD 1080p", "video-1080"),
            "720p":  ("HD 720p",  "video-720"),
            "396p":  ("SD 396p",  "video-396"),
        }
        for f in episode.files:
            if f.quality == "audio":
                audio_map["MP3 (audio only)"] = {
                    "kind": "smtv",
                    "mode": "audio",
                    "quality": "audio",
                    "url": f.download_url,
                }
            elif f.quality in quality_labels:
                label, mode = quality_labels[f.quality]
                video_map[label] = {
                    "kind": "smtv",
                    "mode": mode,
                    "quality": f.quality,
                    "url": f.download_url,
                }
        # The original-quality file (sometimes 4K) goes last so it is never the
        # preselected choice; core.integrations.smtv supports mode "video-max".
        for f in episode.files:
            if f.quality == "max":
                video_map[_("Original (max)")] = {
                    "kind": "smtv",
                    "mode": "video-max",
                    "quality": f.quality,
                    "url": f.download_url,
                }
        if not audio_map:
            # No mp3 on the page yet (the site adds it weeks after the video): the
            # audio-only download takes the sound out of a video file instead.
            source = smtv_mod.audio_choice(episode)
            if source is not None:
                audio_map["Audio (taken from the video)"] = {
                    "kind": "smtv",
                    "mode": smtv_mod.AUDIO_FROM_VIDEO,
                    "quality": source.quality,
                    "url": source.download_url,
                }

        app.audio_format_map = audio_map
        app.video_format_map = video_map
        app.current_video_title = episode.title
        app.current_video_id = ""
        app.current_video_key = None
        # The page edition says nothing about which language the recording uses.
        app.current_video_language = ""
        # SMTV downloads from the site's own server (DownloadService._run_smtv_task;
        # the page text it saves is a description, not a transcript) -- the
        # "use captions instead" shortcut is yt-dlp-specific and never offered here.
        app.current_video_caption_langs = {}
        app._smtv_episode = episode  # type: ignore[attr-defined]

        audio_values = list(audio_map.keys())
        video_values = list(video_map.keys())
        app.audio_format_combo["values"] = audio_values
        app.video_format_combo["values"] = video_values
        app.audio_format_var.set(audio_values[0] if audio_values else "")
        app.video_format_var.set(video_values[0] if video_values else "")
        try:
            app.update_download_mode()
        except Exception:  # noqa: BLE001
            pass

        sib_count = len(episode.siblings)
        suffix = f"; {sib_count} sibling part{'s' if sib_count != 1 else ''} detected" if sib_count else ""
        app.format_status_var.set(
            f"SMTV episode loaded: {len(video_values)} video / "
            f"{len(audio_values)} audio formats{suffix}"
        )
        # Surface the series-toggle checkbox if the tab built one
        toggle = getattr(app, "_smtv_series_toggle", None)
        if toggle is not None:
            try:
                toggle(visible=sib_count > 0)
            except Exception:  # noqa: BLE001
                pass
        try:
            app.update_caption_shortcut_state()
        except Exception:  # noqa: BLE001
            pass

    def _lookup_smtv(self, url: str) -> None:
        """Background SMTV scrape; posts a ``smtv_formats`` event."""
        request = self._request
        self.app.format_status_var.set("Loading SMTV formats...")

        def run() -> None:
            try:
                episode = smtv_mod.fetch_episode(url, timeout=30.0)
                self.app.format_events.put(_LookupEvent(request, "smtv_formats", url, episode))
            except smtv_mod.SmtvError as e:
                self.app.format_events.put(_LookupEvent(request, "error", url, shown_error(e)))
            except Exception as e:  # noqa: BLE001
                self.app.format_events.put(_LookupEvent(request, "error", url, f"SMTV lookup failed: {e}"))

        from core._threads import safe_thread
        safe_thread(run, name="smtv-format-lookup")

    def poll(self) -> None:
        app = self.app
        # Don't pump new lookups into a tearing-down interpreter.
        if getattr(app, "_closing", False):
            return
        try:
            while True:
                try:
                    event = app.format_events.get_nowait()
                    if isinstance(event, _LookupEvent) and event.request is not self._request:
                        continue
                    kind, url, payload = event
                except Empty:
                    break
                # One malformed event must not kill the whole poll loop:
                # before this, an exception here skipped the reschedule at
                # the end and ALL future format lookups silently stopped.
                try:
                    self._handle_event(kind, url, payload)
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "format poll: error handling %r event for %r", kind, url
                    )
                    try:
                        app.format_status_var.set(_("Could not read formats for this URL"))
                        # English: also the reason the download warning and the log quote.
                        app.format_lookup_error = "Could not read formats for this URL"
                    except Exception:  # noqa: BLE001
                        pass
        finally:
            # Always re-arm (unless shutting down) so a transient error
            # never permanently wedges format lookups.
            if not getattr(app, "_closing", False):
                app.after(200, self.poll)

    def _handle_error_event(self, url: str, message: str) -> None:
        app = self.app
        cfg = getattr(app, "app_config", None) or {}
        cookie_setting = str(cfg.get("cookies_from_browser", "") or "").strip()
        hint = login_required_hint(
            message,
            cookie_setting,
            cookies_unreadable=cookies_failed_before(self.app, cookie_setting),
        )
        if not hint and mentions_missing_js_runtime(message):
            hint = missing_js_runtime_hint(app.yt_dlp_path())
        refused = isinstance(message, RefusalText)
        # The refusal keeps its type: App._retry_refused_link_lookup asks for it.
        if hint and _VIDEO_LOCKED.search(message):
            shown, hint = hint, ""
        else:
            shown = message if hint or refused else plain_lookup_error(message)
        if refused or shown != message:
            app.log(for_details(f"The link could not be read: {english_error(message)}"))
        app.format_status_var.set(f"{hint}\n{message}" if hint else shown)
        app.format_lookup_error = shown
        prompt = getattr(app, "update_js_runtime_prompt", None)
        if callable(prompt) and helper_cannot_cure(message):
            prompt("")  # no button beside an error it does not help with; the next lookup asks again
        if getattr(app, "pending_link_start", "") == url:
            app.pending_link_start = ""
            app.log(for_person(_("Cannot load this link"), problem=True,
                               detail="The link could not be read, so its download did not start; see the "
                                      "message on the Download tab."))
        offer = getattr(app, "offer_yt_dlp_update", None)
        if callable(offer) and yt_dlp_update.should_offer_update(message):
            offer(message)
        app.current_video_caption_langs = {}
        app.current_video_id = ""
        app.current_video_key = None
        if hasattr(app, "update_caption_shortcut_state"):
            app.update_caption_shortcut_state()

    def _handle_event(self, kind: str, url: str, payload: Any) -> None:
        app = self.app
        if url != smtv_mod.clean_url(app.download_url_var.get()):
            return

        if kind == "error":
            self._handle_error_event(url, payload if isinstance(payload, RefusalText) else str(payload))
            return

        if kind == "smtv_formats":
            # A lookup that worked: an earlier "may be out of date" offer no longer applies.
            hide_offer = getattr(app, "hide_yt_dlp_offer", None)
            if callable(hide_offer):
                hide_offer()
            self._apply_smtv_formats(payload)
            self._start_pending_download(url)
            return

        if not isinstance(payload, dict):
            # Defence-in-depth: run() already rejects non-dict JSON, but a
            # future event source must not be able to crash the handler.
            raise RuntimeError(f"format payload is not a dict: {type(payload).__name__}")

        # A watch link can have playlist metadata but still owns just one file.
        if kind == "formats" and isinstance(payload.get("entries"), list):
            video = single_video(payload)
            if video is None:
                self._handle_collection(url, payload)
                return
            payload = video

        # A lookup that worked: an earlier "may be out of date" offer no longer applies.
        hide_offer = getattr(app, "hide_yt_dlp_offer", None)
        if callable(hide_offer):
            hide_offer()

        # The labels are only this lookup's map keys (the choice is never saved
        # or matched by its text elsewhere), so the shown label can be translated.
        best_audio, best_video = _("Best audio"), _("Best video")
        audio_values = [best_audio]
        video_values = [best_video]
        app.audio_format_map = {best_audio: {"kind": "best_audio"}}
        app.video_format_map = {best_video: {"kind": "best_video"}}
        app.current_video_title = payload.get("title", "")
        app.current_video_id = str(payload.get("id") or "")
        app.current_video_key = video_key(payload, url)
        app.current_video_key_url = url
        app.current_video_language = video_language(payload)
        app.current_video_caption_langs = caption_lang_map(payload)

        for fmt in payload.get("formats", []):
            format_id = str(fmt.get("format_id", ""))
            ext = fmt.get("ext") or "unknown"
            resolution = fmt.get("resolution") or (
                f"{fmt.get('width')}x{fmt.get('height')}"
                if fmt.get("width") and fmt.get("height")
                else ""
            )
            note = fmt.get("format_note") or ""
            acodec = fmt.get("acodec") or ""
            vcodec = fmt.get("vcodec") or ""
            if not format_id:
                continue

            if acodec and acodec != "none" and (not vcodec or vcodec == "none"):
                abr = f"{fmt.get('abr')}k" if fmt.get("abr") else ""
                label = " | ".join(p for p in (format_id, ext, note, abr, f"a:{acodec}") if p)
                if label not in app.audio_format_map:
                    audio_values.append(label)
                    app.audio_format_map[label] = {
                        "kind": "format_id", "format_id": format_id, **_track_language(fmt),
                    }

            if vcodec and vcodec != "none":
                fps = f"{fmt.get('fps')}fps" if fmt.get("fps") else ""
                label = " | ".join(
                    p for p in (format_id, ext, resolution, note, fps, f"v:{vcodec}") if p
                )
                if label not in app.video_format_map:
                    video_values.append(label)
                    app.video_format_map[label] = {
                        "kind": "format_id", "format_id": format_id,
                        "has_audio": acodec != "none" if acodec else None,
                        **(_track_language(fmt) if acodec != "none" else {}),
                    }

        app.audio_format_combo["values"] = audio_values
        app.video_format_combo["values"] = video_values
        if audio_values:
            app.audio_format_var.set(audio_values[0])
        if video_values:
            app.video_format_var.set(video_values[0])
        # Feed the probed video length to the Download-tab position
        # sliders (0 / missing → live or unknown → sliders disabled).
        duration = payload.get("duration")
        try:
            app.set_download_duration(float(duration) if duration else 0.0)
        except (AttributeError, TypeError, ValueError):
            pass
        app.update_download_mode()
        title = str(payload.get("title") or "").strip()
        if (audio_values or video_values) and title:
            # Which video the link is: the counts said nothing a person checks (review, 2026-10-21).
            from app.widgets.tabs import clock_length, elide_middle

            seconds = payload.get("duration")
            if isinstance(seconds, (int, float)) and seconds > 0:
                self._found_status = _("Found: {title} ({length})", title=elide_middle(title, 70),
                                       length=clock_length(float(seconds)))
            else:
                self._found_status = _("Found: {title}", title=elide_middle(title, 70))
            app.format_status_var.set(self._found_status)
        elif audio_values or video_values:
            app.format_status_var.set(_(
                "{audio} audio and {video} video formats loaded",
                audio=len(audio_values), video=len(video_values),
            ))
        else:
            app.format_status_var.set(_("No formats found"))
        app.update_caption_shortcut_state()
        self._start_pending_download(url)

    def _handle_collection(self, url: str, payload: dict[str, Any]) -> None:
        app = self.app
        app.audio_format_map = {}
        app.video_format_map = {}
        app.audio_format_combo["values"] = []
        app.video_format_combo["values"] = []
        app.audio_format_var.set("")
        app.video_format_var.set("")
        app.current_video_title = ""
        app.current_video_language = ""
        app.current_video_id = ""
        app.current_video_key = None
        app.current_video_caption_langs = {}
        entries = [] if is_watch_link(url) else entries_from_probe(payload)
        if not entries:
            self._handle_error_event(
                url, _("This link opens several videos. Paste a link to one video."),
            )
            return
        app.pending_link_start = ""
        app.format_lookup_error = ""
        app.update_caption_shortcut_state()
        app.hide_yt_dlp_offer()
        self._found_status = _("Choose videos")
        app.format_status_var.set(self._found_status)
        # Coming back online retries the same URL without editing it.
        request = self._request
        if self._picker_request is request:
            return
        self._picker_request = request

        def show() -> None:
            from tkinter import TclError

            if (getattr(app, "_closing", False) or request is not self._request
                    or url != smtv_mod.clean_url(app.download_url_var.get())):
                return
            try:
                busy = app.grab_current() is not None
            except (KeyError, TclError):
                # Native dialogs can own grabs that have no Python widget.
                busy = True
            if busy:
                app.after(200, show)
                return
            if self._store_lookup_blocked():
                return
            if offline.is_offline():
                self._handle_error_event(url, refusal_text(offline.refused("looking up this link")))
                return
            app.open_playlist_dialog(url, str(payload.get("title") or ""), entries)

        show()

    def _start_pending_download(self, url: str) -> None:
        """Start the download a Transcribe-button link is waiting for, once its formats are in."""
        app = self.app
        if not url or getattr(app, "pending_link_start", "") != url:
            return
        app.pending_link_start = ""
        revision = self._lookup_revision

        def start_if_current() -> None:
            if revision == self._lookup_revision and smtv_mod.clean_url(app.download_url_var.get()) == url:
                app.add_download()

        app.after(0, start_if_current)
