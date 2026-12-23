"""The macOS build inputs are pinned like the Windows ones.

platform/macos/pyinstaller/fetch_mac_binaries.sh downloads every tool and model
at a fixed version and checks its SHA-256; yt-dlp, Deno and the diarization
models are the same versions and files as platform/windows/build-deps.json.
constraints-macos.txt pins numpy and PyInstaller. The spec bundles and mirrors
bin/diarization.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FETCH = ROOT / "platform" / "macos" / "pyinstaller" / "fetch_mac_binaries.sh"
CONSTRAINTS = ROOT / "platform" / "macos" / "pyinstaller" / "constraints-macos.txt"
SPEC = ROOT / "platform" / "macos" / "pyinstaller" / "whisper_project_mac.spec"
VERIFY = ROOT / "platform" / "macos" / "pyinstaller" / "verify_mac_bundle.sh"


def _vars(text: str) -> dict[str, str]:
    return dict(re.findall(r'(?m)^([A-Z0-9_]+)="([^"]*)"$', text))


def _windows_pin(name: str) -> dict:
    deps = json.loads((ROOT / "platform" / "windows" / "build-deps.json").read_text(encoding="utf-8"))
    return next(d for d in deps["deps"] if d["name"] == name)


def _code(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def test_no_download_follows_latest():
    code = _code(FETCH.read_text(encoding="utf-8"))
    assert "latest" not in code
    assert "getrelease" not in code


def test_every_pinned_url_has_a_sha256():
    v = _vars(FETCH.read_text(encoding="utf-8"))
    urls = [k for k in v if k.endswith("_URL")]
    assert len(urls) >= 6
    for key in urls:
        assert v[key].startswith("https://"), key
        assert re.fullmatch(r"[0-9a-f]{64}", v[key[: -len("_URL")] + "_SHA256"]), key
    for key in ("YTDLP_MACOS_ZIP_SHA256", "DENO_X86_64_SHA256", "DENO_AARCH64_SHA256"):
        assert re.fullmatch(r"[0-9a-f]{64}", v[key]), key


def test_every_download_is_checked():
    code = _code(FETCH.read_text(encoding="utf-8"))
    # Only download() fetches (curl, or Python where macOS 10.15's curl cannot do the TLS), and only
    # the checked helper calls download().
    assert len(re.findall(r"^\s*curl\s", code, re.M)) == 1  # command lines, not messages
    assert code.count("urlopen(") == 1
    dl = code[code.index("download() {"):]
    dl = dl[: dl.index("\n}\n")]
    assert re.search(r"^\s*curl\s", dl, re.M) and "urlopen(" in dl
    assert code.count('download "') == 1
    assert 'fetch_checked() {' in code and '[ "$got" = "$2" ]' in code
    # Written to a temp file and moved only after the hash check.
    helper = code[code.index("fetch_checked() {"):]
    helper = helper[: helper.index("\n}\n")]
    assert helper.index('[ "$got" = "$2" ]') < helper.index('mv -f "$part" "$3"')
    assert 'download "$1" "$part"' in helper


def test_a_kept_tool_must_match_its_pinned_executable_hash():
    text = FETCH.read_text(encoding="utf-8")
    v = _vars(text)
    pins = [k for k in v if k.endswith("_BIN_SHA256")]
    assert pins
    for key in pins:
        assert re.fullmatch(r"[0-9a-f]{64}", v[key]), key
    tool = _code(text)
    tool = tool[tool.index("fetch_tool() {"):]
    tool = tool[: tool.index("\n}\n")]
    # The copy in bin/ is kept only when its own SHA-256 equals the pin; otherwise it is downloaded.
    assert '= "${!binsha}" ]' in tool and "shasum -a 256" in tool
    assert tool.index("return 0") < tool.index("fetch_zip")


def test_ytdlp_and_deno_match_the_windows_pins():
    v = _vars(FETCH.read_text(encoding="utf-8"))
    assert v["YTDLP_VERSION"] == _windows_pin("yt-dlp")["version"]
    assert v["DENO_VERSION"] == _windows_pin("deno")["version"]


def test_ytdlp_bundles_the_updated_youtube_player_and_solver():
    # 2026.12.06 reworked YouTube player handling (EJS 0.9.0); 2026.12.12 repairs two of its clients.
    pin = _windows_pin("yt-dlp")
    version = pin["version"]
    assert tuple(map(int, version.split("."))) >= (2026, 12, 12)
    assert pin["url"] == f"https://github.com/yt-dlp/yt-dlp/releases/download/{version}/yt-dlp.exe"
    assert pin["files"][0]["sha256"] == pin["sha256"]
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert f"/yt-dlp/tree/{version}#licensing" in notices
    assert f"/yt-dlp/blob/{version}/THIRD_PARTY_LICENSES.txt" in notices


def test_diarization_models_match_the_windows_pins():
    text = FETCH.read_text(encoding="utf-8")
    v = _vars(text)
    for key, name, target in (
        ("DIAR_SEGMENTATION", "diarization-segmentation", "segmentation.onnx"),
        ("DIAR_EMBEDDING", "diarization-embedding", "embedding.onnx"),
    ):
        pin = _windows_pin(name)
        assert v[key + "_URL"] == pin["url"]
        assert v[key + "_SHA256"] == pin["sha256"]
        assert pin["files"][0]["to"] == "bin/diarization/" + target
        assert f'"$BIN/diarization/{target}"' in text


def test_ffplay_is_no_longer_fetched_or_required():
    code = _code(FETCH.read_text(encoding="utf-8"))
    assert "for t in ffmpeg ffprobe; do" in code
    assert 'rm -f "$BIN/ffplay"' in code
    spec = _code(SPEC.read_text(encoding="utf-8"))
    assert "ffplay" not in spec


def test_spec_requires_and_mirrors_the_diarization_folder():
    spec = _code(SPEC.read_text(encoding="utf-8"))
    assert "for _n in ('segmentation.onnx', 'embedding.onnx'):" in spec
    # Every folder in Frameworks/bin gets its Contents/MacOS/bin link, not only yt-dlp's.
    assert "_is_dir = os.path.isdir(_target)" in spec


def test_spec_ships_the_licence_and_the_notices():
    spec = _code(SPEC.read_text(encoding="utf-8"))
    assert "(os.path.join(_REPO_ROOT, 'LICENSE'), '.')" in spec
    assert "(os.path.join(_REPO_ROOT, 'THIRD_PARTY_NOTICES.md'), '.')" in spec


def test_constraints_pin_numpy_and_pyinstaller():
    pins = dict(
        re.findall(r"(?m)^([A-Za-z0-9_.-]+)==(\S+)$", CONSTRAINTS.read_text(encoding="utf-8"))
    )
    assert pins.get("numpy") == "1.26.4"
    assert re.fullmatch(r"\d+\.\d+\.\d+", pins.get("pyinstaller", ""))
    assert pins.get("onnxruntime") == "1.19.2"


def _filter_check_snippet() -> str:
    lines = VERIFY.read_text(encoding="utf-8").splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith('filters="$('))
    end = next(i for i in range(start, len(lines)) if lines[i].lstrip().startswith("|| {"))
    return "\n".join(lines[start : end + 1])


def _find_bash() -> str | None:
    """A real bash. On Windows the PATH can offer the WSL launcher stub
    (WindowsApps or System32 bash.exe), which prints a UTF-16 "install WSL"
    message instead of running the script; prefer Git for Windows' bash."""
    candidates = []
    git = shutil.which("git")
    if git:
        candidates.append(Path(git).resolve().parent.parent / "bin" / "bash.exe")
    found = shutil.which("bash")
    if found:
        candidates.append(Path(found))
    for cand in candidates:
        low = str(cand).lower()
        if "windowsapps" in low or "system32" in low or not cand.is_file():
            continue
        try:
            probe = subprocess.run([str(cand), "-c", "echo ok"], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0 and probe.stdout.strip() == "ok":
            return str(cand)
    return None


def _run_filter_check(tmp_path: Path, filter_list: str) -> subprocess.CompletedProcess:
    bash = _find_bash()
    if bash is None:
        pytest.skip("no working bash (Git for Windows or a Unix shell) is installed")
    fake = tmp_path / "ffmpeg"
    fake.write_text("#!/usr/bin/env bash\ncat <<'LIST'\n" + filter_list + "LIST\n", encoding="utf-8", newline="\n")
    fake.chmod(0o755)
    script = tmp_path / "check.sh"
    script.write_text(
        "set -uo pipefail\nB='" + tmp_path.as_posix() + "'\nbad=0\n" + _filter_check_snippet() + '\necho "bad=$bad"\n',
        encoding="utf-8", newline="\n",
    )
    return subprocess.run([bash, str(script)], capture_output=True, text=True, timeout=60)


_FILTERS_WITH = (
    "Filters:\n  T.. = Timeline support\n"
    " ... scale             V->V       Scale the input video size.\n"
    " .S. ass               V->V       Render ASS subtitles onto input video using the libass library.\n"
    " .S. subtitles         V->V       Render text subtitles onto input video using the libass library.\n"
)


def test_bundle_check_passes_an_ffmpeg_that_lists_the_subtitles_filter(tmp_path):
    done = _run_filter_check(tmp_path, _FILTERS_WITH)
    assert done.stdout.strip().endswith("bad=0"), done.stdout + done.stderr


def test_bundle_check_fails_an_ffmpeg_without_the_subtitles_filter(tmp_path):
    without = "".join(ln + "\n" for ln in _FILTERS_WITH.splitlines() if " subtitles " not in ln)
    done = _run_filter_check(tmp_path, without)
    assert "no 'subtitles' filter" in done.stdout
    assert done.stdout.strip().endswith("bad=1"), done.stdout + done.stderr
