"""JSON can represent the detector verdict and the segment language."""
import json
from pathlib import Path

from core.convert import convert_file
from core.writers import json_writer


def test_json_conversion_carries_the_viewers_review_flags(tmp_path):
    cue = {
        "start": 0.0, "end": 2.0, "text": "Thanks for watching.",
        "language": "en", "suspect": True, "suspect_reason": "repetition",
    }
    source = tmp_path / "review.json"
    source.write_text(json_writer.write([cue]), encoding="utf-8")
    result = Path(convert_file(str(source), "json"))
    assert result != source
    assert json.loads(result.read_text(encoding="utf-8")) == [cue]
    assert json.loads(source.read_text(encoding="utf-8")) == [cue]
