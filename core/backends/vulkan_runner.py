"""One disposable decode. No source media name, export path or job operations."""
from __future__ import annotations

import ctypes as c
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any
import zipfile


# Adapted from whisper.cpp (https://github.com/ggml-org/whisper.cpp/blob/v1.9.6/include/whisper.h) — x64 C ABI.
# Preserve native defaults in opaque fields. Both structs are passed by value.
class _Context(c.Structure):
    _fields_ = [("use_gpu", c.c_bool), ("rest", c.c_byte * 47)]


class _Params(c.Structure):
    _fields_ = [
        ("options", c.c_byte * 72), ("initial_prompt", c.c_char_p),
        ("tokens", c.c_byte * 24), ("language", c.c_char_p),
        ("decoding", c.c_byte * 64), ("progress", c.c_void_p),
        ("remaining", c.c_byte * 120),
    ]


def _library(folder: Path) -> Any:
    from .vulkan_probe import ARCHIVE_HASH, ARCHIVE_SIZE, archive

    with archive().open("rb") as f:
        blob = f.read(ARCHIVE_SIZE + 1)
    if len(blob) != ARCHIVE_SIZE or hashlib.sha256(blob).hexdigest() != ARCHIVE_HASH:
        raise ValueError("Unverified graphics runtime")
    win = os.name == "nt"
    platform = "win-x64" if win else "linux-x64"
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for lib in ("ggml-base-whisper", "ggml-cpu-whisper", "ggml-vulkan-whisper", "ggml-whisper", "whisper"):
            name = lib + ".dll" if win else "lib" + lib + ".so"
            with (folder / name).open("xb") as target:
                target.write(z.read(f"build/{platform}/{name}"))
            if not win:
                c.CDLL(str(folder / name), mode=c.RTLD_GLOBAL)
    return c.CDLL(str(folder / ("whisper.dll" if win else "libwhisper.so")))


def _gpu(folder: Path, path: Path, pcm: Any, language: str, prompt: str) -> tuple[list[Any], str]:
    from ..hardware_probe import NativeDecodeError
    from .whisper_cpp import _usable_path

    path = _usable_path(path)
    w = _library(folder)
    ptr, string, integer = c.c_void_p, c.c_char_p, c.c_int

    def bind(name: str, result: Any, *args: Any) -> Any:
        function = getattr(w, "whisper_" + name)
        function.argtypes = args
        function.restype = result
        return function

    if bind("version", string)() != b"1.9.6-dev":
        raise RuntimeError("Unexpected native version")
    context = bind("context_default_params", _Context)()
    context.use_gpu = True
    model = bind("init_from_file_with_params", ptr, string, _Context)(str(path).encode(), context)
    if not model:
        raise NativeDecodeError("Model could not load")
    params = bind("full_default_params", _Params, integer)(0)
    params.language = language.encode()
    params.initial_prompt = prompt.encode()

    @c.CFUNCTYPE(None, ptr, ptr, integer, ptr)
    def progress(*_: Any) -> None:
        os.utime(folder, None)

    params.progress = c.cast(progress, ptr)
    full = bind("full", integer, ptr, _Params, ptr, integer)
    if full(model, params, pcm.ctypes.data, len(pcm)):
        raise NativeDecodeError("Decode failed")
    count = bind("full_n_segments", integer, ptr)(model)
    start = bind("full_get_segment_t0", c.c_int64, ptr, integer)
    end = bind("full_get_segment_t1", c.c_int64, ptr, integer)
    text = bind("full_get_segment_text", string, ptr, integer)
    detected = bind("full_lang_id", integer, ptr)(model)
    lang = bind("lang_str", string, integer)(detected)
    return [[start(model, i), end(model, i), text(model, i).decode()] for i in range(count)], lang.decode()


def _watch_parent(identity: tuple[int, float]) -> None:
    from .. import _proc

    while _proc.parent_alive(identity):
        time.sleep(1)
    os._exit(1)


def worker(folder: Path) -> None:
    from .. import _proc

    identity = _proc.parent_identity()
    if identity is not None:
        threading.Thread(target=_watch_parent, args=(identity,), daemon=True).start()
    if os.name == "nt":
        c.windll.kernel32.SetErrorMode(3)
    import numpy as np

    with os.fdopen(0, "rb", closefd=False) as stream:
        path, language, prompt, gpu = json.loads(stream.readline())
        pcm = np.fromfile(stream, dtype="<f4")
    if len(pcm) > 2**31 - 1:
        raise ValueError("Recording too long for whisper.cpp")
    elapsed = 0.0
    if gpu:
        rows, detected = _gpu(folder, Path(path), pcm, language, prompt)
    else:
        from .. import optional_deps
        from .whisper_cpp import _open_model

        optional_deps.activate()
        from pywhispercpp.model import Model  # type: ignore[import-not-found]

        cpu = _open_model(Model, Path(path))
        started = time.monotonic()
        segments = cpu.transcribe(pcm, language=language, initial_prompt=prompt)
        elapsed = time.monotonic() - started
        rows = [[row.t0, row.t1, row.text] for row in segments]
        detected = language
    sys.stdout.buffer.write(json.dumps([rows, detected] if gpu else [rows, detected, elapsed]).encode("ascii"))
    sys.stdout.buffer.flush()
