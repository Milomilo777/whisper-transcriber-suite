"""Optional PP-OCRv5 mobile readers by PaddleOCR, ONNX conversions by RapidAI (Apache-2.0)."""
from __future__ import annotations

import hashlib
import io
import re
import unicodedata
from pathlib import Path
from threading import Event, Lock
from typing import Any, Callable

from . import offline, verified_download as vd
from .paths import user_cache_dir
from .storage import cache_root, ensure_directory

MODEL_LOCK = Lock()
_BASE = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/"
# RapidOCR default_models.yaml, embedded character dictionaries.
PINS = {
    "arabic": (8023828, "c1192e632d0baa9146ae5b756a0e635e3dc63c1733737ebfd1629e87144e9295"),
    "ch": (16631306, "5825fc7ebf84ae7a412be049820b4d86d77620f204a041697b0494669b1742c5"),
    "cyrillic": (8074092, "90f761b4bfcce0c8c561c0cb5c887b0971d3ec01c32164bdf7374a35b0982711"),
    "devanagari": (7940361, "d6f0a906580e3fa6b324a318718f1f31f268b6ea8ef985f91c2012a37f52c91e"),
    "el": (7832350, "b4368bccd557123c702b7549fee6cd1e94b581337d1c9b65310f109131542b7f"),
    "en": (7872351, "c3461add59bb4323ecba96a492ab75e06dda42467c9e3d0c18db5d1d21924be8"),
    "eslav": (7911802, "08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab"),
    "korean": (13488748, "cd6e2ea50f6943ca7271eb8c56a877a5a90720b7047fe9c41a2e541a25773c9b"),
    "latin": (7904513, "b20bd37c168a570f583afbc8cd7925603890efbcdc000a59e22c269d160b5f5a"),
    "ta": (7909926, "a42448808b7dea87597336f12438935f40353f1949e8360acd9e06b4da21bfe1"),
    "te": (7923102, "a3690451b50028a09a3316a1274f7c05728151ea3f8fd392696397a7fefcbd92"),
    "th": (7915294, "de541dd83161c241ff426f7ecfd602a0ba77d686cf3ab9a6c255ea82fd08006e"),
}
_GROUPS = {
    "en": "eng", "ch": "chi_sim chi_tra jpn", "korean": "kor", "arabic": "ara fas urd",
    "latin": "deu fra spa ita por nld pol tur vie ces swe nor dan fin hun ron hrv slv slk ind",
    "eslav": "rus ukr bel", "cyrillic": "bul", "devanagari": "hin mar nep",
    "el": "ell", "th": "tha", "ta": "tam", "te": "tel",
}
_MODELS = {lang: key for key, languages in _GROUPS.items() for lang in languages.split()}


def model_dir() -> Path:
    return cache_root(user_cache_dir()) / "models" / "picture-subtitles"


def _path(folder: Path, key: str) -> Path:
    return folder / f"{key}_PP-OCRv5_rec_mobile.onnx"


def model_files(folder: Path | None = None) -> list[Path]:
    folder = folder or model_dir()
    return [file for key in PINS for file in (_path(folder, key), vd.part_path(_path(folder, key)))]


def download_mb(lang: str) -> int:
    return (PINS[_MODELS[lang]][0] + 999_999) // 1_000_000 if lang in _MODELS else 0


def install(lang: str, stop: Event, progress: Callable[[int, int], None]) -> None:
    what = "downloading the picture subtitle reader"
    vd.raise_if_cancelled(stop, what)
    offline.require_online(what)
    key = _MODELS[lang]
    size, digest = PINS[key]
    folder = model_dir()
    ensure_directory(folder)
    dest = _path(folder, key)
    if not MODEL_LOCK.acquire(blocking=False):
        raise vd.DownloadError("Reader busy")
    try:
        with vd.exclusive_lock(folder / ".lock", "Reader busy", strict=True):
            vd.download_verified(_BASE + dest.name, dest, size=size, sha256=digest, what=what,
                                 cancel_event=stop, progress_cb=progress)
    finally:
        MODEL_LOCK.release()


def verified(lang: str) -> bytes | None:
    """Pass the exact checked bytes to ORT even if the file is later replaced."""
    if lang not in _MODELS:
        return None
    key = _MODELS[lang]
    size, digest = PINS[key]
    try:
        with _path(model_dir(), key).open("rb") as source:
            data = source.read(size + 1)
    except OSError:
        return None
    return data if len(data) == size and hashlib.sha256(data).hexdigest() == digest else None


def logical(text: str, lang: str) -> str:
    if lang not in ("ara", "fas", "urd"):
        return text
    if not any(unicodedata.bidirectional(c) in {"AL", "R"} for c in text):
        return text
    from bidi.algorithm import get_display

    text = str(get_display(text, base_dir="R"))
    if lang == "fas":
        text = text.translate(str.maketrans("يكى", "یکی"))
        # The dictionary lacks ZWNJ. Restore it for common inflected verb forms and flag for review.
        text = re.sub(r"\b(ن?می) ?(?=(?:رو|کن|شو|بین|گو|آی|دان|خوان|نویس|خواه|گیر|ده|خور|رس)(?:م|ی|د|یم|ید|ند)\b)",
                      r"\1" + "\u200c", text)
    return text


def _upright(image: Any) -> Any:
    """Move upright vertical glyphs into reading order without rotating the ink."""
    from PIL import Image, ImageOps

    w, h = image.size
    ys = [i for i, ink in enumerate(ImageOps.invert(image).getprojection()[1]) if ink]
    gaps = [(a, b) for a, b in zip(ys, ys[1:]) if b-a > 1]
    cuts = [0]
    while h-cuts[-1] > 1.65*w and len(cuts) < 80:
        target = cuts[-1] + 1.13*w
        best = min((max(a+1, min(round(target), b)) for a, b in gaps),
                   key=lambda y: abs(y-target), default=0)
        if not .7*w < best-cuts[-1] < 1.55*w:
            break
        cuts.append(best)
    cuts.append(h)
    side = max(w, max(b-a for a, b in zip(cuts, cuts[1:])))
    if side*side*(len(cuts)-1) > 10_000_000:
        return image
    out = Image.new("L", (side*(len(cuts)-1), side), 255)
    for i, (a, b) in enumerate(zip(cuts, cuts[1:])):
        out.paste(image.crop((0, a, w, b)), (side*i+(side-w)//2, (side-b+a)//2))
    return out


def uncertain(scores: list[float]) -> bool:
    # A weak character or a generally weak line. A single close choice
    # among many confident characters is common in long, correct lines.
    return not scores or min(scores) < .50 or sum(scores)/len(scores) < .94


class Reader:
    def __init__(self, data: bytes, lang: str, stop: Event):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(data, options, providers=["CPUExecutionProvider"])
        self.keys = [""] + self.session.get_modelmeta().custom_metadata_map["character"].splitlines() + [" "]
        self.lang = lang
        self.stop = stop

    def line(self, image: Any) -> tuple[str, bool]:
        # Adapted from PaddleOCR (https://github.com/PaddlePaddle/PaddleOCR) — 48px input and CTC decoding.
        import numpy as np
        from PIL import ImageOps

        if self.stop.is_set():
            raise InterruptedError
        image = ImageOps.expand(image, round(image.height*.12), 255)
        width = max(8, round(image.width*48/image.height))
        w = min(width, 3200)
        x = np.zeros((1, 3, 48, max(w, 320)), np.float32)
        x[:, :, :, :w] = np.asarray(image.resize((w, 48)), dtype=np.float32)/127.5 - 1
        scores = np.asarray(self.session.run(None, {self.session.get_inputs()[0].name: x})[0])[0]
        indices = scores.argmax(1)
        keep = (indices != 0) & (indices != np.roll(indices, 1))
        keep[0] = indices[0] != 0
        text = logical("".join(self.keys[i] for i in indices[keep]).strip(), self.lang)
        doubtful = width > w or not text or uncertain(scores.max(1)[keep].tolist())
        return text or "?", doubtful or "\u200c" in text

    def __call__(self, row: dict) -> tuple[str, bool]:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(row["png"])) as source:
            mask = ImageOps.invert(source)
            box = mask.getbbox()
            if not box:
                return "?", True
            image = source.crop(box)
        if row["vertical"]:
            return self.line(_upright(image))
        if not row["multi"]:
            return self.line(image)
        ys = [i for i, ink in enumerate(mask.crop(box).getprojection()[1]) if ink]
        cuts = [0, *((a+b)//2 for a, b in zip(ys, ys[1:]) if b-a > max(3, image.height*.06)), image.height]
        lines = [self.line(image.crop((0, a, image.width, b))) for a, b in zip(cuts, cuts[1:])]
        return "\n".join(text for text, _ in lines), True
