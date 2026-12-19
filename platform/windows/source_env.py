"""Synchronize the Windows source environment after pulling the checkout."""
import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
import sys

REQUIREMENTS = Path("requirements.txt")
MARKER = Path(".venv/.requirements.sha256")


def run(*args):
    # Never let a pip configuration redirect the install or turn it into a dry run.
    env = dict(os.environ, PIP_CONFIG_FILE=os.devnull)
    for option in ("TARGET", "PREFIX", "ROOT", "DRY_RUN", "USER", "PYTHON", "NO_DEPS"):
        env.pop("PIP_" + option, None)
    # A windowless child cannot rely on inheriting the parent's console handles.
    with subprocess.Popen(
        [sys.executable, "-I", "-X", "utf8", "-u", "-m", *args],
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
    ) as process:
        for line in process.stdout:
            print(line, end="", flush=True)
        return process.wait() == 0


def install(upgrade):
    if importlib.util.find_spec("pip") is None and not run("ensurepip", "--upgrade"):
        return False
    if upgrade:
        run("pip", "install", "--upgrade", "pip", "wheel")
    flags = ["--upgrade"] if upgrade else []
    return run("pip", "install", *flags, "-r", str(REQUIREMENTS.absolute()))


def sync(upgrade):
    if sys.prefix == sys.base_prefix or not Path(sys.prefix).samefile(".venv"):
        sys.exit("Refusing to install outside the project .venv.")
    manifest = REQUIREMENTS.read_bytes()
    digest = hashlib.sha256(manifest).hexdigest().encode("ascii")
    if not upgrade and MARKER.is_file() and MARKER.read_bytes() == digest:
        return

    # Even if the manifest is later reverted, a partial install needs repair.
    MARKER.unlink(missing_ok=True)
    print("[whisper] installing requirements in .venv ...", flush=True)
    if install(upgrade) and REQUIREMENTS.read_bytes() == manifest:
        MARKER.write_bytes(digest)
    elif upgrade:
        sys.exit("Dependency install failed or requirements changed. Retry the update.")
    else:
        print("[whisper] WARNING: setup incomplete. Trying existing packages. "
              "Setup will retry next time.", flush=True)


if __name__ == "__main__":
    sync(sys.argv[1] == "update")
