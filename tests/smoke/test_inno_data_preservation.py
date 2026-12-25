"""Compile the actual uninstall directives into a lowest-privilege fixture."""
import json
import os
from pathlib import Path
import subprocess
import time
import uuid
import re

import pytest

from tests.smoke.inno_prerequisites import inno_compiler, require_historical_script

from tools.inno_sections import uninstall_delete_section

ROOT=Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(os.name != 'nt', reason='Windows-only Inno smoke gate')


def test_model_cache_path_reader_handles_utf8_and_json_escapes(tmp_path, inno_compiler):
    def pascal(value):
        return "'" + value.replace("'", "''") + "'"

    profile = tmp_path / "profile"
    config = profile / "WhisperTranscriberSuite" / "config.json"
    config.parent.mkdir(parents=True)
    hub = "C:\\Users\\Jos\u00e9-\U00010437\\Cache\\models"
    config.write_text(json.dumps({"hub_folder": hub}, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    reader = (ROOT / "platform/windows/installer_hub_path.iss").read_text(encoding="utf-8")
    reader = reader.replace("{localappdata}", str(profile).replace("'", "''"))
    marker = tmp_path / "passed.txt"
    setup_log = tmp_path / "setup.log"
    literal_escape = pascal(r'"C:\\users\\u00e9"')
    invalid_hex = pascal(r'"C:\\bad\u00xx"')
    embedded_null = pascal(r'"C:\\bad\u0000path"')
    script = tmp_path / "path-probe.iss"
    script.write_text(f"""[Setup]
AppName=Model cache path fixture
AppVersion=1
DefaultDirName={tmp_path / "unused"}
PrivilegesRequired=lowest
Uninstallable=no
OutputDir={tmp_path}
OutputBaseFilename=path-probe
[Code]
{reader}
function InitializeSetup(): Boolean;
begin
  Result := False;
  if ExtractHubFolder() <> {pascal(hub)} then begin Log('Path fixture: UTF-8 path differs'); Exit; end;
  if DecodeHubFolderValue({pascal(json.dumps(hub) + ",")}) <> {pascal(hub)} then begin Log('Path fixture: escaped path differs'); Exit; end;
  if DecodeHubFolderValue({literal_escape}) <> 'C:\\users\\u00e9' then begin Log('Path fixture: literal escape differs'); Exit; end;
  if DecodeHubFolderValue({invalid_hex}) <> '' then begin Log('Path fixture: accepted invalid escape'); Exit; end;
  if DecodeHubFolderValue({embedded_null}) <> '' then begin Log('Path fixture: accepted null'); Exit; end;
  if not SaveStringToFile({pascal(str(marker))}, 'ok', False) then Exit;
end;
""", encoding="utf-8-sig")
    compile_result = subprocess.run(
        [str(inno_compiler), "/Qp", str(script)], cwd=tmp_path, capture_output=True,
        timeout=45, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert compile_result.returncode == 0, (compile_result.stdout + compile_result.stderr).decode(errors="replace")
    result = subprocess.run(
        [str(tmp_path / "path-probe.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES",
         "/NORESTART", "/SP-", f"/LOG={setup_log}"],
        cwd=tmp_path, capture_output=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    # The probe always stops at InitializeSetup without installing anything.
    assert result.returncode == 1
    assert marker.is_file(), [
        line for line in setup_log.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        if "Path fixture:" in line
    ]
    assert marker.read_text(encoding="ascii") == "ok"


def test_actual_uninstall_section_retains_user_additions(tmp_path, inno_compiler):
    actual=(ROOT/'installer_embed.iss').read_text(encoding='utf-8')
    section=uninstall_delete_section(actual)
    app=tmp_path/'app'
    (tmp_path/'tracked.txt').write_text('tracked fixture',encoding='utf-8')
    script=tmp_path/'fixture.iss'
    script.write_text(f'''[Setup]
AppId=WhisperQaFixture{uuid.uuid4().hex}
AppName=Whisper QA private uninstall fixture
AppVersion=1
DefaultDirName={app}
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir={tmp_path}
OutputBaseFilename=fixture
Compression=none
CreateUninstallRegKey=no
[Files]
Source: "{tmp_path}/tracked.txt"; DestDir: "{{app}}/assets"
[UninstallDelete]
{section}
''',encoding='utf-8')

    def run(args):
        result=subprocess.run(args,cwd=tmp_path,capture_output=True,timeout=45,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        assert result.returncode==0,(result.stdout+result.stderr).decode(errors='replace')

    run([str(inno_compiler),'/Q',str(script)])
    run([str(tmp_path/'fixture.exe'),'/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART'])
    originals=[]
    for name in ('app','core','bin','assets','python','Lib'):
        path=app/name/'untracked-user-original.txt'
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(b'user-owned fixture bytes')
        originals.append(path)
    uninstaller=app/'unins000.exe'
    run([str(uninstaller),'/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART'])
    deadline=time.monotonic()+15
    while uninstaller.exists() and time.monotonic()<deadline:
        time.sleep(.1)
    assert not uninstaller.exists(),'private uninstaller did not finish'
    assert all(path.is_file() and path.read_bytes()==b'user-owned fixture bytes' for path in originals), 'uninstall destroyed untracked originals'


def test_an_upgrade_leaves_one_version_folder_per_bundled_package(tmp_path, inno_compiler):
    text = (ROOT / 'installer_embed.iss').read_text(encoding='utf-8')
    section = re.search(r'(?ms)^\[InstallDelete\]\s*$(.*?)(?=^\[|\Z)', text).group(1)
    app = tmp_path / 'app'
    for name in ('tokenizers-0.23.3', 'sherpa_onnx-1.13.8', 'sherpa_onnx_core-1.13.8'):
        folder = tmp_path / 'embed_build/Lib/site-packages' / f'{name}.dist-info'
        folder.mkdir(parents=True)
        (folder / 'METADATA').write_text('new', encoding='utf-8')
    packages = app / 'Lib/site-packages'
    old = ('tokenizers-0.21.0', 'Sherpa_ONNX-1.12.0', 'sherpa_onnx_core-1.12.0')
    added = ('tokenizers_extra-1.0', 'my_package-2.0')  # installed there by the user
    for name in (*old, *added):
        (packages / f'{name}.dist-info').mkdir(parents=True)
        (packages / f'{name}.dist-info/METADATA').write_text('old', encoding='utf-8')
    (packages / 'tokenizers').mkdir()
    (packages / 'tokenizers/mine.txt').write_text('user', encoding='utf-8')
    script = tmp_path / 'fixture.iss'
    script.write_text(f'''[Setup]
AppId=WhisperQaFixture{uuid.uuid4().hex}
AppName=Whisper QA private package fixture
AppVersion=1
DefaultDirName={app}
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir={tmp_path}
OutputBaseFilename=fixture
Compression=none
Uninstallable=no
[Files]
Source: "embed_build\\*"; DestDir: "{{app}}"; Flags: ignoreversion recursesubdirs createallsubdirs
[InstallDelete]
{section}
''', encoding='utf-8')
    for args in ([str(inno_compiler), '/Q', str(script)],
                 [str(tmp_path / 'fixture.exe'), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART']):
        result = subprocess.run(args, cwd=tmp_path, capture_output=True, timeout=45,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        assert result.returncode == 0, (result.stdout + result.stderr).decode(errors='replace')
    assert sorted(p.name for p in packages.glob('*.dist-info')) == sorted(
        f'{name}.dist-info' for name in
        ('tokenizers-0.23.3', 'sherpa_onnx-1.13.8', 'sherpa_onnx_core-1.13.8', *added))
    assert (packages / 'tokenizers/mine.txt').read_text(encoding='utf-8') == 'user'


def test_first_upgrade_and_later_uninstall_preserve_old_user_additions(tmp_path, inno_compiler):
    old_path=require_historical_script(os.name, os.environ)
    old=old_path.read_text(encoding='utf-8')
    current=(ROOT/'installer_embed.iss').read_text(encoding='utf-8')
    app=tmp_path/'app'
    app_id='WhisperQaFixture'+uuid.uuid4().hex
    tracked=tmp_path/'tracked.txt'
    tracked.write_bytes(b'old tracked payload')
    old_exe=str(app/'unins000.exe').replace("'","''")
    prepare=re.search(r'(?ms)^function PrepareToInstall\b.*?^end;',current).group(0)
    helpers=re.search(r'(?s)// Versioned shortcut maintenance\.\n(.*?)// End versioned shortcut maintenance\.',current)
    shortcut_code=helpers.group(1) if helpers else ''
    shortcut_code=shortcut_code.replace('{group}',str(tmp_path/'private-menu')).replace('{commondesktop}',str(tmp_path/'private-desktop'))
    # The data-preservation fixture has no icons; still compile its real helper
    # dependencies, with every inspected location confined to this tmp_path.
    shortcut_code=shortcut_code.replace('{#MyAppVersion}','2.4.0')
    stubs=f'''const OldAppId = 'fixture-legacy';
function ThisAppId():String; begin Result := 'fixture-current'; end;
function GetUninstallString():String; begin Result := '{old_exe}'; end;
function GetUninstallStringForAppId(AnAppId:String):String; begin Result := ''; end;
function SharesPredecessorFolder():Boolean; begin Result := False; end;
function RunOldUninstaller(AnAppId, What:String):String;
var ExitCode:Integer;
begin
  Result := '';
  if not Exec('{old_exe}', '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '',
      SW_HIDE, ewWaitUntilTerminated, ExitCode) then
    Result := 'Private fixture uninstaller failed';
end;
'''

    def run(args):
        result=subprocess.run(args,cwd=tmp_path,capture_output=True,timeout=45,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        assert result.returncode==0,(result.stdout+result.stderr).decode(errors='replace')

    def install(name,text,code=''):
        section=uninstall_delete_section(text)
        log_mode=re.search(r'(?m)^UninstallLogMode=(\w+)',text)
        mode=log_mode.group(1) if log_mode else 'append'
        old_only=(f'Source: "{tracked}"; DestDir: "{{app}}/assets"; DestName: "old-only.txt"' if name=='old' else '')
        script=tmp_path/(name+'.iss')
        script.write_text(f'''[Setup]
AppId={app_id}
AppName=Whisper QA private upgrade fixture
AppVersion=1
DefaultDirName={app}
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir={tmp_path}
OutputBaseFilename={name}
Compression=none
CreateUninstallRegKey=no
UninstallLogMode={mode}
[Files]
Source: "{tracked}"; DestDir: "{{app}}/assets"
{old_only}
[UninstallDelete]
{section}
[Code]
{code}
''',encoding='utf-8')
        run([str(inno_compiler),'/Q',str(script)])
        run([str(tmp_path/(name+'.exe')),'/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART'])

    install('old',old)
    originals=[]
    for folder in ('app','core','bin','assets','python','Lib'):
        path=app/folder/'private-original.txt'
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(b'irreplaceable synthetic original')
        originals.append(path)
    tracked.write_bytes(b'new tracked payload')
    install('new',current,stubs+shortcut_code+prepare)
    assert all(path.is_file() and path.read_bytes()==b'irreplaceable synthetic original' for path in originals), 'first upgrade destroyed originals'
    assert (app/'assets/tracked.txt').read_bytes()==b'new tracked payload'
    run([str(app/'unins000.exe'),'/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART'])
    deadline=time.monotonic()+15
    while (app/'unins000.exe').exists() and time.monotonic()<deadline:
        time.sleep(.1)
    assert not (app/'unins000.exe').exists()
    assert all(path.is_file() and path.read_bytes()==b'irreplaceable synthetic original' for path in originals), 'old uninstall-log actions survived the upgrade'
    # Retiring an unsafe historical log deliberately retains old-only files.
    assert (app/'assets/old-only.txt').read_bytes()==b'old tracked payload'


@pytest.mark.parametrize('installer',['installer_embed.iss','installer.iss'])
def test_deselecting_shell_integration_retires_previous_registration(tmp_path,installer, inno_compiler):
    import winreg
    text=(ROOT/installer).read_text(encoding='utf-8')
    registry=re.search(r'(?ms)^\[Registry\]\s*$(.*?)(?=^\[|\Z)',text).group(1)
    key='Software\\WhisperQA\\Fixture\\'+uuid.uuid4().hex+'\\ShellIntegration'
    assert key.startswith('Software\\WhisperQA\\Fixture\\')
    registry=registry.replace('Root: HKCR;','Root: HKCU;').replace('*\\shell\\WhisperTranscriberSuiteTranscribe',key)
    assert all('Root: HKCU;' in line for line in registry.splitlines() if line.startswith('Root:'))
    app=tmp_path/'app'
    appid='WhisperQaShell'+uuid.uuid4().hex
    (tmp_path/'payload.txt').write_bytes(b'tracked fixture payload')
    mode_match=re.search(r'(?m)^UninstallLogMode=(\w+)',text)
    mode=mode_match.group(1) if mode_match else 'append'

    def exists():
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,key,0,winreg.KEY_READ|winreg.KEY_WOW64_32KEY):return True
        except FileNotFoundError:return False

    def cleanup(path):
        assert path==key or path.startswith(key+'\\')
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,path,0,winreg.KEY_READ|winreg.KEY_WOW64_32KEY) as handle:
                children=[]
                index=0
                while True:
                    try:children.append(winreg.EnumKey(handle,index));index+=1
                    except OSError:break
            for child in children:cleanup(path+'\\'+child)
            winreg.DeleteKeyEx(winreg.HKEY_CURRENT_USER,path,winreg.KEY_WOW64_32KEY)
        except FileNotFoundError:pass

    def run(args):
        result=subprocess.run(args,cwd=tmp_path,capture_output=True,timeout=45,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        assert result.returncode==0,(result.stdout+result.stderr).decode(errors='replace')

    def install(name,tasks):
        script=tmp_path/(name+'.iss')
        script.write_text(f'''[Setup]
AppId={appid}
AppName=Whisper QA private integration fixture
AppVersion=1
DefaultDirName={app}
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir={tmp_path}
OutputBaseFilename={name}
Compression=none
CreateUninstallRegKey=no
UninstallLogMode={mode}
[Tasks]
Name: "shellext"; Description: "Private fixture integration"; Flags: unchecked
[Files]
Source: "{tmp_path}/payload.txt"; DestDir: "{{app}}"
[Registry]
{registry}
''',encoding='utf-8')
        run([str(inno_compiler),'/Q',str(script)])
        run([str(tmp_path/(name+'.exe')),'/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/TASKS='+tasks])

    assert not exists(),'fixture namespace was not fresh'
    try:
        install('on','shellext')
        assert exists(),'positive-control installation did not register the private integration'
        install('off','')
        present_after_deselect=exists()
        uninstaller=app/'unins000.exe'
        run([str(uninstaller),'/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART'])
        deadline=time.monotonic()+15
        while uninstaller.exists() and time.monotonic()<deadline:time.sleep(.1)
        assert not uninstaller.exists()
        present_after_uninstall=exists()
        assert not present_after_deselect,'deselected shell integration retained its old registration'
        assert not present_after_uninstall,'uninstall retained stale integration registration'
    finally:
        cleanup(key)


@pytest.mark.parametrize('user_files', [True, False])
def test_uninstalling_an_upgraded_copy_leaves_no_empty_folders(tmp_path, inno_compiler, user_files):
    text = (ROOT / 'installer_embed.iss').read_text(encoding='utf-8')
    cleanup = re.search(r'(?s)// Begin empty folder cleanup\.(.*?)// End empty folder cleanup\.', text).group(1)
    app = tmp_path / 'app'
    tree = tmp_path / 'tree'
    for name in ('app/dialogs', 'core/server/static', 'Lib/site-packages/one', 'python/DLLs', 'bin', 'assets'):
        (tree / name).mkdir(parents=True)
        (tree / name / 'file.txt').write_text('packaged', encoding='utf-8')
    app_id = 'WhisperQaFixture' + uuid.uuid4().hex

    def run(args):
        result = subprocess.run(args, cwd=tmp_path, capture_output=True, timeout=45,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        assert result.returncode == 0, (result.stdout + result.stderr).decode(errors='replace')

    for version in ('1', '2'):
        script = tmp_path / f'fixture{version}.iss'
        script.write_text(f'''[Setup]
AppId={app_id}
AppName=Whisper QA private folder fixture
AppVersion={version}
DefaultDirName={app}
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir={tmp_path}
OutputBaseFilename=fixture{version}
Compression=none
CreateUninstallRegKey=no
UninstallLogMode=overwrite
[Files]
Source: "{tree}\\*"; DestDir: "{{app}}"; Flags: ignoreversion recursesubdirs createallsubdirs
[UninstallDelete]
{uninstall_delete_section(text)}
[Code]
{cleanup}
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then RemoveEmptyAppFolders();
end;
''', encoding='utf-8')
        run([str(inno_compiler), '/Q', str(script)])
        run([str(tmp_path / f'fixture{version}.exe'), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'])

    wanted: list[str] = []
    if user_files:
        for path in (app / 'Lib/site-packages/mine/module.py', app / 'my folder/notes.txt'):
            path.parent.mkdir(parents=True)
            path.write_text('user', encoding='utf-8')
        (app / 'my empty folder').mkdir()
        wanted = ['Lib', 'Lib/site-packages', 'Lib/site-packages/mine', 'Lib/site-packages/mine/module.py',
                  'my empty folder', 'my folder', 'my folder/notes.txt']
    run([str(app / 'unins000.exe'), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'])

    def left():
        return sorted(p.relative_to(app).as_posix() for p in app.rglob('*'))

    # The uninstaller goes on in a copy of itself after this process has ended.
    deadline = time.monotonic() + 15
    while (left() != wanted or app.exists() != user_files) and time.monotonic() < deadline:
        time.sleep(.1)
    assert left() == wanted
    assert app.exists() == user_files
