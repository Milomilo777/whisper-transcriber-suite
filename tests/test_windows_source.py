"""Drive the Windows source entry points through cmd, with no network or GUI."""
from functools import cache
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import venv
import zipfile

import pytest

from tests.timing import HANG_TIMEOUT

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows source checkout")
UPDATE = "platform/windows/update.bat"
LAUNCH = "run_from_source.bat"


def fake_exe(path, code, interpreter=sys.executable):
    # Use pip's Windows entry point wrapper just as in test_update_entrypoint_audit.
    import pip._vendor.distlib
    stub = Path(pip._vendor.distlib.__file__).with_name(
        "t64.exe" if struct.calcsize("P") == 8 else "t32.exe")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("__main__.py", code)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(stub.read_bytes() + f'#!"{interpreter}"\n'.encode() + buffer.getvalue())


def copy_setup(source):
    for helper in (ROOT / "platform/windows").glob("source_env.*"):
        shutil.copy(helper, source / "platform/windows")


LOG = """
from pathlib import Path
import json, os, sys
def log(*row):
    with Path("events").open("a", encoding="utf8") as stream:
        print(json.dumps(row), file=stream)
"""
PYTHON = LOG + """
import shutil, venv
exe = Path(sys.argv[0])
args = sys.argv[1:]
log(exe.parent.name, *args)
if exe.parent.name == 'WindowsApps' and exe.name != 'py.exe':
    sys.exit(90)
if exe.name == 'py.exe':
    selector = args.pop(0)
    versions = os.environ['VERSIONS'].split()
    if not versions or selector not in ['-3', *['-' + v for v in versions]]:
        sys.exit(1)
    version = versions[0] if selector == '-3' else selector[1:]
else:
    version = exe.parent.name
if '-c' in args:
    sys.version_info = tuple(map(int, version.split('.'))) + (0, 'final', 0)
    exec(args[-1])
elif args[-3:] == ['-m', 'venv', '.venv']:
    log('create', version)
    if os.getenv('FAIL_CREATE'):
        sys.exit(71)
    venv.EnvBuilder(with_pip=False).create('.venv')
    shutil.copy('fake-pip', '.venv/Lib/site-packages/pip.py')
else:
    sys.exit(92)
"""
PIP = LOG + """
log('pip', sys.prefix, *sys.argv[1:])
if '-r' in sys.argv:
    req = Path(sys.argv[sys.argv.index('-r')+1])
    log('requirements', req.read_text())
    for key in ("PIP_TARGET", "PIP_PREFIX", "PIP_ROOT", "PIP_DRY_RUN", "PIP_USER", "PIP_PYTHON"):
        if os.getenv(key):
            log("redirect", key)
    if os.getenv("INTERRUPT"):
        os._exit(49)
    print('visible progress')
    if os.getenv('CHANGE'):
        req.write_text('concurrent')
    sys.exit(int(os.getenv('FAIL_PIP', 0)))
"""
GIT = LOG + """
log('git', *sys.argv[1:])
if os.getenv('PULL'):
    Path('requirements.txt').write_text(os.environ['PULL'])
sys.exit(int(os.getenv('FAIL_GIT', 0)))
"""


@cache
def pause_prompt():
    result = subprocess.run(
        [os.environ["COMSPEC"], "/d", "/c", "pause"], input=b"x", capture_output=True,
        timeout=HANG_TIMEOUT, creationflags=subprocess.CREATE_NO_WINDOW)
    return result.stdout.strip()


class Checkout:
    def __init__(self, tmp, name):
        self.root = tmp / name
        (self.root / "platform/windows").mkdir(parents=True)
        for script in [LAUNCH, UPDATE]:
            shutil.copy(ROOT / script, self.root / script)
        copy_setup(self.root)
        self.req = self.root / "requirements.txt"
        self.req.write_text("one")
        (self.root / ".git").write_text("gitdir: unused")
        (self.root / "fake-pip").write_text(PIP)
        (self.root / "core.py").write_text("__version__ = 'test'")
        (self.root / "app.py").write_text("class App: pass")
        (self.root / "gui.py").write_text(LOG + """
log('gui', sys.prefix)
sys.exit(int(os.getenv('FAIL_GUI', 0)))
""")
        self.bin = tmp / "bin"
        fake_exe(self.bin / "git.exe", GIT)
        fake_exe(self.bin / "py.exe", PYTHON)
        self.paths = [self.bin, tmp / "WindowsApps"]
        self.venv = self.root / ".venv"
        fake_exe(self.paths[1] / "python.exe", PYTHON)

    def python(self, version, name="python.exe"):
        folder = self.root.parent / "میز کار (A&B)" / version
        self.paths.append(folder)
        fake_exe(folder / name, PYTHON)

    def run(self, script=LAUNCH, *, versions="3.12 3.11", fail=False, **env):
        cmd = os.environ["COMSPEC"]
        path = os.pathsep.join(map(str, [*self.paths, Path(cmd).parent]))
        events = self.root / "events"
        events.write_text("")
        result = subprocess.run(
            f'"{cmd}" /d /s /c ""{self.root / script}""', cwd=self.root.parent,
            env={**os.environ, "PATH": path, "VERSIONS": versions, "PIP_NO_INDEX": "1",
                 "PIP_CONFIG_FILE": os.devnull, **env},
            capture_output=True, input=b"x\r\n", timeout=2 * HANG_TIMEOUT,  # builds a real venv
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.output = (result.stdout + result.stderr).decode(errors="replace")
        self.calls = [json.loads(row) for row in events.read_text(encoding="utf8").splitlines()]
        assert (result.returncode != 0) == fail, (self.output, self.calls)
        assert all(row[0].startswith("-3") for row in self.rows("WindowsApps"))
        for row in self.rows("gui") + self.rows("pip"):
            assert Path(row[0]) == self.venv
        if fail:
            assert pause_prompt() and pause_prompt() in result.stdout
        elif script == LAUNCH:
            assert len(self.rows("gui")) == 1, self.output
        return self

    def rows(self, name):
        return [row[1:] for row in self.calls if row[0] == name]


@pytest.fixture
def checkout(tmp_path):
    return Checkout(tmp_path, "نسخه‌ی من (A & B)!")


@pytest.mark.parametrize("versions,path,expected", [
    ("3.14 3.11 3.12", ["3.14"], "3.12"),
    ("3.11", ["3.14", "3.12"], "3.12"),
    ("3.14 3.11", ["3.14"], "3.11"),
    ("3.14", ["3.11"], "3.11"),
    ("3.14", [], "3.14"),
    (None, ["3.10", "3.14"], "3.14"),
])
def test_create(checkout, versions, path, expected):
    if versions is None:
        (checkout.bin / "py.exe").unlink()
    for version in path:
        checkout.python(version)
    checkout.run(versions=versions or "")
    assert checkout.rows("create") == [[expected]]
    assert checkout.rows("requirements") == [["one"]]
    assert "visible progress" in checkout.output


@pytest.mark.parametrize("script", [LAUNCH, UPDATE])
def test_no_python(checkout, script):
    (checkout.bin / "py.exe").unlink()
    checkout.python("3.10")
    checkout.run(script, fail=True)
    assert "python.org/downloads" in checkout.output
    assert not checkout.venv.exists()


@pytest.mark.parametrize("name", ["control", "عربي (أ & ب)", "中 文", "ไทย", "Tiếng Việt"])
def test_existing_offline_and_pull(tmp_path, name):
    c = Checkout(tmp_path, name)
    venv.EnvBuilder(with_pip=False).create(c.venv)
    shutil.copy(c.root / "fake-pip", c.venv / "Lib/site-packages/pip.py")
    (c.venv / "keep").touch()
    c.run()
    assert not c.rows("bin") and (c.venv / "keep").exists()
    assert c.rows("requirements") == [["one"]]
    c.req.touch()
    c.run(FAIL_GIT="1", FAIL_PIP="1")
    assert not c.rows("pip") and "WARNING" in c.output
    c.run(PULL="two")
    assert c.rows("git") == [["pull", "--ff-only"]]
    assert c.rows("requirements") == [["two"]]
    (c.bin / "git.exe").unlink()
    c.run()
    assert not c.rows("pip")


def test_retry_and_revert(checkout):
    c = checkout.run()
    c.req.write_text("two")
    c.run(FAIL_PIP="23")
    assert "WARNING" in c.output and c.rows("requirements")
    c.req.write_text("one")
    assert c.run().rows("requirements") == [["one"]]
    c.req.write_text("new")
    c.run(FAIL_PIP="1", FAIL_GUI="12", fail=True)
    assert c.rows("gui")
    assert c.run().rows("requirements") == [["new"]]
    assert not c.run().rows("pip")


def test_changed_during_install(checkout):
    c = checkout.run(CHANGE="1")
    c.req.write_text("one")
    assert c.run().rows("requirements") == [["one"]]


def test_errors_wait(checkout):
    c = checkout.run(FAIL_CREATE="1", fail=True)
    assert not c.rows("gui")
    c.run(FAIL_GUI="1", fail=True)
    assert c.rows("gui")


def test_broken_base_preserved(checkout):
    c = checkout.run()
    (c.venv / "pyvenv.cfg").write_text("home = Z:\\missing-base\n")
    (c.venv / "keep").write_text("mine")
    c.run()
    assert "WARNING" in c.output and "base Python" in c.output
    backups = list(c.root.glob(".venv.broken-*/keep"))
    assert len(backups) == 1 and backups[0].read_text() == "mine"
    assert c.rows("requirements") == [["one"]]


def test_update_shares_marker(checkout):
    c = checkout.run(UPDATE)
    assert c.rows("create") == [["3.12"]]
    assert c.rows("requirements") == [["one"]]
    assert not c.run().rows("pip")
    c.run(UPDATE, FAIL_PIP="1", fail=True)
    assert c.run().rows("requirements") == [["one"]]


def test_manager_launcher(checkout):
    c = checkout
    (c.bin / "py.exe").rename(c.paths[1] / "py.exe")
    assert c.run().rows("create") == [["3.12"]]


def test_installer_isolation(checkout):
    c = checkout.run(PIP_TARGET="other", PIP_PREFIX="other", PIP_ROOT="other",
                     PIP_DRY_RUN="1", PIP_USER="1", PIP_PYTHON="other")
    assert c.rows("requirements") and not c.rows("redirect")


def test_interrupted_install(checkout):
    c = checkout.run(INTERRUPT="1")
    assert "WARNING" in c.output
    assert c.run().rows("requirements") == [["one"]]


def test_unseeded_fallback(checkout):
    c = checkout
    venv.EnvBuilder(with_pip=False).create(c.venv)
    packages = c.venv / "Lib/site-packages"
    (packages / "sitecustomize.py").write_text(
        "import sys\nsys.path.insert(0, r'LibMock')\n")
    (c.root / "LibMock").mkdir()
    (c.root / "LibMock/ensurepip.py").write_text("raise SystemExit(1)")
    assert "WARNING" in c.run().output
    shutil.copy(c.root / "fake-pip", packages / "pip.py")
    assert c.run().rows("requirements") == [["one"]]


def test_update_sanity_wait(checkout):
    (checkout.root / "app.py").write_text("raise ImportError('broken')")
    checkout.run(UPDATE, fail=True)
