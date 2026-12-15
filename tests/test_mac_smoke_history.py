"""The frozen smoke CLI should have its own temporary history."""

from pathlib import Path
import shlex


def test_smoke_cli_keeps_history_out_of_the_real_home(tmp_path):
    script = Path(__file__).resolve().parents[1] / "platform/macos/pyinstaller/smoke_test_app.sh"
    line = next(line for line in script.read_text(encoding="utf-8").splitlines()
                if '"$BIN" transcribe' in line)
    prefix = shlex.split(line.partition('"$BIN"')[0])
    # The caller has explicitly requested a disposable profile.
    home = tmp_path / "real-home"
    profile = tmp_path / "isolated"
    env = {"HOME": str(home), "WTS_PROFILE_DIR": str(profile)}
    if "-i" in prefix:
        env.clear()
    for arg in prefix:
        if "=" in arg:
            key, value = arg.split("=", 1)
            env[key] = value.replace("$HOME", str(home)).replace("$WTS_PROFILE_DIR", str(profile))
    assert env.get("WTS_PROFILE_DIR") or (env.get("HOME") and Path(env["HOME"]) != home)
