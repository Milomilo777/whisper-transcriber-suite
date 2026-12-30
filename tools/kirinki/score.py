"""Compare offline TinyASR and Kirinki outputs on the original FLEURS test clips.

Pass the reference directory (LANG/refs.json), TinyASR results directory
(tiny-GROUP.jsonl), Kirinki results (LANG.jsonl) and independent source manifests. Each Kirinki
record contains file (basename), language, sha256 (WAV bytes), and text.
"""
from __future__ import annotations

import hashlib
import json
import sys
import unicodedata
from pathlib import Path

GROUP = dict(en="en-ru-uk", es="en-es-it-pt", fr="fr-de", de="fr-de", it="en-es-it-pt",
             pt="en-es-it-pt", pl="pl-cs-sk", ja="ja", ko="ko")
BASE = dict(en=6.4, es=5.1, fr=8.8, de=7.7, it=4.8, pt=6.3, pl=8.5, ja=6.9, ko=3.7)
# SHA-256 over sorted basenames joined by LF, no final LF.
SETS = {
    "en": "c4b402391aa61a1fe8f6fe1e1ccf074badb7cdc4402ccac3a5b5b2dae7c49ad5",
    "es": "918e1008a75240739e7a06196450425b68b68ce8ff195173954c8a68914f55fe",
    "fr": "369c9a4ffec08774d9e8546e62bb241af93db7cefe467b7b4d754e4ef6149239",
    "de": "3bbb789cb9c87df798c500888d1bac2496b0074f6e990965cf0fc19cd898e26c",
    "it": "6d6f7a019efcda3ef7c612908eaae40792c1bbfcd0f47595e60da9c66bc38f26",
    "pt": "c205b1bdf5c30752a6b0e25f1b9e2327c7535fed7173d6976bad2308ccf575f1",
    "pl": "0099471bd55f92704f5e5df95af3421264cf5b4e7ec6501d3511723acbcd0547",
    "ja": "d264caa067acea721507b83b524ccacf4d9b86948fa53c54ebcd9451b04bb841",
    "ko": "fc3d1a533bce544fb3e9a47da7833cb446f0bbe789c90748bcd007bfbdf1fd48",
}


def tokens(text: str, language: str) -> list[str]:
    """Match the TinyASR comparison, including apostrophes and full-width digits."""
    if language not in GROUP:
        raise ValueError(language)
    out = []
    for c in unicodedata.normalize("NFKC", text).casefold():
        if c in "\u200c\u200d'’‘ʻʼ`´\u0670\u0640" or "\u064b" <= c <= "\u065f":
            continue
        if c.isdecimal():
            out.append(str(unicodedata.decimal(c)))
        else:
            out.append(" " if unicodedata.category(c)[0] in "PSZC" else c)
    words = "".join(out).split()
    return list("".join(words)) if language in ("ja", "ko") else words


def distance(ref: list[str], hyp: list[str]) -> int:
    prev = list(range(len(hyp) + 1))
    for i, x in enumerate(ref, 1):
        row = [i]
        for j, y in enumerate(hyp, 1):
            row.append(min(row[-1] + 1, prev[j] + 1, prev[j - 1] + (x != y)))
        prev = row
    return prev[-1]


def choose(tiny: int, kirinki: int) -> str:
    return "Kirinki" if kirinki < tiny else "TinyASR"


def validate_pair(names: set[str], files: list[str]) -> None:
    if len(files) != 50 or len(names) != 50 or set(files) != names:
        raise ValueError("Expected the same 50 distinct recordings")


def compare(lang: str, audio: Path, baseline: Path, output: Path, manifests: Path) -> tuple:
    folder = audio / lang
    manifest = json.loads((manifests / f"{lang}.json").read_bytes())
    refs = json.loads((folder / "refs.json").read_bytes())
    if hashlib.sha256("\n".join(sorted(refs)).encode()).hexdigest() != SETS[lang]:
        raise ValueError(f"Wrong FLEURS recordings for {lang}")
    rows = (baseline / f"tiny-{GROUP[lang]}.jsonl").read_bytes().splitlines()
    tiny = [r for r in map(json.loads, rows) if r.get("file", "").startswith(f"fl/{lang}/")]
    kir = list(map(json.loads, (output / f"{lang}.jsonl").read_bytes().splitlines()))
    validate_pair(set(refs), [r["file"] for r in kir])
    validate_pair(set(refs), [r["file"].split("/")[-1] for r in tiny])
    if any(r.get("language") != lang for r in kir) or any(r.get("lang") != lang for r in tiny):
        raise ValueError(f"Wrong decoding language for {lang}")
    sep = "" if lang in ("ja", "ko") else " "
    before = {r["file"].split("/")[-1]: sep.join(w[0] for w in r["words"]) for r in tiny}
    units = old = new = 0
    for record in kir:
        name = record["file"]
        source = manifest[name]
        if refs[name]["raw"] != source["raw"]:
            raise ValueError(f"Reference changed for {name}")
        with (folder / name).open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != record["sha256"] or digest != source["sha256"]:
            raise ValueError(f"Recording changed for {name}")
        ref = tokens(refs[name]["raw"], lang)
        units += len(ref)
        old += distance(ref, tokens(before[name], lang))
        new += distance(ref, tokens(record["text"], lang))
    if round(100 * old / units, 1) != BASE[lang]:
        raise ValueError(f"TinyASR rate changed for {lang}")
    return lang, units, old, new, round(100 * new / units, 1), choose(old, new)


if __name__ == "__main__":
    paths = list(map(Path, sys.argv[1:]))
    results = [compare(code, *paths) for code in GROUP]
    print("Language Units TinyASR_errors Kirinki_errors Kirinki_% Preferred")
    for result in results:
        print(*result)
