"""Check embedded Setup's upgrade policy without compiling or running Setup."""

import re

from tests.test_installer_embed_script import _function, _section, _text


# File names and SHA-256 from the 2.7.0 Windows Portable ZIP.
OLD_DLLS = {
    "ggml-1e032c08db5e0e15c29ea04244293a33.dll":
        "3974600f37997d535a78c3503d9eec1f6110cf52024857617d293f7d8945e7f9",
    "ggml-base-0e272b71f72b021714eb3387b9be91c6.dll":
        "697809bfe3c7681dc845940b44c0cc39c9c10da6d16a66df1af1603cf52a7203",
    "ggml-cpu-9a43108c31d9a3a1442cbc954beab8c4.dll":
        "e911ae323d8dc5a5bae7f38039d73efb923dc37b41a599cec1bcac3a3d70d81a",
    "whisper-deb191d593e4e34d60fc6bb1108139b2.dll":
        "509f9f1a66773de73e5ce40348549f6cb5585c8e334d0a38c6a4f4815378c1ed",
}


def _code():
    return re.sub(r"(?m)^\s*//.*$", "", _section(_text(), "Code"))


def test_only_retired_packaged_dlls_are_candidates():
    script = _text()
    code = _code()
    cleanup = _function(code, "CleanupOldLibraries")
    assert r'#define BundledDll(Name) FileExists(AddBackslash(SourcePath) + "embed_build\Lib\site-packages\" + Name)' in code
    calls = re.findall(
        r"""(?m)^#if !BundledDll\("([^"]+)"\)\s+RemoveOldLibrary\(Folder, '\1',\s*'([a-f0-9]{64})'\);\s+#endif$""",
        cleanup,
    )
    assert dict(calls) == OLD_DLLS
    assert code.count("RemoveOldLibrary(") == len(OLD_DLLS) + 1  # Includes declaration
    for section in ("InstallDelete", "UninstallDelete"):
        assert ".dll" not in _section(script, section).lower()


def test_cleanup_requires_successful_upgrade_in_registered_folder():
    code = _code()
    step = " ".join(_function(code, "CurStepChanged").split())
    assert ("if CurStep = ssInstall then RegisteredUpgrade := UpgradingInPlace and "
            "RegQueryStringValue(HKLM, UninstallKeyPath(ThisAppId()), 'Inno Setup: App Path', OldFolder) and "
            "(CompareText(OldFolder, ExpandConstant('{app}')) = 0);") in step
    assert "if (CurStep = ssDone) and RegisteredUpgrade then CleanupOldLibraries();" in step
    assert step.index("CleanupOldLibraries();") < step.index("if CurStep <> ssPostInstall")
    assert code.count("CleanupOldLibraries();") == 2


def test_cleanup_preserves_redirected_and_modified_files():
    code = _code()
    cleanup = _function(code, "CleanupOldLibraries")
    assert (r"Folder := ExpandConstant('{app}\Lib\site-packages');" + "\n"
            "  if not PlainShortcutFolder(Folder) then Exit;") in cleanup
    assert cleanup.index("PlainShortcutFolder(") < cleanup.index("RemoveOldLibrary(")
    assert cleanup.count("Folder :=") == 1
    assert "((Attributes and $400) <> 0) then Exit;" in _function(code, "PlainShortcutFolder")
    remove = " ".join(_function(code, "RemoveOldLibrary").split())
    assert ("Path := AddBackslash(Folder) + FileName; "
            "Attributes := ShortcutFileAttributes(Path); "
            "if (Attributes and (FILE_ATTRIBUTE_DIRECTORY or $400)) <> 0 then Exit; "
            "try if CompareText(GetSHA256OfFile(Path), ExpectedHash) <> 0 then Exit; "
            "if not DeleteFile(Path) then Log(") in remove
    assert remove.count("DeleteFile(") == 1 and "DelTree(" not in remove
