"""Read a bounded list of individual video pages from yt-dlp's flat JSON."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any
from urllib.parse import parse_qs, urlsplit

MAX_SHOWN = 500


@dataclass(frozen=True)
class Entry:
    site: str
    id: str
    url: str
    title: str
    duration: float | None = None
    section: str = ""


def is_watch_link(url: str) -> bool:
    """A playlist parameter on a watch or share link must never open the picker."""
    try:
        parts = urlsplit(url if "://" in url else "//" + url)
        host = parts.hostname or ""
    except ValueError:
        return False
    if host in ("youtu.be", "www.youtu.be"):
        return bool(parts.path.strip("/"))
    if host != "youtube.com" and not host.endswith(".youtube.com"):
        return False
    return bool(parse_qs(parts.query).get("v")) or parts.path.startswith(("/shorts/", "/live/", "/embed/", "/v/"))


def video_key(raw: dict[str, Any], url: str) -> tuple[str, str] | None:
    """One key for both the watch-page result and the flat playlist entry."""
    video_id = str(raw.get("id") or "").strip()
    if not video_id:
        return None
    site = str(raw.get("ie_key") or raw.get("extractor_key") or "").lower()
    if not site or site == "generic":
        try:
            host = urlsplit(url if "://" in url else "//" + url).hostname
        except ValueError:
            return None
        if not host:
            return None
        site = "youtube" if is_watch_link(url) else host.removeprefix("www.")
    return site, video_id


def _available(raw: dict[str, Any]) -> bool:
    return not (raw.get("is_live") or raw.get("live_status") in ("is_live", "is_upcoming")
                or raw.get("availability") == "private")


def single_video(info: dict[str, Any]) -> dict[str, Any] | None:
    """Unwrap only a single raw result, before filtering or deduplication."""
    while isinstance(entries := info.get("entries"), list):
        if len(entries) != 1 or not isinstance(entries[0], dict):
            return None
        if any(info.get(key) not in (None, 1, "1") for key in ("playlist_count", "n_entries")):
            return None
        info = entries[0]
    # A fully resolved clip need not have a page of its own. Never substitute
    # its temporary media URL for the original link in the form or History.
    if _available(info) and (info.get("formats") or _entry(info, "")):
        return info
    return None


def _entry(raw: dict[str, Any], section: str) -> Entry | None:
    if not _available(raw):
        return None
    # A fully extracted entry's url is often an expiring media stream.
    url = raw.get("webpage_url") if raw.get("formats") else raw.get("url") or raw.get("webpage_url")
    if not isinstance(url, str) or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    try:
        page = urlsplit(url)
        host = page.hostname
        if page.scheme not in ("http", "https") or not host or page.username is not None:
            return None
    except ValueError:
        return None
    key = video_key(raw, url)
    if not key:
        return None
    site, video_id = key
    title = str(raw.get("title") or "").replace("\0", "").strip() or video_id
    duration = raw.get("duration")
    if not isinstance(duration, (float, int)) or not (0 < duration < math.inf):
        duration = None
    return Entry(site, video_id, url, title, duration, section)


def entries_from_probe(info: dict[str, Any]) -> list[Entry]:
    """Keep the original order across a playlist or a channel's nested tabs.

    Distinct IDs sharing one page cannot be downloaded separately. Decline
    the collection in that case, as for any other ambiguous multi-video post.
    """
    groups = info.get("entries")
    if not isinstance(groups, list):
        return []
    result: list[Entry] = []
    section_sizes: dict[str, int] = {}
    ranks: list[int] = []
    seen: set[tuple[str, str]] = set()
    pages: set[str] = set()
    for group in groups:
        if not isinstance(group, dict):
            continue
        children = group.get("entries")
        section = ""
        if isinstance(children, list):
            section = str(group.get("title") or "").rsplit(" - ", 1)[-1].strip()
        else:
            children = [group]
        for raw in children:
            if not isinstance(raw, dict):
                continue
            entry = _entry(raw, section)
            if entry is None or (entry.site, entry.id) in seen:
                continue
            if entry.url in pages:
                return []
            seen.add((entry.site, entry.id))
            pages.add(entry.url)
            result.append(entry)
            ranks.append(section_sizes.get(section, 0))
            section_sizes[section] = ranks[-1] + 1
    if len(result) <= MAX_SHOWN:
        return result
    # Take the first from each tab, then the second, etc., but display in
    # original order. A busy Videos tab must not hide all Shorts and Live.
    chosen = sorted(range(len(result)), key=ranks.__getitem__)[:MAX_SHOWN]
    return [result[i] for i in sorted(chosen)]
