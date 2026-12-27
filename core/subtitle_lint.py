"""Offline subtitle checks, with one result per input and no dialogue in reports."""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys
from typing import NoReturn
from collections.abc import Iterator
from pathlib import Path

from app.i18n import _
from core import subtitle_qc, subtitle_translate

_MAX_FILES = 4096
_MAX_BYTES = 16 * 1024 * 1024


def _inputs(names: list[str]) -> Iterator[Path | None]:
    seen: set[Path] = set()
    for name in names:
        path = Path(name)
        try:
            if os.name == "nt" and path.drive.startswith("\\\\"):
                raise ValueError
            matches = [path]
            if not path.exists() and any(c in path.name for c in "*?["):
                matches = []
                with os.scandir(path.parent) as entries:
                    for entry in entries:
                        if fnmatch.fnmatch(entry.name, path.name):
                            matches.append(Path(entry.path))
                            if len(matches) > _MAX_FILES:
                                raise ValueError
                if not matches:
                    raise ValueError
                matches.sort()
            for item in matches:
                key = Path(os.path.abspath(item))
                if key not in seen:
                    if len(seen) >= _MAX_FILES:
                        yield None
                        return
                    seen.add(key)
                    yield item
        except (OSError, ValueError):
            yield None


def _check(path: Path | None) -> tuple[int, list[dict]]:
    try:
        if path is None or path.suffix.lower() not in {".srt", ".vtt", ".json"} or not path.is_file():
            raise ValueError
        info: dict = {}
        with path.open("rb") as stream:
            raw = stream.read(min(os.fstat(stream.fileno()).st_size, _MAX_BYTES) + 1)
            if stream.read(1):
                raise ValueError
        if len(raw) > _MAX_BYTES:
            raise ValueError
        rows = subtitle_translate._read(path, raw, lint_info=info)
        if not rows:
            raise ValueError
        language = info.get("language")
        if not isinstance(language, str) or not re.fullmatch(r"[a-zA-Z]{2,3}(?:[-_][a-zA-Z0-9]{2,8})*", language):
            language = None
        findings = subtitle_qc.check_segments(rows, language=language)
        return int(bool(findings)), [
            {"cue": issue.index + 1, "code": issue.code, "severity": issue.severity}
            for issue in findings]
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return 2, [{"code": "input_error", "severity": "error"}]


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse errors can contain private filenames.
        self.print_usage(sys.stderr)
        self.exit(2)


def main(argv: list[str]) -> int:
    parser = _Parser(allow_abbrev=False, prog="gui.py lint", description=_("Check subtitles without transcription"))
    parser.add_argument("files", metavar="FILE", nargs="+")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_intermixed_args(argv)
    result = 0
    for index, path in enumerate(_inputs(args.files), 1):
        status, issues = _check(path)
        result = max(result, status)
        if args.json:
            print(json.dumps({"input": index, "issues": issues}), flush=True)
        elif status == 2:
            print(_("Could not read all cues in input {index}.", index=index))
        elif not issues:
            print(_("Input {index} has no findings.", index=index))
        else:
            for issue in issues:
                print(_("Input {index}, cue {cue}", index=index, cue=issue["cue"]), issue["severity"], issue["code"])
        del issues
    return result
