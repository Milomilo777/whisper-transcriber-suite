"""Check PyInstaller inputs without running a build or signing a bundle."""
import ast
from pathlib import Path

import pytest


@pytest.mark.parametrize("spec", [
    "whisper_project_onefile.spec",
    "whisper_project_onedir.spec",
    "platform/macos/pyinstaller/whisper_project_mac.spec",
])
def test_desktop_payload(spec):
    path = Path(__file__).resolve().parents[1] / spec
    tree = ast.parse(path.read_bytes())
    analysis = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name) and node.func.id == "Analysis")
    options = {kw.arg: kw.value for kw in analysis.keywords}
    hidden = {item.value for item in options["hiddenimports"].elts if isinstance(item, ast.Constant)}
    assert {"segno", "sounddevice"} <= hidden
    sources = set()
    for entry in options["datas"].elts:
        if isinstance(entry, ast.Tuple):
            source, destination = entry.elts
            if isinstance(destination, ast.Constant) and destination.value == ".":
                # macOS builds the source path with os.path.join(_REPO_ROOT, name).
                if isinstance(source, ast.Call):
                    source = source.args[-1]
                if isinstance(source, ast.Constant):
                    sources.add(source.value)
    assert {"LICENSE", "THIRD_PARTY_NOTICES.md"} <= sources
