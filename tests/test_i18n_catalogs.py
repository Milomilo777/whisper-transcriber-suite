"""Every interface catalog in app/locales is valid, fits en.json, and en.json is current.

The validator accepts partial fixtures; every shipped catalog must cover the source messages.
"""
from __future__ import annotations

import json
import re
import string
import subprocess
import sys
import warnings
from pathlib import Path
from typing import Any

import pytest

from app import i18n

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "app" / "locales"
EXTRACTOR = ROOT / "tools" / "i18n_extract.py"
# LRM, RLM, LRE..RLO, LRI..PDI
BIDI_MARKS = frozenset(chr(c) for c in (0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)))
# Ideographic comma and full stop; only Chinese and Japanese text uses them.
CJK_PUNCT = frozenset("、。")
CJK_PUNCT_CODES = frozenset({"ja", "zh-Hans", "zh-Hant"})
# printf-style sequences print literally under str.format: "50%%" stays "50%%" on screen and
# "%(name)s" shows the name in parentheses. The layer's placeholders are named braces. No space
# flag: "75 % de" (French puts a space before %) and "% done" are ordinary text.
PRINTF_STYLE = re.compile(r"%%|%(?:\([^)]*\))?[-#0+]*\d*(?:\.\d+)?[sdf]")


def _fields(text: str) -> set[str] | None:
    try:
        return {name for _lit, name, _spec, _conv in string.Formatter().parse(text) if name is not None}
    except ValueError:
        return None


def _check_escapes(key: str, form: str, allowed: list[str], problems: list[str]) -> None:
    """Escapes the layer would draw instead of interpret: printf-style sequences and a
    carriage return (the source messages have none; check no translation sneaks one in)."""
    if "\r" in form:
        problems.append(f"{key!r} has a carriage return")
    known = set().union(*(set(PRINTF_STYLE.findall(text)) for text in allowed))
    for seq in sorted(set(PRINTF_STYLE.findall(form)) - known):
        problems.append(f"{key!r} has printf-style {seq!r}; the layer formats with str.format")


def _double_decoded(text: str) -> str | None:
    """The text a UTF-8 file decoded as Latin-1 would show, when ``text`` is such a mojibake.

    Encoding back to Latin-1 and decoding as UTF-8 only succeeds when every character of
    ``text`` is the Latin-1 view of whole UTF-8 bytes; natural accented text fails to decode
    ("Âge" -> 0xC2 'g' ...) while mojibake round-trips to the original ("Ã©" -> "é").
    """
    if not all(ord(ch) <= 0xFF for ch in text):
        return None
    try:
        fixed = text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return None
    return fixed if fixed != text else None


def _check_line_breaks(key: str, form: str, allowed: list[str], problems: list[str]) -> None:
    """The source's line breaks stay in the translation (docs/TRANSLATING.md): each line of a
    right-to-left catalog gets its own direction marks, and a lost break reflows a dialog."""
    breaks = form.count("\n")
    if breaks not in {text.count("\n") for text in allowed}:
        problems.append(f"{key!r} has {breaks} line breaks, the source has "
                        f"{sorted({text.count(chr(10)) for text in allowed})}")


def catalog_problems(path: Path, source: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(problems, missing keys) of one catalog file against the source messages."""
    problems: list[str] = []
    duplicates: list[str] = []

    def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for name, value in pairs:
            if name in values:
                duplicates.append(name)
            values[name] = value
        return values

    try:
        raw = path.read_bytes()
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    except (OSError, UnicodeDecodeError, ValueError) as e:
        return [f"not valid UTF-8 JSON: {e}"], []
    if b"\r" in raw:
        problems.append("has CR line endings (LF only)")
    # json.loads keeps only the last of two copies of a key, so the older translation would
    # silently fall out of the app too (app.i18n reads the file the same way).
    problems.extend(f"{name!r} appears more than once; the last copy wins"
                    for name in sorted(set(duplicates)))
    if not isinstance(doc, dict) or set(doc) != {"_meta", "messages"}:
        return problems + ["top level must be exactly _meta and messages"], []
    meta, messages = doc["_meta"], doc["messages"]
    if not isinstance(meta, dict) or not isinstance(messages, dict):
        return problems + ["_meta and messages must be objects"], []
    code = path.stem
    lang = i18n.LANGUAGES_BY_CODE.get(code)
    if lang is None:
        return problems + [f"{code} is not in SUPPORTED_LANGUAGES"], []
    if meta.get("code") != code:
        problems.append(f"_meta.code {meta.get('code')!r} differs from the file name")
    if meta.get("name") != lang.endonym:
        problems.append(f"_meta.name {meta.get('name')!r} is not {lang.endonym!r}")
    if meta.get("direction") != lang.direction:
        problems.append(f"_meta.direction {meta.get('direction')!r} is not {lang.direction!r}")
    if meta.get("plural") != lang.plural:
        problems.append(f"_meta.plural {meta.get('plural')!r} is not {lang.plural!r}")
    expected_status = {"source"} if code == "en" else {"machine", "reviewed"}
    if meta.get("status") not in expected_status:
        problems.append(f"_meta.status {meta.get('status')!r} not in {sorted(expected_status)}")
    nforms = i18n.PLURAL_RULES[lang.plural][0]
    for key, value in messages.items():
        if key not in source:
            problems.append(f"{key!r} is not in en.json")
            continue
        msgid = key.split(i18n.CONTEXT_SEPARATOR, 1)[-1]
        if isinstance(source[key], list):
            if not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
                problems.append(f"{key!r} needs a list of {nforms} plural forms")
                continue
            if any(value) and len(value) != nforms:
                problems.append(f"{key!r} has {len(value)} plural forms, rule {lang.plural} needs {nforms}")
            wanted = (_fields(source[key][0]) or set()) | (_fields(source[key][1]) or set())
            for form in value:
                got = _fields(form)
                if form and (got is None or not got <= wanted | {"n"}):
                    problems.append(f"{key!r} form {form!r} has placeholders {got} (allowed {wanted | {'n'}})")
                if form:
                    _check_escapes(key, form, list(source[key]), problems)
                    _check_line_breaks(key, form, list(source[key]), problems)
                    fixed = _double_decoded(form)
                    if fixed:
                        problems.append(f"{key!r} is UTF-8 decoded twice (shows as {fixed[:40]!r})")
        else:
            if not isinstance(value, str):
                problems.append(f"{key!r} must be a string")
                continue
            if value and _fields(value) != _fields(msgid):
                problems.append(f"{key!r}: placeholders {_fields(value)} differ from {_fields(msgid)}")
            if value:
                _check_escapes(key, value, [msgid], problems)
                _check_line_breaks(key, value, [msgid], problems)
                fixed = _double_decoded(value)
                if fixed:
                    problems.append(f"{key!r} is UTF-8 decoded twice (shows as {fixed[:40]!r})")
    # Direction marks are added by app.i18n where Tk needs them (docs/TRANSLATING.md); one typed
    # into a translation doubles them, and Tk on Windows draws the isolates as boxes.
    for key, value in messages.items():
        forms = value if isinstance(value, list) else [value]
        found = {f"U+{ord(ch):04X}" for form in forms if isinstance(form, str) for ch in form
                 if ch in BIDI_MARKS}
        if found:
            problems.append(f"{key!r} has direction marks {sorted(found)}; the app adds them itself")
    # A stray ideographic full stop slips in when a line is edited with a CJK input method on.
    if code not in CJK_PUNCT_CODES:
        for key, value in messages.items():
            forms = value if isinstance(value, list) else [value]
            if any(ch in CJK_PUNCT for form in forms if isinstance(form, str) for ch in form):
                problems.append(f"{key!r} has CJK punctuation (U+3001/U+3002) outside a CJK catalog")
    if code == "en":
        for key, value in messages.items():
            want = source.get(key)
            if value != want:
                problems.append(f"en.json {key!r} is {value!r}, expected {want!r}")
    missing = [k for k in source if k not in messages or messages[k] in ("", [])]
    return problems, missing


def _source() -> dict[str, Any]:
    return json.loads((LOCALES / "en.json").read_text(encoding="utf-8"))["messages"]


CATALOGS = sorted(LOCALES.glob("*.json"))


def test_en_json_exists_and_is_the_source() -> None:
    assert (LOCALES / "en.json") in CATALOGS
    doc = json.loads((LOCALES / "en.json").read_text(encoding="utf-8"))
    assert doc["_meta"]["status"] == "source"
    for key, value in doc["messages"].items():
        msgid = key.split(i18n.CONTEXT_SEPARATOR, 1)[-1]
        assert value == msgid or (isinstance(value, list) and len(value) == 2 and value[0] == key)


@pytest.mark.parametrize("path", CATALOGS, ids=lambda p: p.name)
def test_catalog_is_valid(path: Path) -> None:
    problems, missing = catalog_problems(path, _source())
    assert problems == []
    if missing:
        warnings.warn(f"{path.name}: {len(missing)} of {len(_source())} messages not translated",
                      stacklevel=1)


@pytest.mark.parametrize("path", CATALOGS, ids=lambda p: p.name)
def test_catalog_covers_every_source_message(path: Path) -> None:
    """A shipped catalog keeps every source key and its format fields."""
    problems, missing = catalog_problems(path, _source())
    assert not missing, f"{path.name}: {len(missing)} missing messages: {missing}"
    assert not problems, f"{path.name}: {problems}"
    messages = json.loads(path.read_text(encoding="utf-8"))["messages"]
    empty = [key for key, value in messages.items()
             if any(not isinstance(form, str) or not form.strip()
                    for form in (value if isinstance(value, list) else [value]))]
    assert not empty, f"{path.name}: empty translation forms: {empty}"


def _format_signatures(text: str) -> set[tuple[str, str, str]]:
    signatures = set()
    for _literal, field, spec, conversion in string.Formatter().parse(text):
        if field is not None:
            signatures.add((field, conversion or "", spec))
            signatures.update(_format_signatures(spec))
    return signatures


@pytest.mark.parametrize("path", CATALOGS, ids=lambda p: p.name)
def test_catalog_preserves_required_format_fields(path: Path) -> None:
    messages = json.loads(path.read_text(encoding="utf-8"))["messages"]
    for key, source in _source().items():
        if key not in messages:
            continue  # The completeness test reports missing keys independently.
        plural = isinstance(source, list)
        wanted = set().union(*(_format_signatures(form) for form in source)) if plural else _format_signatures(source)
        forms = messages[key] if plural else [messages[key]]
        for form in forms:
            got = _format_signatures(form)
            # n may be implicit in grammar. voice_clone_tab._on_text_modified also passes
            # count == n for this exact counter; singular/dual forms spell the number in words.
            implicit = {"n", "count"} if key == "{count} characters" else {"n"}
            required = {field for field in wanted if not (plural and field[0] in implicit)}
            assert required <= got <= wanted, (path.name, key, form, wanted, got)


def test_en_json_is_current() -> None:
    res = subprocess.run([sys.executable, str(EXTRACTOR), "--check"], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, timeout=120)
    assert res.returncode == 0, res.stdout + res.stderr


# --- the validator itself catches each kind of broken catalog -------------------------------

SOURCE = {"Save": "Save", "Saved {name}": "Saved {name}", "{n} file": ["{n} file", "{n} files"],
          "menu\x04Open": "Open"}


def _write(tmp_path: Path, code: str, messages: Any, meta: dict[str, Any] | None = None) -> Path:
    lang = i18n.LANGUAGES_BY_CODE.get(code)
    base = {"code": code, "name": lang.endonym if lang else code, "plural": lang.plural if lang else "x",
            "direction": lang.direction if lang else "ltr", "status": "machine"}
    base.update(meta or {})
    path = tmp_path / f"{code}.json"
    path.write_text(json.dumps({"_meta": base, "messages": messages}, ensure_ascii=False), encoding="utf-8")
    return path


def test_validator_accepts_a_good_partial_catalog(tmp_path: Path) -> None:
    path = _write(tmp_path, "ru", {"Saved {name}": "Сохранено: {name}",
                                   "{n} file": ["{n} файл", "{n} файла", "{n} файлов"]})
    problems, missing = catalog_problems(path, SOURCE)
    assert problems == []
    assert sorted(missing) == ["Save", "menu\x04Open"]


def test_validator_accepts_cjk_punctuation_in_japanese(tmp_path: Path) -> None:
    path = _write(tmp_path, "ja", {"Save": "保存します。"})
    assert catalog_problems(path, SOURCE)[0] == []


@pytest.mark.parametrize("code,messages,meta,needle", [
    ("de", {"Unknown": "x"}, {}, "not in en.json"),
    ("de", {"Saved {name}": "Gespeichert {nom}"}, {}, "placeholders"),
    ("de", {"Saved {name}": "Gespeichert"}, {}, "placeholders"),
    ("de", {"Save": "50%% gespeichert"}, {}, "printf-style"),
    ("de", {"Saved {name}": "%(name)s gespeichert"}, {}, "printf-style"),
    ("de", {"Save": "Speichern\r"}, {}, "carriage return"),
    ("de", {"Save": "Gespeichert Ã©"}, {}, "decoded twice"),
    ("ru", {"{n} file": ["{n} файл", "{n} файлов\r"]}, {}, "carriage return"),
    ("ru", {"{n} file": ["{n} файл", "{n} файлов"]}, {}, "plural forms"),
    ("de", {"{n} file": "Datei"}, {}, "list"),
    ("de", {"Save": ["a"]}, {}, "must be a string"),
    ("de", {}, {"code": "fr"}, "differs from the file name"),
    ("de", {}, {"status": "draft"}, "status"),
    ("de", {}, {"plural": "pl"}, "plural"),
    ("de", {}, {"direction": "rtl"}, "direction"),
    ("xx", {}, {}, "not in SUPPORTED_LANGUAGES"),
    ("fa", {"Save": chr(0x202B) + "ذخیره" + chr(0x202C)}, {}, "direction marks"),
    ("fa", {"Save": "ذخیره" + chr(0x200F)}, {}, "direction marks"),
    ("he", {"{n} file": ["{n} קובץ", "x" + chr(0x2067), "y"]}, {}, "direction marks"),
    ("hi", {"Save": "सहेजें" + chr(0x3002)}, {}, "CJK punctuation"),
    ("de", {"{n} file": ["{n} Datei", "{n} Dateien" + chr(0x3001)]}, {}, "CJK punctuation"),
])
def test_validator_catches(tmp_path: Path, code: str, messages: Any, meta: dict[str, Any],
                           needle: str) -> None:
    problems, _missing = catalog_problems(_write(tmp_path, code, messages, meta), SOURCE)
    assert any(needle in p for p in problems), problems


def test_validator_catches_bad_json_and_crlf(tmp_path: Path) -> None:
    bad = tmp_path / "de.json"
    bad.write_bytes(b"{nope")
    assert catalog_problems(bad, SOURCE)[0]
    crlf = _write(tmp_path, "fr", {})
    crlf.write_bytes(crlf.read_bytes().replace(b"\n", b"\r\n") + b"\r\n")
    assert any("CR" in p for p in catalog_problems(crlf, SOURCE)[0])


def test_validator_catches_a_duplicated_key(tmp_path: Path) -> None:
    """json.loads keeps the last copy of a doubled key, so one translation silently vanishes."""
    path = _write(tmp_path, "de", {"Save": "Speichern"})
    raw = json.dumps({"_meta": {"code": "de"}, "messages": {"Save": "Speichern (alt)",
                                                            "Saved {name}": "Gespeichert"}},
                     ensure_ascii=False).replace('"Save": "Speichern (alt)"',
                                                 '"Save": "Speichern (alt)", "Save": "Speichern"')
    path.write_text(raw, encoding="utf-8")
    problems, _missing = catalog_problems(path, SOURCE)
    assert any("'Save'" in p and "more than once" in p for p in problems), problems


def test_validator_catches_a_lost_line_break(tmp_path: Path) -> None:
    source = dict(SOURCE, **{"One\nTwo": "One\nTwo"})  # en.json stores the msgid as the value
    merged = _write(tmp_path, "de", {"Save": "Speichern", "One\nTwo": "Eins Zwei"})
    problems, _missing = catalog_problems(merged, source)
    assert any("line breaks" in p for p in problems), problems
    kept = _write(tmp_path, "de", {"Save": "Speichern", "One\nTwo": "Eins\nZwei"})
    assert not [p for p in catalog_problems(kept, source)[0] if "line breaks" in p]


def test_shipped_catalog_rejects_blank_plural_form(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = {"{n} file": ["{n} file", "{n} files"]}
    path = _write(tmp_path, "ru", {"{n} file": ["", "{n} файла", "{n} файлов"]})
    monkeypatch.setattr(sys.modules[__name__], "_source", lambda: source)
    with pytest.raises(AssertionError, match="empty"):
        test_catalog_covers_every_source_message(path)


def test_validator_allows_an_empty_multiline_translation(tmp_path):
    source = dict(SOURCE, **{"One\nTwo": "One\nTwo"})
    catalog = _write(tmp_path, "de", {"Save": "Speichern", "One\nTwo": ""})

    problems, missing = catalog_problems(catalog, source)

    assert problems == []
    assert "One\nTwo" in missing
