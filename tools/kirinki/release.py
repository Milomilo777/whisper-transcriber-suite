"""Stage, exercise and verify the direct-download Kirinki worker. Run from repo root."""
import hashlib
import os
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

from build import REV, SOURCE
from native import FLAGS, build

WORKER = Path("core/backends/kirinki")
WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin" and platform.machine() == "arm64"
LIB = "libkirinki.dylib" if MAC else ("kirinki.dll" if WINDOWS else "libkirinki.so")
LLVM = "llvm-mingw-20250613-ucrt-x86_64"
GCC = {
    "gcc-11-base": (20810, "db854b9af0f94eded5039830177f57a5b2d529f76e2b5b0de8ec0b26f7aedc83"),
    "g++-11": (11391844, "373f35df458c26a7461473409628f88c0787679068e0fc794be6d01ebc8cfb3d"),
    "gcc-11": (20082430, "0320b98a2d4664b10f6de2ec3f3e2409cb8c3dbec8c32d938a6beaa78e1fed76"),
    "cpp-11": (9966190, "4a5f4f03b461f56c765e124677c89dc0bc981035527f3b7c2d3b4a2efad6cff5"),
    "libstdc++-11-dev": (2083066, "9bf057085dbce0f9b06157df34ca55819d8f5c0262cd7de1eac7515b5138a8a2"),
    "libgcc-11-dev": (2526190, "adae5a301c7899c1bce8ae26b5423716a47e516df25c09d6d536607bc34853bc"),
}


def verify(path, size, digest):
    with path.open("rb") as stream:
        actual = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            actual.update(block)
    if path.stat().st_size != size or actual.hexdigest() != digest:
        raise ValueError(f"Wrong size or SHA-256 for {path.name}")


def fetch(name, url, size, digest):
    cache = Path(os.environ["RUNNER_TEMP"]) / "kirinki"
    cache.mkdir(exist_ok=True)
    path = cache / name
    if path.exists():
        verify(path, size, digest)
    else:
        with tempfile.TemporaryDirectory(dir=cache) as work:
            partial = Path(work) / name
            run("curl.exe" if WINDOWS else "curl", "--proto", "=https", "--proto-redir", "=https",
                "-fsSL", "--retry", "3", "-o", partial, url)
            verify(partial, size, digest)
            partial.replace(path)
    print(name, size, digest, flush=True)
    return path


def run(*cmd, **kwargs):
    result = subprocess.run(cmd, creationflags=FLAGS, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs)
    if result.stdout:
        sys.stdout.buffer.write(result.stdout)
        sys.stdout.buffer.flush()
    result.check_returncode()


def stage(tmp):
    for target in (WORKER / LIB, WORKER / "native-NOTICE"):
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"Use a clean checkout, found {target}")
    sdk = fetch("engine.tar.gz", f"https://codeload.github.com/Feanor-Labs/kirinki/tar.gz/{REV}",
                3687440, SOURCE)
    if WINDOWS:
        archive = fetch("llvm.zip", f"https://github.com/mstorsjo/llvm-mingw/releases/download/20250613/{LLVM}.zip",
                        152446205, "45145c035d9246e1de16f1873aa9afa863d93909f4a8f363e2eb38a04031d3c3")
        with zipfile.ZipFile(archive) as z:
            z.extractall(tmp)
        root = tmp / LLVM
        compiler = root / "bin/x86_64-w64-mingw32-clang++.exe"
        mingw = root / "x86_64-w64-mingw32/share/mingw32"
        notices = [root / "LICENSE.TXT", mingw / "COPYING.MinGW-w64-runtime.txt", mingw / "COPYING.winpthreads.txt"]
    elif MAC:
        archive = fetch("llvm.tar.xz", "https://github.com/llvm/llvm-project/releases/download/"
                        "llvmorg-20.1.7/LLVM-20.1.7-macOS-ARM64.tar.xz", 1449924896,
                        "6aa75de00575ad0663183b00f00f39992ded611b5136e57649ace1e6a53c0d16")
        run("tar", "-xf", archive, "-C", tmp)
        compiler = next(tmp.glob("LLVM*/bin/clang++"))
        notices = [WORKER / "LICENSE"]
    else:
        for name, pin in GCC.items():
            url = ("https://mirrors.edge.kernel.org/ubuntu/pool/main/g/gcc-11/"
                   + name.replace("+", "%2B") + "_11.2.0-19ubuntu1_amd64.deb")
            run("dpkg-deb", "-x", fetch(name + ".deb", url, *pin), tmp)
        compiler = tmp / "usr/bin/g++-11"
        notices = [tmp / "usr/share/doc/gcc-11-base/copyright"]
    build(sdk, compiler, tmp / "out", gcc="11.2.0")
    if MAC:
        run("codesign", "--force", "--sign", "-", tmp / "out" / LIB)
    elif not WINDOWS:
        run(sys.executable, "platform/linux/glibc_floor.py", tmp / "out")
    (WORKER / "native-NOTICE").write_bytes(b"\n\n".join(n.read_bytes() for n in notices))
    shutil.copyfile(tmp / "out" / LIB, WORKER / LIB)


def test(tmp, deno, ffmpeg):
    model = fetch("global.zip", "https://huggingface.co/FeanorLabs/Kirinki-Global/resolve/"
                  "89ee3f888432076d31830bc5373405cdd62b317a/portable/kirinki-global-v1.zip",
                  133233274, "ac0e9efac7337aac28cd6973a9b3bb8741a36a7e578417e9153ed451063d39e9")
    pcm = tmp / "speech.raw"
    run(ffmpeg, "-nostdin", "-v", "error", "-i", "assets/sample_clip.mp3", "-t", "6", "-ar", "16000",
        "-ac", "1", "-f", "f32le", pcm)
    run(deno, "test", "--no-config", "--no-lock", "--allow-read", "--allow-env=KIRINKI_TEST_ARCHIVE",
        f"--allow-ffi=./{WORKER.as_posix()}/{LIB}", "tools/kirinki/native_test.mjs", "--", pcm,
        env={**os.environ, "KIRINKI_TEST_ARCHIVE": str(model)})


def check(root):
    archive = zipfile.ZipFile(root) if root.is_file() else None
    try:
        for name in ("run.mjs", "native.mjs", "host.mjs", "rows.mjs", "speech.mjs", "engine.wasm",
                     "relaxed.wasm", "threads.wasm", "LICENSE", "NOTICE", "MODEL-NOTICE",
                     LIB, "native-NOTICE"):
            path = WORKER / name
            if not archive and (root / path).is_symlink():
                raise ValueError(f"Unexpected packaged symlink: {path}")
            data = archive.read(path.as_posix()) if archive else (root / path).read_bytes()
            if not data or data != path.read_bytes():
                raise ValueError(f"Packaged bytes differ for {path}")
        print(root, LIB, hashlib.sha256((WORKER / LIB).read_bytes()).hexdigest())
    finally:
        if archive:
            archive.close()


if __name__ == "__main__":
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as directory:
        if sys.argv[1] == "check":
            check(Path(sys.argv[2]))
        else:
            {"stage": stage, "test": test}[sys.argv[1]](Path(directory), *sys.argv[2:])
    print(f"Kirinki {sys.argv[1]} took {time.monotonic() - start:.1f}s")
