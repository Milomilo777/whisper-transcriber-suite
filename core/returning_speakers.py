"""Explicit project voices. No global profiles, media references or automatic edits."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
from threading import Event
import time
import unicodedata

from . import _proc, diarization, voiceprint
from .config import user_data_dir
from .paths import bundled_binary

_MODEL = "357a834f702b80161e5b981182c038e18553c1f2ca752ed6cec2052365d4129b"
_SCOPE = "cam++/1/" + _MODEL + "/"
_LIMIT = 2048
Vector = list[float]
Pair = tuple[Vector, Vector]
Catalog = dict[str, list[voiceprint.EnrolledVoice]]


def database() -> Path:
    path = (user_data_dir() / "project-speakers.db").resolve()
    if str(path).startswith("//") or path.name != "project-speakers.db":
        raise ValueError
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
            raise ValueError
    from . import embedded_subtitles
    parent = next(p for p in path.parents if p.exists())
    if not embedded_subtitles.local_video_or_subtitle(parent, directory=True):
        raise ValueError
    if path.exists() and not embedded_subtitles.local_video_or_subtitle(path):
        raise ValueError
    return path


def _open() -> sqlite3.Connection:
    db = voiceprint._open_db(database())
    try:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS project_name ON voices(source,name)")
        return db
    except Exception:
        db.close()
        raise


def catalog() -> Catalog:
    result: Catalog = {}
    if database().exists():
        with closing(_open()) as db:
            for row in voiceprint.list_voices(conn=db):
                if row.source.startswith(_SCOPE):
                    result.setdefault(row.source[len(_SCOPE):], []).append(row)
    return result


def valid(text: str) -> bool:
    return (0 < len(text) <= 64 and text.strip() == text and text.splitlines() == [text]
            and any(c.isalnum() for c in text)
            and not any(c in "/\\:" or (unicodedata.category(c).startswith("C") and c not in "\u200c\u200d")
                        for c in text))


def remember(project: str, name: str, vector: Vector) -> voiceprint.EnrolledVoice:
    if not valid(project) or not valid(name):
        raise ValueError
    # Keep the float32 representation a later read will observe.
    stored = voiceprint._blob_to_vector(voiceprint._vector_to_blob(_unit(vector)), 512)
    with closing(_open()) as db:
        key = voiceprint.enrol_with_vector(name, stored, conn=db, source=_SCOPE + project)
    return voiceprint.EnrolledVoice(key, name, stored, _SCOPE + project)


def forget(project: str, row_id: int) -> None:
    with closing(_open()) as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM voices WHERE id=? AND source=?", (row_id, _SCOPE + project)).fetchone():
            raise ValueError
        voiceprint.delete_voice(row_id, conn=db)


def _unit(vector: Vector) -> Vector:
    length = math.hypot(*vector)
    if len(vector) != 512 or not 0 < length < math.inf:
        raise ValueError
    return [x / length for x in vector]


def _dot(a: Vector, b: Vector) -> float:
    return sum(x*y for x, y in zip(a, b, strict=True))


def reference(pair: Pair) -> Vector | None:
    a, b = map(_unit, pair)
    if _dot(a, b) < .50:
        return None
    return _unit([x+y for x, y in zip(a, b)])


def match(pair: Pair, bank: dict[int, Vector]) -> int | None:
    a, b = map(_unit, pair)
    if not bank or _dot(a, b) < .30:
        return None
    # Both halves must independently agree, including the margin over every rival.
    try:
        bank = {k: _unit(v) for k, v in bank.items()}
    except ValueError:
        return None  # A damaged rival cannot be safely ignored.
    winners = []
    for half in (a, b):
        scores = sorted(((_dot(half, v), key) for key, v in bank.items()), reverse=True)
        score, winner = scores[0]
        if score < .50 or (len(scores) > 1 and score - scores[1][0] < .10):
            return None
        winners.append(winner)
    return winners[0] if winners[0] == winners[1] else None


@dataclass
class Label:
    seconds: float = 0.
    lines: set[int] = field(default_factory=set)
    samples: dict[int, tuple[int, ...]] = field(default_factory=dict)
    times: dict[int, float] = field(default_factory=dict)
    start: float = math.inf
    end: float = 0.


def plan(rows: list[dict]) -> tuple[dict[str, Label], list[dict]]:
    """Keep every labelled cue. Only clean spans can contribute evidence."""
    labels: dict[str, Label] = {}
    spans: list[dict] = []
    blocked: set[int] = set()
    last = prior_end = 0.
    for i, row in enumerate(rows):
        a, b = row.get("start"), row.get("end")
        if (not isinstance(a, (float, int)) or not isinstance(b, (float, int))
                or isinstance(a, bool) or isinstance(b, bool) or not last <= a < b <= 1e9):
            raise ValueError
        if a < prior_end:
            blocked.update((i-1, i))
        last, prior_end = a, max(b, prior_end)

    first = 0
    previous = ""
    for i, row in enumerate(rows):
        name = row.get("speaker")
        if not isinstance(name, str) or not name.strip():
            previous = ""
            continue
        name = name.strip()
        label = labels.setdefault(name, Label())
        label.start = min(label.start, row["start"])
        label.end = max(label.end, row["end"])
        label.lines.add(i)
        label.seconds += row["end"] - row["start"]
        words = row.get("words")
        if words is None:
            words = []
        if (i in blocked or not isinstance(words, list)
                or any(not isinstance(w, dict) or w.get("speaker") not in (None, "", name) for w in words)):
            previous = ""
            continue
        if previous != name or row["start"] - rows[i-1]["end"] > .25:
            first = i
        start, end = rows[first]["start"], row["end"]
        if end-start < 4:
            previous = name
            continue
        previous = ""
        count = math.ceil((end-start)/8)
        if len(spans)+count > _LIMIT:
            raise OverflowError
        # A mixed decision must never credit a reply between the two
        # measured slices. A split group still needs every window to agree.
        step = (end-start)/(2*count)
        heard = tuple(n for n in range(first, i+1)
                      if (rows[n]["start"]-start) % step < 2
                      or rows[n]["end"] > start + (1 + int((rows[n]["start"]-start)/step))*step)
        for j in range(count):
            label.times[len(spans)] = start+(end-start)*(j+.5)/count
            label.samples[len(spans)] = heard
            spans.append(dict(start=start+(end-start)*j/count, end=end if j+1 == count else start+(end-start)*(j+1)/count))
    return labels, spans


@dataclass
class Decision:
    key: int | None
    lines: set[int]
    mixed: bool
    vector: Vector | None
    previews: list[int]


_FAR = .50
_SHARE = .10
_SPREAD = 1/3


def assess(label: Label, pairs: list[Pair | None], bank: dict[int, Vector]) -> Decision:
    """Vote on independent samples. Only mixed labels need line-by-line proof."""
    previews = list(label.samples)
    probes = {i: pair for i in previews if (pair := pairs[i]) is not None}
    # Count a repeated clip once, but retain all its occurrences for edits.
    unique: dict[tuple[float, ...], int] = {}
    source = {i: unique.setdefault((*a, *b), i) for i, (a, b) in probes.items()}
    votes = {i: probes[i] for i in unique.values()}
    hits = {i: k for i, p in votes.items() if (k := match(p, bank)) is not None}
    key = Counter(hits.values()).most_common(1)[0][0] if hits else None
    anchor = vector = None
    if not hits:
        # Enrol a real, playable sample near the centre of this label.
        refs = {i: v for i, p in votes.items() if (v := reference(p)) is not None}
        if not refs:
            return Decision(None, set(), False, None, previews)
        centre = [sum(column, 0.) for column in zip(*refs.values())]
        anchor = max(refs, key=lambda i: round(_dot(refs[i], centre), 12))
        vector = refs[anchor]
        hits = {i: 0 for i, p in votes.items() if match(p, {0: vector}) is not None}

    agreed = [i for i in hits if key is None or hits[i] == key]

    def direction(indices: list[int]) -> Vector:
        return _unit(list(map(sum, zip(*(half for i in indices for half in probes[i])))))

    main = direction(agreed)
    # Each probe contributes four seconds. Missing audio supplies no vote.
    supporters = set(agreed)
    against = sum(i in hits or max(_dot(half, main) for half in p) < _FAR
                  for i, p in votes.items() if i not in supporters)
    mixed = against >= _SHARE * len(votes)
    if anchor is not None and len(agreed) >= 2:
        # A central sample can match two different voices. Compare the
        # groups nearest and farthest from an outlier, in any time order.
        extreme = min((h for i in agreed for h in votes[i]), key=lambda h: _dot(main, h))
        ranked = sorted(agreed, key=lambda i: sum(_dot(extreme, h) for h in votes[i]))
        size = len(ranked)//2
        mixed |= _dot(direction(ranked[:size]), direction(ranked[-size:])) < _FAR
    agreed = [i for i in probes if source[i] in supporters]
    lines: set[int] = set()
    if mixed and key is not None:
        for i in agreed:
            lines.update(label.samples[i])
        for i in label.samples.keys() - set(agreed):
            lines.difference_update(label.samples[i])
        agreed = [i for i in agreed if lines.issuperset(label.samples[i])]

    # Repeated audio counts once. A short run at one end cannot name the file.
    times = label.times
    last = next((i for i in reversed(agreed) if source[i] != source[agreed[0]]), None)
    if last is None:
        return Decision(None, set(), mixed, None, previews)
    if not mixed:
        # A single replay cannot supply the only late evidence.
        cutoff = times[agreed[0]] + _SPREAD * (label.end - label.start) - 4
        late = {source[i] for i in agreed if times[i] >= cutoff}
        if times[last] < cutoff or (times[source[last]] < cutoff and len(late) < 2):
            return Decision(None, set(), False, None, previews)
    if anchor is not None:
        other = max((i for i in agreed if probes[i] != probes[anchor]),
                    key=lambda i: abs(times[i]-times[anchor]))
        return Decision(None, set(), mixed, None if mixed else vector, [anchor, other])
    agreed.remove(last)
    agreed.insert(1, last)
    return Decision(key, lines if mixed else label.lines.copy(), mixed, None, agreed)


def suggest(label: Label, pairs: list[Pair | None], bank: dict[int, Vector]) -> Decision:
    """A vote nominates a name. Every named line must independently support it."""
    vote = assess(label, pairs, bank)
    if vote.key is None:
        return vote
    import numpy as np

    def agreeing(samples: list[int]) -> list[int]:
        """Two voices can both match a central profile. Leave out the turns that
        contradict most others until none do, then ask for a clear majority.
        Equal contradiction does not show which turn is the guest: drop both."""
        turns = np.asarray([_unit(list(map(sum, zip(*map(_unit, pair))))) for i in samples
                            if (pair := pairs[i]) is not None]).reshape(-1, 512)
        clash = turns @ turns.T < _FAR
        count = clash.sum(axis=1)
        alive = np.ones(len(turns), bool)
        while len(turns) and count.max() > 0:
            worst = count == count.max()
            alive &= ~worst
            count = np.where(alive, count - clash[:, worst].sum(axis=1), 0)
        return [i for i, good in zip(samples, alive) if good] if alive.sum() * 3 > len(turns) * 2 else []

    proven = [i for i in label.samples if (pair := pairs[i]) is not None and match(pair, bank) == vote.key]
    if (not vote.mixed and len(proven) == len(label.samples) and len(agreeing(proven)) == len(proven)
            and {n for i in proven for n in label.samples[i]} == label.lines):
        return vote
    # Otherwise name only the lines whose own voice proves it. A sample over
    # several cues cannot tell which of them it heard. One line is no pattern.
    kept = agreeing([i for i in proven if len(label.samples[i]) == 1])
    lines = {n for i in kept for n in label.samples[i]}
    for i in label.samples.keys() - set(kept):
        lines.difference_update(label.samples[i])
    kept = [i for i in kept if lines.issuperset(label.samples[i])]
    if len(lines) < 2:
        return Decision(None, set(), True, None, list(label.samples))
    return Decision(vote.key, lines, True, None, kept)


def analyse(source: str, rows: list[dict], cancel: Event) -> list[Pair | None]:
    """Bound native work and keep child diagnostics out of the application log."""
    if cancel.is_set():
        raise InterruptedError
    spans = [(row["start"], row["end"]) for row in rows]
    request = json.dumps({"audio_path": os.path.abspath(source), "voice_windows": spans}) + "\n"
    deadline = time.monotonic() + max(90, len(spans))
    with subprocess.Popen(diarization._worker_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, encoding="utf-8", cwd=Path(__file__).resolve().parents[1],
                          **_proc.new_session_kwargs()) as child:
        try:
            data: str | None = request
            while not cancel.is_set() and time.monotonic() < deadline:
                try:
                    output, _ = child.communicate(data, timeout=.2)
                    break
                except subprocess.TimeoutExpired:
                    data = None
            else:
                raise InterruptedError
        finally:
            if child.poll() is None:
                _proc.kill_process_tree(child, force=True)
    if child.returncode or cancel.is_set():
        raise ValueError
    pairs = json.loads(output)["pairs"]
    if not isinstance(pairs, list) or len(pairs) != len(rows):
        raise ValueError
    # Sample indices are shared with the speaker labels. Never shift a later vote.
    results: list[Pair | None] = []
    for pair in pairs:
        if (isinstance(pair, list) and len(pair) == 2
                and all(isinstance(v, list) and all(type(x) in (int, float) for x in v) for v in pair)):
            try:
                results.append((_unit(pair[0]), _unit(pair[1])))
                continue
            except (ValueError, OverflowError):
                pass
        results.append(None)
    return results


def signal_ok(samples: Vector) -> bool:
    # A silent or constant input can still produce a repeatable model output.
    return max(samples) - min(samples) > .001


def extract(source: str, spans: list[list[float]]) -> list[Pair | None]:
    """Only in the isolated Sherpa process. No temporary audio on disk."""
    import numpy as np
    import sherpa_onnx  # type: ignore[import-untyped]

    model = diarization._model_path(diarization.EMBEDDING_MODEL)
    with open(model, "rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != _MODEL:
            raise ValueError
    if not 1 <= len(spans) <= _LIMIT:
        raise ValueError
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=model, num_threads=1))
    def embed(x: np.ndarray) -> Pair | None:
        halves = []
        for part in np.array_split(x, 2):
            # Match the two-second inputs used to calibrate the frozen scores.
            part = part[:32000]
            if not signal_ok(part.tolist()):
                return None
            stream_in = extractor.create_stream()
            stream_in.accept_waveform(16000, part)
            stream_in.input_finished()
            try:
                halves.append(_unit(list(extractor.compute(stream_in))))
            except (TypeError, ValueError, OverflowError):
                return None  # An unusable half supplies no evidence for this window.
        return halves[0], halves[1]

    # Amortise seeks and process startup without buffering the recording.
    prior = 0.
    for start, end in spans:
        if not (prior <= start < end < math.inf and 4 <= end - start <= 8):
            raise ValueError
        prior = end
    pairs: list[Pair | None] = []
    with ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 1)) as pool:
        while len(pairs) < len(spans):
            i = len(pairs)
            start, end = spans[i]
            j = i+1
            while j < len(spans) and spans[j][1]-start <= 90:
                end = spans[j][1]
                j += 1
            audio = subprocess.run(
                [bundled_binary("ffmpeg"), "-v", "error", "-protocol_whitelist", "file",
                 "-ss", f"{start:.6f}", "-i", os.path.abspath(source), "-map", "0:a:0",
                 "-t", f"{end-start:.6f}", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                check=True, timeout=15, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            x = np.frombuffer(audio.stdout, dtype="<f4")
            if abs(len(x) - round((end-start)*16000)) > 2:
                pairs.extend([None] * (j-i))
                continue
            pairs.extend(pool.map(embed, (x[round((a-start)*16000):round((b-start)*16000)]
                                          for a, b in spans[i:j])))
    return pairs
