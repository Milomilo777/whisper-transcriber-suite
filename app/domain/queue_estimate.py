"""Session-local queue estimates and order."""
from __future__ import annotations

import heapq
import math
import os
from datetime import datetime, timedelta
from statistics import median
from typing import Any

from app.domain.speed_text import duration_text
from app.i18n import ngettext

Rates = dict[tuple[str, bool], list[float]]
_MAX_MISSING = 3


def restore_lengths(tasks: list[Any]) -> None:
    """Background only. A restored waiting row has no cached FFprobe result."""
    from app.services.folder_scan import is_local_file
    from core.watcher import media_duration

    for job in tasks:
        try:
            if job.status in ("waiting", "running") and is_local_file(job.file_path):
                job.media_seconds = media_duration(job.file_path)
        except Exception:
            continue  # An unknown length simply leaves the estimate hidden.


def move_waiting(queue: list[Any], task: Any, direction: int) -> bool:
    """Move one step, or to the front for zero. Never displace a non-waiting row."""
    slots = [i for i, t in enumerate(queue) if t.status == "waiting"]
    current = next((i for i, slot in enumerate(slots) if queue[slot] is task), None)
    if current is None:
        return False
    target = current + direction if direction else 0
    if not 0 <= target < len(slots) or target == current:
        return False
    step = 1 if current < target else -1
    for i in range(current, target, step):
        queue[slots[i]] = queue[slots[i + step]]
    queue[slots[target]] = task
    return True


def _key(job: Any, speakers: bool) -> tuple[str, bool]:
    settings = getattr(job, "task_settings", None) or {}
    return (getattr(job, "queue_selection", ""),
            bool(settings.get("diarization_enabled", speakers)))


def remember(rates: Rates, job: Any) -> None:
    if (job.status != "finished" or getattr(job, "speed_resumed", False)
            or getattr(job, "retry_model", None) or not getattr(job, "queue_selection", "")):
        return
    length = getattr(job, "speed_audio_s", 0)
    elapsed = (job.end_time or 0) - (job.start_time or 0)
    if job.start_time and elapsed > 0 and length > 0 and math.isfinite(length / elapsed):
        samples = rates.setdefault(_key(job, False), [])
        samples.append(length / elapsed)
        del samples[:-5]


def estimate(queue: list[Any], rates: Rates, slots: int, speakers: bool = False) -> tuple[int, float] | None:
    running, waiting = [], []
    total = missing = 0
    sources: set[str] = set()
    identities = set()
    live = {}
    for job in queue:
        if job.status == "paused" or (job.status == "running" and getattr(job, "stall_text", "")):
            return None
        if job.status not in ("waiting", "running"):
            continue
        total += 1
        if slots > 1:
            # Match _dispatchable_sources without touching the filesystem.
            # Two ranges of one recording cannot occupy independent slots.
            source = os.path.normcase(os.path.abspath(job.file_path))
            identity = getattr(job, "queue_file_id", None)
            if source in sources or (identity and identity in identities):
                return None
            sources.add(source)
            if identity:
                identities.add(identity)
        key = _key(job, speakers)
        if not key[0] or getattr(job, "retry_model", None):
            missing += 1
            if missing > _MAX_MISSING:
                return None  # No later job can make the estimate usable.
            continue
        if job.status == "waiting":
            waiting.append(job)
        else:
            running.append(job)
            # The worker leaves speed unset until the meter has a stable sample.
            if job.speed_live and job.live_speed_x and job.live_speed_x > 0:
                live[key] = job.live_speed_x
    if not (running or waiting):
        return None
    ends: list[float] = []
    for job in running + waiting:
        key = _key(job, speakers)
        rate = median(rates[key]) if rates.get(key) else live.get(key)
        length = getattr(job, "media_seconds", None)
        if not rate or not math.isfinite(rate) or not length or length <= 0 or not math.isfinite(length):
            missing += 1
            continue
        length = min(length, job.clip_end or length) - (job.clip_start or 0)
        if length <= 0:
            missing += 1
            continue
        if job.status == "running":
            remaining = length * (1 - min(100, max(0, job.progress)) / 100)
            seconds = job.live_eta_s if job.live_eta_s is not None and not key[1] else remaining / rate
            heapq.heappush(ends, seconds)
        else:
            earliest = heapq.heappop(ends) if len(ends) >= max(1, slots) else 0
            heapq.heappush(ends, earliest + length / rate)
    if not ends or missing > _MAX_MISSING:
        return None
    known = total - missing
    return (known, max(ends)) if known > missing else None


def summary(queue: list[Any], rates: Rates, slots: int, now: datetime, speakers: bool = False) -> str:
    result = estimate(queue, rates, slots, speakers)
    if result is None:
        return ""
    count, seconds = result
    if not 0 < seconds < 365 * 86400:
        return ""
    step = 300 if seconds >= 3600 else 60
    rounded = math.ceil(seconds / step) * step
    total = sum(job.status in ("running", "waiting") for job in queue)
    if count < total:
        return ngettext("About {duration} for {known} of {n} job",
                        "About {duration} for {known} of {n} jobs",
                        total, known=count, duration=duration_text(rounded))
    finish = now + timedelta(seconds=rounded)
    clock = finish.strftime("%H:%M" if finish.date() == now.date() else "%Y-%m-%d %H:%M")
    return ngettext("{n} job left, about {duration}. Ready around {clock}.",
                    "{n} jobs left, about {duration}. Ready around {clock}.",
                    count, duration=duration_text(rounded), clock=clock)
