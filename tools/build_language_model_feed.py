"""Publish or withdraw a language model without a new version of the app (docs/evaluations/language-models).

The app reads ``language_models`` from site/app_config.json (served as the online config). Run from the
repository root:

    python tools/build_language_model_feed.py check
    python tools/build_language_model_feed.py add row.json
    python tools/build_language_model_feed.py withdraw <slug>
    python tools/build_language_model_feed.py restore <slug>

``row.json`` holds one row without ``files``: language, name, model, base, licence, claim, source, hf_repo,
revision, and optionally notices and decode. ``add`` asks the Hugging Face API for that exact commit, writes
the size and SHA-256 of every file the engine needs, and replaces the row of the same slug. No weights are
downloaded. The rules are the app's own (core/language_model_feed.py); nothing that fails them is written.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from core import language_model_feed as feed
from core import language_models as lm
from tools.build_model_manifest import build_entry, fetch_bytes

CONFIG = ROOT / "site" / "app_config.json"


def complete(row: dict[str, Any], fetcher: Callable[[str], bytes] = fetch_bytes) -> dict[str, Any]:
    """``row`` with its engine and the files of its pinned commit, checked by the app's rules."""
    if "files" in row or not row.get("revision"):
        raise ValueError("give the row a revision and leave files out: they come from the Hugging Face API")
    files = build_entry(row["hf_repo"], row["revision"], fetcher)["files"]
    done = {**row, "engine": lm.ENGINE_WHISPER,
            "files": {name: info for name, info in files.items() if name in lm.CT2_RUNTIME_FILES}}
    feed.parse_row(done)
    return done


def change(config: dict[str, Any], *, add: dict[str, Any] | None = None, withdraw: str = "",
           restore: str = "") -> dict[str, Any]:
    """A copy of the online config with one change, or ValueError when the app would not take all of it."""
    current = config.get("language_models") or {}
    rows = [dict(row) for row in current.get("rows", [])]
    withdrawn = set(current.get("withdrawn", []))
    if add is not None:
        rows = [row for row in rows if row["model"] != add["model"]] + [add]
    if withdraw:
        if withdraw not in {row.model for row in lm.LANGUAGE_MODELS.values()} | {row["model"] for row in rows}:
            raise ValueError(f"no language model is called {withdraw!r}")
        withdrawn.add(withdraw)
    withdrawn.discard(restore)
    published = {"rows": sorted(rows, key=lambda row: (row["language"], row["model"])), "withdrawn": sorted(withdrawn)}
    problems = feed.parse_feed(published)[2]
    if problems:
        raise ValueError("; ".join(problems))
    return {**config, "language_models": published}


def main(argv: list[str] | None = None, *, path: Path = CONFIG,
         fetcher: Callable[[str], bytes] = fetch_bytes) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("check")
    actions.add_parser("add").add_argument("row", type=Path)
    actions.add_parser("withdraw").add_argument("slug")
    actions.add_parser("restore").add_argument("slug")
    args = parser.parse_args(argv)
    config = json.loads(path.read_text(encoding="utf-8"))
    try:
        if args.action == "check":
            rows, withdrawn, problems = feed.parse_feed(config.get("language_models"))
            if problems:
                raise ValueError("; ".join(problems))
            print(f"{len(rows)} published, {len(withdrawn)} withdrawn: fine")
            return 0
        if args.action == "add":
            row = complete(json.loads(args.row.read_text(encoding="utf-8")), fetcher)
            config = change(config, add=row)
        else:
            config = change(config, **{args.action: args.slug})
    except (ValueError, KeyError, TypeError) as exc:
        print(f"Not published: {exc}", file=sys.stderr)
        return 1
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(config, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
