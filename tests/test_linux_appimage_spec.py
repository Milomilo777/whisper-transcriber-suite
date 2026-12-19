"""Exercise the Linux spec with a recording Analysis, without installing PyInstaller."""

import ast
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
LINUX = ROOT / "platform/linux"


def _record_spec(monkeypatch, extra=()):
    def record(*args, **kw):
        if "hiddenimports" in kw:
            kw["binaries"].extend(extra)
        return SimpleNamespace(pure=[], scripts=[], **kw)

    hooks = SimpleNamespace(collect_all=lambda name: ([], [], [name]),
                            collect_submodules=lambda name: [name],
                            copy_metadata=lambda name: [])
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", hooks)
    return runpy.run_path(str(LINUX / "whisper_project_linux.spec"), init_globals={
        "SPECPATH": str(LINUX), "Analysis": record, "EXE": record,
        "PYZ": record, "COLLECT": record,
    })


def test_linux_spec_includes_pillow_tk_finder(monkeypatch):
    # The native _imagingtk extension imports this by name on first PhotoImage.
    assert "PIL._tkinter_finder" in _record_spec(monkeypatch)["a"].hiddenimports


def test_linux_spec_includes_windows_imports(monkeypatch):
    spec = ast.parse((ROOT / "whisper_project_onedir.spec").read_text(encoding="utf-8"))
    hidden = next(x.value for x in ast.walk(spec) if isinstance(x, ast.keyword)
                  and x.arg == "hiddenimports")
    required = {x.value for x in hidden.elts if isinstance(x, ast.Constant)}
    assert {"core.worker", "app.i18n", "core.live", "bidi.bidi"} <= required
    state = _record_spec(monkeypatch)
    actual = set(state["a"].hiddenimports)
    assert required <= actual
    assert {"pystray._xorg", "Xlib", "tkinterdnd2", "_cffi_backend"} <= actual
    assert state["exe"].contents_directory == "."

def test_portaudio_resolution_is_narrow(monkeypatch, tmp_path):
    import ctypes.util

    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(ctypes.util, "find_library", lambda name: "host:" + name)
    runpy.run_path(str(LINUX / "rthook_portaudio.py"))
    assert ctypes.util.find_library("portaudio") == str(tmp_path / "libportaudio.so.2")
    assert ctypes.util.find_library("portaudio-extra") == "host:portaudio-extra"

def test_apprun_defaults_to_cpu_but_accepts_explicit_devices():
    script = (LINUX / "build_appimage.sh").read_text(encoding="utf-8")
    run = script.split("<<'RUN'\n")[1].split("\nRUN\n")[0]
    assert "export CUDA_VISIBLE_DEVICES=${CUDA_VISIBLE_DEVICES-}\n" in run
    assert run.endswith('exec "$(dirname "$0")/usr/bin/WhisperTranscriberSuite" "$@"')


def test_desktop_cpp_runtime(monkeypatch):
    names = ["libstdc++.so.6", "libgcc_s.so.1", "libgcc_s-private.so.1", "libX11.so.6"]
    entries = [(name, "/lib/" + name, "BINARY") for name in names]
    result = _record_spec(monkeypatch, entries)["a"].binaries
    assert [item for item in result if item in entries] == entries[2:]
