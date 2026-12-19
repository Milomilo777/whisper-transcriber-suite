"""Exercise the displayed update command and selector with network-free runtimes."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv

import pytest

from core.updates import update_command
from tests.test_windows_source import copy_setup, fake_exe

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='Windows updater entry points')
NAMES = ['Amp&ersand', 'Space Path', 'bang!folder', 'paren (1)', '100%done',
         "single'quote", 'dollar$folder', 'caret^folder']


def _fake_py(path, interpreter):
    # Only the selector may bootstrap the environment. The two pip commands
    # and the sanity check must then run under the project interpreter.
    fake_exe(path, r"""import json, os, shutil, sys, venv
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["WTS_FAKE_PY_LOG"]).open("a") as f:
    f.write(json.dumps(args) + "\n")
if not args or args[0] != "-3.12":
    sys.exit(79)
if args[-3:] == ["-m", "venv", ".venv"]:
    venv.EnvBuilder(with_pip=False).create(".venv")
    shutil.copy("fake-pip", ".venv/Lib/site-packages/pip.py")
elif "-c" not in args:
    sys.exit(78)
""", interpreter)


def _layout(tmp_path, name, *, project=True, mutation=None):
    source = tmp_path / name
    script = source / 'platform/windows/update.bat'
    script.parent.mkdir(parents=True)
    text = (ROOT / 'platform/windows/update.bat').read_text()
    copy_setup(source)
    if mutation in ('bootstrap', 'requirements'):
        helper = script.with_name('source_env.py')
        body = helper.read_text()
        old = '[sys.executable,'
        assert old in body
        condition = '"-r" in args' if mutation == 'requirements' else '"wheel" in args'
        launcher = str(tmp_path / "_launcher/py.exe")
        helper.write_text(body.replace(old, f'[{launcher!r} if {condition} else sys.executable,', 1))
    elif mutation == 'sanity':
        old = r'".venv\Scripts\python.exe" -c'
        assert old in text
        text = text.replace(old, 'py.exe -c', 1)
    script.write_text(text)
    (source / 'gui.py').write_text('')
    (source / 'app').mkdir()
    (source / 'app/__init__.py').write_bytes((ROOT / 'app/__init__.py').read_bytes())
    (source / 'app/app.py').write_text('class App: pass\n')
    (source / 'requirements.txt').write_text('')
    (source / 'core').mkdir()
    (source / 'core/__init__.py').write_text(
        "import json,sys\nfrom pathlib import Path\n"
        "Path('sanity-call.json').write_text(json.dumps({'prefix':sys.prefix,'executable':sys.executable}))\n"
        "__version__='fixture'\n")
    (source / 'fake-pip').write_text(
        '# network-free updater fixture\nfrom pathlib import Path\nimport json,sys\n'
        "with Path('pip-calls.jsonl').open('a') as f:f.write(json.dumps("
        "{'argv':sys.argv[1:],'prefix':sys.prefix,'executable':sys.executable})+'\\n')\n")
    system = tmp_path / '_system-python'
    venv.EnvBuilder(with_pip=False, symlinks=False).create(system)
    if project:
        venv.EnvBuilder(with_pip=False, symlinks=False).create(source / '.venv')
        shutil.copy(source / 'fake-pip', source / '.venv/Lib/site-packages/pip.py')
    if mutation == 'priority':
        # Simulate sending both installs and the sanity check to the same
        # wrong Python. The argument lists alone cannot catch this.
        shutil.copy(source / 'fake-pip', system / 'Lib/site-packages/pip.py')
        helper = script.with_name('source_env.py')
        helper.write_text(helper.read_text().replace('[sys.executable,', f'[{str(system / "Scripts/python.exe")!r},'))
        script.write_text(text.replace(r'".venv\Scripts\python.exe"', f'"{system / "Scripts/python.exe"}"'))
    binary = tmp_path / '_launcher'
    binary.mkdir()
    _fake_py(binary / 'py.exe', system / 'Scripts/python.exe')
    env = os.environ.copy()
    for key in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONSAFEPATH'):
        env.pop(key, None)
    env.update(PYTHONNOUSERSITE='1', PIP_NO_INDEX='1', PIP_NO_CACHE_DIR='1',
               PIP_DISABLE_PIP_VERSION_CHECK='1', PIP_CONFIG_FILE=os.devnull,
               WTS_FAKE_PY_LOG=str(tmp_path / 'launcher.jsonl'))
    # Only the synthetic native launcher and Windows commands are discoverable.
    env['PATH'] = str(binary) + os.pathsep + str(Path(env.get('COMSPEC', 'C:/Windows/System32/cmd.exe')).parent)
    return source, script, system, env


def _run(source, command, env, shell='cmd'):
    if shell == 'powershell':
        powershell = Path(env.get('SystemRoot', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        args = [str(powershell), '-NoProfile', '-NonInteractive', '-Command', command]
    else:
        args = subprocess.list2cmdline([env.get('COMSPEC', 'cmd.exe')]) + ' /d /s /c ' + command
    return subprocess.run(args, cwd=source, env=env, capture_output=True, input=b'x\r\n',
                          timeout=45, creationflags=subprocess.CREATE_NO_WINDOW)


def _assert_calls(result, source, prefix):
    assert result.returncode == 0, result.stdout.decode(errors='replace') + result.stderr.decode(errors='replace')
    calls = [json.loads(line) for line in (source / 'pip-calls.jsonl').read_text().splitlines()]
    assert [call['argv'] for call in calls] == [
        ['install', '--upgrade', 'pip', 'wheel'],
        ['install', '--upgrade', '-r', str(source / 'requirements.txt')]]
    assert all(Path(call['prefix']).resolve() == prefix.resolve() for call in calls), 'Wrong interpreter prefix'
    sanity = json.loads((source / 'sanity-call.json').read_text())
    assert Path(sanity['prefix']).resolve() == prefix.resolve(), 'Sanity check used the wrong interpreter'
    assert b'core version fixture' in result.stdout
    return calls


@pytest.mark.parametrize(('name', 'shell'), [(name, shell) for name in NAMES for shell in ('cmd', 'powershell')],
                         ids=[f'{shell}-{name}' for name in NAMES for shell in ('cmd', 'powershell')])
def test_advertised_command_runs_the_real_updater(tmp_path, name, shell):
    source, script, system, env = _layout(tmp_path, name)
    result = _run(source, update_command(source, sys_platform='win32'), env, shell)
    _assert_calls(result, source, source / '.venv')
    assert not Path(env['WTS_FAKE_PY_LOG']).exists(), 'Project venv must win over launcher fallback'


def test_selector_creates_venv_for_both_pip_calls_and_sanity(tmp_path):
    source, script, system, env = _layout(tmp_path, 'fallback', project=False)
    result = _run(source, update_command(source, sys_platform='win32'), env)
    _assert_calls(result, source, source / '.venv')
    argv = [json.loads(line) for line in Path(env['WTS_FAKE_PY_LOG']).read_text().splitlines()]
    assert len(argv) == 2 and all(args[0] == '-3.12' for args in argv)
    assert '-c' in argv[0] and argv[1][-3:] == ['-m', 'venv', '.venv']


@pytest.mark.parametrize('mutation', ['bootstrap', 'requirements', 'sanity'])
def test_bypassing_venv_mutations_are_detected(tmp_path, mutation):
    source, script, system, env = _layout(tmp_path, 'fallback', project=False, mutation=mutation)
    result = _run(source, update_command(source, sys_platform='win32'), env)
    argv = [json.loads(line) for line in Path(env['WTS_FAKE_PY_LOG']).read_text().splitlines()]
    assert any(args[0] != '-3.12' for args in argv)
    with pytest.raises((AssertionError, FileNotFoundError)):
        _assert_calls(result, source, source / '.venv')


def test_priority_mutation_passes_legacy_argv_checks_but_fails_identity(tmp_path):
    source, script, system, env = _layout(tmp_path, 'priority', mutation='priority')
    result = _run(source, update_command(source, sys_platform='win32'), env)
    assert result.returncode == 0
    calls = [json.loads(line) for line in (source / 'pip-calls.jsonl').read_text().splitlines()]
    assert [call['argv'] for call in calls] == [
        ['install', '--upgrade', 'pip', 'wheel'],
        ['install', '--upgrade', '-r', str(source / 'requirements.txt')]]
    assert all(Path(call['prefix']).resolve() == system.resolve() for call in calls)
    with pytest.raises(AssertionError, match='Wrong interpreter prefix'):
        _assert_calls(result, source, source / '.venv')


@pytest.mark.parametrize('shell', ['cmd', 'powershell'])
def test_paired_percent_path_fails_closed_before_environment_substitution(tmp_path, shell):
    source, script, system, env = _layout(tmp_path, 'literal%WTS_UPDATER_PATH_TOKEN%')
    env['WTS_UPDATER_PATH_TOKEN'] = 'replacement'
    decoy = source.parent / 'literalreplacement/platform/windows/update.bat'
    decoy.parent.mkdir(parents=True)
    decoy.write_text('@echo off\necho wrong checkout>"%~dp0decoy-ran.txt"\nexit /b 0\n')
    result = _run(source, update_command(source, sys_platform='win32'), env, shell)
    assert result.returncode == 1
    assert b'paired percent markers' in result.stdout
    assert not decoy.with_name('decoy-ran.txt').exists()
    assert not (source / 'pip-calls.jsonl').exists()
    assert not Path(env['WTS_FAKE_PY_LOG']).exists()
