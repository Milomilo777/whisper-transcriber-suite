"""Only the nested runtime copy of sitecustomize.py belongs to the package."""

from pathlib import Path
import re

from tools.inno_sections import uninstall_delete_section


def test_uninstaller_preserves_root_level_user_customization():
    root = Path(__file__).resolve().parents[1]
    builder = (root / "build_embed_installer.bat").read_text(encoding="utf-8")
    generated = re.findall(
        r'^>+ "%BUILD%\\([^"]*sitecustomize\.py)" echo ', builder, re.M | re.I,
    )
    assert set(generated) == {r"python\Lib\sitecustomize.py"}
    directives = uninstall_delete_section((root / "installer_embed.iss").read_text(encoding="utf-8"))
    removed = re.findall(
        r'^\s*Type:\s*files;\s*Name:\s*"\{app\}\\([^"]+)"', directives, re.M | re.I,
    )
    assert "sitecustomize.py" not in {path.casefold() for path in removed}
