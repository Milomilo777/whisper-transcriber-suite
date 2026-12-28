"""The user's own corrections, applied to every new transcript.

The list is one ``config.json`` string (``corrections``), one ``wrong = right`` per line.
Viewer suggestions use ``wrong ⟹ right`` for stricter whole-run boundaries. Older
versions ignore those lines rather than applying them inside compounds.
``core.transcriber`` applies it to the finished segments, whatever engine made them,
before any output file is written. Pure Python, no Tk.

These rules change people's text without asking again, so a missed match is always
preferred to a wrong one:

* whole words only ("Ann" never touches "Anna", nor "co" the word "co-op": a hyphen between
  letters is part of the word unless the rule has a hyphen itself); scripts written without spaces have no
  word edge, so a rule there needs two characters or more;
* literal and case-sensitive. Only spellings of the same letters compare equal: composed
  and decomposed accents, Arabic/Persian kaf and yeh, tatweel, and a half-space that one
  side lacks. Accents, dotted and dotless i and vowel marks stay different letters;
* one pass, leftmost then longest match: the result of one rule is never input to another;
* a rule with an empty side, or whose two sides are the same, is never applied.

For live transcription: ``correct_text(line, parse(cfg.get("corrections")).rules)`` gives
the corrected line, and :func:`correct_segments` does a whole saved transcript.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from . import config
from .writers.base import words_match_text

CONFIG_KEY = "corrections"
#: Segment field (and JSON field) that keeps the line as the engine wrote it.
RECOGNIZED_KEY = "recognized_text"

_ZWNJ = "\u200c"
_ZWJ = "\u200d"
# Tatweel, soft hyphen and direction marks: no letters, wherever they stand.
_IGNORED = frozenset("\u0640\u00ad\u200b\u200e\u200f\u061c\ufeff")
# Arabic kaf/yeh typed for the Persian ones. Alef maksura (U+0649) is NOT folded: in
# Arabic it makes a different word ("on" / the name Ali).
_SAME_LETTER = {"\u0643": "\u06a9", "\u064a": "\u06cc"}
_HYPHENS = frozenset("-\u2010\u2011\u05be")  # the last one is the Hebrew maqaf
_WHOLE_SEPARATOR = " ⟹ "
_SEPARATOR = re.compile(r"(?:^|\s)[=\uff1d](?:\s|$)")


@dataclass(frozen=True)
class _Folded:
    """A text as comparable letters; ``starts``/``ends`` are offsets in the original."""

    units: tuple[str, ...]
    starts: tuple[int, ...]
    ends: tuple[int, ...]
    half_spaces: frozenset[int]  # a half-space stands before unit n


def _extends(ch: str) -> bool:
    """A character that belongs to the letter before it (marks, conjoining Hangul)."""
    return ch == _ZWJ or "\u1160" <= ch <= "\u11ff" or unicodedata.category(ch).startswith("M")


def _fold(text: str) -> _Folded:
    units: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    half_spaces: set[int] = set()
    for i, ch in enumerate(text):
        if ch.isalnum() and ch.isascii():
            pass
        elif ch == _ZWNJ:
            half_spaces.add(len(units))
            continue
        elif ch in _IGNORED:
            continue
        elif ch in "\u00a0\u202f" and units and units[-1].isdigit():
            # Keep grouping distinct from the space between independent numbers.
            after = i + 1
            while after < len(text) and text[after] in _IGNORED:
                after += 1
            ch = "\u00a0" if text[after:after + 1].isdigit() else " "
        elif ch.isspace():
            if units and units[-1] == " " and ends[-1] == i:
                ends[-1] = i + 1
                continue
            ch = " "
        elif units and units[-1] != " " and _extends(ch):
            units[-1] += ch
            ends[-1] = i + 1
            continue
        units.append(ch)
        starts.append(i)
        ends.append(i + 1)
    letters = (unit if unit.isascii() else unicodedata.normalize("NFC", unit) for unit in units)
    return _Folded(tuple(_SAME_LETTER.get(unit, unit) for unit in letters),
                   tuple(starts), tuple(ends), frozenset(half_spaces))


def _is_word(unit: str) -> bool:
    return unit[0].isalnum() or unit[0] == "_" or unicodedata.category(unit[0]).startswith("M")


def _is_katakana(unit: str) -> bool:
    return ("\u30a1" <= unit[0] <= "\u30ff" and unit[0] != "\u30fb"
            or "\u31f0" <= unit[0] <= "\u31ff" or "\uff66" <= unit[0] <= "\uff9f")


def _is_spaceless(unit: str) -> bool:
    """A letter of a script written without spaces between words."""
    ch = unit[0]
    return _is_katakana(unit) or any(low <= ch <= high for low, high in (
        ("\u3005", "\u3007"), ("\u3040", "\u309f"),  # iteration mark and zero, hiragana
        ("\u3400", "\u4dbf"), ("\u4e00", "\u9fff"), ("\uf900", "\ufaff"),
        ("\U00020000", "\U0003ffff"),
        ("\u0e00", "\u0eff"), ("\u1000", "\u109f"), ("\u1780", "\u17ff"),  # Thai, Lao, Burmese, Khmer
    ))


def _joined(edge: str, neighbour: str) -> bool:
    """True when *neighbour* continues the word that ends (or starts) with *edge*."""
    if not _is_word(neighbour):
        return False
    if _is_katakana(edge) and _is_katakana(neighbour):
        return True
    return not (_is_spaceless(edge) or _is_spaceless(neighbour))


def _continues(units: tuple[str, ...], edge: int, step: int) -> bool:
    """True when the word at *edge* goes on in direction *step* (-1 or 1)."""
    near = edge + step
    if not 0 <= near < len(units):
        return False
    if step > 0 and units[near] in "#+":
        return True  # "C#" and "C++" are not the word "C"
    if _joined(units[edge], units[near]):
        return True
    beyond = near + step
    if not 0 <= beyond < len(units):
        return False
    # An address or a number is one word: "ann.lee@example.com", "3.5", "10:30".
    if units[near] in "@." and _joined(units[edge], units[beyond]):
        return True
    if units[near] in ",:/،٫٬，．：'’＇\u00a0" and units[edge].isdigit() and units[beyond].isdigit():
        return True
    # "Don't" is not the name Don.
    return (step > 0 and units[edge] in "nN" and units[near] in "'\u2019" and units[beyond] in "tT"
            and not (beyond + 1 < len(units) and _is_word(units[beyond + 1])))


def _hyphenated(units: tuple[str, ...], edge: int, step: int) -> bool:
    """True when a hyphen joins the word at *edge* to more letters in direction *step*."""
    beyond = edge + 2 * step
    return (0 <= beyond < len(units) and units[edge + step] in _HYPHENS
            and units[edge][0].isalpha() and units[beyond][0].isalpha())


def _whole(units: tuple[str, ...], first: int, last: int) -> bool:
    if _HYPHENS.isdisjoint(units[first:last + 1]) and (
            _hyphenated(units, first, -1) or _hyphenated(units, last, 1)):
        return False
    return not _continues(units, first, -1) and not _continues(units, last, 1)


class _Rule(NamedTuple):
    wrong: str
    right: str
    half_spaces: frozenset[int]
    right_units: tuple[str, ...]
    spelling_only: bool  # both sides are the same letters: only the exact spelling matches
    whole_run: bool = False


def _clean(text: str) -> str:
    # Normalize spaces around rule separators but retain grouping inside amounts.
    return re.sub(r"(?<=\d)([\u00a0\u202f])(?=[\u061c\u200e\u200f]*\d)|\s+",
                  lambda m: m[1] or " ", text.strip())


def _make_rule(wrong: str, right: str) -> tuple[tuple[str, ...], _Rule] | None:
    """The rule and its lookup key; None for a rule that must not be applied."""
    wrong, right = _clean(wrong), _clean(right)
    folded, target = _fold(wrong), _fold(right)
    units = folded.units
    if not target.units or wrong == right or not any(map(_is_word, units)):
        return None
    if len(units) == 1 and _is_spaceless(units[0]):
        return None
    inside = frozenset(n for n in folded.half_spaces if 0 < n < len(units))
    return units, _Rule(wrong, right, inside, target.units, units == target.units)


@dataclass
class Rules:
    """Compiled corrections. False when there is nothing to apply."""

    by_key: dict[tuple[str, ...], list[_Rule]] = field(default_factory=dict)
    lengths: dict[str, list[int]] = field(default_factory=dict)  # first letter -> lengths, longest first

    def __bool__(self) -> bool:
        return bool(self.by_key)


class Parsed(NamedTuple):
    rules: Rules
    refused: list[str]  # lines that hold no usable rule


def _split_line(line: str) -> tuple[str, str]:
    if _whole_rule(line):
        wrong, _, right = line.partition(_WHOLE_SEPARATOR)
        return wrong, right
    match = _SEPARATOR.search(line)
    if match:
        return line[:match.start()], line[match.end():]
    wrong, _sep, right = line.replace("\uff1d", "=").partition("=")
    return wrong, right


def _whole_rule(line: str) -> bool:
    return _WHOLE_SEPARATOR in line and "=" not in line and "＝" not in line


def _lines(text: object) -> list[str]:
    if not isinstance(text, str):
        return []
    return [line for line in (_clean(raw) for raw in text.splitlines()) if line]


def parse(text: object) -> Parsed:
    """Read the ``corrections`` setting. A later line wins over an earlier one."""
    rules = Rules()
    refused: list[str] = []
    for line in _lines(text):
        wrong, right = _split_line(line)
        made = _make_rule(wrong, right)
        if made is None:
            refused.append(line)
            continue
        key, rule = made
        if _whole_rule(line):
            rule = rule._replace(whole_run=True)
        same = [old for old in rules.by_key.get(key, []) if old.wrong != rule.wrong]
        rules.by_key[key] = [rule, *same]
    for key in rules.by_key:
        lengths = rules.lengths.setdefault(key[0], [])
        if len(key) not in lengths:
            lengths.append(len(key))
    for lengths in rules.lengths.values():
        lengths.sort(reverse=True)
    return Parsed(rules, refused)


def add_rule(text: object, wrong: str, right: str, *, whole_run: bool = False) -> str | None:
    """*text* with one more rule; None when the rule cannot be kept.

    An older line for the same wrong spelling is replaced, and so is the exact opposite of
    the new rule: kept together, the two would swap both spellings. Every other line, also
    one that holds no usable rule, stays as it was.
    """
    wrong, right = _clean(wrong), _clean(right)
    line = wrong + (_WHOLE_SEPARATOR if whole_run else " = ") + right
    if _make_rule(wrong, right) is None or _split_line(line) != (wrong, right):
        return None
    kept = []
    for old in _lines(text):
        old_wrong, old_right = map(_clean, _split_line(old))
        if old_wrong != wrong and (old_wrong, old_right) != (right, wrong):
            kept.append(old)
    return "\n".join([*kept, line])


def remember(live: dict[str, Any], spellings: Iterable[str], right: str, *, whole_run: bool = False) -> list[str]:
    """Add "spelling = right" rules to config.json and to the running app's *live* config.

    Returns the lines that were added. The file is changed in one transaction, so rules
    saved by another window stay. Raises OSError when the file cannot be written.
    """
    added: list[str] = []
    text = ""

    def change(settings: dict[str, Any]) -> None:
        nonlocal text
        text = settings.get(CONFIG_KEY)
        text = text if isinstance(text, str) else ""
        for wrong in spellings:
            longer = add_rule(text, wrong, right, whole_run=whole_run)
            if longer is not None:
                text = longer
                added.append(longer.rsplit("\n", 1)[-1])
        settings[CONFIG_KEY] = text

    config.update_config(change)
    live[CONFIG_KEY] = text
    baseline = live._config_baseline if isinstance(live, config.LoadedConfig) else None
    if baseline is not None:
        baseline[CONFIG_KEY] = text  # already on disk: the app's next save must not repeat it
    return added


def whole_spelling(text: str, start: int, end: int) -> str | None:
    """How *text* spells the words of ``text[start:end]``; None when it cuts a word."""
    folded = _fold(text)
    units = [n for n in range(len(folded.units))
             if folded.starts[n] < end and folded.ends[n] > start and folded.units[n] != " "]
    if (not units or folded.starts[units[0]] < start or folded.ends[units[-1]] > end
            or not _whole(folded.units, units[0], units[-1])):
        return None
    return text[folded.starts[units[0]]:folded.ends[units[-1]]]


Edit = tuple[int, int, str]


def _accepts(rule: _Rule, original: str, inside: frozenset[int]) -> bool:
    if rule.spelling_only:
        return original == rule.wrong
    # A half-space may be missing on one side, but never stand somewhere else.
    return inside <= rule.half_spaces or rule.half_spaces <= inside


def _corrected_span(units: tuple[str, ...], at: int, key: tuple[str, ...], rule: _Rule) -> int:
    """End of an occurrence of the right text around this match; 0 when there is none.

    "Smith = John Smith" must not turn a correct "John Smith" into "John John Smith".
    """
    target = rule.right_units
    if rule.spelling_only:
        return 0
    for offset in range(len(target) - len(key) + 1):
        begin = at - offset
        if begin >= 0 and target[offset:offset + len(key)] == key and (
                units[begin:begin + len(target)] == target):
            return begin + len(target)
    return 0


def internal_joiner(units: tuple[str, ...], index: int) -> bool:
    """An apostrophe or hyphen between word characters belongs to the spelling."""
    return (0 < index < len(units) - 1 and (units[index] in _HYPHENS or units[index] in ("'", "’"))
            and _is_word(units[index - 1]) and _is_word(units[index + 1]))


def _whole_run(units: tuple[str, ...], at: int, end: int) -> bool:
    # Viewer proposals have no per-occurrence review. Even in unsegmented
    # scripts, require a visible boundary on both sides of each replacement.
    return all(not _is_word(units[i]) and not internal_joiner(units, i)
               for i in (at - 1, end) if 0 <= i < len(units))


def find_edits(text: str, rules: Rules) -> list[Edit]:
    """The ``(start, end, replacement)`` spans of *text* to change, in order."""
    edits: list[Edit] = []
    if not rules:
        return edits
    folded = _fold(text)
    units = folded.units
    at = 0
    while at < len(units):
        step = 1
        for length in rules.lengths.get(units[at], ()):
            key = units[at:at + length]  # shorter than length at the end of the text
            candidates = rules.by_key.get(key) if len(key) == length else None
            if candidates is None or not _whole(units, at, at + length - 1):
                continue
            begin, end = folded.starts[at], folded.ends[at + length - 1]
            original = text[begin:end]
            inside = frozenset(n - at for n in folded.half_spaces if at < n < at + length)
            exact_first = sorted(candidates, key=lambda rule: rule.wrong != original)
            rule = next((r for r in exact_first if _accepts(r, original, inside)
                         and (not r.whole_run or _whole_run(units, at, at + length))), None)
            if rule is None:
                continue
            step = length
            correct_until = _corrected_span(units, at, key, rule)
            if correct_until:
                step = max(length, correct_until - at)
            elif original != rule.right:
                edits.append((begin, end, rule.right))
            break
        at += step
    return edits


def _apply(text: str, edits: Iterable[Edit]) -> str:
    parts: list[str] = []
    last = 0
    for begin, end, right in edits:
        parts += (text[last:begin], right)
        last = end
    parts.append(text[last:])
    return "".join(parts)


def correct_text(text: str, rules: Rules) -> tuple[str, int]:
    """*text* with the corrections applied once, and how many places changed."""
    edits = find_edits(text, rules)
    return (_apply(text, edits), len(edits)) if edits else (text, 0)


def _word_spans(text: str, words: list[Any]) -> list[tuple[int, int]] | None:
    """Where each word record stands in *text*; None unless the records spell it."""
    spans: list[tuple[int, int]] = []
    at = 0
    for word in words:
        label = str(word["word"]).strip()
        while at < len(text) and text[at].isspace():
            at += 1
        if not label or not text.startswith(label, at):
            return None
        spans.append((at, at + len(label)))
        at += len(label)
    return None if text[at:].strip() else spans


def _spread(tokens: list[str], group: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Time records for *tokens* inside the time of the words they replace."""
    if len(tokens) == len(group):
        return [{**word, "word": token} for word, token in zip(group, tokens)]
    start = float(group[0]["start"])
    end = max(start, float(group[-1]["end"]))
    if not (math.isfinite(start) and math.isfinite(end)):
        raise ValueError("word time is not finite")
    base = dict(group[0])
    if "probability" in base:
        # As sure as the least sure word that was heard here.
        base["probability"] = min(float(word.get("probability", 0.0)) for word in group)
    total = sum(map(len, tokens))
    records = []
    done = 0
    begin = start
    for token in tokens:
        done += len(token)
        stop = end if done == total else min(end, start + (end - start) * done / total)
        records.append({**base, "word": token, "start": begin, "end": stop})
        begin = stop
    return records


def _correct_words(text: str, words: list[Any], edits: list[Edit]) -> list[dict[str, Any]] | None:
    """The word records of the corrected text; None when they cannot be kept."""
    try:
        spans = _word_spans(text, words)
        if spans is None:
            return None
        # (first word, last word, edits): two edits in one word are one group.
        groups: list[tuple[int, int, list[Edit]]] = []
        word = 0
        for edit in edits:
            while spans[word][1] <= edit[0]:
                word += 1
            first = last = word
            while last + 1 < len(spans) and spans[last + 1][0] < edit[1]:
                last += 1
            if groups and first <= groups[-1][1]:
                first, _last, earlier = groups.pop()
                groups.append((first, last, [*earlier, edit]))
            else:
                groups.append((first, last, [edit]))
            word = last
        result: list[dict[str, Any]] = []
        kept = 0
        for first, last, own in groups:
            begin, end = spans[first][0], spans[last][1]
            changed = _apply(text[begin:end], [(b - begin, e - begin, right) for b, e, right in own])
            result += words[kept:first]
            result += _spread(changed.split(), words[first:last + 1])
            kept = last + 1
        return result + words[kept:]
    except (KeyError, TypeError, ValueError, OverflowError, IndexError):
        return None  # damaged records: the corrected line is kept without word times


def correct_segments(segments: list[dict[str, Any]], rules: Rules) -> tuple[list[dict[str, Any]], int]:
    """New segment list with the corrections applied, and how many places changed.

    The input is never changed. An untouched segment is passed on as the same object; a
    corrected one keeps the recognised line in ``recognized_text``. Its word times are
    kept when they can follow the change, otherwise that one line loses them.
    """
    result: list[dict[str, Any]] = []
    count = 0
    for segment in segments:
        text = segment.get("text") if isinstance(segment, Mapping) else None
        edits = find_edits(text, rules) if isinstance(text, str) else []
        if not isinstance(text, str) or not edits:
            result.append(segment)
            continue
        count += len(edits)
        changed = {**segment, "text": _apply(text, edits)}
        changed.setdefault(RECOGNIZED_KEY, text)
        words = segment.get("words")
        if isinstance(words, list) and words:
            records = _correct_words(text, words, edits)
            if records is not None:
                changed["words"] = records
            if records is None or not words_match_text(changed):
                del changed["words"]
        result.append(changed)
    return result, count
