"""A saved log can end with a valid final object but no line terminator."""
import json

from core import synthetic_audio
from tests.core.test_tts_job import _write_wav


def test_consent_append_preserves_unterminated_last_record(tmp_path):
    log = tmp_path / "consent.jsonl"
    reference = tmp_path / "reference.wav"
    _write_wav(str(reference), 5)

    def append(index):
        output = tmp_path / f"output-{index}.wav"
        _write_wav(str(output), 1, value=index)
        synthetic_audio.tag_wav(output)
        return synthetic_audio.append_consent_record(
            output, [str(reference)], consent_accepted=True, engine="omnivoice", log_path=log)

    first = append(1)
    log.write_bytes(log.read_bytes().rstrip(b"\r\n"))
    assert json.loads(log.read_text(encoding="utf-8")) == first
    second = append(2)
    third = append(3)
    records = log.read_text(encoding="utf-8").splitlines()
    assert len(records) == 3
    assert [json.loads(line) for line in records] == [first, second, third]
