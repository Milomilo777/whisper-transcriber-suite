"""Long Text to Voice jobs, written piece by piece.

A long text is split at sentence boundaries into pieces (:func:`split_text`).
Each finished piece is written as its own WAV file into a work folder next to
the final file, and a small progress file records which pieces are done. A
job that is cancelled, crashes or loses power therefore continues where it
stopped: the next run with the same text, voice and speed (:func:`job_key`)
skips the finished pieces. The final file is joined from the pieces only at
the end, tagged as AI-generated and checked; only then are the pieces removed
(finished work is on disk before anything reports "done").

Layout, under ``core.tts_plan.output_root()``::

    job-<key>/output.wav                      the final file (after the join)
    job-<key>/output.parts/progress.json      which pieces are done
    job-<key>/output.parts/piece-0001.wav     one WAV per finished piece

Tk-free and engine-free: :func:`run` takes a ``speak(text, path, progress)``
function from the caller (the tab wraps Kokoro or the OmniVoice worker).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Callable, Generator

from . import synthetic_audio, tts_plan
from ._checkpoint import _strict_sync

logger = logging.getLogger(__name__)

#: Largest piece (characters, outer spaces not counted) per engine. Kokoro
#: is fast (a 2,000-character piece is about two minutes of speech and a
#: minute or two of compute on a CPU). OmniVoice on a CPU needs about 20 s
#: per second of speech, so its pieces stay short: a crash or a Cancel loses
#: at most one piece (500 characters, about 30 s of speech).
PIECE_CHARS = {"kokoro": 2000, "tinyava": 95, "omnivoice": 500}

#: Unfinished job folders are kept this long after their last finished piece
#: (finished outputs follow ``core.voice_clone.SCRATCH_MAX_AGE_DAYS``).
UNFINISHED_MAX_AGE_DAYS = 30.0

PARTS_DIR = "output.parts"
PROGRESS_FILE = "progress.json"
OUTPUT_FILE = "output.wav"
#: Written once the joined file is checked and on disk: the next Generate
#: with the same text, voice and speed reuses output.wav instead of
#: speaking everything again.
FINISHED_FILE = "finished.json"
LOCK_FILE = ".lock"
#: A clone job's own copies of its reference clips (ref-1.wav, ...).
REFERENCES_DIR = "references"
_PROGRESS_VERSION = 1
_COPY_FRAMES = 1 << 16
_MAX_RIFF_BYTES = 0xFFFFFFFF


# ------------------------------------------------------------------ splitting

# Sentence ends: final punctuation (Latin, Arabic, Devanagari, Urdu,
# Ethiopic, ...) plus closing quotes/brackets, followed by spaces; CJK
# full-width ends need no space; a line break always ends a segment.
_SENTENCE_END = re.compile(
    "(?:[.!?\u2026\u203c\u2047-\u2049\u061f\u0964\u0965\u06d4\u1362\u1367]+"
    "[\"'\u201d\u2019\u00bb)\\]}]*\\s+"
    "|[\u3002\uff01\uff1f]+[\"'\u201d\u2019\u300d\u300f)\uff09]*\\s*"
    "|\\n\\s*)"
)
# Clause punctuation a long sentence may be cut after.
_CLAUSE_END = re.compile("[,;:\u060c\u061b\u3001\uff0c\uff1b](?=\\s)|[\u3001\uff0c\uff1b]")


def _segments(text: str) -> "list[str]":
    """*text* cut after every sentence end; joining them gives *text* back."""
    out: list[str] = []
    start = 0
    for m in _SENTENCE_END.finditer(text):
        if m.end() > start:
            out.append(text[start:m.end()])
            start = m.end()
    if start < len(text):
        out.append(text[start:])
    return out


def _continues_cluster(ch: str) -> bool:
    """True for a character that belongs to the one before it (a combining
    mark, a joiner, a variation selector, an emoji skin tone, a Hangul vowel
    or final jamo): a piece never starts with one."""
    cp = ord(ch)
    return (unicodedata.category(ch) in ("Mn", "Mc", "Me")
            or ch in ("\u200c", "\u200d")
            or 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF
            or 0x1F3FB <= cp <= 0x1F3FF or 0x1160 <= cp <= 0x11FF
            or 0xD7B0 <= cp <= 0xD7FF)


def _joins_next(ch: str) -> bool:
    """True for a character that binds the NEXT one to it (a virama, which
    forms a conjunct, a zero-width joiner, or a Thai/Lao leading vowel,
    which is written before the consonant it is spoken after): no cut
    right after it."""
    return (ch == "\u200d" or unicodedata.combining(ch) == 9
            or ch in _LEADING_VOWELS)


# Thai and Lao vowels written before their consonant (Thai sara e, ae, o,
# ai maimuan, ai maimalai; the same five in Lao): a syllable starts here.
_LEADING_VOWELS = frozenset("\u0e40\u0e41\u0e42\u0e43\u0e44\u0ec0\u0ec1\u0ec2\u0ec3\u0ec4")
# Thai and Lao vowels written after their consonant without being a
# combining mark (sara a, sara aa, sara am, lakkhangyao; Lao a, aa, am):
# a piece never starts with one.
_FOLLOWING_VOWELS = frozenset("\u0e30\u0e32\u0e33\u0e45\u0eb0\u0eb2\u0eb3")


def _hard_cut(rest: str, lead: int, limit: int, *, legacy: bool = False) -> int:
    """The last position in (lead, limit] to cut a run with no space at.

    Thai and Lao are written without spaces between words, so the best cut
    is right before a leading vowel in the second half of the window (a
    syllable surely starts there). Next best splits no cluster, conjunct or
    syllable; then one that at least starts no piece with a mark; else
    *limit* (nothing but marks).
    """
    def adjacent(ch: str) -> bool:
        return ch.isdecimal() or ch in "_.,:+/-" or (ch.isascii() and ch.isalpha())

    def clean(i: int) -> bool:
        # A per-piece number reader needs the whole amount, including
        # context that distinguishes a decimal, a sign or an identifier.
        left, right = rest[i - 1], rest[i]
        if not legacy:
            if ((left.isdecimal() and adjacent(right))
                    or (right.isdecimal() and adjacent(left))
                    or (left in ".," and i >= 2 and rest[i - 2].isdecimal()
                        and right.isascii() and (right.isalnum() or right == "_"))):
                return False
        return (not _continues_cluster(rest[i]) and rest[i] not in _FOLLOWING_VOWELS
                and not _joins_next(rest[i - 1]) and not _flag_second_half[i - lead])

    # Two regional indicators form one emoji flag: the second half of a pair
    # (an odd offset into a run of them) never starts a piece.
    _flag_second_half = [False] * (limit - lead + 1)
    run = 0
    if 0x1F1E6 <= ord(rest[lead]) <= 0x1F1FF:
        j = lead
        while j > 0 and 0x1F1E6 <= ord(rest[j - 1]) <= 0x1F1FF:
            j -= 1
        run = lead - j  # indicators before the window, still pairing up
    for k in range(lead, limit + 1):
        run = run + 1 if 0x1F1E6 <= ord(rest[k]) <= 0x1F1FF else 0
        _flag_second_half[k - lead] = run > 0 and run % 2 == 0

    for i in range(limit, max(lead, limit - (limit - lead) // 2), -1):
        if rest[i] in _LEADING_VOWELS and clean(i):
            return i
    for i in range(limit, lead, -1):
        if clean(i):
            return i
    for i in range(limit, lead, -1):
        if not _continues_cluster(rest[i]) and not _flag_second_half[i - lead]:
            return i
    return limit


def _split_long(seg: str, max_chars: int, *, legacy: bool = False) -> "list[str]":
    """Cut one over-long segment after clause punctuation, else after a
    space, else (no space at all) at *max_chars* without splitting a
    character from its marks."""
    out: list[str] = []
    rest = seg
    while len(rest.strip()) > max_chars:
        lead = len(rest) - len(rest.lstrip())
        limit = lead + max_chars  # rest[lead:limit] is the most one piece holds
        cut = 0
        for m in _CLAUSE_END.finditer(rest, lead, limit):
            cut = m.end()
        if not cut:
            for j in range(min(limit, len(rest) - 1), lead, -1):
                if rest[j].isspace():
                    cut = j
                    break
        if not cut:
            cut = _hard_cut(rest, lead, limit, legacy=legacy)
        while cut < len(rest) and rest[cut].isspace():
            cut += 1  # spaces stay with the piece before them
        out.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        out.append(rest)
    return out


def split_text(text: str, max_chars: int, *, legacy: bool = False) -> "list[str]":
    """Split *text* into pieces of at most *max_chars* characters each
    (outer spaces not counted), cut at sentence ends where possible.

    Lossless: ``"".join(split_text(t, n)) == t`` for every text. Spaces stay
    with the piece before them, so no piece is only spaces unless the whole
    text is.
    """
    if max_chars < 1:
        raise ValueError("max_chars must be at least 1")
    parts: list[str] = []
    for seg in _segments(text):
        parts.extend(_split_long(seg, max_chars, legacy=legacy))
    pieces: list[str] = []
    cur = ""
    for part in parts:
        if cur.strip() and part.strip() and len((cur + part).strip()) > max_chars:
            pieces.append(cur)
            cur = part
        else:
            cur += part
    if cur:
        pieces.append(cur)
    return pieces


# ------------------------------------------------------------------ identity


def split_for_engine(engine: str, text: str, voice_key: str = "") -> list[str]:
    if engine == "tinyava":
        from .tts_tinyava import numbers

        text = numbers(text, voice_key)
    return split_text(text, PIECE_CHARS[engine])


def job_key(engine: str, text: str, voice: "dict[str, object]", speed: float) -> str:
    """Identity of a job: the same text, engine, voice settings and speed
    give the same key, so the next run can continue an unfinished job."""
    if engine == "tinyava":
        from .tts_tinyava import price_version

        voice = {**voice, "version": price_version(text)}
    payload = json.dumps(
        {"v": _PROGRESS_VERSION, "engine": engine, "text": text, "voice": voice,
         "speed": round(float(speed), 3), "piece_chars": PIECE_CHARS[engine]},
        sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ the job


@dataclass(frozen=True)
class PieceDone:
    frames: int
    audio_seconds: float
    compute_seconds: float
    sha256: str = ""  # Older progress files only recorded the length.


def _wav_frames(path: Path) -> "tuple[int, tuple[int, int, int]]":
    """Frame count and (channels, sample width, rate) of a WAV file."""
    with wave.open(str(path), "rb") as w:
        return w.getnframes(), (w.getnchannels(), w.getsampwidth(), w.getframerate())


def _complete_wav_frames(path: Path) -> int:
    """Check the header against the last frame before trusting the length."""
    try:
        with wave.open(str(path), "rb") as w:
            frames = w.getnframes()
            if frames <= 0:
                return 0
            w.setpos(frames - 1)
            if len(w.readframes(1)) != w.getnchannels() * w.getsampwidth():
                return 0
            return frames
    except (FileNotFoundError, EOFError, RuntimeError, wave.Error):
        return 0


def _wav_complete(path: Path, frames: int, digest: str = "") -> bool:
    return (frames > 0 and _complete_wav_frames(path) == frames
            and (digest == "" or synthetic_audio.sha256_file(path) == digest))


def has_speech(text: str) -> bool:
    """True when *text* holds a letter or digit: a piece of only
    punctuation (a scene break such as ``***`` or ``---``) makes no sound,
    and the engines fail on it with "produced no audio"."""
    return any(ch.isalnum() for ch in text)


def _fsync_file(path: "str | os.PathLike[str]") -> None:
    with open(path, "rb+") as f:
        _strict_sync(f)


class JobBusy(RuntimeError):
    """Another app instance is speaking (or starting over) this job."""


class JobChanged(RuntimeError):
    """Another window saved a different take after confirmation opened."""


class _JobLock:
    """An OS file lock on one job folder, released when its process ends
    (a crash included), so a stale lock never blocks a job."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fh: "IO[bytes] | None" = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            # Open the reparse point itself, so even a dangling link swapped
            # in after the caller's lstat cannot create a file at its target.
            import ctypes
            from ctypes import wintypes
            import msvcrt

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
            kernel.CreateFileW.restype = wintypes.HANDLE
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int,
                ctypes.c_void_p, wintypes.DWORD]
            handle = kernel.CreateFileW(str(self.path), 0xC0000000, 3, None, 4, 0x00200000, None)
            if handle == wintypes.HANDLE(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                attributes = (wintypes.DWORD * 2)()
                if not kernel.GetFileInformationByHandleEx(handle, 9, attributes, ctypes.sizeof(attributes)):
                    raise ctypes.WinError(ctypes.get_last_error())
                if attributes[0] & 0x400:
                    raise OSError("Job lock is a reparse point")
                fd = msvcrt.open_osfhandle(int(handle), os.O_RDWR | os.O_BINARY)
            except BaseException:
                kernel.CloseHandle(handle)
                raise
        else:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        fh = os.fdopen(fd, "r+b")  # noqa: SIM115 - held open on purpose
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            fh.close()
            raise JobBusy("This text and voice are being spoken in another window of the "
                          "app. Wait for it to finish, or cancel it there.") from e
        self._fh = fh

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass  # closing the file releases it anyway
        fh.close()


def _write_json_atomic(path: Path, data: object) -> None:
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
            _strict_sync(f)
        synthetic_audio._replace_with_retry(tmp, str(path))
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


class Job:
    """One long text, its pieces and which of them are already on disk."""

    def __init__(self, root: "str | os.PathLike[str]", key: str, engine: str,
                 pieces: "list[str]", *, reference_hashes: tuple[str, ...] = ()) -> None:
        if not pieces:
            raise ValueError("a job needs at least one piece")
        self.key = key
        self.reference_hashes = reference_hashes
        self.engine = engine
        self._new_pieces = list(pieces)
        self._set_pieces(self._new_pieces)
        self.folder = Path(root) / f"job-{key[:16]}"
        self.parts_dir = self.folder / PARTS_DIR
        self.progress_path = self.parts_dir / PROGRESS_FILE
        self.output_path = self.folder / OUTPUT_FILE
        self.finished_path = self.folder / FINISHED_FILE
        self.done: dict[int, PieceDone] = {}
        #: True when an earlier run already joined and checked output.wav.
        self.finished = False
        self.finished_audio_seconds = 0.0
        self._lock = _JobLock(self.folder / LOCK_FILE)
        self._lock_depth = 0
        self.read_error: OSError | None = None
        try:
            self._reload()
        except OSError as exc:
            # Planning can explain a sharing error. A writer must recheck
            # under the lock and let any remaining error stop the job.
            self.read_error = exc

    # ---------------------------------------------------------- lock

    @contextlib.contextmanager
    def claimed(self) -> Generator[None, None, None]:
        """Hold this job for this app instance while the block runs; raises
        :class:`JobBusy` when another instance holds it. Taking the lock
        reloads the job from disk: another window may have finished pieces
        (or the whole job) since this one was opened."""
        if self._lock_depth == 0:
            self._lock.acquire()
            try:
                self._reload()
            except BaseException:
                self._lock.release()
                raise
        self._lock_depth += 1
        try:
            yield
        finally:
            self._lock_depth -= 1
            if self._lock_depth == 0:
                self._lock.release()

    # ---------------------------------------------------------- progress

    def piece_path(self, index: int) -> Path:
        return self.parts_dir / f"piece-{index + 1:04d}.wav"

    def _reload(self) -> None:
        if self.pieces is not self._new_pieces:
            self._set_pieces(self._new_pieces)
        self.read_error = None
        self.output_changed = False
        self._revision = ""
        self.done.clear()
        self.finished = False
        self.finished_audio_seconds = 0.0
        self.finished_sha256 = ""
        if not self._load_finished() and not self.output_changed:
            if self.pieces is not self._new_pieces:
                self._set_pieces(self._new_pieces)
            self._load()

    def _piece_hashes(self) -> "list[str]":
        return [_text_hash(p) for p in self.pieces]

    def _set_pieces(self, pieces: list[str]) -> None:
        self.pieces = pieces
        # Scene breaks produce no audio and are left out of the join.
        self.silent = frozenset(i for i, p in enumerate(pieces) if not has_speech(p))
        if len(self.silent) == len(pieces):
            raise ValueError("The text has nothing to speak (no letters or digits).")
        self.units = [0.0 if i in self.silent else tts_plan.speech_units(p)
                      for i, p in enumerate(pieces)]

    def _matches_split(self, hashes: object) -> bool:
        if hashes == self._piece_hashes():
            return True
        # A job saved before numeric boundaries were protected still owns
        # its pieces. Accept only a complete match to that exact old split.
        if self.engine not in PIECE_CHARS:
            return False
        old = split_text("".join(self._new_pieces), PIECE_CHARS[self.engine], legacy=True)
        if hashes != [_text_hash(p) for p in old]:
            return False
        self._set_pieces(old)
        return True

    def _load_finished(self) -> bool:
        """True (and :attr:`finished` set) when an earlier run joined this
        job and its output.wav is still there, whole."""
        try:
            data = json.loads(self.finished_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return False
        except ValueError as e:
            logger.warning("Ignoring an unreadable job marker %s: %s", self.finished_path, e)
            return False
        if (not isinstance(data, dict) or data.get("version") != _PROGRESS_VERSION
                or data.get("key") != self.key or not self._matches_split(data.get("pieces"))):
            return False
        try:
            frames = int(data["frames"])
            seconds = float(data["audio_seconds"])
        except (KeyError, TypeError, ValueError):
            return False
        actual_frames = _complete_wav_frames(self.output_path)
        if not actual_frames:
            return False
        self._revision = str(data.get("revision", ""))
        actual = synthetic_audio.sha256_file(self.output_path)
        if actual_frames != frames or ("sha256" in data and actual != data["sha256"]):
            # A valid recording of another length is not a truncated write.
            self._revision += ":" + actual
            self.output_changed = True
            return False
        self.finished_sha256 = actual
        self.finished = True
        self.finished_audio_seconds = seconds
        return True

    def _load(self) -> None:
        """Take over the finished pieces of an earlier run of this job. A
        piece counts only when the progress file lists it and its WAV file
        is still there, whole, with the recorded length."""
        try:
            data = json.loads(self.progress_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except ValueError as e:
            logger.warning("Ignoring an unreadable job progress file %s: %s", self.progress_path, e)
            return
        if (not isinstance(data, dict) or data.get("version") != _PROGRESS_VERSION
                or data.get("key") != self.key
                or not self._matches_split(data.get("pieces"))):
            return
        done = data.get("done")
        if not isinstance(done, dict):
            return
        self._revision = str(data.get("revision", ""))
        for raw_index, raw in done.items():
            try:
                index = int(raw_index)
                rec = PieceDone(int(raw["frames"]), float(raw["audio_seconds"]),
                                float(raw["compute_seconds"]), raw.get("sha256", ""))
            except (KeyError, TypeError, ValueError):
                continue
            if not 0 <= index < len(self.pieces) or index in self.silent:
                continue
            if _wav_complete(self.piece_path(index), rec.frames, rec.sha256):
                self.done[index] = rec

    def _save(self, done: dict[int, PieceDone] | None = None) -> None:
        self.parts_dir.mkdir(parents=True, exist_ok=True)
        if done is None:
            done = self.done
        revision = uuid.uuid4().hex
        _write_json_atomic(self.progress_path, {
            "revision": revision,
            "version": _PROGRESS_VERSION,
            "key": self.key,
            "engine": self.engine,
            "pieces": self._piece_hashes(),
            "done": {str(i): {"frames": d.frames, "audio_seconds": d.audio_seconds,
                              "compute_seconds": d.compute_seconds, "sha256": d.sha256}
                     for i, d in sorted(done.items())},
            "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })
        self._revision = revision

    def record(self, index: int, compute_seconds: float) -> PieceDone:
        """Mark piece *index* as finished once its WAV file is on disk.
        Raises ``ValueError`` when the file holds no audio."""
        path = self.piece_path(index)
        frames, (_ch, _width, rate) = _wav_frames(path)
        if frames <= 0 or rate <= 0:
            raise ValueError(f"piece {index + 1} produced no audio")
        # On disk before the progress file says so: a power cut must not
        # leave a recorded piece that is only half written.
        _fsync_file(path)
        rec = PieceDone(frames, frames / float(rate), max(0.0, float(compute_seconds)),
                        synthetic_audio.sha256_file(path))
        # Cancellation and error notices count only recoverable pieces.
        self._save({**self.done, index: rec})
        self.done[index] = rec
        return rec

    def pending(self) -> "list[int]":
        if self.finished:
            return []
        return [i for i in range(len(self.pieces))
                if i not in self.done and i not in self.silent]

    def spoken(self) -> "list[int]":
        """The pieces that make sound, in order (the ones the join uses)."""
        return [i for i in range(len(self.pieces)) if i not in self.silent]

    @property
    def done_units(self) -> float:
        return sum(self.units[i] for i in self.done)

    @property
    def done_compute(self) -> float:
        return sum(d.compute_seconds for d in self.done.values())

    @property
    def total_units(self) -> float:
        return sum(self.units)

    def discard(self) -> None:
        """Forget the finished pieces, or the finished file's marker (Start
        over). Raises :class:`JobBusy` while another instance runs the job."""
        # A new attempt can have the very same piece count and duration.
        expected = (self._revision, self.finished, {} if self.finished else self.done.copy())
        with self.claimed():
            if expected != (self._revision, self.finished, self.done):
                raise JobChanged
            # Never hand off to synthesis if it could reload the old pieces.
            try:
                self.parts_dir.lstat()
            except FileNotFoundError:
                pass
            else:
                shutil.rmtree(self.parts_dir)
            try:
                self.finished_path.unlink()
            except FileNotFoundError:
                pass
            self.done.clear()
            self._revision = ""
            self.finished = False
            self.finished_sha256 = ""
            self.output_changed = False
            self._set_pieces(self._new_pieces)

    def reuse_finished(self) -> None:
        """Check the offered recording again and renew its scratch retention."""
        revision, digest = self._revision, self.finished_sha256
        with self.claimed():
            if not self.finished or self._revision != revision or self.finished_sha256 != digest:
                raise JobChanged
            # The sweeper checks descendants. Leave the audio timestamp alone.
            os.utime(self.finished_path, None)

    def keep_references(self, paths: "list[str]") -> "list[str]":
        """Copy the reference clips of a clone job into its folder (once)
        and return the copies, in order. The job key hashes the clips'
        contents, so the copies stand for the same voice; a recorded clip's
        scratch folder is swept after a week and the clip list is not saved
        between sessions, so only these copies let the job continue later."""
        with self.claimed():
            if self.done:
                # An older release could have spoken pieces using a different
                # clip under this key. Do not hide that evidence by replacing it.
                for n, digest in enumerate(self.reference_hashes, 1):
                    for clip in (self.folder / REFERENCES_DIR).glob(f"ref-{n}.*"):
                        if clip.is_symlink() or synthetic_audio.sha256_file(clip) != digest:
                            raise ReferenceChanged("The kept recording changed. Start over to replace it.")
            return stage_references(self.folder / REFERENCES_DIR, paths, self.reference_hashes)

    @contextlib.contextmanager
    def clone_session(self, paths: list[str], restart: bool,
                      cancel: threading.Event) -> Generator[list[str], None, None]:
        """Keep the claim from reference checks through the last spoken piece."""
        expected = (self._revision, self.finished, self.done.copy())
        with self.claimed():
            if restart:
                if self.read_error or expected != (self._revision, self.finished, self.done):
                    raise JobChanged("The saved job changed. Review it again before starting over.")
                if cancel.is_set():
                    raise Cancelled()
                paths = stage_references(self.folder / REFERENCES_DIR, paths, self.reference_hashes)
                if cancel.is_set():
                    raise Cancelled()
                self.discard()
            elif not self.finished:
                paths = self.keep_references(paths)
            yield paths

    def _drop(self, index: int) -> None:
        """Forget piece *index* (damaged on disk) so the next run redoes it."""
        self.done.pop(index, None)
        try:
            self._save()
        except OSError:
            logger.exception("Could not update the job progress file")

    # ---------------------------------------------------------- join

    def join(self, on_joined: "Callable[[Path], None] | None" = None) -> Path:
        """Join every piece into :attr:`output_path`, tag it as AI-generated,
        check its length, and only then remove the pieces. Raises when a
        piece is missing or differs in format; the pieces stay on disk. A
        piece found damaged is forgotten, so the next run speaks it again
        instead of failing here every time."""
        if self.pending():
            raise RuntimeError(f"{len(self.pending())} piece(s) are not finished yet")
        params = None
        total_frames = 0
        digests: dict[int, str] = {}
        for i in self.spoken():
            if not _wav_complete(self.piece_path(i), self.done[i].frames):
                self._drop(i)
                raise RuntimeError(f"piece {i + 1} changed on disk; press Generate again "
                                   "to speak that piece again")
            # Legacy progress records have only lengths. Pin their bytes now.
            digests[i] = self.done[i].sha256 or synthetic_audio.sha256_file(self.piece_path(i))
            _frames, p = _wav_frames(self.piece_path(i))
            if params is None:
                params = p
            elif p != params:
                raise RuntimeError(f"piece {i + 1} has another audio format than piece 1")
            total_frames += self.done[i].frames
        assert params is not None
        channels, width, rate = params
        gap = rate // 10 if self.engine == "tinyava" else 0
        total_frames += gap * (len(digests) - 1)
        for stale in (*self.folder.glob(".join-*.wav"), *self.folder.glob(".tag-*.tmp")):
            try:  # left by a join that was killed half-way
                stale.unlink()
            except OSError:
                pass
        if total_frames * channels * width + 8192 > _MAX_RIFF_BYTES:
            raise RuntimeError("The speech is too long for one WAV file (over 4 GB). "
                               f"The finished pieces are kept in {self.parts_dir}.")
        fd, tmp = tempfile.mkstemp(prefix=".join-", suffix=".wav", dir=self.folder)
        os.close(fd)
        try:
            with wave.open(tmp, "wb") as out:
                out.setnchannels(channels)
                out.setsampwidth(width)
                out.setframerate(rate)
                for position, i in enumerate(self.spoken()):
                    if position and gap:
                        out.writeframes(bytes(gap * channels * width))
                    # Hash exactly what the join will consume. Opening the
                    # public name again after verification lets a replacement
                    # with the same frame count silently change the speech.
                    with tempfile.SpooledTemporaryFile(max_size=8 << 20, dir=str(self.folder)) as take:
                        digest = hashlib.sha256()
                        with self.piece_path(i).open("rb") as source:
                            for chunk in iter(lambda: source.read(1 << 20), b""):
                                digest.update(chunk)
                                take.write(chunk)
                        if digest.hexdigest() != digests[i]:
                            self._drop(i)
                            raise RuntimeError(f"piece {i + 1} changed on disk; press Generate again "
                                               "to speak that piece again")
                        take.seek(0)
                        with wave.open(take, "rb") as src:
                            if (src.getnchannels(), src.getsampwidth(), src.getframerate()) != params:
                                raise RuntimeError(f"piece {i + 1} has another audio format than piece 1")
                            while block := src.readframes(_COPY_FRAMES):
                                out.writeframes(block)
            synthetic_audio.tag_wav(tmp)
            frames, _p = _wav_frames(Path(tmp))
            if frames != total_frames:
                raise RuntimeError(f"joined file has {frames} frames, expected {total_frames}")
            if synthetic_audio.read_info(tmp).get("ICMT") != synthetic_audio.AI_COMMENT:
                raise RuntimeError("joined file lost its AI-generated tag")
            output_digest = synthetic_audio.sha256_file(tmp)
            synthetic_audio._replace_with_retry(tmp, str(self.output_path))
            _fsync_file(self.output_path)  # on disk before the pieces go
            if on_joined is not None:
                on_joined(self.output_path)
            if synthetic_audio.sha256_file(self.output_path) != output_digest:
                raise JobChanged("The selected file changed. Choose it again.")
            audio_seconds = total_frames / float(rate)
            revision = uuid.uuid4().hex
            _write_json_atomic(self.finished_path, {
                "revision": revision,
                "version": _PROGRESS_VERSION, "key": self.key,
                "pieces": self._piece_hashes(), "frames": total_frames,
                "sha256": output_digest,
                "audio_seconds": audio_seconds,
                "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        # The final file is complete, checked and marked: the pieces can go.
        self._revision = revision
        self.finished = True
        self.finished_audio_seconds = audio_seconds
        self.finished_sha256 = output_digest
        shutil.rmtree(self.parts_dir, ignore_errors=True)
        return self.output_path


class ReferenceChanged(ValueError):
    """A reference clip no longer matches the confirmed voice."""


def stage_references(dest: Path, paths: list[str], expected: tuple[str, ...]) -> list[str]:
    """Verify every staged clip before publishing any, in the planned order."""
    if len(paths) != len(expected):
        raise ReferenceChanged("The reference list changed.")
    dest.mkdir(parents=True, exist_ok=True)
    kept: list[str] = []
    staged: list[tuple[str, str]] = []
    with tempfile.TemporaryDirectory(prefix=".refs-", dir=dest) as scratch:
        for n, (src, digest) in enumerate(zip(paths, expected), 1):
            # A clip may have moved or changed extension since the last run.
            existing = next((p for p in dest.glob(f"ref-{n}.*")
                             if p.is_file() and not p.is_symlink()
                             and synthetic_audio.sha256_file(p) == digest), None)
            if existing is not None:
                kept.append(str(existing))
                continue
            target = dest / f"ref-{n}{Path(src).suffix.lower() or '.wav'}"
            tmp = os.path.join(scratch, target.name)
            shutil.copyfile(src, tmp)
            if synthetic_audio.sha256_file(tmp) != digest:
                raise ReferenceChanged("The reference recording changed.")
            _fsync_file(tmp)
            staged.append((tmp, str(target)))
            kept.append(str(target))
        for tmp, target_path in staged:
            synthetic_audio._replace_with_retry(tmp, target_path)
    return kept


def open_job(engine: str, text: str, voice: "dict[str, object]", speed: float,
             root: "str | os.PathLike[str] | None" = None) -> Job:
    """The job for this text, voice and speed, with the pieces an earlier run
    already finished (none for a new job)."""
    key = job_key(engine, text, voice, speed)
    refs = voice.get("references")
    return Job(root if root is not None else tts_plan.output_root(), key, engine,
               split_for_engine(engine, text, str(voice.get("voice") or "")),
               reference_hashes=tuple(refs) if isinstance(refs, (list, tuple)) else ())


def is_unfinished_job_dir(folder: Path) -> bool:
    return (folder / PARTS_DIR / PROGRESS_FILE).is_file()


def find_kept_references(engine: str, text: str, voice: "dict[str, object]", speed: float,
                         root: "str | os.PathLike[str] | None" = None,
                         *, digests: list[str] | None = None,
                         ) -> "tuple[list[str], bool] | None":
    """The reference clips a clone job for this exact *text*, voice
    settings (*voice* without its ``references``) and *speed* kept in its
    folder, and whether that job is finished. Only offer an unambiguous
    match. When several voices fit, the user needs to select the clips."""
    base = Path(root if root is not None else tts_plan.output_root())
    match = None
    hashes: list[str] = []
    for refs_dir in sorted(base.glob(f"job-*/{REFERENCES_DIR}")):
        folder = refs_dir.parent
        # A folder that kept clips but finished no piece yet (cancelled or
        # killed before the first piece) still counts: the copies are the
        # only thing that identifies that job's voice.
        finished = (folder / FINISHED_FILE).is_file()
        clips = []
        for p in refs_dir.glob("ref-*"):
            try:
                clips.append((int(p.stem.split("-", 1)[1]), p))
            except (IndexError, ValueError):
                continue
        clips.sort()
        # Older jobs could keep the same numbered clip under two suffixes.
        # Collapse identical copies only. Conflicting recordings are ambiguous.
        by_index: dict[int, tuple[Path, str]] = {}
        try:
            for n, path in clips:
                digest = synthetic_audio.sha256_file(path)
                if by_index.setdefault(n, (path, digest))[1] != digest:
                    by_index.clear()
                    break
        except OSError:
            continue
        identity = {**voice, "references": [digest for _, digest in by_index.values()]}
        if by_index and folder.name == f"job-{job_key(engine, text, identity, speed)[:16]}":
            if match is not None:
                return None
            match = [str(path) for path, _ in by_index.values()], finished
            hashes = [digest for _, digest in by_index.values()]
    if digests is not None and match is not None:
        digests.extend(hashes)
    return match


# ------------------------------------------------------------------ running


@dataclass(frozen=True)
class Progress:
    pieces_done: int
    pieces_total: int
    #: Share of the job's speech units finished, 0..1.
    fraction: float
    #: Seconds left from the speed measured so far (None: nothing measured yet).
    seconds_left: "float | None"


@dataclass(frozen=True)
class RunResult:
    output_path: str
    #: Speech length of the whole final file.
    audio_seconds: float
    #: What this run did (earlier runs of a continued job not included).
    pieces_run: int
    units_run: float
    audio_seconds_run: float
    compute_seconds_run: float


class Cancelled(RuntimeError):
    """The job was cancelled between pieces; finished pieces are kept."""


#: ``speak(text, path, on_fraction) -> compute seconds``: write one piece's
#: WAV to *path*; *on_fraction* takes 0..1 progress within the piece.
SpeakFn = Callable[[str, str, Callable[[float], None]], float]


def seconds_left(job: Job, piece_units: float = 0.0, piece_fraction: float = 0.0,
                 piece_elapsed: float = 0.0,
                 fallback_per_unit: "float | None" = None) -> "float | None":
    """Time left from the speed measured so far on this job: compute seconds
    per speech unit of the finished pieces (and the running one), times the
    units still to speak. *fallback_per_unit* is used until a piece is done."""
    units = job.done_units + piece_units * piece_fraction
    compute = job.done_compute + piece_elapsed
    remaining = max(0.0, job.total_units - units)
    if job.done and units > 0 and compute > 0:
        return remaining * compute / units
    if fallback_per_unit is not None:
        return remaining * fallback_per_unit
    return None


def run(job: Job, speak: SpeakFn, *,
        cancel_event: "threading.Event | None" = None,
        on_progress: "Callable[[Progress], None] | None" = None,
        fallback_per_unit: "float | None" = None,
        clock: Callable[[], float] = time.monotonic,
        on_joined: "Callable[[Path], None] | None" = None) -> RunResult:
    """Speak every unfinished piece of *job*, then join the final file.
    *on_joined* runs on the joined, checked file before the job is marked
    finished (a cloning job writes its consent record there).

    Each piece is recorded in the progress file as soon as its WAV is on
    disk. Raises :class:`Cancelled` when *cancel_event* is set between
    pieces; any error from *speak* propagates. Either way the finished
    pieces stay for the next run. A job an earlier run already finished
    returns its file at once. Raises :class:`JobBusy` when another app
    instance runs the same job.
    """
    def is_cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    def report(index: "int | None" = None, frac: float = 0.0, elapsed: float = 0.0) -> None:
        if on_progress is None:
            return
        piece_units = job.units[index] if index is not None else 0.0
        total = job.total_units or 1.0
        on_progress(Progress(
            pieces_done=len(job.done), pieces_total=len(job.spoken()),
            fraction=min(1.0, (job.done_units + piece_units * frac) / total),
            seconds_left=seconds_left(job, piece_units, frac, elapsed, fallback_per_unit)))

    with job.claimed():  # reloads: another window may have done the work meanwhile
        if job.output_changed:
            raise JobChanged("The selected file changed. Choose it again.")
        if job.finished:  # joined by an earlier run: nothing to speak again
            return RunResult(str(job.output_path), job.finished_audio_seconds,
                             0, 0.0, 0.0, 0.0)
        return _run_claimed(job, speak, is_cancelled, report, clock, on_joined)


def _run_claimed(job: Job, speak: SpeakFn, is_cancelled: Callable[[], bool],
                 report: Callable[..., None], clock: Callable[[], float],
                 on_joined: "Callable[[Path], None] | None") -> RunResult:
    pieces_run = 0
    units_run = audio_run = compute_run = 0.0
    report()
    for index in job.pending():
        if is_cancelled():
            raise Cancelled(f"{len(job.done)} of {len(job.spoken())} pieces finished")
        path = job.piece_path(index)
        path.parent.mkdir(parents=True, exist_ok=True)
        t0 = clock()

        def on_fraction(frac: float, _i: int = index, _t0: float = t0) -> None:
            report(_i, max(0.0, min(1.0, float(frac))), clock() - _t0)

        # Outer spaces carry no speech, and a long run of blank lines must
        # not push a piece past the engine's one-pass limit.
        # A cancelled subprocess may still finish its last write after
        # the caller releases the lock. Only this owner can publish a
        # successful attempt under the reusable piece name.
        attempt = path.with_name(f".take-{uuid.uuid4().hex}.wav")
        try:
            compute = speak(job.pieces[index].strip(), str(attempt), on_fraction)
            synthetic_audio._replace_with_retry(str(attempt), str(path))
        finally:
            with contextlib.suppress(OSError):
                attempt.unlink()
        # A piece that came back whole is kept even when Cancel was pressed
        # meanwhile: the check at the top of the loop stops the next one.
        rec = job.record(index, compute)
        pieces_run += 1
        units_run += job.units[index]
        audio_run += rec.audio_seconds
        compute_run += rec.compute_seconds
        report()
    output = job.join(on_joined)
    return RunResult(str(output), job.finished_audio_seconds, pieces_run, units_run,
                     audio_run, compute_run)
