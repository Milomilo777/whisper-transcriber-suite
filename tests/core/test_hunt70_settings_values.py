"""Typed numbers and broken characters in settings."""
import json

import pytest

from core import config as c


@pytest.mark.parametrize("text, number", [
    ("80", 80), (" 80 ", 80), ("80,5", 80.5), ("۸۰٫۵", 80.5), ("٨٠", 80),
    ("1,000", None), ("abc", None), ("", None), ("-5", None), ("80 85,1", 8085.1),
])
def test_read_number(text, number):
    assert c.read_number(text) == number


def test_broken_characters_do_not_block_a_save(tmp_path):
    path = tmp_path / "config.json"
    c._write_disk_dict(str(path), {
        "hotwords": "a\ud800b", "corrections": [{"x\udc00": "\ud83d\ude00"}], "batch_size": 4})
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == {"hotwords": "a\ufffdb", "corrections": [{"x\ufffd": "\U0001F600"}], "batch_size": 4}
