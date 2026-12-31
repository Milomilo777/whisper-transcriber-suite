"""Build an optional process-local Kirinki library from the same archive as WASM."""
import hashlib
import io
import platform
import subprocess
import sys
import tarfile
from pathlib import Path

from build import REV, SOURCE

HERE = Path(__file__).resolve().parent
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def prepare(src: Path) -> None:
    # Adapted from Kirinki (https://github.com/Feanor-Labs/kirinki) — keep the
    # memory reader and the language table, omit POSIX files and other models.
    def edit(name, transform):
        path = src / name
        path.write_text(transform(path.read_text("utf8")), encoding="utf8")

    def memory_only(s):
        s = s[:s.index("kirinki_status_t KbinFile::open(")] + s[s.index("kirinki_status_t KbinFile::open_memory"):]
        return s.replace("#include <sys/mman.h>", "").replace("::munmap(map_ptr_, map_len_);", "").replace(
            "::sysconf(_SC_PAGESIZE)", "4096")

    edit("kbin_loader.cpp", memory_only)
    # Clang does not accept "f16c" in __builtin_cpu_supports. The panel
    # dispatch checks the CPUID bit before the SDK is initialized.
    edit("thread_pool.cpp", lambda s: "#include <thread>\n" + s.replace(
        "long n = ::sysconf(_SC_NPROCESSORS_ONLN);", "long n = std::thread::hardware_concurrency();"
    ).replace('if (__builtin_cpu_supports("f16c")) flags |= KIRINKI_ISA_X86_F16C;', ''))
    api = (src / "kirinki_c_api.cpp").read_text("utf8")
    pos = api.index("KIRINKI_API int32_t kirinki_language_prompt_token_id")
    (src / "lang.inc").write_text(api[pos:api.index("\n}", pos) + 2], encoding="utf8")

    def dispatch(s):
        prefix = "#if defined(__x86_64__)\n#include <map>\n#include <cpuid.h>\n#include <immintrin.h>\n#endif\n"
        pos = s.index("void linear_scalar_impl")
        call = s.index("    parallel_for(pool,", pos)
        return (prefix + s[:pos] + '#if defined(__x86_64__)\n#include "avx.inc"\n#endif\n' + s[pos:call]
                + "#if defined(__x86_64__)\n    if (packed(x, weight, bias, bias_f32, y, M, pool, accumulate)) return;\n"
                + "#endif\n" + s[call:])

    edit("lut_gemm.cpp", dispatch)


def build(archive: Path, compiler: Path, output: Path, *, gcc: str = "15.2.0") -> None:
    # Keep the compiler driver's basename (clang++ and g++ can be symlinks).
    compiler = compiler.absolute()
    version = subprocess.check_output([compiler, "--version"], text=True, creationflags=FLAGS).splitlines()[0]
    target = subprocess.check_output([compiler, "-dumpmachine"], text=True, creationflags=FLAGS).strip()
    library, options, pin = {
        "win32": ("kirinki.dll", ["-shared", "-static", "-Wl,--no-insert-timestamp"], "clang version 20.1.7"),
        "linux": ("libkirinki.so", ["-shared", "-fPIC", "-pthread", "-static-libstdc++"], gcc),
        "darwin": ("libkirinki.dylib", ["-dynamiclib", "-fPIC", "-pthread"], "clang version 20.1.7"),
    }[sys.platform]
    arch = platform.machine().lower().replace("amd64", "x86_64")
    if sys.platform == "darwin":
        options.extend(["-arch", arch, "-Wl,-install_name,@rpath/" + library])
    valid = {
        "win32": target == "x86_64-w64-windows-gnu",
        "linux": target == "x86_64-linux-gnu" and "g++" in version.split()[0],
        "darwin": arch in ("arm64", "x86_64") and "apple-darwin" in target,
    }
    reported = version.split()[-1] if sys.platform == "linux" else version.split(" (")[0]
    if reported != pin or not valid[sys.platform]:
        raise ValueError(f"Expected {pin} for the target architecture")
    data = archive.read_bytes()
    if hashlib.sha256(data).hexdigest() != SOURCE:
        raise ValueError("Unexpected Kirinki source archive")
    output = output.resolve()
    output.mkdir()
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(output, filter="data")
    root = output / f"kirinki-{REV}" / "cpp"
    prepare(root / "src")
    units = "kbin_loader lut_gemm nn_ops mel_frontend tokenizer overlap_stitcher global_runner thread_pool"
    subprocess.run([compiler, "-std=c++20", "-O3", "-fno-math-errno", "-DKIRINKI_BUILD_SHARED",
                    "-fvisibility=hidden", "-Iinclude", "-Isrc", "-I" + str(HERE), *options,
                    *[f"src/{unit}.cpp" for unit in units.split()], HERE / "native.cpp",
                    *(["-lwinpthread"] if sys.platform == "win32" else []), "-o", output / library],
                   cwd=root, check=True, creationflags=FLAGS)
    print(library, hashlib.sha256((output / library).read_bytes()).hexdigest())


if __name__ == "__main__":
    build(*map(Path, sys.argv[1:]))
