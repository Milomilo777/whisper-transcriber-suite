"""Playlist selection and history matching, independent of Tk."""
from __future__ import annotations

from collections.abc import Iterable
from itertools import groupby
import os
from urllib.parse import parse_qs, urlsplit

from app.services.download_service import _saved_media_stamp
from app.services.folder_scan import readable_transcript, speech_output, whole_recording
from core.history import HistoryDB
from core.paths import saved_stamp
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


def downloaded(history: HistoryDB, entries: list[Entry],
               missing: dict[VideoKey, int] | None = None) -> set[VideoKey]:
    by_url = {e.url: (e.site, e.id) for e in entries}
    wanted = set(by_url.values())
    done: set[VideoKey] = set()
    # Each completed download takes over its path. A transcript can only
    # belong to the last recording there when transcription began. Several
    # completions in one clock tick leave the association uncertain.
    latest: dict[str, VideoKey | None] = {}
    stamps: dict[str, object] = {}
    snapshot = history.playlist_history()
    # Even a later clip takes ownership of an overwritten transcript.
    owners = {os.path.normcase(out): row for row in sorted(
        (r for r in snapshot if r["file_path"] is not None and isinstance(r["output_paths"], list)),
        key=lambda r: (r["completed"], r["job"]))
        for out in row["output_paths"] if isinstance(out, str)}
    for _, group in groupby(snapshot, key=lambda row: row["at_time"]):
        rows = list(group)
        seen: set[str] = set()
        changed: set[str] = set()
        anonymous: set[str] = set()
        named_legacy: set[str] = set()
        for row in rows:
            if row["file_path"] is not None:
                continue
            info = row["media_info"] if isinstance(row["media_info"], dict) else {}
            paths = row["output_paths"]
            if not isinstance(paths, list) or not paths or not isinstance(paths[0], str):
                continue
            key = _download_key(info, row["url"], by_url)
            path = os.path.normcase(paths[0])
            if not info:
                if key is None:
                    anonymous.add(path)
                    continue
                named_legacy.add(path)
            if info.get("section_start") is not None or info.get("section_end") is not None:
                key = None
            count = info.get("missing_parts")
            if type(count) is int and count > 0:
                if missing is not None and key in wanted and key is not None and _survives(paths, info.get("stamp")):
                    missing[key] = count
                key = None  # A transcript of the partial cannot restore missing speech.
            if path in latest:
                changed.add(path)
            stamps[path] = saved_stamp(info.get("stamp"))
            latest[path] = None if path in seen else key
            seen.add(path)
            if key is not None and key in wanted and key not in done and _survives(paths, info.get("stamp")):
                done.add(key)
        # An unidentified completion still ends any earlier association.
        # Only a legacy batch with no stamps in this same second retains
        # its single identifiable link, regardless of row order.
        for path in anonymous - named_legacy:
            latest[path] = None
        for row in rows:
            if isinstance(row["file_path"], str) and whole_recording(row.get("run_options")):
                path = os.path.normcase(row["file_path"])
                # A replacement and transcript in the same second can be
                # in either order. The next second has an unambiguous owner.
                if path in changed or (row.get("source_stamp") is not None and stamps.get(path) is not None
                                       and stamps[path] != saved_stamp(row.get("source_stamp"))):
                    continue
                key = latest.get(path)
                paths = row["output_paths"]
                if (key is not None and key in wanted and key not in done and isinstance(paths, list)
                        and any(isinstance(out, str) and os.path.isabs(out)
                                and owners.get(os.path.normcase(out)) is row
                                and speech_output(out, row["word_count"]) and readable_transcript(out)
                                for out in paths)):
                    done.add(key)
    return done


def _download_key(info: dict, url: object, by_url: dict[str, VideoKey]) -> VideoKey | None:
    stored = info.get("video_key")
    if isinstance(stored, list) and len(stored) == 2 and all(isinstance(x, str) for x in stored):
        return stored[0], stored[1]
    if isinstance(url, str):
        return by_url.get(url) or _legacy_key(url)
    return None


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
