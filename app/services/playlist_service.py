"""Playlist selection and history matching, independent of Tk."""
from __future__ import annotations

from collections.abc import Iterable
import os
from urllib.parse import parse_qs, urlsplit

from app.services.download_service import _saved_media_stamp
from core.history import HistoryDB
from core.playlist import Entry

MAX_SELECTED = 200
VideoKey = tuple[str, str]


def initial_selection(entries: list[Entry], done: set[VideoKey]) -> set[int]:
    if len(entries) > 100:
        return set()
    return {i for i, e in enumerate(entries) if (e.site, e.id) not in done}


def select_visible(selected: set[int], visible: Iterable[int]) -> None:
    for i in visible:
        if len(selected) >= MAX_SELECTED:
            break
        selected.add(i)


def _legacy_key(url: str) -> VideoKey | None:
    """Recognise common share links in records made before extractor keys were saved."""
    try:
        page = urlsplit(url if "://" in url else "//" + url)
        host = (page.hostname or "").removeprefix("www.")
    except ValueError:
        return None
    path = page.path.strip("/").split("/")
    if host == "youtu.be":
        return "youtube", path[0]
    if host in ("youtube.com", "m.youtube.com", "music.youtube.com"):
        if len(path) >= 2 and path[0] in ("shorts", "embed", "live", "v"):
            return "youtube", path[1]
        return "youtube", parse_qs(page.query).get("v", [""])[0]
    if host in ("vimeo.com", "player.vimeo.com") and path[-1].isdigit():
        return "vimeo", path[-1]
    return None


def _survives(paths: object, stamp: object = None) -> bool:
    if not isinstance(paths, list):
        return False
    return any(
        isinstance(path, str) and os.path.isabs(path) and os.path.isfile(path)
        and (stamp is None or _saved_media_stamp(stamp, path) is not None)
        for path in paths
    )


def downloaded(history: HistoryDB, entries: list[Entry]) -> set[VideoKey]:
    by_url = {e.url: (e.site, e.id) for e in entries}
    wanted = set(by_url.values())
    done: set[VideoKey] = set()
    for row in history.playlist_history():
        info = row.get("media_info")
        if not isinstance(info, dict):
            info = {}
        if info.get("section_start") is not None or info.get("section_end") is not None:
            continue
        stored = info.get("video_key")
        if isinstance(stored, list) and len(stored) == 2 and all(isinstance(x, str) for x in stored):
            key = stored[0], stored[1]
        elif isinstance(row["url"], str):
            key = by_url.get(row["url"]) or _legacy_key(row["url"])
        else:
            continue
        if key is None or key not in wanted or key in done:
            continue
        # A matching transcript can outlive the original recording. Only
        # the media has a saved stamp, and older rows have none at all.
        if _survives(row["output_paths"], info.get("stamp")) or _survives(row["transcripts"]):
            done.add(key)
    return done


def manual_track(tracks: dict[str, str], spoken: str | None, translate: bool) -> str:
    """Never substitute another language or a machine-generated translation."""
    import re
    from app.domain.languages import lang_code_matches

    choices = [key for key, kind in tracks.items()
               if kind == "manual" and re.fullmatch(r"[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]+)*", key)]
    wanted = "en" if translate else spoken
    if not wanted:
        return choices[0] if len(choices) == 1 else ""
    if wanted in choices:
        return wanted
    return next((code for code in choices if lang_code_matches(wanted, code)
                 or lang_code_matches(code, wanted)), "")
