"""Offline restart and publication contract for every reading engine."""
import threading
import wave

import pytest

from core import tts_job as jobs
from core.tts_tinyava import numbers

CASES = {
    "kokoro": (2000, {"voice": "af_heart"}, "Read this again, please! ", 24000),
    "tinyava": (95, {"voice": "mana"}, "من ۱۲ کتاب می‌خوانم. ", 24000),
    "omnivoice": (500, {"mode": "clone", "language": "zh", "references": ["a" * 64]},
                  "你好，今天好吗？ ", 24000),
}


@pytest.fixture(params=jobs.PIECE_CHARS)
def reading(request, tmp_path):
    engine = request.param
    limit, identity, sentence, rate = CASES[engine]
    assert jobs.PIECE_CHARS[engine] == limit
    text = "".join(f"{i} {sentence}" for i in range(2 * limit // len(sentence) + 2))
    root = tmp_path / "Voice files می‌خوانم"

    def reopen(voice=identity):
        return jobs.open_job(engine, text, voice, 1.1, root=root)

    pieces = jobs.split_for_engine(engine, text, identity.get("voice", ""))
    prepared = numbers(text, "mana") if engine == "tinyava" else text
    assert "".join(pieces) == prepared
    assert len(pieces) >= 3
    assert reopen().pieces == pieces
    return reopen, [p.strip() for p in pieces], rate


def take(path, rate, value):
    with wave.open(path, "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", ""))
        out.writeframes(bytes([value, 0]) * 120)


def test_voice_restart_matrix(reading):
    reopen, expected, rate = reading
    cancel = threading.Event()
    spoken, progress = [], []

    def speak(text, path, fraction):
        assert text == expected[len(spoken)]
        spoken.append(text)
        fraction(.5)
        take(path, rate, len(spoken))
        if len(spoken) == 1:
            cancel.set()
        return .2

    with pytest.raises(jobs.Cancelled):
        jobs.run(reopen(), speak, cancel_event=cancel, on_progress=progress.append)
    job = reopen()
    n = len(expected)
    assert job.pending() == list(range(1, n))
    assert progress[-1].pieces_done == 1
    changed = {"references": ["b" * 64], "mode": "clone", "language": "zh"} if (
        job.engine == "omnivoice") else {"voice": "am_adam" if job.engine == "kokoro" else "sara"}
    assert reopen(changed).pending() == list(range(n))
    jobs.run(job, speak, on_progress=progress.append)
    assert spoken == expected
    assert progress[-1].pieces_done == progress[-1].pieces_total == n
    assert progress[-1].fraction == 1
    assert [p.fraction for p in progress] == sorted(p.fraction for p in progress)
    gap = rate // 10 if job.engine == "tinyava" else 0
    with wave.open(str(job.output_path)) as src:
        assert src.getframerate() == rate
        assert src.getnframes() == n * 120 + gap * (n - 1)
        assert src.readframes(src.getnframes()) == bytes(gap * 2).join(
            bytes([i, 0]) * 120 for i in range(1, n + 1))
    assert reopen().finished
    jobs.run(reopen(), pytest.fail)


def test_voice_publish_matrix(reading):
    reopen, expected, rate = reading
    job = reopen()
    spoken, published = [], []

    def fail(text, path, fraction):
        take(path, rate, 9)
        raise OSError("bad take")

    with job.claimed(), pytest.raises(jobs.JobBusy):
        jobs.run(reopen(), pytest.fail)
    with pytest.raises(OSError, match="bad take"):
        jobs.run(job, fail)
    assert not job.output_path.exists() and not reopen().finished
    assert reopen().pending() == job.spoken()

    def speak(text, path, fraction):
        spoken.append(text)
        take(path, rate, 1)
        return .1

    def reject(path):
        assert path.is_file() and not reopen().finished
        raise OSError("record failed")

    with pytest.raises(OSError, match="record failed"):
        jobs.run(reopen(), speak, on_joined=reject)
    assert not reopen().finished and not reopen().pending()
    assert spoken == expected
    jobs.run(reopen(), pytest.fail, on_joined=published.append)
    original = job.output_path.read_bytes()
    assert reopen().finished
    jobs.run(reopen(), pytest.fail, on_joined=published.append)
    assert published == [job.output_path]
    assert job.output_path.read_bytes() == original
