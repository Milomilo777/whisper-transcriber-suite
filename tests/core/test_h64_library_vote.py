"""Comparison preferences refer to versions chosen by the user."""
from pathlib import Path

from core.history import HistoryDB


def test_new_rerun_does_not_inherit_a_deleted_results_vote(tmp_path, monkeypatch):
    from core import transcriber

    monkeypatch.setattr(transcriber, "config", {"output_filename_template": "{base}.{ext}"})
    media = tmp_path / "talk.wav"
    media.write_bytes(b"recording")
    with HistoryDB(tmp_path / "history.db") as db:
        def run(model, text):
            row = db.insert_transcription(str(media), model=model)
            outputs = transcriber._write_outputs(
                str(tmp_path / "talk"), [{"start": 0, "end": 1, "text": text}],
                str(media), ["json"], chapters=[],
            )
            assert db.finish_transcription(row, "finished", outputs)
            return next(p for p in outputs if p.endswith(".json"))

        original = run("tiny", "first")
        prior = run("small", "reviewed")
        db.record_transcript_comparison(original, prior)
        db.prefer_transcript(original, prior, prior)
        db.record_transcript_comparison(original, prior)
        assert db.transcript_comparison_for(original) == (original, prior, prior)

        Path(prior).unlink()
        current = run("medium", "unreviewed")
        assert current == prior
        db.record_transcript_comparison(original, current)
        assert db.transcript_comparison_for(original) == (original, current, None)
        db.prefer_transcript(original, current, current)
        run("large", "unrelated rerun")
        assert db.transcript_comparison_for(original) == (original, current, current)


def test_reused_lower_number_becomes_the_latest_comparison(tmp_path):
    original, first, second = [str(tmp_path / f"talk{i}.json") for i in ("", " (1)", " (2)")]
    with HistoryDB(tmp_path / "history.db") as db:
        db.record_transcript_comparison(original, first)
        db.record_transcript_comparison(original, second)
        assert db.transcript_comparison_for(original)[1] == second
        run = db.insert_transcription("talk.wav")
        db.finish_transcription(run, "finished", [first])
        db.record_transcript_comparison(original, first)
        assert db.transcript_comparison_for(original) == (original, first, None)


def test_duplicate_finish_keeps_vote_and_unencodable_output_is_saved(tmp_path):
    original, result = str(tmp_path / "talk.json"), str(tmp_path / "talk (1).json")
    with HistoryDB(tmp_path / "history.db") as db:
        row = db.insert_transcription("talk.wav")
        paths = [result, "bad\ud800.json"]
        assert db.finish_transcription(row, "finished", paths)
        assert db.list_transcriptions()[0]["output_paths"] == paths
        db.record_transcript_comparison(original, result)
        db.prefer_transcript(original, result, result)
        assert db.finish_transcription(row, "finished", paths)
        assert db.transcript_comparison_for(original) == (original, result, result)
