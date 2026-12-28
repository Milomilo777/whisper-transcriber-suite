"""Exercise the Linux spec with a recording Analysis, without installing PyInstaller."""

import ast
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
LINUX = ROOT / "platform/linux"


def _record_spec(monkeypatch, extra=(), data=()):
    def record(*args, **kw):
        if "hiddenimports" in kw:
            kw["binaries"].extend(extra)
            kw["datas"].extend(data)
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


def test_linux_spec_leaves_out_the_vulnerable_image_math(monkeypatch):
    # GHSA-rr9w-vmjp-9cg9: Pillow up to 13.0.0 and no fixed release to pin.
    analysis = _record_spec(monkeypatch)["a"]
    assert {"PIL.ImageMath", "PIL._imagingmath"} <= set(analysis.excludes)
    assert not set(analysis.excludes) & set(analysis.hiddenimports)
    users = [path for folder in ("app", "core") for path in (ROOT / folder).rglob("*.py")
             if "ImageMath" in path.read_text(encoding="utf-8")]
    assert users == []


def test_the_image_carries_its_licence_texts_and_no_gnu_readline(monkeypatch):
    assert "readline" in _record_spec(monkeypatch)["a"].excludes
    script = (LINUX / "build_appimage.sh").read_text(encoding="utf-8")
    pack = script.index('"$work/appimagetool" --appimage-extract-and-run')
    for check in ('test -s "$payload/notices/python/CPython.txt"\n',
                  'test -s "$payload/notices/ubuntu/libjack-jackd2-0.txt"\n',
                  'test -z "$(find "$payload" -name "*readline*.so*")"\n'):
        assert 0 < script.index(check) < pack
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    for part in ("**python-xlib**", "**ALSA library**", "JACK client library", "Berkeley DB 5.3",
                 "the macOS app and the Linux AppImage (`platform/windows/build-deps.json`"):
        assert part in notices, part


def test_linux_spec_ships_the_windows_data_files(monkeypatch):
    spec = ast.parse((ROOT / "whisper_project_onedir.spec").read_text(encoding="utf-8"))
    datas = next(x.value for x in ast.walk(spec) if isinstance(x, ast.keyword) and x.arg == "datas")
    windows = {tuple(ast.literal_eval(x)) for x in datas.elts if isinstance(x, ast.Tuple)}
    windows.remove(("bin", "bin"))  # build_appimage.sh puts the Linux tools there itself
    assert ("app/locales", "app/locales") in windows
    linux = {(Path(source).relative_to(ROOT).as_posix(), target)
             for source, target in _record_spec(monkeypatch)["a"].datas}
    assert windows <= linux


def test_pinned_packages_satisfy_the_runtime_requirements():
    requirements = pytest.importorskip("packaging.requirements")
    pins = {}
    for line in (LINUX / "appimage-requirements.txt").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            name, version = line.split()[0].split("==")
            pins[name.lower()] = version
    checked = 0
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if not (text := line.split("#")[0].strip()):
            continue
        wanted = requirements.Requirement(text)
        if wanted.marker and not wanted.marker.evaluate({"sys_platform": "linux"}):
            continue
        assert pins[wanted.name.lower().replace("_", "-")] in wanted.specifier, text
        checked += 1
    assert checked > 15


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


def test_libraries_of_the_desktop_stay_out_of_the_image(monkeypatch):
    # An older libasound does not load the plug-in of PipeWire (raw microphone), an older fontconfig
    # keeps VLC from loading its decoders (no picture).
    left_out = ["libstdc++.so.6", "libgcc_s.so.1", "libasound.so.2", "libX11.so.6", "libXau.so.6", "libXdmcp.so.6",
                "libfontconfig.so.1", "libfreetype.so.6", "libpng16.so.16", "libexpat.so.1", "libuuid.so.1", "libz.so.1"]
    kept = ["libgcc_s-private.so.1", "libportaudio.so.2", "libXft.so.2", "libXss.so.1", "libtk8.6.so", "libbz2.so.1.0",
            "libasound-fb5348bf.so.2.0.0", "pillow.libs/libfreetype-57f805ba.so.6.20.6"]
    entries = [(name, "/lib/" + name, "BINARY") for name in left_out + kept]
    result = _record_spec(monkeypatch, entries)["a"].binaries
    assert [item[0] for item in result if item in entries] == kept


def test_the_modules_of_tcl_lie_where_a_moved_tcl_looks(monkeypatch):
    # Tcl looks in tcl8/8.6 beside its library; Ubuntu keeps them inside it, and found none in the image.
    # Without msgcat Tk's own boxes say Yes and No in every language.
    entries = [(name, "/usr/share/tcltk/" + name, "DATA") for name in (
        "_tcl_data/init.tcl", "_tcl_data/tcl8/msgcat-1.6.1.tm", "_tcl_data/tcl8/platform/shell-1.1.4.tm")]
    names = [item[0] for item in _record_spec(monkeypatch, data=entries)["a"].datas]
    assert names[-3:] == ["_tcl_data/init.tcl", "tcl8/8.6/msgcat-1.6.1.tm", "tcl8/8.6/platform/shell-1.1.4.tm"]


def test_the_build_fails_when_a_library_of_the_desktop_is_in_the_image(tmp_path):
    audit = runpy.run_path(str(LINUX / "glibc_floor.py"))
    assert {"libasound.so.2", "libfontconfig.so.1", "libX11.so.6"} <= audit["HOST_LIBRARIES"]
    (tmp_path / "usr/bin").mkdir(parents=True)
    (tmp_path / "usr/bin/libasound.so.2").write_bytes(b"")
    with pytest.raises(SystemExit, match="libasound"):
        audit["audit"](tmp_path)
