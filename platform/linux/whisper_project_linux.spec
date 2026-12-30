"""Linux CPU onedir. Build from the repository root with build_appimage.sh."""

import ast
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

here = Path(SPECPATH)
root = here.parents[1]
# Share literal imports without executing the Windows EXE/COLLECT pipeline.
# Starred entries collect platform-dependent packages and are handled below.
windows = ast.parse((root / "whisper_project_onedir.spec").read_text(encoding="utf-8"))
imports = next(node.value for node in ast.walk(windows)
               if isinstance(node, ast.keyword) and node.arg == "hiddenimports")
hidden = [item.value for item in imports.elts if isinstance(item, ast.Constant)]
hidden += ["pystray._xorg", "_cffi_backend", "_sounddevice", "tkinterdnd2"]
# Pillow's native _imagingtk imports this helper when ImageTk draws the first
# PhotoImage. PyInstaller can see the extension but not its C-level import.
hidden.append("PIL._tkinter_finder")
hidden += collect_submodules("Xlib")
datas = [(str(root / path), path) for path in (
    "assets", "core/backends/kirinki", "core/server/static", "core/writers/templates", "app/locales",
)]
datas += [(str(root / "core" / name), "core") for name in (
    "telemetry_registry.json", "opencc.zip", "model_manifest.json",
)]
datas += [(str(root / name), ".") for name in ("LICENSE", "THIRD_PARTY_NOTICES.md")]
binaries = [("/usr/lib/x86_64-linux-gnu/libportaudio.so.2", ".")]
# VAD models, delayed native imports, lazy Hub exports, themes and RTL shaping.
for pkg in (
    "faster_whisper", "ctranslate2", "av", "onnxruntime", "pywhispercpp",
    "sherpa_onnx", "huggingface_hub", "sv_ttk", "arabic_reshaper", "bidi",
):
    data, libs, modules = collect_all(pkg)
    datas += data
    binaries += libs
    hidden += modules
for dist in ("sherpa-onnx-core", "tokenizers", "numpy", "reportlab"):
    datas += copy_metadata(dist)

a = Analysis(
    [str(root / "gui.py")], pathex=[str(root)], binaries=binaries, datas=datas,
    hiddenimports=hidden, runtime_hooks=[str(root / "platform/rthook_pyz.py"), str(here / "rthook_children.py"), str(here / "rthook_portaudio.py")],
    # Nothing here uses ImageMath, and its native half can crash on a crafted
    # image (GHSA-rr9w-vmjp-9cg9, no fixed Pillow release yet): never pack it.
    # GNU Readline is GPL and only serves an interactive Python prompt.
    excludes=["PIL.ImageMath", "PIL._imagingmath", "readline"],
)
# Plug-ins of the desktop share our loader namespace: these must be its own.
host = {line for line in (here / "host_libraries.txt").read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")}
a.binaries = [item for item in a.binaries if item[0] not in host]
# Ubuntu keeps the modules of Tcl inside its library. Tcl knows that path only on Ubuntu itself; a moved one
# looks beside the library. Without msgcat the buttons of Tk's boxes stay English.
inside = "_tcl_data/tcl8/"
a.datas = [("tcl8/8.6/" + item[0][len(inside):], *item[1:]) if item[0].startswith(inside) else item
           for item in a.datas]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], name="WhisperTranscriberSuite",
          exclude_binaries=True, console=True, contents_directory=".")
coll = COLLECT(exe, a.binaries, a.datas, name=exe.name)
