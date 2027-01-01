"""Translations typed in 2.8.0 vanish from lines with italics or "&" once the subtitle was edited."""
import sqlite3
from contextlib import closing

from core import subtitle_translate as st

CUES = """1
00:00:01,000 --> 00:00:02,000
<i>Hello there</i>

2
00:00:03,000 --> 00:00:04,000
A plain line

"""


def test_typed_lines_follow_an_edited_subtitle_after_the_update(tmp_path, monkeypatch):
    source, drafts = tmp_path / "film.srt", tmp_path / "drafts"
    source.write_text(CUES, encoding="utf-8")

    # 2.8.0 stored the text without markup and had no table of suggestions.
    with monkeypatch.context() as old:
        old.setattr(st.Line, "key_text", property(lambda line: line.original))
        draft = st.Draft.open(source, "fa", folder=drafts)
        draft.keep(0, "سلام", 0)
        draft.keep(1, "خط ساده", 1)
        with closing(sqlite3.connect(draft.database)) as db, db:
            db.execute("DROP TABLE suggestions")

    # The user corrects one time in the subtitle, updates the app and opens it again.
    source.write_text(CUES.replace("00:00:03,000", "00:00:02,900"), encoding="utf-8")
    draft = st.Draft.open(source, "fa", folder=drafts)
    assert [line.translation for line in draft.lines] == ["سلام", "خط ساده"]  # now: ["", "خط ساده"]
