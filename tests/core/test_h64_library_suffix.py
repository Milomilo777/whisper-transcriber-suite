"""Use the same named source that Last result already handles."""
from app.domain.task_outputs import pick_transcript_json
from core import finish_hooks


def test_chapters_in_media_name_does_not_hide_speech_from_finish_hooks(tmp_path, monkeypatch):
    from core import transcriber

    monkeypatch.setattr(transcriber, "config", {"output_filename_template": "{base}.{ext}"})
    source = tmp_path / "talk.chapters.wav"
    source.write_bytes(b"recording")
    outputs = transcriber._write_outputs(
        str(tmp_path / source.stem), [{"start": 1, "end": 2, "text": "We agree."}],
        str(source), ["json"], chapters=[],
    )
    assert pick_transcript_json(outputs, str(source)) == str(tmp_path / "talk.chapters.json")
    job = finish_hooks.FinishedJob(
        job_id="h1", title=source.stem, source=str(source), status="finished", output_paths=outputs,
    )
    sent = []

    def capture(url, job, *, include_text, segments, **kwargs):
        sent.append(finish_hooks.webhook_payload(job, include_text=include_text, segments=segments))

    monkeypatch.setattr(finish_hooks, "send_webhook", capture)
    finish_hooks.deliver({
        "obsidian_vault_dir": str(tmp_path), "finish_webhook_url": "https://example.invalid/",
        "finish_webhook_include_text": True,
    }, job)

    notes = [p.read_text(encoding="utf-8") for p in tmp_path.glob("*.md")]
    assert (sent[0]["transcript"], any("We agree." in note for note in notes)) == ("We agree.", True)


def test_actual_chapter_sidecar_does_not_supply_transcript_text(tmp_path):
    chapters = tmp_path / "talk.chapters.json"
    chapters.write_text('[{"start":0,"end":4,"title":"Private title","segment_start":0}]', encoding="utf-8")
    assert finish_hooks.load_segments([str(chapters)]) == []
    text = tmp_path / "talk.txt"
    text.write_text("Speech", encoding="utf-8")
    assert finish_hooks.load_segments([str(chapters), str(text)]) == [{"text": "Speech"}]
