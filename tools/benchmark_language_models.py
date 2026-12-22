"""Compare pinned language models with Whisper on CPU. See docs/evaluations/language-models."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import statistics
import sys
import tempfile
import time
import wave
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import language_models as lm, model_download as md, model_manager as mm, offline
from core.hub import model_folder_for
from tools import benchmark_multilingual as bm

FLEURS_REVISION = "70bb2e84b976b7e960aa89f1c648e09c59f894dd"
DATA = f"https://huggingface.co/datasets/google/fleurs/resolve/{FLEURS_REVISION}/data"
FOLDERS = {"da": "da_dk", "sk": "sk_sk", "lt": "lt_lt", "th": "th_th"}
COUNT = 60
VAD = {"min_silence_duration_ms": 500, "threshold": 0.5, "speech_pad_ms": 400}
LARGE, TURBO = "large-v3", "large-v3-turbo"
INCUMBENT = lm.LANGUAGE_MODELS["th"].model
#: Offered rows and the ones only kept for this comparison, one per language above.
ROWS = tuple(row for row in (*lm.pinned_models(), *lm.CANDIDATES) if row.language in FOLDERS)
Clip = tuple[str, Path, str]


def models(row: lm.LanguageModel) -> dict[str, dict]:
    slugs = [LARGE, TURBO]
    if row.language == "th":
        slugs.append(INCUMBENT)
    return {**{s: mm.MODEL_REGISTRY[s] for s in slugs}, row.model: lm.registry_entry(row)}


def verify_files(folder: Path, pin: md.ManifestEntry) -> None:
    """The app can reuse older installations. A comparison requires the exact snapshot."""
    for name, info in pin.files.items():
        path = folder / name
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if path.stat().st_size != info.size or digest.hexdigest() != info.sha256:
            raise ValueError(f"Unexpected bytes in {path}. Choose a fresh --cache.")


def prepare_model(cache: Path, entry: dict, pin: md.ManifestEntry) -> Path:
    repo = entry["hf_repo"]
    if pin.files.keys() != lm.CT2_RUNTIME_FILES:
        raise ValueError(f"Incomplete or unexpected runtime files for {repo}")
    hub = cache / "models" / pin.commit
    path = model_folder_for(hub, entry["name"])
    if not md.ModelDownloader().download(repo, path, pin):
        raise RuntimeError(f"Download cancelled for {repo}")
    verify_files(path, pin)
    return hub


def rate(pairs: list[tuple[str, str]], metric: str, lang: str) -> float:
    scores = [bm.score(ref, hyp, metric, lang) for ref, hyp in pairs]
    if not scores or any(s.ref_len == 0 for s in scores):
        raise ValueError("Empty normalized reference")
    return sum(s.errors for s in scores) / sum(s.ref_len for s in scores)


def montage(clips: list[Clip], out: Path) -> list[tuple[float, float]]:
    """Estimate first/last audible frames independently of any recognizer."""
    import numpy as np
    from faster_whisper.audio import decode_audio

    anchors = []
    hz = 16_000
    with wave.open(str(out), "wb") as audio:
        audio.setparams((1, 2, hz, 0, "NONE", "NONE"))
        gap = bytes(2 * hz * 2)
        audio.writeframes(gap)
        for uid, wav, _ in clips:
            samples = decode_audio(str(wav), sampling_rate=hz)
            # 20 ms RMS, 3% of peak with a noise floor. These are proxies for
            # speech boundaries. Review the waveform before the release decision.
            frames = np.pad(samples, (0, -len(samples) % 320)).reshape(-1, 320)
            rms = np.sqrt(np.mean(frames ** 2, axis=1))
            audible = np.flatnonzero(rms >= max(0.001, 0.03 * rms.max()))
            if not len(audible):
                raise ValueError(f"No audible reference for {uid}")
            offset = audio.tell() / hz
            anchors.append((offset + int(audible[0]) * 0.02,
                            offset + min(len(samples) / hz, (int(audible[-1]) + 1) * 0.02)))
            pcm = np.clip(np.rint(samples * 32768), -32768, 32767).astype("<i2")
            audio.writeframes(pcm.tobytes())
            audio.writeframes(gap)
    return anchors


def timing(anchors: list[tuple[float, float]], cues: list[tuple[float, float, str]],
           duration: float) -> dict:
    """Signed SRT onset/offset errors. A missing sentence counts against both edges."""
    previous = 0.0
    invalid = False
    for start, end, _ in cues:
        if (not (0 <= start < end <= duration + 0.1 and start >= previous - 0.02)
                or not any(start < right and end > left for left, right in anchors)):
            invalid = True
        previous = end
    offsets = []
    hits = 0
    for left, right in anchors:
        inside = [(start, end) for start, end, _ in cues if start < right and end > left]
        if not inside:
            offsets.append(None)
            continue
        cursor = left
        for start, end in inside:
            if start - cursor >= 5:
                invalid = True
            cursor = max(cursor, end)
        if right - cursor >= 5:
            invalid = True
        errors = (inside[0][0] - left, inside[-1][1] - right)
        offsets.append(errors)
        hits += max(map(abs, errors)) <= 0.5
    return {"on_time": hits / len(anchors), "missing": offsets.count(None),
            "invalid": invalid, "offsets": offsets}


def failures(row: lm.LanguageModel, scores: dict[str, dict]) -> list[str]:
    """Public screening only. Human timing and domain checks remain required."""
    trial = scores[row.model]
    lang = row.language
    reasons = []
    metric = "cer" if lang == "th" else "wer"
    best = min(scores[LARGE][metric], scores[TURBO][metric])
    if not best or trial[metric] > 0.90 * best:
        reasons.append("stock")
    metric = "cer" if lang in ("lt", "th") else "wer"
    limit = {"da": 0.75, "sk": 0.75, "lt": 0.85, "th": 0.80}[lang]
    if not scores[LARGE][metric] or trial[metric] > limit * scores[LARGE][metric]:
        reasons.append("large-v3")
    if trial["rtf"] > 1.1 * scores[LARGE]["rtf"]:
        reasons.append("speed")
    if lang == "th":
        if trial["cer"] > scores[INCUMBENT]["cer"]:
            reasons.append("Thai accuracy")
        if 1.5 * trial["rtf"] > scores[INCUMBENT]["rtf"]:
            reasons.append("Thai speed")
    if trial["silence"]:
        reasons.append("silence")
    if len(trial["timing"]) != 2 or any(
        t["on_time"] < 0.90 or t["missing"] or t["invalid"] for t in trial["timing"]
    ):
        reasons.append("timing")
    return reasons


def measure(backend, lang: str, clips: list[Clip], anchors: list[tuple[float, float]],
            out: Path) -> dict:
    from core.integrations.otranscribe import _parse_srt
    from core.writers import srt

    def decode(wav: Path, words: bool = True):
        duration = bm.audio_seconds(wav)
        bm._seed_decoder()
        start = time.perf_counter()
        segments, _ = backend.transcribe_to_segments(
            str(wav), language=lang, duration=duration, want_words=words, vad_parameters=VAD.copy())
        return segments, time.perf_counter() - start

    decode(clips[0][1])  # untimed warm-up
    pairs = []
    elapsed = []
    with (out / "clips.jsonl").open("x", encoding="utf-8") as log:
        for uid, wav, ref in clips:
            segments, seconds = decode(wav)
            hyp = " ".join(s["text"] for s in segments)
            pairs.append((ref, hyp))
            elapsed.append(seconds)
            log.write(json.dumps({"id": uid, "ref": ref, "hyp": hyp, "decode_s": seconds,
                                  "segments": segments}, ensure_ascii=False, allow_nan=False) + "\n")
            log.flush()

    # Repeat the same five-clip block twice more. Accuracy always uses pass one.
    sample = clips[:5]
    length = sum(bm.audio_seconds(wav) for _, wav, _ in sample)
    times: list[float] = [sum(elapsed[:5])]
    for _ in range(2):
        times.append(sum(decode(wav)[1] for _, wav, _ in sample))
    rtf = statistics.median(times) / length
    if not math.isfinite(rtf) or rtf <= 0:
        raise ValueError("Invalid warm speed")

    joined = out.parent / "timing.wav"
    checks = []
    for words, mode in ((True, "words"), (False, "segments")):
        segments, seconds = decode(joined, words)
        text = srt.write(segments)
        (out / f"{mode}.srt").write_text(text, encoding="utf-8")
        (out / f"{mode}.json").write_text(json.dumps(segments, ensure_ascii=False, allow_nan=False),
                                           encoding="utf-8")
        check = timing(anchors, list(_parse_srt(text)), bm.audio_seconds(joined))
        if words and any(s["text"].strip() and not s.get("words") for s in segments):
            check["invalid"] = True
        checks.append(dict(check, mode=mode, decode_s=seconds))
    silence, _ = decode(out.parent / "silence.wav")
    return {"wer": rate(pairs, "wer", lang), "cer": rate(pairs, "cer", lang),
            "rtf": rtf, "warm_s": times, "sample_s": length, "timing": checks,
            "silence": [s["text"] for s in silence if s["text"].strip()]}


def save(path: Path, details: dict) -> None:
    bm._write_atomic(path, json.dumps(details, ensure_ascii=False, allow_nan=False,
                                      indent=2).encode("utf-8"))


@contextmanager
def decoding_profile(run_dir: Path):
    """Isolate the worker's lazy config import. Keep the real offline switch for downloads."""
    previous = os.environ.get("WTS_PROFILE_DIR")
    os.environ["WTS_PROFILE_DIR"] = str(run_dir / "profile")
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("WTS_PROFILE_DIR", None)
        else:
            os.environ["WTS_PROFILE_DIR"] = previous


def run(cache: Path, languages: list[str]) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="run-", dir=cache))
    print(f"Writing results in {ascii(str(run_dir))}", flush=True)
    pins = md.load_manifest(md.MANIFEST_PATH)
    save(run_dir / "environment.json", {
        "os": platform.system(), "arch": platform.machine(), "logical_cpus": os.cpu_count(),
        "python": platform.python_version(), "omp_threads": os.environ.get("OMP_NUM_THREADS"),
        "versions": {p: version(p) for p in ("faster-whisper", "ctranslate2", "av", "numpy")},
        "fleurs": FLEURS_REVISION, "vad": VAD, "seed": bm.SEED,
    })
    for row in ROWS:
        lang = row.language
        if lang not in languages:
            continue
        offline.require_online("fetching the public evaluation clips and models")
        folder = run_dir / lang
        folder.mkdir()
        clips = bm.fetch_utterances(lang, COUNT, folder, folder=FOLDERS[lang], base_url=DATA)
        anchors = montage(clips, folder / "timing.wav")
        save(folder / "references.json", {uid: {"ref": ref, "edges": edges,
                                                "sha256": hashlib.sha256(wav.read_bytes()).hexdigest()}
                                          for (uid, wav, ref), edges in zip(clips, anchors)})
        with wave.open(str(folder / "silence.wav"), "wb") as silence:
            silence.setparams((1, 2, 16000, 0, "NONE", "NONE"))
            silence.writeframes(bytes(60 * 16000 * 2))
        scores = {}
        for slug, entry in models(row).items():
            repo = entry["hf_repo"]
            pin = pins[repo]
            print(f"{lang} {slug} - {repo}", flush=True)
            hub = prepare_model(cache, entry, pin)
            out = folder / slug
            out.mkdir()
            with decoding_profile(run_dir):
                backend, load_s = bm.load_backend(slug, cache, hub, entry=entry)
                try:
                    if backend.device != "cpu" or backend.compute_type not in {"int8", "int8_float32"}:
                        raise RuntimeError(f"Expected CPU int8, got {backend.device}/{backend.compute_type}")
                    score = measure(backend, lang, clips, anchors, out)
                    score.update(repo=repo, revision=pin.commit, load_s=load_s, compute=backend.compute_type)
                    save(out / "score.json", score)
                    scores[slug] = score
                    print(f"WER {score['wer']:.2%}  CER {score['cer']:.2%}  RTF {score['rtf']:.3f}", flush=True)
                finally:
                    backend.unload()
        reasons = failures(row, scores)
        save(folder / "screen.json", {"failed_checks": reasons, "manual_review_required": True,
                                      "models": scores})
        print(f"{lang} public screen: {', '.join(reasons) if reasons else 'passed'} - manual review required",
              flush=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--yes-download", action="store_true", required=True,
                        help="Allow downloading public speech and pinned weights (about 18 GB for all models)")
    parser.add_argument("--languages", choices=list(FOLDERS), nargs="+", default=list(FOLDERS))
    parser.add_argument("--cache", type=Path, default=Path.home() / "whisper-language-evaluation")
    args = parser.parse_args(argv)
    cache = args.cache.expanduser().resolve()
    if cache == bm.ROOT or bm.ROOT in cache.parents:
        parser.error("Choose a --cache outside the repository")
    os.environ["OMP_NUM_THREADS"] = "4"
    run(cache, args.languages)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
