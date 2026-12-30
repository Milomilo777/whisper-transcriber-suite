"""A confirmation whose "Yes" destroys something must not be the default answer.

Tk's ``askyesno`` / ``askyesnocancel`` select "Yes" unless told otherwise, so pressing Return on
"Cancel transcription?" or "Discard changes?" did the destructive thing. Every such call in
``app/`` is listed here with its kind; a new Yes/No dialog fails the test until it is classified,
so the choice is made on purpose.
"""
from __future__ import annotations

import ast
import pathlib
from typing import Any

import pytest

APP = pathlib.Path(__file__).resolve().parents[2] / "app"

# "Yes" (or the dialog's first button) stops, discards, overwrites or quits: the safe answer
# must be the default. The value is what ``default=`` has to be.
DESTRUCTIVE = {
    ("app/widgets/tabs.py", "'Speech server'"): "no",  # consent to sending files
    ("app/services/transcription_service.py", "'ElevenLabs Scribe'"): "no",
    ("app/dialogs/voice_note.py", "'Create voice note'"): "no",
    ("app/dialogs/voice_note.py", "'Retry transcript'"): "no",
    ("app/dialogs/library.py", "'Add files'"): "no",  # start transcription jobs
    ("app/dialogs/advanced.py", "'Remove'"): "no",  # optional model files
    ("app/dialogs/advanced.py", "'Use the graphics chip (AMD, Intel)'"): "no",  # optional download
    ("app/dialogs/script_timing.py", "'Time a script'"): "no",  # accept unchecked times
    ("app/dialogs/viewer_voices.py", "'Rename speaker'"): "no",  # merge speaker identities
    ("app/dialogs/viewer_ear.py", "'Correct by ear'"): "cancel",  # retain the open draft
    ("app/dialogs/viewer_ear.py", "'Unsaved transcript edits'"): "no",  # discard the typing
    ("app/app.py", "title"): "no",                    # switch engine; exit with queued tasks
    ("app/app.py", "'Cancel transcription?'"): "no",
    ("app/app.py", "'Cancel download?'"): "no",
    ("app/app.py", "'Stop web access'"): "no",        # stops server and cancels active server jobs
    ("app/dialogs/advanced.py", "title"): "no",       # move storage folder
    ("app/dialogs/advanced.py", "'Advanced settings'"): "no",          # close without saving the changes
    ("app/dialogs/translate_subtitles.py", "'Discard changes?'"): "no",
    ("app/dialogs/translate_subtitles.py", "'Clear machine drafts'"): "no",
    ("app/dialogs/transcript_viewer.py", "'Discard changes?'"): "no",  # text being typed
    ("app/dialogs/transcript_viewer.py", "'Transcript changed on disk'"): "no",   # overwrite
    ("app/dialogs/transcript_viewer.py", "'Open in Subtitle Edit'"): "no",        # outdated subtitle
    ("app/dialogs/transcript_viewer.py", "'Some files were not updated'"): "no",  # burn stale subtitle
    ("app/dialogs/transcript_viewer.py", "'Rename speaker'"): "no",               # merge speaker identities
    ("app/dialogs/transcript_viewer.py", "'Save changes  ({shortcut})'"): "no",    # adopt legacy exports
    ("app/dialogs/presets.py", "'Replace preset?'"): "no",
    ("app/dialogs/presets.py", "'Delete preset?'"): "no",
    ("app/services/integrations_service.py", "'Replace .otr file?'"): "cancel",   # Yes replaces
    ("app/services/integrations_service.py", "'Some files were not updated'"): "no",  # stale SRT
    ("app/widgets/live_tab.py", "'Watched folder'"): "no",                        # auto-transcribes saved copy
    ("app/widgets/live_tab.py", "'Hold to dictate'"): "no",                      # discards unsent speech
}

# "Yes" is the helpful, harmless answer (open, save, download, show, continue).
HARMLESS = {
    ("app/dialogs/picture_review.py", "'Unsaved transcript edits'"),  # recover corrections
    ("app/widgets/live_tab.py", "'Show words as I speak'"),  # optional model download
    ("app/dialogs/timed_words.py", "title"),  # regrouping, one edit with undo
    ("app/dialogs/viewer_speakers.py", "title"),  # speaker labels, one edit with undo
    ("app/dialogs/viewer_recovery.py", "'Unsaved transcript edits'"),  # restore as one edit
    ("app/app.py", "'Convert transcript'"),
    ("app/app.py", "'Open transcript'"),
    ("app/app.py", "'Offline mode is on'"),
    ("app/app.py", "'{feature} needs a download'"),
    ("app/app.py", "'Resume interrupted transcriptions?'"),
    ("app/app.py", "'Resume unfinished work?'"),
    ("app/app.py", "'Resume'"),                                # Yes = go on with the saved part; No keeps it
    ("app/app.py", "'Whisper model required'"),
    ("app/app.py", "'Check for updates'"),
    ("app/app.py", "'Model for {language}'"),                  # Yes = use a one-language model; Switch back undoes it
    ("app/app.py", "'Add files'"),                             # Yes = queue the files picked with Browse
    ("app/app.py", "'Locate file…'"),                          # Yes = queue a separate run
    ("app/dialogs/model_download.py", "title"),
    ("app/dialogs/transcript_viewer.py", "'Unsaved transcript edits'"),   # Yes = save
    ("app/dialogs/translate_subtitles.py", "'Translate subtitles…'"),  # new copy with original lines
    ("app/dialogs/transcript_viewer.py", "'Bilingual subtitle'"),
    ("app/dialogs/transcript_viewer.py", "'Unsaved edits'"),              # Yes = save
    ("app/dialogs/transcript_viewer.py", "'Remove fillers'"),             # an edit, not saved yet
    ("app/app.py", "'Save video with switchable subtitles…'"),    # writes a new copy
    ("app/dialogs/transcript_viewer.py", "'Correct timing drift?'"),  # timing edit with undo
    ("app/dialogs/transcript_viewer.py", "'Bilingual subtitle saved'"),  # one more new file
    ("app/dialogs/transcript_viewer.py", "title"),                 # timing edits, each with undo
    ("app/dialogs/transcript_viewer.py", "'Apply line break'"),           # edit the draft with undo available
    ("app/widgets/hardware_wizard.py", "'Install GPU support'"),
    ("app/widgets/live_tab.py", "'Unsaved live transcript'"),             # Yes = save
    ("app/widgets/subtitle_edit.py", "'Subtitle Edit not found'"),
}

_ASKS = ("askyesno", "askyesnocancel", "askokcancel", "askretrycancel", "askquestion")
# Translation calls around a title (app/i18n.py): the dialog is listed by its English text.
_MARKERS = {"_": 0, "translate": 0, "pgettext": 1}


def _title(node: ast.expr) -> str:
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in _MARKERS and len(node.args) > _MARKERS[node.func.id]):
        return ast.unparse(node.args[_MARKERS[node.func.id]])
    return ast.unparse(node)


def _calls() -> list[tuple[str, int, str, dict[str, Any]]]:
    found: list[tuple[str, int, str, dict[str, Any]]] = []
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = "app/" + path.relative_to(APP).as_posix()
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in _ASKS and node.args):
                kwargs = {k.arg: ast.literal_eval(k.value) for k in node.keywords
                          if k.arg == "default" and isinstance(k.value, ast.Constant)}
                found.append((rel, node.lineno, _title(node.args[0]), kwargs))
    return found


def test_the_scan_sees_the_dialogs() -> None:
    assert len(_calls()) >= 20  # a broken scan would pass everything below


def test_every_yes_no_dialog_is_classified() -> None:
    unknown = [
        f"{rel}:{line} {title}" for rel, line, title, _k in _calls()
        if (rel, title) not in DESTRUCTIVE and (rel, title) not in HARMLESS
    ]
    assert not unknown, "classify these new Yes/No dialogs in DESTRUCTIVE or HARMLESS: " + "; ".join(unknown)


def test_the_classified_dialogs_still_exist() -> None:
    present = {(rel, title) for rel, _line, title, _k in _calls()}
    gone = sorted((set(DESTRUCTIVE) | HARMLESS) - present)
    assert not gone, f"remove from the lists: {gone}"


@pytest.mark.parametrize("rel, title", sorted(DESTRUCTIVE))
def test_a_destructive_confirmation_defaults_to_the_safe_answer(rel: str, title: str) -> None:
    sites = [(line, kwargs) for r, line, t, kwargs in _calls() if (r, t) == (rel, title)]
    assert sites
    for line, kwargs in sites:
        assert kwargs.get("default") == DESTRUCTIVE[(rel, title)], f"{rel}:{line} {title}"
