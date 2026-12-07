"""Checks for the 2.5.1 public notes and their in-app excerpt."""

import subprocess
import sys

import pytest

from core.updates import release_headline, release_highlights
from tools import check_public_release as policy
from tools import check_release_page as page

NOTES_PATH = page.ROOT / "docs/releases/2.5.1.md"
PREVIOUS_NOTES = page.ROOT / "docs/releases/2.5.0.md"
PLACEHOLDERS = (
    "RELEASE_DATE", "SIZE_INSTALLER", "SIZE_PORTABLE", "SIZE_ARM64", "SIZE_X64",
    "BUG_COUNT", "TOP_FIXES",
)
HEADLINE = "Whisper Transcriber Suite 2.5.1 fixes model downloads and add-on installs that failed on every retry, plus many smaller issues."
HIGHLIGHTS = (
    "Model downloads. The app starts fresh when a partial download keeps failing.",
    "Voice add-on. Reinstall the voice add-on when a previous install left it stuck.",
    "Resume transcription. Pick up a failed job when its saved progress can be used.",
)


@pytest.fixture
def notes():
    return NOTES_PATH.read_text(encoding="utf-8")


def test_notes_match_update_excerpt(notes):
    assert release_headline(notes) == HEADLINE
    assert release_highlights(notes) == HIGHLIGHTS
    assert page.check_release_page_251(notes) == tuple(token for token in PLACEHOLDERS if token in notes)


def test_notes_keep_media_and_install_command(notes):
    previous = PREVIOUS_NOTES.read_text(encoding="utf-8")
    assert [line for line in notes.splitlines() if "<img " in line] == [
        line for line in previous.splitlines() if "<img " in line
    ]
    assert notes.split("```bash\n")[1].split("```")[0] == (
        previous.split("```bash\n")[1].split("```")[0].replace("v2.5.0", "v2.5.1")
    )
    assert "[Everything new in 2.5 →](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.5.0)" in notes


def test_notes_keep_credit_and_platform_links(notes):
    assert (
        "Thanks to the reporter of the "
        "[model download](https://github.com/Milomilo777/whisper-transcriber-suite/issues/22) and "
        "[voice add-on install](https://github.com/Milomilo777/whisper-transcriber-suite/issues/23) failures"
    ) in notes
    assert "Intel Macs need macOS 12+; Apple-silicon Macs need macOS 14+." in notes
    assert "](https://sourceforge.net/projects/whisper-transcriber-suite/files/v2.5.1/)" in notes


@pytest.fixture
def draft_path(tmp_path):
    previous = PREVIOUS_NOTES.read_text(encoding="utf-8")
    draft = tmp_path / "docs/releases/2.5.1.md"
    draft.parent.mkdir(parents=True)
    draft.write_text(previous.replace("More than 60 bugs fixed", "BUG_COUNT bugs fixed"),
                     encoding="utf-8")
    (tmp_path / "site").mkdir()
    (tmp_path / "site/facts.json").write_bytes((page.ROOT / "site/facts.json").read_bytes())
    return draft


@pytest.mark.parametrize("notes_kind, upload, accepted", [
    ("draft", False, True),
    (None, True, False),
    ("draft", True, False),
    ("previous", True, False),
    ("complete", True, True),
])
def test_public_policy_handles_251_draft(tmp_path, draft_path, notes_kind, upload, accepted):
    command = [sys.executable, str(page.ROOT / "tools/check_public_release.py"), "--root", str(tmp_path)]
    if notes_kind == "draft":
        command.extend(("--notes", str(draft_path)))
    elif notes_kind == "previous":
        command.extend(("--notes", str(PREVIOUS_NOTES)))
    elif notes_kind == "complete":
        complete = tmp_path / "complete.md"
        complete.write_text(PREVIOUS_NOTES.read_text(encoding="utf-8").replace("v2.5.0", "v2.5.1"),
                            encoding="utf-8")
        command.extend(("--notes", str(complete)))
    if upload:
        command.extend(("--assets", "WhisperTranscriberSuite-Installer-Windows-v2.5.1.exe"))
    result = subprocess.run(command, capture_output=True, text=True, timeout=30,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert (result.returncode == 0) == accepted, result.stdout + result.stderr
    if accepted:
        assert "Draft 2.5.1 has unfilled release placeholders: BUG_COUNT" in result.stdout
    else:
        assert "unfilled release placeholders" in result.stderr


def test_draft_can_be_filled(notes):
    values = ("2026-12-07", "241 MB", "360 MB", "279 MB", "305 MB", "57", "Downloads recover.")
    for token, value in zip(PLACEHOLDERS, values):
        notes = notes.replace(token, value)
    assert page.check_release_page_251(notes) == ()
    policy.check_release_notes(notes)


@pytest.mark.parametrize("extra", ["\n[Build](https://example.org/commit/1234567)", "\nSHA-256"])
def test_notes_reject_verification_metadata(notes, extra):
    with pytest.raises(AssertionError, match="hash|verification metadata"):
        page.check_release_page_251(notes + extra)


@pytest.mark.parametrize("old,new,message", [
    ("/master/docs/badges/", "/badges/", "missing badge"),
    ("v2.5.1-this-version.svg", "v2.5.0-this-version.svg", "missing badge"),
    ("/download/v2.5.1/WhisperTranscriberSuite-Installer", "/download/v2.5.0/WhisperTranscriberSuite-Installer",
     "invalid download"),
    ("- **Cancel while loading.**", "- **Extra.** Another fix.\n\n- **Cancel while loading.**",
     "invalid highlight bullets"),
])
def test_notes_reject_invalid_template_edits(notes, old, new, message):
    assert old in notes
    with pytest.raises(AssertionError, match=message):
        page.check_release_page_251(notes.replace(old, new))
