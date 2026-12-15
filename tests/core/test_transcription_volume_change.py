"""A completed decode must not follow a reused mount point."""
import json
from pathlib import Path

import pytest

from core import transcriber as tr
from core.backends.base import LanguageInfo
from core.task import TranscriptionTask
from tests.core.test_transcription_endpoint_bounds import endpoint_case


@pytest.mark.parametrize("change", ["decode", "post", "render", "unchanged"])
def test_exchange_after_decode_keeps_words_off_replacement_drive(
    endpoint_case, tmp_path, monkeypatch, change,
):
    folder = tmp_path / "Field"
    folder.mkdir()
    media = folder / "recording.wav"
    media.write_bytes(endpoint_case.audio.read_bytes())
    task = TranscriptionTask(str(media))
    task.output_formats = ["json"]
    tr.config["transcribe_backend"] = "mlx_whisper"

    def exchange():
        folder.rename(tmp_path / "first")
        folder.mkdir()
        media.write_bytes(b"someone else's recording")

    class Backend:
        def transcribe_to_segments(self, *args, **kwargs):
            if change == "decode":
                exchange()
            return [{"start": 0.0, "end": 1.0, "text": "original words"}], LanguageInfo("en", 0.9)

    def post(*args, **kwargs):
        assert change != "decode"
        if change == "post":
            exchange()
        return 0

    monkeypatch.setattr(tr, "_get_alt_backend", lambda *args: Backend())
    monkeypatch.setattr(tr, "_run_post_pipeline", post)
    monkeypatch.setattr(tr.media_audio, "probe_audio_tracks", lambda path: [])
    if change == "render":
        def render(*args):
            exchange()
            return "[]"
        monkeypatch.setattr(tr, "get_writer", lambda fmt: render)
    if change == "unchanged":
        tr.transcribe(task)
        assert task.output_paths == [str(media.with_suffix(".json"))]
        return

    with pytest.raises(tr._OutputRecoveryError) as caught:
        tr.transcribe(task)
    kept = Path(caught.value.recovery_path)
    assert kept.parent == tmp_path / "transcript-recovery"
    payload = json.loads(kept.read_text(encoding="utf-8"))
    assert payload["segments"][0]["text"] == "original words"
    assert not payload["source_path"]
    assert not task.output_paths
    assert bool(endpoint_case.writes) == (change == "render")
    assert list(folder.iterdir()) == [media]


def test_replaced_recording_cannot_receive_partial_subtitles(endpoint_case, tmp_path):
    task = TranscriptionTask(str(endpoint_case.audio))
    tr._note_run_identity(task)
    endpoint_case.audio.write_bytes(b"new recording")
    detail = tr._save_partial_subtitles(
        task, [{"start": 0.0, "end": 1.0, "text": "paid words"}], None,
    )
    assert not endpoint_case.audio.with_suffix(".partial.srt").exists()
    kept, = (tmp_path / "transcript-recovery").glob("*.json")
    assert str(kept) in detail
    data = json.loads(kept.read_text(encoding="utf-8"))
    assert data["source_path"] == "" and data["segments"][0]["text"] == "paid words"
