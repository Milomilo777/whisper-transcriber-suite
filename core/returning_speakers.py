"""Explicit project voices. No global profiles, media references or automatic edits."""
from __future__ import annotations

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
    conflict: bool = False


def plan(rows: list[dict]) -> tuple[dict[str, Label], list[dict]]:
    """Cover the timeline, never extrapolating to a skipped or overlapping cue."""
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
        label.lines.add(i)
        label.seconds += row["end"] - row["start"]
        words = row.get("words")
        if words is None:
            words = []
        if (i in blocked or not isinstance(words, list)
                or any(not isinstance(w, dict) or w.get("speaker") not in (None, "", name) for w in words)):
            label.conflict = True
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
        for j in range(count):
            label.samples[len(spans)] = tuple(range(first, i+1))
            spans.append(dict(start=start+(end-start)*j/count, end=end if j+1 == count else start+(end-start)*(j+1)/count))
    return labels, spans


@dataclass
class Decision:
    key: int | None
    lines: set[int]
    mixed: bool
    vector: Vector | None
    previews: list[int]


def assess(label: Label, pairs: list[Pair | None], bank: dict[int, Vector]) -> Decision:
    """Two independent windows minimum. A split cue needs every part."""
    if label.conflict:
        return Decision(None, set(), True, None, list(label.samples))
    hits: dict[int, int] = {}
    anchor = None
    vector = None
    for i in label.samples:
        if (pair := pairs[i]) is None:
            continue
        key = match(pair, bank)
        if key is not None:
            hits[i] = key
        if vector is None and (vector := reference(pair)) is not None:
            anchor = i

    rivals = len(set(hits.values())) > 1
    mixed = rivals or bool(hits and len(hits) < len(label.samples))
    key = next(iter(hits.values())) if not rivals and len(hits) >= 2 else None
    lines: set[int] = set()
    if key is not None:
        for i in hits:
            lines.update(label.samples[i])
        for i in label.samples.keys() - hits.keys():
            lines.difference_update(label.samples[i])
        mixed |= lines != label.lines
    previews = [i for i in hits if lines.issuperset(label.samples[i])]
    # A repeated clip (for example, the show's intro) is only one observation.
    if not previews or all(pairs[i] == pairs[previews[0]] for i in previews):
        lines.clear()
        previews = list(label.samples)
    elif len(previews) > 2:
        previews.insert(1, previews.pop())
    if vector is not None and anchor is not None and not hits:
        # The stored reference is the first preview. Require independent
        # corroboration, as far away from it as the clean samples permit.
        other = next((i for i in reversed(previews) if pairs[i] != pairs[anchor]
                      and (probe := pairs[i]) is not None and match(probe, {1: vector}) == 1), None)
        mixed |= any((candidate := pairs[i]) is not None and reference(candidate) is not None
                     and match(candidate, {1: vector}) is None for i in previews)
        if other is None or mixed:
            vector = None
        else:
            previews = [anchor, other]
    else:
        vector = None
    return Decision(key if lines else None, lines, mixed, vector, previews)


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
    if len(pairs) != len(rows):
        raise ValueError
    return [None if pair is None else (_unit(pair[0]), _unit(pair[1])) for pair in pairs]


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
            if not signal_ok(part.tolist()):
                return None
            stream_in = extractor.create_stream()
            stream_in.accept_waveform(16000, part)
            stream_in.input_finished()
            halves.append(_unit(list(extractor.compute(stream_in))))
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
