"""Task models for the queues."""
from __future__ import annotations

import math
import os
import threading
from dataclasses import dataclass, field
from typing import Any

from core.task import TranscriptionTask  # re-exported for callers

__all__ = ["TranscriptionTask", "VideoDownloadTask"]


class VideoDownloadTask:
    """A single yt-dlp download job tracked in the Download Videos queue."""

    def __init__(
        self,
        url: str,
        folder: str,
        format_label: str,
        format_info: dict[str, Any],
        title: str = "",
        subtitles_enabled: bool = False,
        subtitle_lang: str = "",
        detected_language: str = "",
        section_start: float | None = None,
        section_end: float | None = None,
        caption_only: bool = False,
        caption_kind: str = "",
        make_subbed_video: bool = False,
        download_rate_limit_kib: int = 0,
        caption_langs: dict[str, str] | None = None,
    ) -> None:
        self.download_rate_limit_kib = download_rate_limit_kib
        self.url = url
        self.folder = folder
        self.format_label = format_label
        self.format_info = format_info
        self.title = title
        self.status = "waiting"
        self.progress: float = 0
        # R2 — download "pause" is stop-and-continue (yt-dlp has no live
        # pause signal): pause tears down the process like cancel but keeps
        # the partial .part file and flips status to "paused"; resume
        # re-enqueues the SAME task and yt-dlp continues via -c/--continue.
        # Distinct from ``cancelled`` so the teardown path can tell which
        # terminal status to land on.
        self.paused: bool = False
        # The app is exiting: start nothing more. The partial files stay for the next launch.
        self.app_closing: bool = False
        self._run_generation: int
        self.queued_generation: int | None = None
        self.start_time: float | None = None
        # Frozen wall-clock for terminal downloads (finished /
        # cancelled / error) — same role as on TranscriptionTask.
        self.end_time: float | None = None
        self.process: Any = None
        self.cancelled = False
        self.subtitles_enabled = subtitles_enabled
        self.subtitle_lang = subtitle_lang
        self.detected_language = detected_language
        # Keep the site's metadata for caption downloads. The spoken language
        # and translation choice belong to the linked transcription only.
        self.transcribe_language: str | None = None
        # The language of a sound track picked by hand, which can differ from the page's
        # (a dubbed track): "" = picked, but the site does not name its language.
        self.audio_language: str | None = None
        self.translate_to_english = False
        # Phase 3a — primary key in core.history.HistoryDB.downloads
        self.history_id: int = 0
        self.saved_queue_state = ""
        self.recovery_source_id = 0
        self.queue_options_dirty = False
        self._history_start_attempted = False
        self._history_lock = threading.RLock()
        self._history_opening = False
        # v1.0.3 — optional time-range slice (yt-dlp --download-sections).
        # Wall-clock seconds from the start of the source video. Either
        # bound may be None (open-ended on that side). Both None means
        # the full video is downloaded. SMTV downloads ignore these
        # (the SMTV CDN does no server-side slicing); the download
        # service logs a WARN line and proceeds with the full clip.
        # These intentionally do NOT collide with the existing
        # ``start_time`` / ``end_time`` fields above, which are *wall-
        # clock timestamps of the running task* used by the Elapsed
        # column.
        self.section_start: float | None = section_start
        self.section_end: float | None = section_end
        # "Use captions instead" shortcut (see
        # DownloadService.enqueue_caption_only_from_form): when True, the
        # worker fetches only the existing captions and converts them to
        # the configured output formats -- it never downloads media or
        # queues a transcription. caption_kind ("manual"/"auto") is
        # captured at enqueue time from the format lookup's already-
        # fetched caption info and decides whether the rolling-caption
        # dedup pass runs (see core.convert.dedupe_rolling_captions).
        self.caption_only: bool = caption_only
        self._download_refused = False  # the last run ended in the app's own refusal, not in a failure
        self.caption_kind: str = caption_kind
        # Snapshot the lookup before another link replaces the form's tracks.
        self.caption_langs = dict(caption_langs or {})
        # Full path of the finished download (set by DownloadService._finish)
        # so the Download tab can offer a one-click "Open file".
        self.saved_path: str | None = None
        # Files the linked transcription wrote (set when it finishes), so the row
        # can open the transcript, not only the downloaded video.
        # Transfer status stays independent of the requested speech result.
        self.transcript_error = ""
        # Why the ticked companion subtitles are missing (shown on the finished row).
        self.subtitle_note = ""
        self.model_continuation: Any = None
        self.model_retried = False
        self.transcript_paths: list[str] = []
        self.transcript_language: str = ""
        # Files yt-dlp announced it was writing ("[download] Destination:",
        # the merge target). A cancel removes their leftovers (.part, .ytdl,
        # unmerged streams); a pause keeps them so a resume can continue.
        self.partial_paths: list[str] = []
        self.partial_stamps: dict[str, list[int]] | None = None
        self.merge_temps: set[str] = set()
        # Stream pieces (file, piece) the site no longer delivers, noted while the download
        # runs and kept across a pause, and how many the finished file lacks.
        self.missing_pieces: set[tuple[str, str]] = set()
        self.missing_parts: int = 0
        # Only unchanged files published by this run can be removed on cancel.
        self.subtitle_files: dict[str, os.stat_result] = {}
        # Proof for reusing individual outputs, never authority to remove one.
        self.subtitle_receipts: dict[str, dict[str, Any]] = {}
        # Format ids yt-dlp announced ("Downloading 1 format(s): 137+140"): only "name.f137.ext"
        # and "name.f140.ext" are streams of a merge (download_service.partial_download_files).
        self.stream_format_ids: set[str] = set()
        # Files this job created (ADR 0019): what a pause keeps for the resume and what
        # Cancel may delete. A file that is not listed here, or that was in the folder
        # before the run started (``_start_listing``), is never resumed, converted or
        # deleted. ``pending_sources`` are the downloaded audio sources not converted yet.
        self.created_paths: list[str] = []
        self.pending_sources: list[str] = []
        self.source_snapshots: dict[str, os.stat_result] = {}
        # Names (without extension) this job claimed for its output, kept across a pause and
        # recorded in the claims file so the same download resumes its partial after a restart.
        self.claimed_stems: list[str] = []
        self.completed_media: dict[str, list[int]] = {}
        self.completed_sample: tuple[str, tuple[int, ...], str] | None = None
        # A row that fetches the same media into the same folder, for other speech options:
        # its finished file is used instead of a second download.
        self.media_source: "VideoDownloadTask | None" = None
        # Id this task writes into its name claims, so only it resumes its own partial.
        self.claim_token: str = ""
        self.restored_claim = False
        # The "Title (N)" number the output was given (0 = the plain title), chosen before the
        # caption phase so the captions carry the same name as the video.
        self.name_number: int = 0
        self._start_listing: frozenset[str] = frozenset()
        # When auto-transcribe-after-download is on, the spawned
        # TranscriptionTask is linked here so the Download row can show
        # "transcribing" + the live transcription progress (instead of
        # looking idle at 100%). Cleared when that transcription ends.
        self.transcription_task: Any = None
        # Older rows without a submission snapshot use the saved preference.
        self.auto_transcribe: bool | None = None
        self.video_key: tuple[str, str] | None = None
        self.from_playlist = False
        self.captions_first = False
        self.playlist_hold: object | None = None
        # "Make subtitled video": the download always hands off to a
        # transcription, whose SRT is then burned into <title>-subbed.mp4
        # (app/services/subbed_video.py) while the row shows "burning".
        self.make_subbed_video: bool = make_subbed_video
        self.burn_progress: float = 0.0
        self.chain_percent: float = 0.0
        self.burned_path: str | None = None

    def time_range_label(self) -> str | None:
        """Short human-readable badge for the Queue row.

        Returns e.g. ``"0:51 -> 1:25"``, ``"start -> 1:25"``,
        ``"0:51 -> end"``. ``None`` when neither bound is set so the
        caller can skip the badge entirely.
        """
        if self.section_start is None and self.section_end is None:
            return None

        def _fmt(seconds: float | None, *, fallback: str) -> str:
            if seconds is None or not math.isfinite(seconds):
                return fallback
            total = int(seconds)
            hours, rem = divmod(total, 3600)
            minutes, secs = divmod(rem, 60)
            if hours:
                return f"{hours}:{minutes:02d}:{secs:02d}"
            return f"{minutes}:{secs:02d}"

        return f"{_fmt(self.section_start, fallback='start')} -> {_fmt(self.section_end, fallback='end')}"
