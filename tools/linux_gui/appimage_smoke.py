"""Exercise only the finished image under xvfb-run, from outside the checkout."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time


EXTERNAL_KEYS = (
    "LD_LIBRARY_PATH", "LD_LIBRARY_PATH_ORIG", "APPDIR", "APPIMAGE",
    "_PYI_APPLICATION_HOME_DIR", "_PYI_ARCHIVE_FILE",
    "TCL_LIBRARY", "TK_LIBRARY", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "FONTCONFIG_FILE", "FONTCONFIG_PATH",
)


def check_external_env(observed: dict, expected_ld: str) -> None:
    expected = {key: expected_ld if key == "LD_LIBRARY_PATH" else None
                for key in EXTERNAL_KEYS}
    if observed != expected:
        wrong = [key for key in expected if key not in observed or observed[key] != expected[key]]
        raise RuntimeError(f"Unexpected xdg-open environment, check external-env.json: {wrong}")


def opener_probe(profile: Path, receipt: Path) -> dict[str, str]:
    """Capture only allowlisted settings from a separate, system-Python child."""
    tools = profile / "host tools"
    tools.mkdir()
    opener = tools / "xdg-open"
    opener.write_text(f"""#!/usr/bin/python3 -I
import json, os, sys
from pathlib import Path
if sys.argv[1:] != [{str(profile / "logs")!r}]:
    sys.exit(1)
observed = {{key: os.environ.get(key) for key in {EXTERNAL_KEYS!r}}}
Path({str(receipt)!r}).write_text(json.dumps(observed, indent=2), encoding="utf-8")
""", encoding="utf-8")
    opener.chmod(0o755)
    env = {key: value for key, value in os.environ.items() if key not in EXTERNAL_KEYS}
    env["PATH"] = str(tools) + os.pathsep + env["PATH"]
    caller = profile / "caller libraries"
    caller.mkdir()
    env["LD_LIBRARY_PATH"] = str(caller)
    return env


# For transcription Tk supplies coordinates and XTEST clicks the sample.
# Run only on the job's private Xvfb display.
SAMPLE_BUTTON = """
apply {{} {
    set pending [list .]
    while {[llength $pending]} {
        set w [lindex $pending 0]
        set pending [lrange $pending 1 end]
        if {![winfo viewable $w]} continue
        if {[winfo class $w] in {Button TButton} &&
            [$w cget -text] eq "Try it now (sample clip)"} {
            set x [expr {[winfo rootx $w]+[winfo width $w]/2}]
            set y [expr {[winfo rooty $w]+[winfo height $w]/2}]
            return [list $x $y]
        }
        lappend pending {*}[winfo children $w]
    }
    return {}
}}
"""


def check_text(path: Path) -> None:
    # Public domain excerpt documented in docs/SAMPLE_CLIP.md. Allow tiny
    # to misspell proper names without accepting silence or generic speech.
    text = path.read_text(encoding="utf-8-sig")
    words = set(re.findall("[a-z]+", text.lower()))
    expected = set("writing samoa london perhaps pattern wallpaper room bright climate cheap pretty".split())
    print(path, text, flush=True)
    if len(words & expected) < 3:
        raise RuntimeError(f"{path}: expected the Munsell excerpt, matched {words & expected}")


def run(*args, **kwargs):
    print("Running", *args, flush=True)
    kwargs.setdefault("timeout", 60)
    return subprocess.run(args, check=True, **kwargs)


def burn(tools: Path, out: Path) -> None:
    # Use the shipped binaries even if the host has ffmpeg on PATH.
    movie = out / "burn.mp4"
    run(tools / "ffmpeg", "-hide_banner", "-loglevel", "warning",
        "-f", "lavfi", "-i", "color=black:s=640x360:r=10:d=19",
        "-vf", "subtitles=sample.srt", "-c:v", "libx264", movie)
    run(tools / "ffprobe", "-v", "error", "-show_streams", movie)
    # A successful encode alone would miss an empty render or missing font.
    frames = run(tools / "ffmpeg", "-v", "error", "-i", movie, "-vf",
                 "fps=1", "-pix_fmt", "gray", "-f", "rawvideo", "-",
                 stdout=subprocess.PIPE).stdout
    if len(frames) < 18 * 640 * 360 or max(frames) < 120:
        raise RuntimeError("Subtitle burn is truncated or has no visible glyphs")


# Read the same MM:SS / MM:SS indicator that the user sees. Its textvariable
# comes from libvlc.get_time()/get_length(), independent of the button caption.
VIEWER_TRANSPORT = r"""
apply {{} {
    set pending {}
    foreach top [winfo children .] {
        if {[winfo toplevel $top] eq $top &&
            [string match "Transcript *sample_clip.json" [wm title $top]]} {
            lappend pending $top
        }
    }
    set button {}
    set times {}
    while {[llength $pending]} {
        set w [lindex $pending 0]
        set pending [lrange $pending 1 end]
        if {![winfo viewable $w]} continue
        if {[winfo class $w] eq "TButton" &&
            [regexp { (Play|Pause)$} [$w cget -text] -> action]} {
            set state [string tolower $action]
            if {[$w instate disabled]} {set state disabled}
            set x [expr {[winfo rootx $w]+[winfo width $w]/2}]
            set y [expr {[winfo rooty $w]+[winfo height $w]/2}]
            set button [list $x $y $state]
        }
        if {[winfo class $w] eq "TLabel"} {
            set var [$w cget -textvariable]
            if {$var ne "" && [regexp {^00:[0-9]{2} / 00:[0-9]{2}$} [set ::$var] value]} {
                set times [scan $value "00:%d / 00:%d"]
            }
        }
        lappend pending {*}[winfo children $w]
    }
    if {[llength $button] && [llength $times]} {return [concat $button $times]}
    return {}
}}
"""


def playback_advanced(readings: list[tuple[str, int, int]]) -> bool:
    # A changed button, loaded duration, or one position jump cannot pass.
    positive = [elapsed for state, elapsed, total in readings
                if state == "pause" and 0 < elapsed <= total and 17 <= total <= 20]
    return bool(positive) and positive[-1] >= positive[0] + 2


def verify_playback(app, interp: str, out: Path) -> None:
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    readings = []
    clicked = False
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if app.poll() is not None:
                raise RuntimeError(f"GUI exited during playback ({app.returncode})")
            data = root.tk.call("send", interp, VIEWER_TRANSPORT)
            if data:
                x, y, state, elapsed, total = root.tk.splitlist(data)
                reading = str(state), int(elapsed), int(total)
                if not readings or reading != readings[-1]:
                    readings.append(reading)
                    print("Sample viewer (button, elapsed, duration)", reading, flush=True)
                if not clicked and state == "play":
                    run("xdotool", "mousemove", str(x), str(y), "click", "1")
                    clicked = True
                elif clicked and playback_advanced(readings):
                    run("import", "-window", "root", out / "playing.png")
                    run("xdotool", "mousemove", str(x), str(y), "click", "1")
                    return
            time.sleep(0.35)
        raise TimeoutError(f"Sample playback did not advance: clicked={clicked}, readings={readings}")
    finally:
        root.destroy()
        (out / "playback.json").write_text(json.dumps(readings, indent=2), encoding="utf-8")


def read_receipt(receipt: Path, seconds: float = 30) -> dict:
    """The app starts xdg-open without waiting for it, so the file can come later or half written."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return json.loads(receipt.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)


def locate_sample(app, receipt: Path, expected_ld: str) -> tuple[int, int, str]:
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    try:
        deadline = time.monotonic() + 120
        last = ""
        previous = None
        while time.monotonic() < deadline:
            if app.poll() is not None:
                raise RuntimeError(f"GUI exited before click ({app.returncode})")
            for interp in root.winfo_interps():
                if interp == root.tk.call("tk", "appname"):
                    continue
                try:
                    pos = root.tk.call("send", interp, SAMPLE_BUTTON)
                except tk.TclError as exc:
                    last = str(exc)
                    continue
                if not pos:
                    last = f"{interp}: no visible sample button"
                    continue
                x, y = root.tk.splitlist(pos)
                # Allow window-manager placement and startup layout to settle.
                if previous == (x, y):
                    # Invoke the actual Help menu entry.
                    receipt.unlink(missing_ok=True)
                    root.tk.call("send", interp,
                                 '[[. cget -menu] entrycget end -menu] invoke "Open log folder"')
                    check_external_env(read_receipt(receipt), expected_ld)
                    return int(x), int(y), interp
                previous = x, y
            time.sleep(1)
        raise TimeoutError(f"Cannot locate sample button: {last}")
    finally:
        root.destroy()


def wait_for_exit(app) -> None:
    try:
        code = app.wait(timeout=15)
    except subprocess.TimeoutExpired:
        # Some desktops minimize to tray. Only tolerate our own termination.
        app.terminate()
        code = app.wait(timeout=30)
        if code in (-15, 143):
            return
    if code:
        raise RuntimeError(f"GUI exited abnormally during teardown ({code})")


def gui(image: Path, profile: Path, out: Path) -> None:
    def shot(name):
        run("import", "-window", "root", out / f"{name}.png")

    receipt = profile / "external-env.json"
    env = opener_probe(profile, receipt)
    with (out / "gui.log").open("wb") as log:
        wm = subprocess.Popen(["openbox"], stdout=log, stderr=subprocess.STDOUT)
        try:
            time.sleep(2)
            app = subprocess.Popen([image, "--appimage-extract-and-run"], env=env,
                                   stdout=log, stderr=subprocess.STDOUT)
            try:
                x, y, interp = locate_sample(app, receipt, env["LD_LIBRARY_PATH"])
                shot("before")
                run("xdotool", "mousemove", str(x), str(y), "click", "1")
                time.sleep(1)
                shot("clicked")
                deadline = time.monotonic() + 240
                samples = profile / "data" / "samples"
                while time.monotonic() < deadline:
                    if app.poll() is not None:
                        raise RuntimeError(f"GUI exited during job ({app.returncode})")
                    transcripts = list(samples.glob("*.srt"))
                    if transcripts:
                        check_text(transcripts[0])
                        shutil.copyfile(transcripts[0], out / "gui.srt")
                        time.sleep(3)
                        shot("finished")
                        verify_playback(app, interp, out)
                        return
                    time.sleep(1)
                raise TimeoutError(f"No GUI SRT in {samples}")
            except Exception:
                shot("failure")
                raise
            finally:
                if receipt.exists():
                    shutil.copyfile(receipt, out / receipt.name)
                # Ask Tk to quit before terminating the outer extraction wrapper.
                subprocess.run(["xdotool", "search", "--onlyvisible", "--name",
                                "Whisper Transcriber Suite v", "windowactivate",
                                "key", "alt+F4"], check=False, timeout=10)
                wait_for_exit(app)
        finally:
            wm.terminate()
            wm.wait(timeout=10)


def main(image: Path, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        os.chdir(work)
        profile = work / "test profile"
        (profile / "config").mkdir(parents=True)
        hub = profile / "models"
        hub.mkdir()
        os.environ.update(WTS_PROFILE_DIR=str(profile), WTS_UI_LANGUAGE="en",
                          HF_HUB_DISABLE_TELEMETRY="1", HF_HUB_DISABLE_XET="1")
        config = dict(hub_folder=str(hub), device="cpu", compute_type="int8",
                      output_formats=["srt", "json"], quick_start_done=True,
                      first_file_guidance_done=True, telemetry_opt_in=False,
                      update_check_enabled=False)
        (profile / "config/config.json").write_text(json.dumps(config), encoding="utf-8")
        try:
            run(image, "--appimage-extract", stdout=subprocess.DEVNULL, timeout=180)
            bundle = work / "squashfs-root/usr/bin"
            clip = work / "sample.mp3"
            shutil.copyfile(bundle / "assets/sample_clip.mp3", clip)
            with (out / "cli.log").open("wb") as log:
                run(image, "--appimage-extract-and-run", "transcribe", clip,
                    "--model", "tiny", "--language", "en", "--formats", "srt",
                    timeout=600, stdout=log, stderr=subprocess.STDOUT)
            subtitle, = work.glob("*.srt")
            check_text(subtitle)
            shutil.copyfile(subtitle, out / "cli.srt")
            if subtitle.name != "sample.srt":
                shutil.copyfile(subtitle, work / "sample.srt")
            burn(bundle / "bin", out)
            saved = json.loads((profile / "config/config.json").read_text(encoding="utf-8"))
            if saved.get("whisper_model") != "tiny":
                raise RuntimeError("CLI did not save Tiny for the GUI")
            gui(image, profile, out)
        finally:
            if (profile / "logs").exists():
                shutil.copytree(profile / "logs", out / "app-logs", dirs_exist_ok=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]).resolve())
