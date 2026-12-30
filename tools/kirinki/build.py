"""Build the offline evaluation engine in a fresh output directory with WASI SDK 35."""
from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

REV = "cafd4191917b27dcaf65d9595231d7e828ff85bd"
SOURCE = "75b90e6144f63b79b2ef59dec12b2ada5afaef08e41c85dca2d1ff7e627952d6"
HERE = Path(__file__).resolve().parent


def prepare(src: Path) -> None:
    # Adapted from Kirinki (https://github.com/Feanor-Labs/kirinki) — in-memory,
    # single-threaded port of the Global runner. Keep upstream notices in the build.
    loader = src / "kbin_loader.cpp"
    text = loader.read_text(encoding="utf8")
    text = text[:text.index("kirinki_status_t KbinFile::open(")] + text[text.index("kirinki_status_t KbinFile::open_memory"):]
    loader.write_text(text.replace("#include <sys/mman.h>", "").replace("::munmap(map_ptr_, map_len_);", ""), encoding="utf8")
    pool = src / "thread_pool.h"
    text = pool.read_text(encoding="utf8").replace("#include <pthread.h>", "")
    pool.write_text(text[:text.index("std::vector<pthread_t>")] + text[text.index("alignas(64) std::atomic<uint64_t>"):],
                    encoding="utf8")
    api = (src / "kirinki_c_api.cpp").read_text(encoding="utf8")
    start = api.index("KIRINKI_API int32_t kirinki_language_prompt_token_id")
    bridge = (HERE / "bridge.cpp").read_text(encoding="utf8")
    (src / "bridge.cpp").write_text(bridge + "\n" + api[start:api.index("\n}", start) + 2], encoding="utf8")
    gemm = src / "lut_gemm.cpp"
    text = gemm.read_text(encoding="utf8")
    index = text.index("    parallel_for(pool,", text.index("void linear_scalar_impl"))
    tile = (HERE / "tile.inc").read_text(encoding="utf8")
    gemm.write_text("#include <wasm_simd128.h>\n" + text[:index] + tile + text[index:], encoding="utf8")


def build(archive: Path, compiler: Path, output: Path) -> None:
    data = archive.read_bytes()
    if len(data) != 3687440 or hashlib.sha256(data).hexdigest() != SOURCE:
        raise ValueError("Unexpected Kirinki source archive")
    output.mkdir()
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(output, filter="data")
    root = output / f"kirinki-{REV}"
    for name in ("LICENSE", "NOTICE"):
        shutil.copyfile(root / name, output / name)
    prepare(root / "cpp/src")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    units = "bridge kbin_loader lut_gemm nn_ops mel_frontend tokenizer overlap_stitcher global_runner"
    objects = []
    for name in units.split():
        objects.append(name + ".o")
        subprocess.run([compiler.resolve(), "-O3", "-msimd128", "-std=c++20", "-fno-exceptions",
                        "-Iinclude", "-c", f"src/{name}.cpp", "-o", objects[-1]],
                       cwd=root / "cpp", check=True, creationflags=flags)
    subprocess.run([compiler.resolve(), "-mexec-model=reactor", "-Wl,-z,stack-size=2097152",
                    "-Wl,--max-memory=402653184", "-Wl,--strip-all", "-Wl,--export=malloc",
                    "-Wl,--export=init", "-Wl,--export=decode", "-Wl,--export=output",
                    *objects, "-o", "../../engine.wasm"], cwd=root / "cpp", check=True, creationflags=flags)
    print(hashlib.sha256((output / "engine.wasm").read_bytes()).hexdigest())


if __name__ == "__main__":
    build(*map(Path, sys.argv[1:]))
