"""Only reuse a complete timed transcript belonging to the selected take."""
from contextlib import closing
import json
import os

import pytest

from core import voice_note as vn
from core.history import HistoryDB
from core.writers import json_writer, srt

_ROWS = [{"start": 63.2, "end": 65, "text": "\u0645\u06cc\u200c\u0631\u0648\u0645 \u4e2d\u6587"}]


def _pair(folder, suffix=".json"):
    audio = folder / "take.1.wav"
    audio.write_bytes(b"selected")
    os.utime(audio, (100000, 100000))
    side = audio.with_suffix(suffix)
    side.write_text((json_writer if suffix == ".json" else srt).write(_ROWS), encoding="utf-8")
    return audio, side


def test_adjacent_json_first(tmp_path):
    audio, side = _pair(tmp_path)
    audio.with_suffix(".srt").write_text(srt.write([dict(_ROWS[0], text="other")]), encoding="utf-8")
    with closing(HistoryDB(tmp_path / "history.db")) as db:
        for history in (None, db):
            result = vn.beside(audio, audio.stat(), history)
            assert "00:01:03" in result and _ROWS[0]["text"] in result and "other" not in result


@pytest.mark.parametrize("bad", [None, {"start": True}, {"start": 0, "end": True}, {"end": 0}, {"end": float("inf")},
                                 {"text": 3}, {"text": " "}, {"audio_repaired": True}])
def test_no_partial_json(tmp_path, bad):
    audio, side = _pair(tmp_path)
    side.write_text(json.dumps([*_ROWS, dict(_ROWS[0], **bad) if bad else None]), encoding="utf-8")
    assert not vn.beside(audio, audio.stat())


@pytest.mark.parametrize("change", ["ambiguous", "old", "changed", "damaged", "missing", "partial"])
def test_unsafe_neighbor(tmp_path, change):
    audio, side = _pair(tmp_path)
    before = audio.stat()
    if change == "ambiguous":
        audio.with_suffix(".MKV").touch()
    elif change == "old":
        os.utime(side, (2000, 2000))
    elif change == "changed":
        audio.write_bytes(b"replacement")
        os.utime(audio, (120000, 120000))
    elif change == "damaged":
        side.write_bytes(side.read_bytes()[:-3])
    elif change == "missing":
        side.rename(audio.with_suffix(".partial.json"))
    else:
        side.write_text(json.dumps({"segments": _ROWS, "partial": True}), encoding="utf-8")
    assert not vn.beside(audio, before)


@pytest.mark.parametrize("suffix", [".json", ".srt"])
def test_finished_run(tmp_path, suffix):
    audio, side = _pair(tmp_path, suffix)
    stamp = audio.stat()
    with closing(HistoryDB(tmp_path / "history.db")) as db:
        if suffix == ".srt":
            assert not vn.beside(audio, stamp, db)
        for options in ({}, {"clip_end": 68}):
            run = db.insert_transcription(str(audio), run_options=options)
            assert db.finish_transcription(run, "finished", [str(side)])
            result = vn.beside(audio, stamp, db)
            assert not result if options else "00:01:03" in result


@pytest.mark.parametrize("change", ["alias", "swap", "empty", "surrogate"])
def test_side_integrity(tmp_path, monkeypatch, change):
    audio, side = _pair(tmp_path)
    if change == "alias":
        os.link(side, tmp_path / "other.json")
    elif change == "swap":
        read = vn._read

        def swap(path, limit):
            data = read(path, limit)
            path.write_bytes(b"changed")
            return data

        monkeypatch.setattr(vn, "_read", swap)
    elif change == "empty":
        side.write_text("[]", encoding="utf-8")
    else:
        side.write_text(json.dumps([dict(_ROWS[0], text="\ud800")]), encoding="utf-8")
    assert not vn.beside(audio, audio.stat())


def test_damaged_srt(tmp_path):
    audio, side = _pair(tmp_path, ".srt")
    with closing(HistoryDB(tmp_path / "history.db")) as db:
        run = db.insert_transcription(str(audio))
        assert db.finish_transcription(run, "finished", [str(side)])
        side.write_bytes(side.read_bytes().replace(b"1\r\n", b"9\r\n").replace(b"1\n", b"9\n"))
        assert not vn.beside(audio, audio.stat(), db)


def test_wrong_stream_and_valid_alternative(tmp_path):
    audio, side = _pair(tmp_path)
    side.write_text(json_writer.write([dict(_ROWS[0], audio_track=1)]), encoding="utf-8")
    assert not vn.beside(audio, audio.stat())
    subtitle = side.with_suffix(".srt")
    subtitle.write_text(srt.write(_ROWS), encoding="utf-8")
    with closing(HistoryDB(tmp_path / "history.db")) as db:
        run = db.insert_transcription(str(audio))
        assert db.finish_transcription(run, "finished", [str(subtitle)])
        assert "00:01:03" in vn.beside(audio, audio.stat(), db)
        side.write_bytes(b"unrelated")
        assert "00:01:03" in vn.beside(audio, audio.stat(), db)
