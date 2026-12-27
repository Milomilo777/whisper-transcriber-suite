"""Only transcription subtitle files should acquire word-timed display breaks."""
from copy import deepcopy
from pathlib import Path
import re

import pytest
from hypothesis import given, strategies as st

from core import corrections, subtitle_qc as qc, subtitle_split, transcriber as tr
from core.task import TranscriptionTask
from core.writers import get_writer
from core.writers.ass import fmt_ass_time
from core.writers.base import fmt_vtt_time, karaoke_tokens_with_breaks
from tests.core.test_transcription_endpoint_bounds import (
    Segment, Word, endpoint_case, install_model, output_task,
)


def cue(tokens, sep=" ", step=.5):
    words = [dict(start=i * step, end=(i + 1) * step, word=w) for i, w in enumerate(tokens)]
    return dict(start=0, end=words[-1]["end"], text=sep.join(tokens), words=words)


@pytest.mark.parametrize("lang,tokens,sep", [
    ("en", ["Go", "home", "now."], " "),
    ("fa", ["می‌روم", "خانه", "امروز؟"], " "),
    ("ar", ["هل", "تعود", "اليوم؟"], " "),
    ("zh", ["我们", "今天", "回家。"], ""),
    ("th", ["เรา", "ไป", "บ้าน"], ""),
    ("vi", ["Tôi", "về", "nhà."], " "),
])
def test_save_subtitles_only(tmp_path, lang, tokens, sep):
    row = cue(tokens * 18, sep)
    original = deepcopy(row)
    base = tmp_path / "صدا"
    audio = str(base.with_suffix(".wav"))
    for _ in range(2):
        tr._write_outputs(str(base), [row], audio, ["srt", "vtt", "ass", "json", "txt"], lang=lang)
        for fmt in ("txt", "json"):
            assert base.with_suffix("." + fmt).read_text("utf8") == get_writer(fmt)([original], audio)
        srt = base.with_suffix(".srt").read_text("utf8")
        count = srt.count(" --> ")
        assert count >= 4
        vtt = base.with_suffix(".vtt").read_text("utf8")
        ass = base.with_suffix(".ass").read_text("utf8")
        assert vtt.count(" --> ") == ass.count("Dialogue: ") == count
        assert re.findall(r"<c>(.*?)</c>", vtt) == tokens * 18
        assert re.findall(r"\{\\k50\}([^ {\\\n]+)", ass) == tokens * 18
        at = 0
        for block in vtt.strip().split("\n\n")[1:]:
            start = at
            at += block.count("<c>") / 2
            assert block.splitlines()[0] == f"{fmt_vtt_time(start)} --> {fmt_vtt_time(at)}"
            assert f"Dialogue: 0,{fmt_ass_time(start)},{fmt_ass_time(at)}," in ass
            for i in range(int(start * 2) + 1, int(at * 2)):
                assert f"<{fmt_vtt_time(i / 2)}>" in block
        lines = [c.splitlines()[2:] for c in srt.strip().split("\n\n")]
        assert all(1 <= len(pair) <= 2 for pair in lines)
        assert sep.join(line for pair in lines for line in pair) == row["text"]
        assert max(qc.visible_length(s) for pair in lines for s in pair) <= qc.limits_for_language(lang).max_line_chars
        assert row == original
    task = TranscriptionTask(audio)
    tr._save_partial_subtitles(task, [row], None, lang, corrected=True)
    assert Path(task.output_paths[0]).read_text("utf8") == srt


def test_sentence_and_speed():
    row = cue(["seven"] * 8 + ["stop."] + ["seven"] * 9)
    assert subtitle_split.subtitle_cues([row], "en")[0]["text"].strip().endswith("stop.")
    # The sentence edge would leave 53 characters on screen for just one second.
    for i, w in enumerate(row["words"]):
        w.update(start=i / 9 if i < 9 else i - 8, end=(i + 1) / 9 if i < 9 else i - 7)
    row["end"] = 10
    parts = subtitle_split.subtitle_cues([row], "en")
    assert len(parts) == 2
    assert all(qc.visible_length(p["text"].strip()) <= 20 * (p["end"] - p["start"]) for p in parts)


def test_resume_keeps_a_pause_and_the_saved_prefix(endpoint_case, monkeypatch):
    monkeypatch.setattr(tr, "_pcm_duration", lambda path, **kwargs: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.)
    task = output_task(endpoint_case)
    tr._write_periodic_checkpoint(task, [dict(start=0., end=.5, text="Yes.")], .5, "en", .99, None)
    monkeypatch.setattr(tr._resume_seam, "overlap", lambda saved, cursor: (0., ""))
    tokens = ["No."] + [f"word{i}" for i in range(1, 55)]
    words = [Word(i / 2 + 1, i / 2 + 1.5, w) if i < 27 else Word(i / 2 + 10, i / 2 + 10.5, w)
             for i, w in enumerate(tokens)]
    install_model(monkeypatch, [Segment(1., 37.5, " ".join(tokens), words)], duration=60.)
    assert tr.resume_transcription(task)
    srt = endpoint_case.audio.with_suffix(".srt").read_text("utf8")
    blocks = srt.strip().split("\n\n")
    assert len(blocks) > 3
    assert [s for block in blocks for s in " ".join(block.splitlines()[2:]).split()] == ["Yes.", *tokens]
    assert " --> 00:00:14,500" in srt and "00:00:23,500 --> " in srt
    assert len(endpoint_case.writes[-1]) == 3


def test_preceding_zero_cue_cannot_absorb_a_repeated_prefix():
    row = cue(["seven"] * 8 + ["stop."] + ["seven"] * 9)
    prefix = dict(start=0, end=0, text=" ".join(row["text"].split()[:9]))
    rows = [prefix, row]
    for fmt in ("srt", "vtt"):
        saved = get_writer(fmt)(subtitle_split.subtitle_cues(rows, "en"))
        assert saved.count("stop.") == 2
    assert len(subtitle_split.subtitle_cues([dict(prefix, start=-.1, end=0), row], "en")) == 2
    assert len(subtitle_split.subtitle_cues([cue(["earlier"]), dict(row, start=0)], "en")) == 3


def test_blank_record_still_bounds_start_only_ass():
    rows = [dict(start=0, end=0, text="Go"), dict(start=.2, end=.4, text=" ")]
    assert get_writer("ass")(subtitle_split.subtitle_cues(rows, "en")) == get_writer("ass")(rows)


def test_damaged_optional_metadata_does_not_abort_export():
    row = dict(cue(["خانه"] * 30), language=123)
    assert len(subtitle_split.subtitle_cues([row], "fa")) > 1
    assert get_writer("srt")(subtitle_split.subtitle_cues([None, row, None], "fa")).count("خانه") == 30


def test_correction_expansion_does_not_create_a_measured_boundary():
    rows, _ = corrections.correct_segments([cue(["NYC"], step=8)], corrections.parse("NYC = New York").rules)
    assert rows[0]["text"] == "New York"
    assert subtitle_split.subtitle_cues(rows, "en") == rows


def test_wrap_can_replace_a_separator_even_when_no_time_to_split():
    row = cue(["a" * 42, "b" * 42], step=.75)
    part, = subtitle_split.subtitle_cues([row], "en")
    assert part["text"].splitlines() == ["a" * 42, "b" * 42]


def test_limits_include_label_but_never_force_a_flash():
    short = cue(["x" * 22] * 4, step=.25)
    assert len(subtitle_split.subtitle_cues([short], "en")) == 1
    row = dict(cue(["1234567890"] * 7), speaker="Interviewer")
    for p in subtitle_split.subtitle_cues([row], "en"):
        assert len("Interviewer: " + p["text"].splitlines()[0].strip()) <= 42


def test_ambiguous_or_edited_rows_keep_their_boundaries():
    row = cue(["No.", "No.", "می‌روم"] * 18)
    for bad in (dict(row, words=[]), dict(row, text=row["text"] + " No."),
                dict(row, translation="paired"), dict(row, words=list(reversed(row["words"]))),
                dict(row, end=1), dict(row, text=row["text"].replace(" ", "\n", 1))):
        assert subtitle_split.subtitle_cues([bad], "fa") == [bad]
    assert subtitle_split.subtitle_cues([row, row], "fa")[0] == row


@given(st.lists(st.sampled_from(["No.", "No", "می‌روم", "نعم", "家", "回家。", "ไป", "a\u0301", "2.3", "a b"]),
                min_size=1, max_size=90), st.sampled_from(["", " ", "  "]), st.sampled_from([.125, .5, 1.]))
def test_each_word_stays_at_its_own_time(tokens, sep, step):
    row = cue(tokens, sep, step)
    original = deepcopy(row)
    parts = subtitle_split.subtitle_cues([row], None)
    assert row == original
    assert [w for p in parts for w in p["words"]] == original["words"]
    assert subtitle_split.subtitle_cues(parts, None) == parts
    for p in parts:
        assert karaoke_tokens_with_breaks(p)
        assert (p["start"], p["end"]) == (p["words"][0]["start"], p["words"][-1]["end"])
        assert "".join(p["text"].split()) == "".join("".join(w["word"].split()) for w in p["words"])
