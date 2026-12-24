"""Check the 2.7 update excerpt and the files linked from the release body."""
from datetime import date
import os
import re

from core.updates import release_headline, release_highlights
from tools.check_public_release import check_release_notes
from tools.check_release_page import ROOT, RELEASE, check_release_artifacts


NOTES = (ROOT / "docs/releases/2.7.0.md").read_text(encoding="utf-8")
RAW = "https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/"


def test_notes_fit_the_update_bar():
    assert len(NOTES) <= 5300
    assert release_headline(NOTES) == NOTES.splitlines()[0].replace("**", "")
    section = NOTES.split("## What's new in 2.7.0\n")[1].split("\n## ")[0]
    bullets = [line[2:].replace("**", "") for line in section.splitlines() if line.startswith("- ")]
    assert len(bullets) >= 5
    assert release_highlights(NOTES) == tuple(bullets[:3])
    assert release_highlights(NOTES, count=5, max_chars=1000) == tuple(bullets[:5])


def test_notes_link_the_four_release_builds():
    check_release_notes(NOTES)
    rows = [line for line in NOTES.splitlines() if line.startswith("| [")]
    files = ("Installer-Windows-v2.7.0.exe", "Portable-Windows-v2.7.0.zip",
             "v2.7.0-macOS-arm64.dmg", "v2.7.0-macOS-x64.dmg")
    assert len(rows) == len(files)
    for row, name in zip(rows, files):
        assert f"]({RELEASE}download/v2.7.0/WhisperTranscriberSuite-{name})" in row
    # Add build sizes and the publication date together when they are known.
    if "## Download (draft)" in NOTES:
        assert os.environ.get("WTS_REQUIRE_FINAL_NOTES") != "1", "Final metadata is missing"
        assert "Released " not in NOTES
        assert all(row.count("|") == 3 for row in rows)
    else:
        # GitHub shows the publication date beside the title, so the final body carries no "Released" line.
        assert "Released " not in NOTES
        changelog = (ROOT / "docs/CHANGELOG.md").read_text(encoding="utf-8")
        section = changelog.split("## [2.7.0] - ", 1)[1].split("\n## [", 1)[0]
        date.fromisoformat(section.splitlines()[0])
        fixed = section.split("### Fixed\n", 1)[1].split("\n### ", 1)[0]
        count = len(re.findall(r"^- ", fixed, re.M))
        # Some entries repair things that are new in 2.7, so the page names a floor instead of the count.
        assert count > 70 and "## 🐞 More than 70 bugs fixed\n" in NOTES
        check_release_artifacts(NOTES)


def test_download_cells_stay_compact():
    rows = [line for line in NOTES.splitlines() if line.startswith("| [")]
    cells = [[part.strip() for part in row.strip("|").split("|")][1] for row in rows]
    assert cells[2:] == ["Apple-silicon Mac 14+ ¹", "Intel Mac 12+"]
    assert all(len(cell.replace("*", "").split()) <= 5 for cell in cells)
    assert "need macOS" not in NOTES
    terminal = NOTES.split("<details><summary>Or update from Terminal</summary>", 1)[1]
    assert terminal.index("```bash") < terminal.index("</details>")


def test_one_screenshot_at_the_end_and_no_promo_svg():
    images = re.findall(r'<img src="([^"]+)"', NOTES)
    assert images == [f"{RAW}docs/img/screenshot-macos.png"]
    assert NOTES.rstrip().endswith("</p>") and NOTES.rindex("<img") > NOTES.index("## Thank you")
    assert "docs/img/" not in NOTES.replace(images[0], "")


def test_mac_install_command_keeps_the_verified_upgrade_steps():
    previous = (ROOT / "docs/releases/2.6.0.md").read_text(encoding="utf-8")
    command = previous.split("```bash\n")[1].split("```")[0]
    assert NOTES.split("```bash\n")[1].split("```")[0] == command.replace("v2.6.0", "v2.7.0")
